"""Two independent HTTP publishers behind the public group MCP endpoint."""

import hashlib
import json
from types import SimpleNamespace
from urllib.parse import urlsplit

import httpx2
import pytest
import test_direct_diagnosis
from app.db import get_engine, repo
from app.groups.hub import GroupHub
from app.groups.route import GroupDispatch
from app.registry import service
from conftest import mint_token
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.skills import SkillsClientExtension
from mcp.client.extension import advertise
from mcp.shared.exceptions import MCPError
from sqlmodel import Session
from starlette.applications import Starlette
from starlette.routing import Mount
from test_groups import _endpoints, _mk_server, _write_groups

operator = test_direct_diagnosis.operator

ROOT = "skill://lab/review/SKILL.md"
GUIDE = "skill://lab/review/units.txt"
CHART = "notebook://lab/charts/7"
VIEW = "ui://lab/chart.html"
CURRENT = "notebook://lab/current"


class Lab:
    def __init__(self, label, *, visible_to=None):
        self.label = label
        self.units = label + " units"
        self.chart_listed = True
        self.visible_to = visible_to
        self.catalog_unavailable = False
        self.require_consent = False
        self.tasks = False

    async def respond(self, request):
        label = self.label
        if request.method != "POST":
            return httpx2.Response(405)
        msg = json.loads(await request.aread())
        if "id" not in msg:
            return httpx2.Response(202)
        method = msg["method"]
        files = {
            ROOT: f"---\nname: review\ndescription: {label}\n---\nRead the guide.\n",
            GUIDE: self.units,
        }
        entry = {
            "uri": ROOT,
            "frontmatter": {"name": "review", "description": label},
            "resources": [
                {
                    "uri": uri,
                    "size": len(body),
                    "digest": "sha256:" + hashlib.sha256(body.encode()).hexdigest(),
                }
                for uri, body in files.items()
            ],
        }
        if method == "initialize":
            result = {
                "protocolVersion": "2025-11-25",
                "serverInfo": {"name": label, "version": "1"},
                "capabilities": {"resources": {}, "tools": {}},
            }
        elif method == "server/discover":
            result = {
                "supportedVersions": ["2026-07-28"],
                "capabilities": {
                    "resources": {},
                    "tools": {},
                    "extensions": {"io.modelcontextprotocol/skills": {}},
                },
            }
            if self.tasks:
                result["capabilities"]["extensions"][
                    "io.modelcontextprotocol/tasks"
                ] = {}
        elif method == "skills/list":
            if self.catalog_unavailable:
                return httpx2.Response(
                    200,
                    json={
                        "jsonrpc": "2.0",
                        "id": msg["id"],
                        "error": {"code": -32603, "message": "Catalog unavailable"},
                    },
                )
            visible = (
                self.visible_to is None
                or request.headers.get("authorization") == self.visible_to
            )
            result = {"skills": [entry] if visible else []}
        elif method == "tools/list":
            result = {
                "tools": [
                    {
                        "name": "plot",
                        "inputSchema": {"type": "object"},
                        "_meta": {"ui": {"resourceUri": VIEW}},
                    }
                ]
            }
        elif method == "tools/call":
            result = {
                "content": [
                    {
                        "type": "resource_link",
                        "uri": CHART,
                        "name": "chart",
                        "_meta": {
                            "mcpelevator.io/artifact": {
                                "revision": "7",
                                "versionedUri": CHART,
                                "currentUri": CURRENT,
                            }
                        },
                    }
                ]
            }
        elif method == "resources/list":
            result = {
                "resources": [{"uri": CHART, "name": "chart"}]
                if self.chart_listed
                else []
            }
        elif method == "resources/read":
            uri = msg["params"]["uri"]
            if self.require_consent:
                if "requestState" not in msg["params"]:
                    return httpx2.Response(
                        200,
                        json={
                            "jsonrpc": "2.0",
                            "id": msg["id"],
                            "result": {
                                "resultType": "input_required",
                                "requestState": "consent-pending",
                                "inputRequests": {
                                    "consent": {
                                        "method": "elicitation/create",
                                        "params": {
                                            "mode": "form",
                                            "message": "Read lab resource?",
                                            "requestedSchema": {
                                                "type": "object",
                                                "properties": {
                                                    "allow": {"type": "boolean"}
                                                },
                                            },
                                        },
                                    }
                                },
                            },
                        },
                    )
                assert msg["params"]["requestState"] == "consent-pending"
                assert msg["params"]["inputResponses"]["consent"]["content"] == {
                    "allow": True
                }
            if uri == CURRENT:
                files[CURRENT] = label + " current notebook"
            result = {
                "contents": [
                    {
                        "uri": uri,
                        "text": label + " chart"
                        if uri in (CHART, VIEW)
                        else files[uri],
                    }
                ]
            }
        else:
            return httpx2.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": msg["id"],
                    "error": {"code": -32601, "message": method},
                },
            )
        result.update(resultType="complete", ttlMs=0, cacheScope="private")
        return httpx2.Response(
            200, json={"jsonrpc": "2.0", "id": msg["id"], "result": result}
        )


