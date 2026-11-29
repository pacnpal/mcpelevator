"""Exercise two independent notebook publishers through a disposable gateway."""

import argparse
import asyncio
import base64
import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

import core_mcp_fixture
import httpx
from fastmcp import Client
from fastmcp.skills import SkillsClientExtension
from mcp.types import ResourceLink, TextContent, TextResourceContents

ROOT = Path(__file__).resolve().parents[1]
PUBLISHER = Path(__file__).with_name("two_lab_fixture.py")
GROUP = "/g/labs/mcp"

# Inputs and independent expected findings for notebooks with identical filenames.
LABS = {
    "north": ("450 ms", "0.2 s", "250 ms"),
    "south": ("0.8 s", "300 ms", "0.5 s"),
}


def write_notebooks(root):
    notebooks = {}
    for lab, (first, second, _) in LABS.items():
        directory = root / lab
        directory.mkdir(parents=True)
        path = directory / "research.ipynb"
        path.write_text(
            json.dumps(
                {
                    "nbformat": 4,
                    "nbformat_minor": 5,
                    "metadata": {
                        "lab": lab.title(),
                        "kernelspec": {"name": "python3", "display_name": "Python 3", "language": "python"},
                    },
                    "cells": [
                        {"cell_type": "markdown", "id": f"{lab}-a", "metadata": {}, "source": f"Run A: {first}"},
                        {"cell_type": "markdown", "id": f"{lab}-b", "metadata": {}, "source": f"Run B: {second}"},
                    ],
                }
            )
        )
        notebooks[lab] = path
    return notebooks


def report(**event):
    print(json.dumps(event), flush=True)


def loopback_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def run_process(command, cwd, env, *, pass_fds=()):
    with subprocess.Popen(
        command, cwd=cwd, env=env, pass_fds=pass_fds, stdout=sys.stderr
    ) as process:
        try:
            yield process
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()


@contextmanager
def run_gateway(cwd, env, port):
    # Reserve the address before spawning so readiness never reaches another gateway.
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", port or 0))
        listener.listen()
        base = f"http://127.0.0.1:{listener.getsockname()[1]}"
        fd = listener.fileno()
        command = [
            sys.executable, "-m", "uvicorn", "app.main:app",
            "--fd", str(fd), "--log-level", "warning",
        ]
        with run_process(command, cwd, env, pass_fds=(fd,)) as gateway:
            listener.close()
            yield base, gateway


async def wait_http(url, process, headers=None):
    async with asyncio.timeout(45), httpx.AsyncClient(trust_env=False) as http:
        while process.poll() is None:
            try:
                if (await http.get(url, headers=headers)).is_success:
                    return
            except httpx.TransportError:
                pass
            await asyncio.sleep(0.2)
    raise RuntimeError(f"Process exited before {url} was ready")


async def register(http, name, command, args=(), env=None, *, tool_policies=()):
    response = await http.post(
        "/api/servers",
        json={
            "name": name, "runner": "command", "enabled": not tool_policies,
            "auth_provider": "none", "command": command,
            "args": list(args), "env": env or {},
        },
    )
    server = response.raise_for_status().json()
    path = f"/api/servers/{server['id']}"
    if tool_policies:
        (await http.put(f"{path}/tool-policies", json={"policies": list(tool_policies)})).raise_for_status()
        (await http.post(f"{path}/enable")).raise_for_status()
    async with asyncio.timeout(45):
        while True:
            status = (await http.get(path)).raise_for_status().json()
            if status["state"] == "running":
                return server
            if status["state"] == "failed":
                raise RuntimeError(f"{name} failed to activate")
            await asyncio.sleep(0.2)


def resource_bytes(block):
    if isinstance(block, TextResourceContents):
        return block.text.encode("utf-8")
    return base64.b64decode(block.blob)


async def skill_records(base, route):
    async with Client(base + route, extensions=[SkillsClientExtension()]) as client:
        assert client.protocol_version == "2026-07-28", client.protocol_version
        skills = await client.list_skills()
        records = {}
        for skill in skills:
            assert skill.frontmatter.name == "review", skill.frontmatter.name
            lab = skill.frontmatter.description.split()[2].lower()
            assert lab not in records, lab
            await client.get_skill(str(skill.uri))
            guide = next(file for file in skill.resources if file.uri.endswith("/units.txt"))
            (resource,) = await client.read_resource(guide.uri)
            units = LABS[lab][0].split()[-1]
            expected = f"{lab.title()} reports comparisons in {units}.\n"
            observed = resource_bytes(resource).decode()
            assert observed == expected, observed
            records[lab] = observed.removesuffix(".\n").rsplit(" ", 1)[1]
        report(
            client=f"FastMCP {version('fastmcp')}",
            revision=client.protocol_version,
            transport="Streamable HTTP",
            operation="skills/list, skills/get, resources/read",
            route=route,
            units=records,
        )
        return records


