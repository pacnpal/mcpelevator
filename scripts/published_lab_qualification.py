"""Exercise the two canonical notebooks as separately owned published Procedures."""

import asyncio
import hashlib
import json
import os
import subprocess
from contextlib import asynccontextmanager
from importlib.metadata import version
from pathlib import Path
from uuid import uuid4

import httpx2
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.skills import SkillsClientExtension
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import ResourceLink

ROOT = Path(__file__).resolve().parents[1]
SDK = ROOT / "backend/sdk"
PROCEDURE = "/api/blueprints/org.mcpelevator/notebook-procedure"
PROVIDER = "org.mcpelevator/notebook-studio"
PLUGINS = "/api/settings/plugins"
GROUP = "published-labs"
ROUTE = f"/g/{GROUP}/mcp"
TOOL = "compare_runs"
EXPECTED = {"north": ("ms", 250, [450, 200]), "south": ("s", 0.5, [0.8, 0.3])}


def report(**event):
    print(json.dumps(event), flush=True)


def bearer(token):
    return {"Authorization": "Bearer " + token}


async def request(http, method, path, **kwargs):
    response = await http.request(method, path, **kwargs)
    if not response.is_success:
        raise RuntimeError(f"{method} {path}: {response.status_code} {response.text}")
    return response.json() if response.content else None


async def install_examples(http, data, gateway_data):
    authors = data / "authors"
    authors.mkdir()
    subprocess.run(["bash", SDK / "tests/workflows/install.sh", authors], check=True)
    for example, project, source, cli in (
        ("notebook-studio", "python", "plugin.py", "env/bin/mcpe-recipe"),
        ("text-formatter", "typescript", "plugin.mts", "node_modules/.bin/mcpe-recipe"),
        ("notebook-procedure", "python", "plugin.py", "env/bin/mcpe-recipe"),
        ("lab-runs", "typescript", "plugin.mts", "node_modules/.bin/mcpe-recipe"),
    ):
        folder = SDK / "examples" / example
        manifest = json.loads((folder / "manifest.json").read_text())
        namespace, name = manifest["id"], manifest["name"]
        target = gateway_data / "plugins" / namespace / (name + ".json")
        target.parent.mkdir(parents=True, exist_ok=True)
        cwd = authors / project
        with target.open("wb") as out:
            subprocess.run(
                [cwd / cli, "pack-blueprint", folder / "manifest.json", folder / source],
                cwd=cwd, stdout=out, check=True,
            )
        row = next(
            row for row in await request(http, "GET", PLUGINS)
            if (row["namespace"], row["name"]) == (namespace, name)
        )
        await request(
            http, "PUT", f"{PLUGINS}/{namespace}/{name}/approval",
            json={"digest": row["digest"], "grants": row["grants"]},
        )


async def owner(http, lab):
    user = await request(
        http, "POST", "/api/users",
        json={"name": f"{lab.title()} author", "role": "member", "local_runners": False},
    )
    return bearer((await request(
        http, "POST", f"/api/users/{user['id']}/credentials",
    ))["token"])


def authored_input(lab, units):
    return {
        "title": f"{lab.title()} Procedure",
        "steps": [{"step": "org.words/format"}],
        "comparison": [{
            "notebook": "research.ipynb",
            "first_cell": f"{lab}-a",
            "second_cell": f"{lab}-b",
            "step": "org.lab/compare-" + units,
        }],
    }


async def running(http, headers, server, revision=None):
    path = "/api/servers/" + server["id"]
    async with asyncio.timeout(45):
        while True:
            detail = await request(http, "GET", path, headers=headers)
            if detail["state"] == "running" and (revision is None or detail["command"] == revision):
                return detail
            if detail["state"] == "failed":
                raise RuntimeError(f"{server['slug']} failed to activate: {detail['last_error']}")
            await asyncio.sleep(0.2)


async def enable(http, headers, server):
    await request(http, "POST", f"/api/servers/{server['id']}/enable", headers=headers)
    return await running(http, headers, server)


