"""Qualify connection diagnosis against disposable local MCP and HTTP fixtures."""

import argparse
import asyncio
import io
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tarfile
from contextlib import (
    ExitStack,
    asynccontextmanager,
    chdir,
    contextmanager,
    redirect_stdout,
)
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
from unittest.mock import patch
from zipfile import ZipFile

import httpx
import httpx2
import uvicorn
from fastapi import FastAPI
from fastmcp import FastMCP
from graphql import build_schema, graphql_sync
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

MATRIX = {
    "runners": [
        "command",
        "npx",
        "uvx",
        "docker",
        "remote-http",
        "remote-sse",
        "openapi",
        "graphql",
    ],
    "direct_diagnosis": ["2026-07-28"],
    "group_diagnosis": ["2026-07-28", "2025-11-25"],
    "client_calls": ["2026-07-28", "2025-11-25"],
    "control_authority": ["admin", "owner", "other-member", "anonymous"],
    "official_conformance": {
        "commit": "96a6f9478b7f2e125cf0360a213383cf57533893",
        "requirements": ["2026-07-28", "2025-11-25"],
        "roles": ["server", "client"],
    },
}
BACKEND = Path(__file__).resolve().parents[1] / "backend"
STDIO = BACKEND / "tests" / "strict_stdio_server_fixture.py"


@contextmanager
def serve(app, listener=None):
    with ExitStack() as stack:
        if listener is None:
            listener = stack.enter_context(socket.socket())
            listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=port,
                log_level="warning",
                timeout_graceful_shutdown=3,
            )
        )
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 15
            while not server.started:
                if not thread.is_alive() or monotonic() >= deadline:
                    raise RuntimeError("Local fixture failed to start")
                sleep(0.02)
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            thread.join(10)


@asynccontextmanager
async def mcp_connection(url, revision, headers=None):
    async with (
        asyncio.timeout(15),
        httpx2.AsyncClient(headers=headers, trust_env=False) as http,
        streamable_http_client(url, http_client=http) as (read, write),
        ClientSession(read, write) as client,
    ):
        if revision == MATRIX["direct_diagnosis"][0]:
            await client.discover()
        else:
            await client.initialize()
        assert client.protocol_version == revision
        yield client


async def mcp_call(url, revision, tool, headers=None):
    async with mcp_connection(url, revision, headers) as client:
        tools = await client.list_tools()
        assert tool in [entry.name for entry in tools.tools]
        answer = await client.call_tool(tool, {})
        assert not answer.is_error
        return answer.structured_content, [
            item.text for item in answer.content if item.type == "text"
        ]


def wait_state(client, path, desired):
    deadline = monotonic() + 24
    while monotonic() < deadline:
        server = client.get(path).raise_for_status().json()
        if server["state"] == desired:
            return server
        if server["state"] in ("failed", "unhealthy"):
            raise RuntimeError(f"{server['runner']} reached {server['state']} before {desired}")
        sleep(0.1)
    raise TimeoutError(f"Server never reached {desired}")


def stage(report, name):
    return next(item for item in report["stages"] if item["stage"] == name)


def check_diagnosis(client, path, **params):
    return client.post(path + "/diagnostics", params=params).raise_for_status().json()


def elapsed(start):
    return round((monotonic() - start) * 1000, 1)


def member_login(client, name):
    user = (
        client.post("/api/users", json={"name": name, "role": "member"}).raise_for_status().json()
    )
    credential = client.post(f"/api/users/{user['id']}/credentials").raise_for_status().json()
    return user["id"], {"Authorization": f"Bearer {credential['token']}"}


async def read_activation_logs(base, server_id, owner, other, marker):
    revision = MATRIX["direct_diagnosis"][0]
    uri = f"mcpelevator://servers/{server_id}/logs"
    args = {"server_id": server_id}
    async with mcp_connection(base + "/api/mcp", revision, owner) as client:
        report = await client.call_tool("run_server_diagnostics", args)
        assert not report.is_error
        assert marker not in json.dumps(report.model_dump(mode="json"))
        values = report.structured_content or json.loads(report.content[0].text)
        assert values["activation_log_uri"] == uri
        log = await client.call_tool("get_server_logs", args)
        assert not log.is_error and marker in log.content[0].text
        resource = await client.read_resource(uri)
        assert marker in resource.contents[0].text
    async with mcp_connection(base + "/api/mcp", revision, other) as client:
        denied = await client.call_tool("get_server_logs", args)
        assert denied.is_error and marker not in denied.content[0].text