def transport(url, backend, headers=None):
    def http_client(**kwargs):
        return httpx2.AsyncClient(transport=backend, **kwargs)

    return StreamableHttpTransport(
        url, httpx_client_factory=http_client, headers=headers
    )


@pytest.fixture
async def group():
    with Session(get_engine()) as session:
        labs = [_mk_server(session, name) for name in ("West", "East")]
    peers = {"up-" + lab.slug: Lab(lab.slug) for lab in labs}
    hub = GroupHub(
        lambda url: transport(
            url, httpx2.MockTransport(peers[urlsplit(url).hostname].respond)
        )
    )
    app = Starlette(routes=[Mount("/g", GroupDispatch(hub))])

    ports = {lab.id: 49000 + i for i, lab in enumerate(labs)}

    async def mount(*members):
        app.state.supervisor = _endpoints(*members)
        app.state.supervisor.units = {
            member.id: SimpleNamespace(proc=peers["up-" + member.slug])
            for member in members
        }
        app.state.supervisor.running_endpoints = lambda: [
            (member.id, member.slug, "up-" + member.slug, ports.get(member.id, 49100))
            for member in members
        ]
        _write_groups({"labs": [lab.id for lab in members]})
        await hub.sync(app.state.supervisor)

    def caller(headers=None, *, tasks=False, **kwargs):
        extensions = [SkillsClientExtension()]
        if tasks:
            extensions.append(advertise("io.modelcontextprotocol/tasks"))
        return Client(
            transport(
                "http://localhost/g/labs/mcp", httpx2.ASGITransport(app=app), headers
            ),
            extensions=extensions,
            **kwargs,
        )

    try:
        await mount(*labs)
        yield SimpleNamespace(
            labs=labs, mount=mount, caller=caller, peers=peers, app=app, ports=ports
        )
    finally:
        await hub.close()
        _write_groups({}, default_auth_provider="none")
        with Session(get_engine()) as session:
            repo.delete_tokens_by_scope(session, "group:labs")
            for lab in labs:
                repo.delete_server(session, lab.id)


async def test_group_lists_distinct_roots_for_identically_named_skills(group):
    async with group.caller() as client:
        skills = await client.list_skills()
        assert [s.frontmatter.name for s in skills] == ["review", "review"]
        assert len({s.uri for s in skills}) == 2


async def test_saved_guides_keep_their_publisher_after_reorder(group):
    async with group.caller() as client:
        skills = await client.list_skills()
        guides = {s.frontmatter.description: s.resources[1].uri for s in skills}
        await group.mount(*reversed(group.labs))
        for label in ("west", "east"):
            (guide,) = await client.read_resource(guides[label])
            assert guide.text == label + " units"


async def test_group_get_returns_the_selected_publisher_manifest(group):
    async with group.caller() as client:
        east = next(
            s for s in await client.list_skills() if s.frontmatter.description == "east"
        )
        assert await client.get_skill(east.uri) == east


async def test_chart_links_still_open_the_original_lab_after_reorder(group):
    async with group.caller() as client:
        west = (await client.call_tool("west_plot", {})).content[0].uri
        east = (await client.call_tool("east_plot", {})).content[0].uri
        assert west != east
        await group.mount(*reversed(group.labs))
        assert (await client.read_resource(west))[0].text == "west chart"
        assert (await client.read_resource(east))[0].text == "east chart"


@pytest.mark.parametrize("tasks", [False, True], ids=["ordinary", "tasks"])
async def test_only_issuing_caller_can_open_a_link_only_chart(group, tasks):
    group.peers["up-west"].tasks = tasks
    group.peers["up-west"].chart_listed = False
    _write_groups(
        {"labs": [lab.id for lab in group.labs]}, default_auth_provider="bearer"
    )
    async with group.caller(
        {"authorization": "Bearer " + mint_token("group:labs")}, tasks=tasks
    ) as alice:
        chart = (await alice.call_tool("west_plot", {})).content[0].uri
        assert (await alice.read_resource(chart))[0].text == "west chart"
    async with group.caller(
        {"authorization": "Bearer " + mint_token("group:labs")}
    ) as bob:
        with pytest.raises(MCPError, match="Resource not found|unavailable"):
            await bob.read_resource(chart)