async def token(http, scope, headers=None):
    return (await request(
        http, "POST", "/api/tokens", headers=headers,
        json={"name": "Disposable qualification", "scope": scope},
    ))["token"]


@asynccontextmanager
async def stock(base, route, credential):
    async with (
        httpx2.AsyncClient(headers=bearer(credential), timeout=30, trust_env=False) as http,
        streamable_http_client(base + route, http_client=http) as streams,
        ClientSession(*streams) as client,
    ):
        initialize = await client.initialize()
        yield client, initialize.protocol_version


def tool_name(server, route):
    return f"{server['slug']}_{TOOL}" if route == ROUTE else TOOL


async def observe(base, route, credential, server, lab, notebook, expected, phase):
    name = tool_name(server, route)
    expected_units, expected_delta, expected_runs = expected
    async with stock(base, route, credential) as (client, protocol):
        tools = (await client.list_tools()).tools
        tool = next(tool for tool in tools if tool.name == name)
        question = await client.call_tool(name, {})
        assert question.content[0].text == f"{lab.title()} research.ipynb: choose units (ms or s)."
        assert question.structured_content["choices"] == ["ms", "s"]
        arguments = {
            "units": EXPECTED[lab][0],
            "answer_for": question.structured_content["answer_for"],
        }
        result = await client.call_tool(name, arguments)
        assert not result.is_error, result.content
        data = result.structured_content
        source_revision = hashlib.sha256(notebook.read_bytes()).hexdigest()
        assert data == {
            "lab": lab.title(), "notebook": notebook.name, "revision": source_revision,
            "cells": [f"{lab}-a", f"{lab}-b"], "units": expected_units,
            "delta": expected_delta, "runs": expected_runs,
            "publication_revision": server["command"],
            "requested_units": arguments["units"],
        }, data
        assert result.content[0].text == (
            f"{lab.title()} {notebook.name}: {lab}-a − {lab}-b = {expected_delta:g} {expected_units}"
        )
        links = {link.mime_type: link.uri for link in result.content if isinstance(link, ResourceLink)}
        (source,) = (await client.read_resource(links["application/json"])).contents
        cited = json.loads(source.text)
        assert cited["revision"] == source_revision and cited["notebook"] == notebook.name
        assert cited["cells"] == [
            {"id": cell["id"], "source": cell["source"]}
            for cell in json.loads(notebook.read_bytes())["cells"]
        ]
        (csv,) = (await client.read_resource(links["text/csv"])).contents
        assert csv.text == (
            f"cell,value,units\n{lab}-a,{expected_runs[0]:g},{expected_units}\n"
            f"{lab}-b,{expected_runs[1]:g},{expected_units}\n"
        )
        (app,) = (await client.read_resource(tool.meta["ui"]["resourceUri"])).contents
        assert app.mime_type == "text/html;profile=mcp-app"
        assert f'data-lab="{lab.title()}"' in app.text
    report(
        phase=phase, route=route, client=f"MCP SDK {version('mcp')}", protocol=protocol,
        tool=name, question=question.content[0].text, question_arguments={},
        answer_arguments=arguments, finding=result.content[0].text, result=data,
        tool_lists=1, tool_calls=2, status_polls=0, source_reads=1, csv_reads=1, app_reads=1,
        source_bytes=len(source.text.encode()), csv_bytes=len(csv.text.encode()),
        app_bytes=len(app.text.encode()),
    )
    return data, arguments