def qualify_activation(client, owner_id, owner, other):
    marker = "qualification-startup-marker"
    server = (
        client.post(
            "/api/servers",
            json={
                "runner": "command",
                "command": sys.executable,
                "args": [str(STDIO)],
                "name": "Qualification startup failure",
                "enabled": True,
                "auth_provider": "none",
                "setup_script": f"echo {marker} >&2\nexit 9",
            },
        )
        .raise_for_status()
        .json()
    )
    path = f"/api/servers/{server['id']}"
    client.patch(path, json={"owner_id": owner_id}).raise_for_status()
    wait_state(client, path, "failed")
    started = monotonic()
    failure = check_diagnosis(client, path)
    measured = elapsed(started)
    activation = stage(failure, "activation")
    assert (activation["status"], activation["reason"]) == ("fail", "server_failed")
    assert activation["remedy"] == "Inspect the activation log."
    assert marker not in json.dumps(failure)
    base = str(client.base_url).rstrip("/")
    asyncio.run(read_activation_logs(base, server["id"], owner, other, marker))
    client.patch(path, json={"setup_script": ""}).raise_for_status()
    wait_state(client, path, "running")
    recovered = check_diagnosis(client, path)
    assert stage(recovered, "discovery")["status"] == "pass"
    verify_pong(
        asyncio.run(mcp_call(base + recovered["route"], MATRIX["direct_diagnosis"][0], "ping"))
    )
    client.post(path + "/disable").raise_for_status()
    return {
        "reason": activation["reason"],
        "remedy": activation["remedy"],
        "elapsed_ms": measured,
        "authorized_log_reads": ["tool", "resource"],
        "other_member_log": "denied",
        "actionable": True,
        "remediated": True,
    }


def qualify_authority(client, path, group, server, tool, verify):
    owner_id, owner = member_login(client, "Qualification Owner")
    _, other = member_login(client, "Qualification Other")
    client.patch(path, json={"owner_id": owner_id}).raise_for_status()
    visibility = {}
    for role, headers, expected in (
        ("admin", {}, (200, 200)),
        ("owner", owner, (200, 403)),
        ("other-member", other, (404, 404)),
        ("anonymous", {"Authorization": ""}, (401, 401)),
    ):
        direct = client.post(path + "/diagnostics", headers=headers)
        grouped = client.post(path + "/diagnostics", headers=headers, params={"group": group})
        assert (direct.status_code, grouped.status_code) == expected
        if direct.is_success:
            assert direct.json()["caller_role"] == ("admin" if role == "admin" else "member")
        visibility[role] = {"direct": direct.status_code, "group": grouped.status_code}

    local_edit = client.patch(path, headers=owner, json={"args": []})
    assert local_edit.status_code == 403

    group_path = f"/api/groups/{group}"
    client.put(group_path, json={"members": []}).raise_for_status()
    exclusion = stage(check_diagnosis(client, path, group=group), "configuration")
    assert (exclusion["status"], exclusion["reason"]) == ("fail", "group_excluded")
    client.put(group_path, json={"members": [server["id"]]}).raise_for_status()
    client.patch("/api/settings", json={"default_auth_provider": "bearer"}).raise_for_status()
    report = check_diagnosis(client, path, group=group)
    assert report["route_credential"] == "anonymous"
    refusal = stage(report, "route")
    assert (refusal["status"], refusal["reason"]) == ("unknown", "client_authentication_untested")
    token = (
        client.post(
            "/api/tokens",
            json={"name": "Qualification group credential", "scope": f"group:{group}"},
        )
        .raise_for_status()
        .json()["token"]
    )
    verify(
        asyncio.run(
            mcp_call(
                str(client.base_url).rstrip("/") + report["route"],
                MATRIX["group_diagnosis"][0],
                f"{server['slug']}_{tool}",
                headers={"Authorization": f"Bearer {token}"},
            )
        )
    )
    client.patch("/api/settings", json={"default_auth_provider": "none"}).raise_for_status()
    return {
        "visibility": visibility,
        "owner_without_local_runner_edit": local_edit.status_code,
        "group_exclusion": exclusion["reason"],
        "protected_group": {key: refusal[key] for key in ("stage", "status", "reason")},
        "scoped_group_call": "pass",
        "failed_activation": qualify_activation(client, owner_id, owner, other),
    }