async def submit(base, route, submissions):
    receipts = {}
    async with Client(base + route, mode="legacy") as client:
        revision = client.protocol_version
        for prefix, units in submissions.items():
            request_id = f"qualification-{prefix}"
            missing = await client.call_tool(prefix + "compare", {"request_id": request_id})
            assert missing.structured_content == {"required": "units", "choices": ["ms", "s"]}
            args = {"units": units, "request_id": request_id}
            receipt = (await client.call_tool(prefix + "compare", args)).structured_content
            retry = (await client.call_tool(prefix + "compare", args)).structured_content
            assert receipt["job"] == retry["job"], (receipt, retry)
            receipts[prefix] = receipt["job"]
    report(operation="plain compare, units choice and retry", route=route, revision=revision)
    return receipts


async def reopen(base, route, prefix, lab, job, notebook):
    async with Client(base + route, mode="legacy") as client:
        result = await client.call_tool(prefix + "status", {"job": job})
        found = result.structured_content
        assert found["job"] == job
        assert found["cells"] == [f"{lab}-a", f"{lab}-b"], found
        assert found["revision"] == hashlib.sha256(notebook.read_bytes()).hexdigest(), found
        expected = LABS[lab][2]
        finding = f"{lab.title()} research.ipynb: {lab}-a − {lab}-b = {expected}"
        assert result.content[0].text == finding, result.content
        (link,) = [block for block in result.content if isinstance(block, ResourceLink)]
        (data,) = await client.read_resource(link.uri)
        csv = resource_bytes(data)

        status_tool = next(tool for tool in await client.list_tools() if tool.name == prefix + "status")
        (chart,) = await client.read_resource(status_tool.meta["ui"]["resourceUri"])
        assert f'data-lab="{lab.title()}"'.encode() in resource_bytes(chart), chart.uri
        assert chart.mime_type == "text/html;profile=mcp-app", chart.mime_type
        expected_csv = {
            "north": b"cell,value,units\nnorth-a,450,ms\nnorth-b,200,ms\n",
            "south": b"cell,value,units\nsouth-a,0.8,s\nsouth-b,0.3,s\n",
        }
        assert csv == expected_csv[lab], csv
        report(
            operation="plain status + optional chart-data download",
            client=f"FastMCP {version('fastmcp')} / MCP SDK {version('mcp')}",
            revision=client.protocol_version,
            transport="Streamable HTTP",
            route=route,
            status_calls=1,
            csv_bytes=len(csv),
            app_resource_bytes=len(resource_bytes(chart)),
            finding=finding,
            result=found,
            app_tool=prefix + "status",
        )


async def verify_notebooks(base, route, prefix, root, notebooks):
    async with Client(base + route, mode="legacy", timeout=40) as client:
        for lab, path in notebooks.items():
            relative = str(path.relative_to(root))
            await client.call_tool(
                prefix + "use_notebook",
                {"notebook_path": relative, "notebook_name": lab, "mode": "connect"},
            )
            result = await client.call_tool(
                prefix + "read_notebook", {"notebook_name": lab, "response_format": "detailed"}
            )
            text = "\n".join(block.text for block in result.content if isinstance(block, TextContent))
            cells = json.loads(path.read_bytes())["cells"]
            for index, cell in enumerate(cells):
                start = text.index(f"=====Cell {index} | type: markdown")
                end = text.find("=====Cell ", start + 1)
                section = text[start:] if end < 0 else text[start:end]
                assert cell["source"] in section, section
            report(
                operation="Jupyter use_notebook + detailed read_notebook",
                revision=client.protocol_version,
                transport="Streamable HTTP to gateway; stdio to Datalayer",
                route=route,
                notebook=relative,
                ordered_sources=[cell["source"] for cell in cells],
            )


async def qualify_jupyter(base, http, data, root, notebooks, peer_bin):
    config = data / "jupyter"
    config.mkdir()
    token = secrets.token_urlsafe()
    port = loopback_port()
    endpoint = f"http://127.0.0.1:{port}"
    env = {
        "PATH": f"{peer_bin}{os.pathsep}{os.environ['PATH']}",
        "JUPYTER_CONFIG_DIR": str(config),
        "JUPYTER_DATA_DIR": str(config / "data"),
        "JUPYTER_RUNTIME_DIR": str(config / "runtime"),
        "JUPYTER_URL": endpoint,
        "JUPYTER_TOKEN": token,
        "OTEL_SDK_DISABLED": "true",
    }
    with run_process(
        [
            str(peer_bin / "jupyter-lab"), "--no-browser", "--ServerApp.ip=127.0.0.1",
            f"--ServerApp.port={port}", "--ServerApp.port_retries=0",
            f"--ServerApp.root_dir={root}", "--ServerApp.log_level=WARN",
        ],
        config,
        env,
    ) as jupyter:
        await wait_http(endpoint + "/api/status", jupyter, {"Authorization": "token " + token})
        peer = await register(http, "Notebook peer", str(peer_bin / "jupyter-mcp-server"), env=env)
        (await http.put("/api/groups/notebooks", json={"members": [peer["id"]]})).raise_for_status()
        await verify_notebooks(base, f"/s/{peer['slug']}/mcp", "", root, notebooks)
        await verify_notebooks(base, "/g/notebooks/mcp", peer["slug"] + "_", root, notebooks)