async def observe_skill(base, credential, server, baseline):
    transport = StreamableHttpTransport(base + ROUTE, headers=bearer(credential))
    async with Client(transport, extensions=[SkillsClientExtension()]) as client:
        skills = await client.list_skills()
        member_prefix = f"mcpe-content://group.content/{server['id']}/"
        chosen = next(
            (
                skill for skill in skills
                if skill.frontmatter.name == "run-comparison"
                and str(skill.uri).startswith(member_prefix)
            ),
            None,
        )
        assert chosen is not None, [
            (skill.frontmatter.name, str(skill.uri).startswith(member_prefix))
            for skill in skills
        ]
        await client.get_skill(str(chosen.uri))
        (guide,) = await client.read_resource(chosen.uri)
        assert "Read units.txt" in guide.text and TOOL in guide.text
        units_file = next(file for file in chosen.resources if file.uri.endswith("/units.txt"))
        (units_guide,) = await client.read_resource(units_file.uri)
        name = tool_name(server, ROUTE)
        data, arguments = baseline
        assert units_guide.text == f"Report comparisons in {arguments['units']}.\n"
        result = await client.call_tool(name, {"units": units_guide.text.split()[-1].rstrip(".")})
        assert result.structured_content == data
        report(
            phase="tools-plus-skill", route=ROUTE, client=f"FastMCP {version('fastmcp')}",
            protocol=client.protocol_version, skill=chosen.frontmatter.name,
            skill_lists=1, skill_gets=1, guide_reads=2,
            skill_bytes=len(guide.text.encode()), units_bytes=len(units_guide.text.encode()),
            tool=name, arguments={"units": arguments["units"]}, tool_calls=1, status_polls=0, result=data,
        )


async def rehearse_south(base, http, headers, servers, direct, grouped, notebook):
    south = servers["south"]
    active_revision = south["command"]
    case = f"/api/servers/{south['id']}/playground/cases/{uuid4()}"
    source_revision = hashlib.sha256(notebook.read_bytes()).hexdigest()
    await request(
        http, "PUT", case, headers={**headers, "X-MCPE-Verification-Token": direct},
        json={
            "label": "South units and source",
            "tool_name": TOOL,
            "arguments": {"units": "s"},
            "required_for_publication": True,
            "publication_group": GROUP,
            "assertions": [
                {"pointer": f"/structuredContent/{field}", "equals": expected}
                for field, expected in (
                    ("units", "s"), ("delta", 0.5), ("revision", source_revision),
                    ("cells", ["south-a", "south-b"]),
                )
            ],
        },
    )

    async def members(*extra):
        await request(
            http, "PUT", "/api/groups/" + GROUP,
            json={"members": [server["id"] for server in [*servers.values(), *extra]]},
        )

    async def stage(current, entry, *, restore=None):
        edit = {"server_id": south["id"], "revision": current, "upgrade": restore is None}
        if restore is not None:
            edit["restore"] = restore
        plan = await request(
            http, "POST", PROCEDURE + "/preview", headers=headers,
            json={"edit": edit, "input": entry},
        )
        preview_id = plan["preview_id"]
        fixture = await request(
            http, "POST", PROCEDURE + f"/previews/{preview_id}/fixture", headers=headers,
        )
        fixture = await enable(http, headers, fixture)
        await members(fixture)
        return preview_id, fixture

    async def check(fixture, preview_id, *, group):
        scope = grouped if group else await token(http, fixture["id"], headers)
        result = await request(
            http, "POST", case + "/run",
            headers={**headers, "X-MCPE-Verification-Token": scope},
            params={"preview_id": preview_id, **({"group": GROUP} if group else {})},
        )
        assert result["target"]["server_id"] == fixture["id"], result
        report(
            phase="required-case", route=result["target"]["route"], preview=preview_id,
            fixture_revision=fixture["command"], tool=result["target"]["tool_name"],
            arguments={"units": "s"}, status=result["status"], failure=result["failure"],
            pointer=result["pointer"],
        )
        return result

    async def retire(fixture):
        await members()
        await request(http, "POST", f"/api/servers/{fixture['id']}/disable", headers=headers)

    bad, fixture = await stage(active_revision, authored_input("south", "ms"))
    await observe(base, ROUTE, grouped, fixture, "south", notebook, ("ms", 500, [800, 300]), "wrong-candidate")
    for group in (False, True):
        verdict = await check(fixture, bad, group=group)
        assert verdict["failure"] == "assertion" and verdict["pointer"] == "/structuredContent/units", verdict
    blocked = await http.post(
        PROCEDURE + "/commit", headers=headers, json={"preview_id": bad},
    )
    assert blocked.status_code == 409 and "Required case needs a passing rehearsal" in blocked.text
    report(phase="upgrade-blocked", preview=bad, commit_status=blocked.status_code, active_revision=active_revision)
    await observe(base, ROUTE, grouped, south, "south", notebook, EXPECTED["south"], "active-after-failure")
    await retire(fixture)

    async def activate(preview_id, fixture):
        verdict = await check(fixture, preview_id, group=True)
        assert verdict["status"] == "passed", verdict
        receipt = await request(
            http, "POST", PROCEDURE + "/commit", headers=headers,
            json={"preview_id": preview_id},
        )
        detail = await running(http, headers, south, receipt["revision"])
        await retire(fixture)
        return detail

    entry = {**authored_input("south", "s"), "title": "South Procedure Reviewed"}
    reviewed = await activate(*await stage(active_revision, entry))
    await observe(base, ROUTE, grouped, reviewed, "south", notebook, EXPECTED["south"], "reviewed-upgrade")
    restored = await activate(*await stage(reviewed["command"], {}, restore=active_revision))
    history = await request(
        http, "GET", f"{PROCEDURE}/servers/{south['id']}/revisions", headers=headers,
    )
    revisions = {row["revision"] for row in history}
    assert {active_revision, reviewed["command"], restored["command"]} == revisions
    report(phase="history", original=active_revision, newer=reviewed["command"], restored=restored["command"])
    return restored