def sample_runner(client, runner, launch, tool, verify):
    started = monotonic()
    server = (
        client.post(
            "/api/servers",
            json={
                **launch,
                "name": f"Qualification {runner}",
                "enabled": True,
                "auth_provider": "none",
            },
        )
        .raise_for_status()
        .json()
    )
    path = f"/api/servers/{server['id']}"
    route = f"/s/{server['slug']}/mcp"
    revision = MATRIX["direct_diagnosis"][0]
    base = str(client.base_url).rstrip("/")
    wait_state(client, path, "running")
    verify(asyncio.run(mcp_call(base + route, revision, tool)))
    first_calls = [
        {
            "route": "direct",
            "revision": revision,
            "vantage": "loopback-client",
            "start": "create",
            "elapsed_ms": elapsed(started),
        }
    ]
    healthy = check_diagnosis(client, path)
    assert healthy["probe_location"] == "gateway" and healthy["route_credential"] == "anonymous"
    assert healthy["configuration_fingerprint"] and healthy["generation"]
    assert (healthy["route"], healthy["protocol_revision"]) == (route, revision)
    assert stage(healthy, "discovery")["status"] == "pass"

    group = "qualification"
    group_route = f"/g/{group}/mcp"
    client.put(f"/api/groups/{group}", json={"members": [server["id"]]}).raise_for_status()
    group_discovery = {}
    for group_revision in MATRIX["group_diagnosis"]:
        grouped = check_diagnosis(client, path, group=group, protocol_revision=group_revision)
        assert (grouped["route"], grouped["protocol_revision"]) == (group_route, group_revision)
        assert grouped["probe_location"] == "gateway" and grouped["route_credential"] == "anonymous"
        discovery = stage(grouped, "discovery")
        assert (discovery["status"], discovery["reason"]) == ("pass", "tools_listed")
        group_discovery[group_revision] = discovery["reason"]

    for endpoint, revisions, name in (
        (route, MATRIX["client_calls"][1:], tool),
        (group_route, MATRIX["client_calls"], f"{server['slug']}_{tool}"),
    ):
        for client_revision in revisions:
            started = monotonic()
            verify(asyncio.run(mcp_call(base + endpoint, client_revision, name)))
            first_calls.append(
                {
                    "route": "direct" if endpoint == route else "group",
                    "revision": client_revision,
                    "vantage": "loopback-client",
                    "start": "connect",
                    "elapsed_ms": elapsed(started),
                }
            )

    client.patch(path, json={"mcp_http": False}).raise_for_status()
    wait_state(client, path, "running")
    failures = []
    for _ in range(2):
        started = monotonic()
        failure = check_diagnosis(client, path)
        measured = elapsed(started)
        configuration = stage(failure, "configuration")
        assert (configuration["status"], configuration["reason"]) == ("fail", "mcp_http_disabled")
        assert stage(failure, "discovery")["status"] == "skipped"
        failures.append(
            {
                "reason": configuration["reason"],
                "elapsed_ms": measured,
                "remedy": configuration["remedy"],
                "actionable": configuration["remedy"] == "Enable the Server's MCP HTTP transport.",
            }
        )
    client.patch(path, json={"mcp_http": True}).raise_for_status()
    wait_state(client, path, "running")
    recovered = check_diagnosis(client, path)
    assert stage(recovered, "discovery")["status"] == "pass"
    verify(asyncio.run(mcp_call(base + route, revision, tool)))
    assert all(attempt["actionable"] for attempt in failures)
    authority = (
        qualify_authority(client, path, group, server, tool, verify) if runner == "command" else {}
    )
    client.post(path + "/disable").raise_for_status()
    return {
        "runner": runner,
        "first_calls": first_calls,
        "group_discovery": group_discovery,
        "failure_checks": failures,
        "repeat_failure": failures[0]["reason"] == failures[1]["reason"],
        "remediated": True,
        **authority,
    }


def verify_pong(answer):
    assert answer[1] == ["pong"]