async def qualify(data, args):
    root = data / "notebooks"
    notebooks = write_notebooks(root)
    gateway_data = data / "gateway"
    cwd = ROOT / "backend"
    inherited_env = os.environ
    admin = {"Authorization": "Bearer " + secrets.token_urlsafe(32)} if args.published else {}
    if args.core_evidence:
        cwd = data
        inherited_env = {
            "PATH": os.defpath,
            "PYTHONPATH": str(ROOT / "backend"),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        policy_digest = core_mcp_fixture.write_policy(gateway_data)
    env = {
        **inherited_env,
        "MCPE_DATA_DIR": str(gateway_data),
        "MCPE_CONTROL_MCP": "true" if args.core_evidence else "false",
        "MCPE_CATALOG_MIRROR": "false",
        "MCPE_PORT_RANGE_START": "28130" if args.published else "26530",
        "MCPE_PORT_RANGE_END": "28149" if args.published else "26539",
        "MCPE_IDLE_TIMEOUT_S": "0",
    }
    if admin:
        env["MCPE_ADMIN_TOKEN"] = admin["Authorization"].removeprefix("Bearer ")
    with run_gateway(cwd, env, args.port) as (base, gateway):
        await wait_http(base + "/api/health", gateway)
        async with httpx.AsyncClient(base_url=base, timeout=40, trust_env=False, headers=admin) as http:
            if args.published:
                from published_lab_qualification import qualify_publications

                await qualify_publications(base, http, gateway_data, data, notebooks, args.hold)
                return
            publisher = Path(core_mcp_fixture.__file__) if args.core_evidence else PUBLISHER
            if args.core_evidence:
                await core_mcp_fixture.approve_policy(http, policy_digest)
            servers = {}
            for lab, path in notebooks.items():
                policies = (core_mcp_fixture.POLICY,) if args.core_evidence and lab == "north" else ()
                servers[lab] = await register(
                    http, lab.title(), sys.executable, [str(publisher), str(path)], tool_policies=policies,
                )
            ids = [item["id"] for item in servers.values()]
            group_api = "/api/groups/labs"
            (await http.put(group_api, json={"members": ids})).raise_for_status()
            if args.core_evidence:
                await core_mcp_fixture.qualify(base, http, group_api, GROUP, ids[0], notebooks, report)
                return
            expected_labs = {"north": "ms", "south": "s"}
            grouped = await skill_records(base, GROUP)
            assert grouped == expected_labs, grouped
            jobs = await submit(base, GROUP, {lab + "_": units for lab, units in grouped.items()})
            (await http.put(group_api, json={"members": ids[::-1]})).raise_for_status()
            for lab, server in servers.items():
                prefix = server["slug"] + "_"
                await reopen(base, GROUP, prefix, lab, jobs[prefix], notebooks[lab])
                direct = f"/s/{server['slug']}/mcp"
                assert await skill_records(base, direct) == {lab: expected_labs[lab]}
                await reopen(base, direct, "", lab, jobs[prefix], notebooks[lab])
            if args.jupyter_bin:
                await qualify_jupyter(base, http, data, root, notebooks, args.jupyter_bin)
            if args.hold:
                report(operation="ready for interactive client", url=base + GROUP, jobs=jobs)
                await asyncio.Event().wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, help="Use a specific loopback gateway port")
    parser.add_argument("--hold", action="store_true", help="Keep the routes up for an interactive client")
    parser.add_argument("--jupyter-bin", type=Path, help="Bin directory for the pinned Datalayer and JupyterLab installation")
    parser.add_argument("--core-evidence", action="store_true", help="Run supplemental core MCP and cost probes")
    parser.add_argument("--published", action="store_true", help="Qualify published Procedures with two synthetic owners")
    args = parser.parse_args()
    if args.core_evidence and (args.hold or args.jupyter_bin):
        parser.error("--core-evidence runs separately from --hold and --jupyter-bin")
    if args.published and (args.core_evidence or args.jupyter_bin):
        parser.error("--published uses independently packed Procedures")
    if args.jupyter_bin:
        args.jupyter_bin = args.jupyter_bin.resolve(strict=True)
    try:
        with TemporaryDirectory(prefix="mcpe-two-labs-") as data:
            asyncio.run(qualify(Path(data), args))
    except KeyboardInterrupt:
        if not args.hold:
            raise


if __name__ == "__main__":
    main()