async def test_app_chart_templates_from_tool_discovery_keep_the_publisher(group):
    async with group.caller() as client:
        views = {
            tool.name: tool.meta["ui"]["resourceUri"]
            for tool in await client.list_tools()
        }
        assert views["west_plot"] != views["east_plot"]
        await group.mount(*reversed(group.labs))
        for lab in ("west", "east"):
            uri = views[lab + "_plot"]
            assert uri.startswith("ui://")
            assert (await client.read_resource(uri))[0].text == lab + " chart"


async def test_removed_member_no_longer_serves_saved_references(group):
    async with group.caller() as client:
        west = next(
            s for s in await client.list_skills() if s.frontmatter.description == "west"
        )
        chart = (await client.call_tool("west_plot", {})).content[0].uri
        await group.mount(group.labs[1])
        with pytest.raises(MCPError, match="unavailable"):
            await client.get_skill(west.uri)
        for uri in (west.resources[1].uri, chart):
            with pytest.raises(MCPError, match="Resource not found|unavailable"):
                await client.read_resource(uri)


async def test_private_catalog_and_old_guide_use_the_current_caller(group):
    alice = "Bearer " + mint_token("group:labs")
    bob = "Bearer " + mint_token("group:labs")
    with Session(get_engine()) as session:
        service.ensure_builtin(session)
        row = service.get_builtin(session)
        trusted = SimpleNamespace(id=row.id, slug=row.slug)
    try:
        group.peers["up-" + trusted.slug] = Lab("private lab", visible_to=alice)
        _write_groups({"labs": [trusted.id]}, default_auth_provider="bearer")
        await group.mount(trusted)
        async with group.caller({"authorization": alice}) as client:
            page = await client.list_skills_mcp()
            assert page.cache_scope == "private"
            (skill,) = page.skills
        async with group.caller({"authorization": bob}) as client:
            assert await client.list_skills() == []
            with pytest.raises(MCPError, match="unavailable"):
                await client.get_skill(skill.uri)
            with pytest.raises(MCPError, match="Resource not found|unavailable"):
                await client.read_resource(skill.resources[1].uri)
    finally:
        with Session(get_engine()) as session:
            repo.delete_server(session, trusted.id)


async def test_guessed_reference_to_an_unpublished_file_is_unavailable(group):
    async with group.caller() as client:
        chart = str((await client.call_tool("west_plot", {})).content[0].uri)
        with pytest.raises(MCPError, match="Resource not found|unavailable"):
            await client.read_resource(chart.replace("/charts/7", "/charts/8"))
        (first, _) = await client.list_skills()
        with pytest.raises(MCPError, match="Resource not found|unavailable"):
            await client.read_resource(first.uri.replace("SKILL.md", "private.txt"))


async def test_revoked_group_token_cannot_follow_a_saved_chart(group, operator):
    admin, _, _ = operator
    _write_groups(
        {"labs": [lab.id for lab in group.labs]}, default_auth_provider="bearer"
    )
    token = admin.post(
        "/api/tokens", json={"name": "lab reader", "scope": "group:labs"}
    ).json()
    headers = {"authorization": "Bearer " + token["token"]}
    async with group.caller(headers) as client:
        chart = (await client.call_tool("west_plot", {})).content[0].uri
        assert admin.delete("/api/tokens/" + token["id"]).status_code == 204
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=group.app)
        ) as http:
            response = await http.post(
                "http://localhost/g/labs/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "resources/read",
                    "params": {"uri": chart},
                },
            )
            assert response.status_code == 401