def remote_peer(transport):
    upstream = FastMCP("Qualification upstream")

    @upstream.tool
    def ping() -> str:
        return "pong"

    endpoint = "/mcp" if transport == "streamable-http" else "/sse"
    return upstream.http_app(path=endpoint, transport=transport), endpoint


def remote_launch(stack, transport):
    app, endpoint = remote_peer(transport)
    base = stack.enter_context(serve(app))
    return {"runner": "remote", "command": base + endpoint, "args": [transport]}


def offline_remote(client):
    app, endpoint = remote_peer("streamable-http")
    with serve(app) as base:
        server = client.post("/api/servers", json={
            "runner": "remote", "name": "Offline remote", "command": base + endpoint,
            "enabled": True, "auth_provider": "none",
        }).raise_for_status().json()
        path = f"/api/servers/{server['id']}"
        wait_state(client, path, "running")
        healthy = check_diagnosis(client, path)
        route = healthy["route"]
        assert stage(healthy, "discovery")["status"] == "pass"
        url = str(client.base_url).rstrip("/") + route
        verify_pong(asyncio.run(mcp_call(url, healthy["protocol_revision"], "ping")))

    # The peer listener is now closed. Keep the same bridge and selected route.
    offline = check_diagnosis(client, path)
    assert offline["route"] == route
    failures = [item for item in offline["stages"] if item["status"] == "fail"]
    assert failures, offline["stages"]
    failure = failures[0]
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", httpx.URL(base).port))
        restored, _ = remote_peer("streamable-http")
        with serve(restored, listener):
            recovered = check_diagnosis(client, path)
            assert recovered["route"] == route
            discovery = stage(recovered, "discovery")
            assert discovery["status"] == "pass"
            reply = asyncio.run(mcp_call(url, healthy["protocol_revision"], "ping"))
            verify_pong(reply)
    return {
        "route": route,
        "failure": {key: failure[key] for key in ("stage", "status", "reason", "remedy")},
        "action": "Restore the upstream HTTP listener at its configured URL.",
        "recovered": {"discovery": discovery["reason"], "reply": reply[1][0]},
    }


def openapi_launch(stack):
    api = FastAPI()

    @api.get("/ping", operation_id="ping")
    def ping() -> dict[str, str]:
        return {"message": "pong"}

    base = stack.enter_context(serve(api))
    return {"runner": "openapi", "command": base + "/openapi.json"}


def verify_rest_pong(answer):
    assert answer[0] == {"message": "pong"}


def graphql_launch(stack):
    api = FastAPI()
    schema = build_schema("type Query { ping: String! }")

    @api.post("/graphql")
    def query(body: dict) -> dict:
        return graphql_sync(
            schema,
            body["query"],
            root_value={"ping": "pong"},
            variable_values=body.get("variables"),
            operation_name=body.get("operationName"),
        ).formatted

    base = stack.enter_context(serve(api))
    return {"runner": "graphql", "command": base + "/graphql"}


def verify_graphql_pong(answer):
    assert answer[0] == {"result": "pong"}


def npx_package(work):
    package = work / "fixture.tgz"
    manifest = {"name": "mcpe-qualification", "version": "1.0.0", "bin": "ping.js"}
    entrypoint = (
        "#!/usr/bin/env node\n"
        'const { spawnSync } = require("node:child_process");\n'
        "const child = spawnSync(process.env.FIXTURE_PYTHON, [process.env.FIXTURE_STDIO],"
        ' { stdio: "inherit" });\n'
        "process.exit(child.status ?? 1);\n"
    )
    with tarfile.open(package, "w:gz") as archive:
        for name, source in {"package.json": json.dumps(manifest), "ping.js": entrypoint}.items():
            data = source.encode()
            member = tarfile.TarInfo(f"package/{name}")
            member.size = len(data)
            member.mode = 0o755 if name == "ping.js" else 0o644
            archive.addfile(member, io.BytesIO(data))
    return package