async def qualify_publications(base, http, gateway_data, data, notebooks, hold):
    await request(
        http, "PATCH", "/api/settings",
        json={"control_plane_auth": "always", "default_auth_provider": "bearer"},
    )
    await install_examples(http, data, gateway_data)
    actors, servers, credentials = {}, {}, {}
    for lab, notebook in notebooks.items():
        headers = actors[lab] = await owner(http, lab)
        target = await request(
            http, "POST", "/api/servers", headers=headers,
            json={"name": "Lab", "runner": "remote", "command": "http://127.0.0.1:9/mcp"},
        )
        workspace = gateway_data / "workspaces" / PROVIDER / target["id"] / "0"
        workspace.mkdir(parents=True)
        notebooks[lab] = notebook.rename(workspace / notebook.name)
        preview = await request(
            http, "POST", PROCEDURE + "/preview", headers=headers,
            json={"target": target["id"], "input": authored_input(lab, EXPECTED[lab][0])},
        )
        receipt = await request(
            http, "POST", PROCEDURE + "/commit", headers=headers,
            json={"preview_id": preview["preview_id"]},
        )
        servers[lab] = await enable(http, headers, receipt)
        credentials[lab] = await token(http, receipt["id"], headers)
    await request(
        http, "PUT", "/api/groups/" + GROUP,
        json={"members": [server["id"] for server in servers.values()]},
    )
    grouped = await token(http, "group:" + GROUP)
    answers = {}
    for lab, server in servers.items():
        await observe(
            base, f"/s/{server['slug']}/mcp", credentials[lab], server,
            lab, notebooks[lab], EXPECTED[lab], "active-direct",
        )
        baseline = await observe(
            base, ROUTE, grouped, server, lab, notebooks[lab], EXPECTED[lab], "active-group",
        )
        answers[lab] = baseline[1]
        await observe_skill(base, grouped, server, baseline)
    servers["south"] = await rehearse_south(
        base, http, actors["south"], servers, credentials["south"], grouped, notebooks["south"],
    )
    for route, credential in (
        (f"/s/{servers['south']['slug']}/mcp", credentials["south"]),
        (ROUTE, grouped),
    ):
        restored = await observe(
            base, route, credential, servers["south"], "south", notebooks["south"],
            EXPECTED["south"], "restored",
        )
        answers["south"] = restored[1]
    if hold:
        private = data / "group-bearer"
        fd = os.open(private, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as out:
            out.write(grouped)
        report(phase="inspector-ready", url=base + ROUTE, credential_file=str(private),
               tools={lab: tool_name(server, ROUTE) for lab, server in servers.items()},
               arguments=answers)
        await asyncio.Event().wait()