async def test_library_approval_of_grouped_skill_expires_when_only_guide_changes(
    group, operator, monkeypatch
):
    admin, sid, path = operator

    # Serve the selected Library target from the real group edge over ASGI.
    async def group_edge(_transport, request):
        return await httpx2.ASGITransport(app=group.app).handle_async_request(
            httpx2.Request(
                request.method,
                "http://localhost/g/labs/mcp",
                headers=request.headers,
                content=await request.aread(),
            )
        )

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", group_edge)
    supervisor = admin.app.state.supervisor
    supervisor.units[sid] = SimpleNamespace(
        host="localhost",
        port=49222,
        state="running",
        proc=object(),
        config_hash=admin.get(path).json()["config_hash"],
    )
    try:
        path += "/library/skills"
        entries = admin.get(path).json()["skills"]
        west = next(
            entry for entry in entries if entry["frontmatter"]["description"] == "west"
        )
        root = {"uri": west["uri"]}
        revision = admin.post(path + "/inspect", json=root).json()["revision"]
        assert admin.post(
            path + "/approve", json={**root, "revision": revision}
        ).is_success
        assert admin.post(path + "/load", json=root).is_success
        group.peers["up-west"].units = "milligrams"
        response = admin.post(path + "/load", json=root)
        assert response.status_code == 409
        assert west["resources"][1]["uri"] in response.json()["detail"]
    finally:
        supervisor.units.pop(sid)


async def test_chart_revision_and_current_notebook_have_separate_member_links(group):
    async with group.caller() as client:
        link = (await client.call_tool("east_plot", {})).content[0]
        artifact = link.meta["mcpelevator.io/artifact"]
        assert (await client.read_resource(artifact["versionedUri"]))[
            0
        ].text == "east chart"
        assert (await client.read_resource(artifact["currentUri"]))[
            0
        ].text == "east current notebook"


async def test_an_unavailable_catalog_does_not_hide_the_remaining_lab(group):
    group.peers["up-west"].catalog_unavailable = True
    async with group.caller() as client:
        assert [s.frontmatter.description for s in await client.list_skills()] == [
            "east"
        ]


async def test_group_reads_a_paginated_stdio_skill_through_its_bridge(group):
    import sys

    from app.bridge.host import build_app, build_proxy
    from test_live_skills import PEER

    spec = {"command": sys.executable, "args": [str(PEER)]}
    bridge = build_app(spec, build_proxy(spec))
    group.peers["up-west"] = SimpleNamespace(
        respond=httpx2.ASGITransport(app=bridge).handle_async_request
    )
    await group.mount(group.labs[0])
    async with bridge.router.lifespan_context(bridge), group.caller() as client:
        skill = next(
            s for s in await client.list_skills() if s.frontmatter.name == "units"
        )
        guide = next(file for file in skill.resources if file.uri.endswith("units.bin"))
        assert (await client.read_resource(guide.uri))[0].blob == "AP8NCg=="


@pytest.mark.parametrize("port_change", [False, True], ids=["reused-port", "new-port"])
async def test_saved_chart_expires_when_its_publishing_process_is_replaced(
    group, port_change
):
    west = group.labs[0]
    async with group.caller() as client:
        uri = (await client.call_tool("west_plot", {})).content[0].uri
        assert (await client.read_resource(uri))[0].text == "west chart"
        group.peers["up-west"] = Lab("replacement")
        group.app.state.supervisor.units[west.id].proc = group.peers["up-west"]
        with pytest.raises(MCPError, match="Resource not found|unavailable"):
            await client.read_resource(uri)
        if port_change:
            group.ports[west.id] += 100
        await group.mount(*group.labs)
        with pytest.raises(MCPError, match="Resource not found|unavailable"):
            await client.read_resource(uri)
        fresh = (await client.call_tool("west_plot", {})).content[0].uri
        assert (await client.read_resource(fresh))[0].text == "replacement chart"


@pytest.mark.parametrize("resource", ["chart", "guide"])
async def test_scoped_read_relays_the_publishers_consent_question(group, resource):
    questions = []

    async def consent(message, *_):
        questions.append(message)
        return {"allow": True}

    group.peers["up-west"].require_consent = True
    async with group.caller(elicitation_handler=consent) as client:
        if resource == "chart":
            uri = (await client.call_tool("west_plot", {})).content[0].uri
        else:
            west = next(
                s
                for s in await client.list_skills()
                if s.frontmatter.description == "west"
            )
            uri = west.resources[1].uri
        (block,) = await client.read_resource(uri)
        assert questions == ["Read lab resource?"]
        assert block.text == ("west chart" if resource == "chart" else "west units")


async def test_group_catalog_requires_personal_members_owner_token(group, operator):
    control, _, _ = operator
    personal, ordinary = group.labs
    control.patch(
        f"/api/servers/{personal.id}",
        json={"runner": "command", "env": {"LAB_PROFILE": "mcpe-" + "1" * 32}},
    ).raise_for_status()
    await group.mount(personal, ordinary)
    async with group.caller({"authorization": "Bearer " + mint_token("group:labs")}) as caller:
        skills = await caller.list_skills()
        assert [s.frontmatter.description for s in skills] == ["east"]