def uvx_package(work):
    wheel = work / "mcpe_qualification-1.0-py3-none-any.whl"
    dist = "mcpe_qualification-1.0.dist-info"
    with ZipFile(wheel, "w") as archive:
        archive.write(STDIO, "mcpe_qualification_stdio.py")
        archive.writestr(
            "mcpe_qualification.py",
            'from runpy import run_module\n\ndef main():\n    run_module("mcpe_qualification_stdio")\n',
        )
        archive.writestr(
            f"{dist}/METADATA", "Metadata-Version: 2.1\nName: mcpe-qualification\nVersion: 1.0\n"
        )
        archive.writestr(
            f"{dist}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
        )
        archive.writestr(
            f"{dist}/entry_points.txt",
            "[console_scripts]\nmcpe-qualification = mcpe_qualification:main\n",
        )
        archive.writestr(f"{dist}/RECORD", "")
    return wheel


def local_launch(runner, work, image):
    if runner == "npx":
        return {
            "runner": runner,
            "command": shutil.which("npx"),
            "args": [
                "--yes",
                "--offline",
                "--package",
                str(npx_package(work)),
                "mcpe-qualification",
            ],
            "env": {
                "npm_config_cache": str(work / "npm-cache"),
                "npm_config_ignore_scripts": "true",
                "FIXTURE_PYTHON": sys.executable,
                "FIXTURE_STDIO": str(STDIO),
            },
        }
    if runner == "uvx":
        return {
            "runner": runner,
            "command": shutil.which("uvx"),
            "args": [
                "--offline",
                "--no-index",
                "--no-python-downloads",
                "--cache-dir",
                str(work / "uv-cache"),
                "--python",
                sys.executable,
                "--from",
                str(uvx_package(work)),
                "mcpe-qualification",
            ],
            "env": {"UV_TOOL_DIR": str(work / "uv-tools")},
        }
    if runner == "docker":
        return {
            "runner": runner,
            "command": image,
            "args": ["-c", STDIO.read_text()],
            "run_args": ["--entrypoint=python3", "--pull=never", "--network=none"],
        }
    return {"runner": "command", "command": sys.executable, "args": [str(STDIO)]}


def prerequisite(runner, image):
    if runner == "docker":
        if not image:
            return "No local fixture image was supplied."
        if not shutil.which("docker"):
            return "docker is unavailable on PATH."
        probe = subprocess.run(
            ["docker", "image", "inspect", "--", image],
            capture_output=True,
            timeout=8,
            check=False,
        )
        if probe.returncode:
            return "The Docker daemon or supplied local fixture image is unavailable."
    if runner in ("npx", "uvx") and not shutil.which(runner):
        return f"{runner} is unavailable on PATH."
    return None


@contextmanager
def gateway(*, control_mcp=False, docker=False):
    with (
        TemporaryDirectory(prefix="mcpe-qualification-") as tmp,
        chdir(tmp),
        socket.socket() as listener,
        redirect_stdout(sys.stderr),
    ):
        listener.bind(("127.0.0.1", 0))
        admin = secrets.token_urlsafe(32)
        # Isolate both the gateway and bridge children from the invoking .env and MCPE settings.
        for key in list(os.environ):
            if key.upper().startswith("MCPE_"):
                del os.environ[key]
        os.environ.update(
            MCPE_DATA_DIR=tmp,
            MCPE_DB_PATH=str(Path(tmp) / "qualification.sqlite"),
            MCPE_ADMIN_TOKEN=admin,
            MCPE_CONTROL_MCP=str(control_mcp).lower(),
            MCPE_PORT=str(listener.getsockname()[1]),
            NO_PROXY="127.0.0.1,localhost",
            MCPE_CATALOG_MIRROR="false",
            MCPE_DOCKER_RUNNER=str(docker).lower(),
            MCPE_RESTART_BUDGET="1",
            MCPE_START_TIMEOUT_S="15",
            MCPE_PORT_RANGE_START="23960",
            MCPE_PORT_RANGE_END="23979",
        )
        sys.path.insert(0, str(BACKEND))
        from app.main import app

        with (
            serve(app, listener) as base,
            httpx.Client(
                base_url=base,
                headers={"Authorization": f"Bearer {admin}"},
                timeout=25,
                trust_env=False,
            ) as client,
        ):
            client.patch("/api/settings", json={"control_plane_auth": "always"}).raise_for_status()
            yield client, Path(tmp)


