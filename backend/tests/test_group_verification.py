"""Saved verification over the control API and the real group MCP dispatcher."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import uuid4

import httpx2
import pytest
from fastmcp import Client, FastMCP
from fastmcp.client.transports import http as mcp_http

from app.main import create_app
from app.supervisor.supervisor import Supervisor
from conftest import LOOPBACK


@asynccontextmanager
async def lab(monkeypatch, *, on_discover=None):
    bridge = FastMCP("Disposable lab")
    writes = []

    @bridge.tool
    def record_sample(sample: str) -> dict:
        writes.append(sample)
        return {"sample": sample}

    endpoint = bridge.http_app(stateless_http=True, json_response=True)

    def bridge_client(**kwargs):
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=endpoint), **kwargs)

    # Only the bridge process boundary is substituted. The installed MCP client,
    # gateway router, group hub, namespace transform and bridge MCP server all run.
    monkeypatch.setattr(mcp_http, "create_mcp_http_client", bridge_client)
    app = create_app()
    if on_discover is not None:
        @app.middleware("http")
        async def after_group_discovery(request, call_next):
            response = await call_next(request)
            if request.url.path.startswith("/g/") and request.headers.get("mcp-method") == "tools/list":
                await on_discover()
            return response

    app.state.groups._transport_factory = lambda url: mcp_http.StreamableHttpTransport(
        url, httpx_client_factory=bridge_client,
    )
    app.state.supervisor = Supervisor()
    try:
        async with (
            endpoint.router.lifespan_context(endpoint),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                base_url="http://127.0.0.1", headers=LOOPBACK,
            ) as client,
        ):
            try:
                yield client, app, writes
            finally:
                for server_id, unit in list(app.state.supervisor.units.items()):
                    await client.delete(f"/api/groups/verification-{unit.slug}")
                    del app.state.supervisor.units[server_id]
                    await client.delete(f"/api/servers/{server_id}")
    finally:
        await app.state.groups.close()


async def saved_lab(client, app, *, expected_sample="fixture-only"):
    response = await client.post("/api/servers", json={
        "name": f"Sample {uuid4().hex}", "runner": "remote",
        "command": "http://127.0.0.1:49998/mcp", "auth_provider": "none", "enabled": True,
    })
    assert response.status_code == 201, response.text
    server = response.json()
    server_id = server["id"]
    detail = (await client.get(f"/api/servers/{server_id}")).json()
    # The synthetic bridge has no OS process to report its readiness.
    app.state.supervisor.units[server_id] = SimpleNamespace(
        state="running", host="127.0.0.1", port=49999, slug=server["slug"],
        config_hash=detail["config_hash"], tools=[], startup_status=None, pid=None, last_error=None,
    )
    path = f"/api/servers/{server_id}/playground/cases/{uuid4()}"
    saved = await client.put(path, json={
        "label": "Record a synthetic sample", "tool_name": "record_sample",
        "arguments": {"sample": "fixture-only"},
        "assertions": [{"pointer": "/structuredContent/sample", "equals": expected_sample}],
    })
    assert saved.status_code == 200, saved.text
    return server, path


@pytest.mark.asyncio
async def test_saved_case_runs_on_the_selected_group_member(monkeypatch):
    async with lab(monkeypatch) as (client, app, writes):
        server, path = await saved_lab(client, app)
        group = f"verification-{server['slug']}"
        created = await client.put(f"/api/groups/{group}", json={"members": [server["id"]]})
        assert created.status_code == 200, created.text

        response = await client.post(f"{path}/run", params={"group": group})
        assert response.status_code == 200, response.text
        result = response.json()
        assert (result["status"], result.get("target"), writes) == (
            "passed",
            {"route": f"/g/{group}/mcp", "server_id": server["id"],
             "server_slug": server["slug"], "tool_name": f"{server['slug']}_record_sample",
             "upstream_name": "record_sample"},
            ["fixture-only"],
        )


@pytest.mark.asyncio
async def test_group_verification_write_is_separate_from_ordinary_usage(monkeypatch):
    async with lab(monkeypatch) as (client, app, writes):
        server, path = await saved_lab(client, app)
        group = f"verification-{server['slug']}"
        assert (await client.put(f"/api/groups/{group}", json={"members": [server["id"]]})).is_success

        run = await client.post(f"{path}/run", params={"group": group})
        assert run.json()["status"] == "passed", run.text
        transport = mcp_http.StreamableHttpTransport(
            f"http://127.0.0.1/g/{group}/mcp",
            headers={"mcpe.verification_guard": "client-supplied"},
            httpx_client_factory=lambda **kwargs: httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), **kwargs,
            ),
        )
        async with Client(transport) as ordinary:
            await ordinary.call_tool(f"{server['slug']}_record_sample", {"sample": "ordinary-fixture"})
        usage = await client.get(f"/api/servers/{server['id']}/usage")
        assert (usage.json()["tool_calls"], writes) == (
            1, ["fixture-only", "ordinary-fixture"],
        )
        outcomes = await client.get("/api/usage/outcomes", params={"server_id": server["id"]})
        assert outcomes.is_success, outcomes.text
        assert sorted(
            (row["route"], row["tool"], row["attempts"], row["counts"])
            for row in outcomes.json()["hours"]
        ) == [
            ("group", "record_sample", 1, {"complete": 1}),
            ("verification", "record_sample", 1, {"complete": 1}),
        ]


@pytest.mark.asyncio
async def test_group_verification_refuses_a_previous_activation(monkeypatch):
    async with lab(monkeypatch) as (client, app, writes):
        server, path = await saved_lab(client, app)
        group = f"verification-{server['slug']}"
        assert (await client.put(f"/api/groups/{group}", json={"members": [server["id"]]})).is_success
        # The bridge is ready at its new address, but the hub still has the old route.
        app.state.supervisor.units[server["id"]].port = 49997

        run = await client.post(f"{path}/run", params={"group": group})
        assert (run.status_code, writes) == (409, [])


@pytest.mark.asyncio
async def test_direct_and_group_assertion_results_identify_the_dispatched_tool(monkeypatch):
    async with lab(monkeypatch) as (client, app, writes):
        server, path = await saved_lab(client, app, expected_sample="different")
        group = f"verification-{server['slug']}"
        assert (await client.put(f"/api/groups/{group}", json={"members": [server["id"]]})).is_success

        direct = (await client.post(f"{path}/run")).json()
        grouped = (await client.post(f"{path}/run", params={"group": group})).json()
        assert [(result["failure"], result.get("target")) for result in (direct, grouped)] == [
            ("assertion", {"route": f"/s/{server['slug']}/mcp", "server_id": server["id"],
                           "server_slug": server["slug"], "tool_name": "record_sample",
                           "upstream_name": "record_sample"}),
            ("assertion", {"route": f"/g/{group}/mcp", "server_id": server["id"],
                           "server_slug": server["slug"], "tool_name": f"{server['slug']}_record_sample",
                           "upstream_name": "record_sample"}),
        ]
        assert writes == ["fixture-only", "fixture-only"]


@pytest.mark.asyncio
async def test_revoking_group_access_during_discovery_refuses_the_write(monkeypatch):
    revoke_id = None

    async def revoke():
        nonlocal revoke_id
        if revoke_id:
            assert (await client.delete(f"/api/tokens/{revoke_id}")).status_code == 204
            revoke_id = None

    async with lab(monkeypatch, on_discover=revoke) as (client, app, writes):
        server, path = await saved_lab(client, app)
        group = f"verification-{server['slug']}"
        assert (await client.put(f"/api/groups/{group}", json={"members": [server["id"]]})).is_success
        settings = (await client.get("/api/settings")).json()
        assert (await client.patch("/api/settings", json={"default_auth_provider": "bearer"})).is_success
        try:
            minted = await client.post("/api/tokens", json={
                "name": "Disposable verification token", "scope": f"group:{group}",
            })
            assert minted.status_code == 201, minted.text
            token = minted.json()
            headers = {"X-MCPE-Verification-Token": token["token"]}
            run = await client.post(f"{path}/run", params={"group": group}, headers=headers)
            assert run.json()["status"] == "passed", run.text

            revoke_id = token["id"]
            denied = await client.post(f"{path}/run", params={"group": group}, headers=headers)
            assert revoke_id is None, "the group fixture did not revoke the token"
            case = (await client.get(path)).json()
            assert (denied.status_code, writes, case["pending_run_id"]) == (403, ["fixture-only"], None)
            outcomes = await client.get("/api/usage/outcomes", params={"server_id": server["id"]})
            row, = outcomes.json()["hours"]
            assert (row["route"], row["attempts"], row["counts"]) == (
                "verification", 1, {"complete": 1},
            )
        finally:
            await client.patch("/api/settings", json={"default_auth_provider": settings["default_auth_provider"]})