def cold_activation(client, observer):
    from app.outcomes import direct

    samples = []
    replies = []
    with ExitStack() as stack:
        if observer == "off":
            stack.enter_context(patch.object(direct, "begin", lambda *args: None))
        for n in range(3):
            server = client.post("/api/servers", json={
                "name": f"Activation {n}", "runner": "command", "command": sys.executable,
                "args": [str(STDIO)], "enabled": False, "auth_provider": "none",
            }).raise_for_status().json()
            path = f"/api/servers/{server['id']}"
            start = monotonic()
            client.post(path + "/enable").raise_for_status()
            wait_state(client, path, "running")
            samples.append(elapsed(start))
            url = str(client.base_url).rstrip("/") + f"/s/{server['slug']}/mcp"
            reply = asyncio.run(mcp_call(url, MATRIX["direct_diagnosis"][0], "ping"))
            verify_pong(reply)
            replies.append(reply[1][0])
            client.post(path + "/disable").raise_for_status()
    return {"observer": observer, "activation_ms": samples, "verified_replies": replies}


def run(selected, image):
    skipped = []
    available = []
    for runner in dict.fromkeys(selected):
        if reason := prerequisite(runner, image):
            skipped.append({"runner": runner, "reason": reason})
        else:
            available.append(runner)
    if not available:
        return report([], skipped)
    with (
        gateway(control_mcp="command" in available, docker="docker" in available) as (client, tmp),
        ExitStack() as fixtures,
    ):
        samples = []
        for runner in available:
            verify = verify_pong
            upstream = None
            if runner in ("remote-http", "remote-sse"):
                upstream = "streamable-http" if runner == "remote-http" else "sse"
                launch = remote_launch(fixtures, upstream)
            elif runner == "openapi":
                launch = openapi_launch(fixtures)
                upstream = "REST"
                verify = verify_rest_pong
            elif runner == "graphql":
                launch = graphql_launch(fixtures)
                upstream = "GraphQL"
                verify = verify_graphql_pong
            elif runner in ("command", "npx", "uvx", "docker"):
                launch = local_launch(runner, tmp, image)
            else:
                raise ValueError(f"Fixture pending for {runner}")
            sample = sample_runner(client, runner, launch, "ping", verify)
            if upstream:
                sample["upstream"] = upstream
            samples.append(sample)
    return report(samples, skipped)


def timing(values):
    measured = [value for value in values if value is not None]
    return {
        "n": len(measured),
        "unknown": len(values) - len(measured),
        "median_ms": round(median(measured), 1) if measured else None,
    }


def report(samples, skipped):
    failures = [attempt for sample in samples for attempt in sample["failure_checks"]]
    activations = [
        sample["failed_activation"] for sample in samples if "failed_activation" in sample
    ]
    failures.extend(activations)
    return {
        "samples": samples,
        "skipped": skipped,
        "summary": {
            "runners_sampled": len(samples),
            "first_call": timing(
                [
                    call["elapsed_ms"]
                    for sample in samples
                    for call in sample["first_calls"]
                    if call["start"] == "create"
                ]
            ),
            "diagnosis": timing([attempt["elapsed_ms"] for attempt in failures]),
            "actionable_remedies": sum(attempt["actionable"] for attempt in failures),
            "repeat_failures": sum(sample["repeat_failure"] for sample in samples),
            "failures_after_remedy": sum(
                not sample["remediated"] for sample in samples + activations
            ),
            "unknown_observations": sum(
                sample.get("protected_group", {}).get("status") == "unknown" for sample in samples
            ),
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--list", action="store_true", help="print the required qualification matrix"
    )
    parser.add_argument("--runner", action="append", choices=MATRIX["runners"])
    parser.add_argument(
        "--docker-image", help="already-local disposable Python image, with python3 on PATH"
    )
    parser.add_argument("--offline-remote", action="store_true", help="stop and restore one real HTTP peer")
    parser.add_argument("--activation-observer", choices=("off", "on"))
    args = parser.parse_args()
    if args.list:
        print(json.dumps(MATRIX))
    elif args.offline_remote:
        with gateway() as (client, _):
            result = offline_remote(client)
        print(json.dumps(result, indent=2))
    elif args.activation_observer:
        with gateway() as (client, _):
            result = cold_activation(client, args.activation_observer)
        print(json.dumps(result, indent=2))
    else:
        print(json.dumps(run(args.runner or MATRIX["runners"], args.docker_image), indent=2))


if __name__ == "__main__":
    main()
