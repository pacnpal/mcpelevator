"""Notebook revision checks on a published Server through a running gateway."""

import asyncio
import importlib
import json
import os
import secrets
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio


@pytest_asyncio.fixture
async def notebook_publication(tmp_path, monkeypatch, request):
    root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(root / "scripts"))
    runner = importlib.import_module("qualify-two-labs")
    lab = importlib.import_module("published_lab_qualification")
    data = tmp_path / "gateway"
    admin = secrets.token_urlsafe(32)
    selection = getattr(request, "param", "")
    hold_binding = selection == "pause-delivery"
    env = {
        **os.environ,
        "MCPE_ADMIN_TOKEN": admin,
        "MCPE_DATA_DIR": str(data),
        "MCPE_PORT_RANGE_START": "26720" if hold_binding else "26680",
        "MCPE_PORT_RANGE_END": "26729" if hold_binding else "26689",
        "MCPE_IDLE_TIMEOUT_S": "0",
        "MCPE_CONTROL_MCP": "false",
        "MCPE_CATALOG_MIRROR": "false",
        "MCPE_EXPERIMENTAL_NOTEBOOK_EVENTS_SERVER": "north-procedure" if hold_binding else selection,
    }
    if hold_binding:
        env["MCPE_TEST_BINDING_BARRIER"] = str(tmp_path)
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [
            str(root / "backend" / "tests"), env.get("PYTHONPATH", ""),
        ]))
        launch = runner.run_process

        def launch_with_barrier(command, *args, **kwargs):
            assert command[3] == "app.main:app"
            command = [*command[:3], "test_notebook_revision_events:paused_gateway", *command[4:], "--factory"]
            return launch(command, *args, **kwargs)

        monkeypatch.setattr(runner, "run_process", launch_with_barrier)
    with runner.run_gateway(root / "backend", env, None) as (base, gateway):
        await runner.wait_http(base + "/api/health", gateway)
        async with httpx.AsyncClient(
            base_url=base, headers=lab.bearer(admin), timeout=45, trust_env=False
        ) as api:
            await lab.request(api, "PATCH", "/api/settings", json={
                "control_plane_auth": "always", "default_auth_provider": "bearer",
            })
            await lab.install_examples(api, tmp_path, data)
            owner = await lab.owner(api, "north")
            target = await lab.request(api, "POST", "/api/servers", headers=owner, json={
                "name": "Lab", "runner": "remote", "command": "http://127.0.0.1:9/mcp",
            })
            notebook = runner.write_notebooks(tmp_path / "notebooks")["north"]
            workspace = data / "workspaces" / lab.PROVIDER / target["id"] / "0"
            workspace.mkdir(parents=True)
            notebook = notebook.rename(workspace / notebook.name)
            preview = await lab.request(api, "POST", lab.PROCEDURE + "/preview", headers=owner, json={
                "target": target["id"], "input": lab.authored_input("north", "ms"),
            })
            receipt = await lab.request(api, "POST", lab.PROCEDURE + "/commit", headers=owner, json={
                "preview_id": preview["preview_id"],
            })
            server = await lab.enable(api, owner, receipt)
            bearer = await lab.token(api, server["id"], owner)
            yield SimpleNamespace(
                api=api, base=base, bearer=bearer, lab=lab, notebook=notebook,
                route=f"/s/{server['slug']}/mcp", server=server, barrier=tmp_path,
            )


@pytest.mark.asyncio
async def test_plain_poll_reports_current_revision_and_unavailable_history(notebook_publication):
    published = notebook_publication
    discovered = (await modern_rpc(published, "server/discover")).json()["result"]
    assert "io.modelcontextprotocol/events" not in discovered["capabilities"].get("extensions", {})
    async with published.lab.stock(published.base, published.route, published.bearer) as (client, protocol):
        assert protocol == "2025-11-25"
        previous = await client.call_tool("compare_runs", {"units": "ms"})
        published.notebook.write_bytes(published.notebook.read_bytes().replace(b"450 ms", b"550 ms"))
        result = await client.call_tool(
            "check_notebook_revision", {"since_revision": previous.structured_content["revision"]}
        )
        assert not result.is_error, result.content
        assert result.structured_content == {
            "status": "history_unavailable",
            "revision": "39874b666c50a411fce1f090721b6e9b31623ab793b8a6f80287890755ba9334",
        }


@pytest.mark.asyncio
@pytest.mark.parametrize("notebook_publication", ["north-procedure"], indirect=True)
async def test_selected_publication_advertises_events_on_modern_discovery(notebook_publication):
    published = notebook_publication
    response = await modern_rpc(published, "server/discover")
    assert response.status_code == 200, response.text
    capabilities = response.json()["result"]["capabilities"]
    assert capabilities.get("extensions", {}).get("io.modelcontextprotocol/events") == {}


async def modern_rpc(published, method, params=None, *, route=None, bearer=None):
    headers, body = modern_request(published, method, params, bearer)
    return await published.api.post(route or published.route, headers=headers, json=body)


def modern_request(published, method, params, bearer):
    headers = {
        **published.lab.bearer(bearer or published.bearer),
        "Accept": "application/json, text/event-stream",
        "Mcp-Protocol-Version": "2026-07-28",
        "Mcp-Method": method,
    }
    arguments = params or {}
    if "name" in arguments:
        headers["Mcp-Name"] = arguments["name"]
    return headers, {
        "jsonrpc": "2.0", "id": 1, "method": method,
        "params": {**arguments, "_meta": {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientInfo": {"name": "revision-test", "version": "1"},
            "io.modelcontextprotocol/clientCapabilities": {},
        }},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("notebook_publication", ["north-procedure"], indirect=True)
async def test_event_poll_replays_an_observed_revision_with_a_stable_id(notebook_publication):
    published = notebook_publication
    listed = (await modern_rpc(published, "events/list")).json()["result"]["events"]
    assert [entry["name"] for entry in listed] == ["notebook.revised"]

    async def poll(cursor):
        return (await modern_rpc(published, "events/poll", {
            "name": "notebook.revised", "cursor": cursor,
        })).json()["result"]

    start = await poll(None)
    assert start["events"] == []
    published.notebook.write_bytes(published.notebook.read_bytes().replace(b"450 ms", b"550 ms"))
    await asyncio.sleep(start["nextPollMs"] / 1000)
    first = await poll(start["cursor"])
    replay = await poll(start["cursor"])
    assert replay["events"] == first["events"]
    (change,) = replay["events"]
    assert change["eventId"]
    assert change["data"]["revision"] == "39874b666c50a411fce1f090721b6e9b31623ab793b8a6f80287890755ba9334"
    assert (await poll(replay["cursor"]))["events"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("notebook_publication", ["north-procedure"], indirect=True)
async def test_event_poll_signals_a_gap_when_a_receipt_exceeds_the_replay_age(notebook_publication):
    published = notebook_publication

    async def poll(**params):
        return (await modern_rpc(
            published, "events/poll", {"name": "notebook.revised", **params}
        )).json()["result"]

    previous = await poll()
    published.notebook.write_bytes(published.notebook.read_bytes().replace(b"450 ms", b"550 ms"))
    await asyncio.sleep(previous["nextPollMs"] / 1000)
    observed = await poll(cursor=previous["cursor"])
    assert len(observed["events"]) == 1
    expired = await poll(cursor=previous["cursor"], maxAgeMs=0)
    assert (expired["truncated"], expired["events"], expired["cursor"]) == (
        True, [], observed["cursor"],
    )


async def frames(response):
    async for line in response.aiter_lines():
        if line.startswith("data:") and line[5:].strip():
            yield json.loads(line[5:])


@pytest.mark.asyncio
@pytest.mark.parametrize("notebook_publication", ["north-procedure"], indirect=True)
async def test_event_stream_reconnects_from_its_last_cursor(notebook_publication):
    published = notebook_publication
    name = "notebook.revised"
    headers, body = modern_request(published, "events/stream", {"name": name}, None)
    async with asyncio.timeout(12):
        async with published.api.stream("POST", published.route, headers=headers, json=body) as stream:
            assert stream.status_code == 200
            active = await anext(frames(stream))
            assert active["method"] == "notifications/events/active"
            cursor = active["params"]["cursor"]

        published.notebook.write_bytes(published.notebook.read_bytes().replace(b"450 ms", b"550 ms"))
        body["params"]["cursor"] = cursor
        async with published.api.stream("POST", published.route, headers=headers, json=body) as reconnect:
            messages = frames(reconnect)
            active = await anext(messages)
            assert active["params"]["cursor"] == cursor
            change = await anext(messages)

    assert change["method"] == "notifications/events/event"
    params = change["params"]
    assert params["name"] == name and params["cursor"] != cursor
    assert params["_meta"]["io.modelcontextprotocol/subscriptionId"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("notebook_publication", ["north-procedure"], indirect=True)
async def test_event_poll_pages_without_advancing_over_undelivered_events(notebook_publication):
    published = notebook_publication

    async def poll(**params):
        return (await modern_rpc(
            published, "events/poll", {"name": "notebook.revised", **params}
        )).json()["result"]

    start = await poll()
    original = published.notebook.read_bytes()
    published.notebook.write_bytes(original.replace(b"450 ms", b"550 ms"))
    await asyncio.sleep(start["nextPollMs"] / 1000)
    first = await poll(cursor=start["cursor"])
    published.notebook.write_bytes(original.replace(b"450 ms", b"650 ms"))
    await asyncio.sleep(first["nextPollMs"] / 1000)
    second = await poll(cursor=first["cursor"])

    page = await poll(cursor=start["cursor"], maxEvents=1)
    assert (page["events"], page["cursor"], page["hasMore"]) == (
        first["events"], first["cursor"], True,
    )
    tail = await poll(cursor=page["cursor"], maxEvents=1)
    assert (tail["events"], tail["cursor"], tail["hasMore"]) == (
        second["events"], second["cursor"], False,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("notebook_publication", ["north-procedure"], indirect=True)
async def test_group_replay_rejects_history_from_another_reader_or_route(notebook_publication):
    published = notebook_publication
    group = "/g/revision-readers/mcp"
    await published.lab.request(published.api, "PUT", "/api/groups/revision-readers", json={
        "members": [published.server["id"]],
    })
    first = await published.lab.token(published.api, "all")
    other = await published.lab.token(published.api, "all")

    async def poll(credential, route, cursor=None):
        response = await modern_rpc(
            published, "events/poll", {"name": "notebook.revised", "cursor": cursor},
            route=route, bearer=credential,
        )
        assert response.status_code == 200, response.text
        return response.json()["result"]

    start = await poll(first, group)
    published.notebook.write_bytes(published.notebook.read_bytes().replace(b"450 ms", b"550 ms"))
    await asyncio.sleep(start["nextPollMs"] / 1000)
    assert len((await poll(first, group, start["cursor"]))["events"]) == 1

    for credential, route in ((other, group), (first, published.route)):
        replay = await poll(credential, route, start["cursor"])
        assert replay["truncated"] and replay["events"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("notebook_publication", ["north-procedure"], indirect=True)
async def test_active_group_stream_terminates_after_member_removal(notebook_publication):
    published = notebook_publication
    group = "/g/revision-watch/mcp"
    control_route = "/api/groups/revision-watch"
    await published.lab.request(published.api, "PUT", control_route, json={
        "members": [published.server["id"]],
    })
    credential = await published.lab.token(published.api, "group:revision-watch")
    headers, body = modern_request(published, "events/stream", {"name": "notebook.revised"}, credential)
    async with asyncio.timeout(12):
        async with published.api.stream("POST", group, headers=headers, json=body) as stream:
            assert stream.status_code == 200
            messages = frames(stream)
            assert (await anext(messages))["method"] == "notifications/events/active"
            await published.lab.request(published.api, "PUT", control_route, json={"members": []})
            published.notebook.write_bytes(published.notebook.read_bytes().replace(b"450 ms", b"550 ms"))
            terminated = await anext(messages)
            assert terminated["method"] == "notifications/events/terminated"
            assert terminated["params"]["error"]["code"] == -32024


@pytest.mark.asyncio
@pytest.mark.parametrize("notebook_publication", ["north-procedure"], indirect=True)
async def test_events_apply_route_auth_before_metadata_validation(notebook_publication):
    published = notebook_publication
    headers, body = modern_request(published, "events/list", {}, None)
    body["params"]["_meta"]["io.modelcontextprotocol/protocolVersion"] = "2025-11-25"

    denied = await published.api.post(
        published.route, headers={**headers, "Authorization": "Bearer invalid"}, json=body,
    )
    assert denied.status_code == 401
    origin = await published.api.post(
        published.route, headers={**headers, "Origin": "https://untrusted.invalid"}, json=body,
    )
    assert origin.status_code == 403
    mismatch = await published.api.post(published.route, headers=headers, json=body)
    assert mismatch.status_code == 400 and mismatch.json()["error"]["code"] == -32020


@pytest.mark.asyncio
@pytest.mark.parametrize("notebook_publication", ["north-procedure"], indirect=True)
async def test_events_listing_does_not_read_notebook_source(notebook_publication):
    published = notebook_publication
    published.notebook.unlink()
    response = await modern_rpc(published, "events/list")
    assert response.status_code == 200, response.text
    assert [event["name"] for event in response.json()["result"]["events"]] == ["notebook.revised"]


@pytest.mark.asyncio
@pytest.mark.parametrize("notebook_publication", ["north-procedure"], indirect=True)
async def test_events_discovery_drops_a_disabled_observer(notebook_publication):
    published = notebook_publication
    response = await modern_rpc(published, "server/discover")
    assert "io.modelcontextprotocol/events" in response.json()["result"]["capabilities"]["extensions"]

    await published.lab.request(
        published.api, "PATCH", f"/api/servers/{published.server['id']}",
        json={"disabled_tools": ["check_notebook_revision"]},
    )
    async with asyncio.timeout(20):
        while True:
            response = await modern_rpc(published, "server/discover")
            if response.status_code == 200:
                break
            assert response.status_code == 503, response.text
            await asyncio.sleep(0.2)
    assert "io.modelcontextprotocol/events" not in response.json()["result"]["capabilities"].get("extensions", {})


@pytest.mark.asyncio
@pytest.mark.parametrize("notebook_publication", ["north-procedure"], indirect=True)
async def test_events_enforces_its_advertised_sampling_interval(notebook_publication):
    published = notebook_publication

    async def poll(cursor=None):
        reply = await modern_rpc(published, "events/poll", {
            "name": "notebook.revised", "cursor": cursor,
        })
        return reply.json()["result"]

    before = await poll()
    published.notebook.write_bytes(published.notebook.read_bytes().replace(b"450 ms", b"550 ms"))
    early = await poll(before["cursor"])
    assert (early["events"], early["cursor"]) == ([], before["cursor"])
    await asyncio.sleep(before["nextPollMs"] / 1000)
    assert len((await poll(before["cursor"]))["events"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("notebook_publication", ["north-procedure"], indirect=True)
async def test_active_stream_recovers_from_unavailable_observation(notebook_publication):
    published = notebook_publication
    headers, body = modern_request(published, "events/stream", {"name": "notebook.revised"}, None)
    original = published.notebook.read_bytes()
    async with asyncio.timeout(15):
        async with published.api.stream("POST", published.route, headers=headers, json=body) as stream:
            messages = frames(stream)
            active = await anext(messages)
            assert active["method"] == "notifications/events/active"
            cursor = active["params"]["cursor"]
            published.notebook.unlink()
            failure = await anext(messages)
            assert failure["method"] == "notifications/events/error"
            assert "cursor" not in failure["params"]
            assert failure["params"]["error"]["data"]["retryAfterMs"] >= 1000

            published.notebook.write_bytes(original.replace(b"450 ms", b"550 ms"))
            recovered = await anext(messages)
            assert recovered["method"] == "notifications/events/event"
            assert recovered["params"]["cursor"] != cursor
            replay = await modern_rpc(published, "events/poll", {
                "name": "notebook.revised", "cursor": cursor,
            })
            assert [event["eventId"] for event in replay.json()["result"]["events"]] == [
                recovered["params"]["eventId"],
            ]


@pytest.mark.asyncio
@pytest.mark.parametrize("notebook_publication", ["north-procedure"], indirect=True)
async def test_active_stream_terminates_when_its_bearer_is_revoked(notebook_publication):
    published = notebook_publication
    grant = await published.lab.request(published.api, "POST", "/api/tokens", json={
        "name": "Disposable Events revocation test", "scope": published.server["id"],
    })
    headers, body = modern_request(published, "events/stream", {"name": "notebook.revised"}, grant["token"])
    async with asyncio.timeout(12):
        async with published.api.stream("POST", published.route, headers=headers, json=body) as stream:
            messages = frames(stream)
            assert (await anext(messages))["method"] == "notifications/events/active"
            await published.lab.request(published.api, "DELETE", f"/api/tokens/{grant['id']}")
            ended = await anext(messages)
            assert ended["method"] == "notifications/events/terminated"
            assert ended["params"]["error"]["code"] == -32024
            result = await anext(messages)
            assert result["id"] == body["id"] and result["result"]["resultType"] == "complete"


def paused_gateway():
    """Run the real gateway with a barrier at the awaited delivery lookup."""
    from app.main import app
    from app.plugins.notebook_events import NotebookEvents

    root = Path(os.environ["MCPE_TEST_BINDING_BARRIER"])
    delivering = ContextVar("test_events_delivery", default=False)
    reauthorize = NotebookEvents._reauthorize
    active_binding = NotebookEvents.active_binding

    async def during_delivery(self, *args):
        token = delivering.set(True)
        try:
            return await reauthorize(self, *args)
        finally:
            delivering.reset(token)

    async def wait_for_release(self, *args):
        if delivering.get() and (root / "armed").exists():
            (root / "entered").touch()
            async with asyncio.timeout(10):
                while not (root / "released").exists():
                    await asyncio.sleep(0.01)
        return await active_binding(self, *args)

    NotebookEvents._reauthorize = during_delivery
    NotebookEvents.active_binding = wait_for_release
    return app


@pytest.mark.asyncio
@pytest.mark.parametrize("notebook_publication", ["pause-delivery"], indirect=True)
async def test_replay_rechecks_a_bearer_revoked_during_binding_lookup(notebook_publication):
    published = notebook_publication
    group = "/g/revocation-race/mcp"
    await published.lab.request(published.api, "PUT", "/api/groups/revocation-race", json={
        "members": [published.server["id"]],
    })
    grant = await published.lab.request(published.api, "POST", "/api/tokens", json={
        "name": "Disposable Events delivery race", "scope": "group:revocation-race",
    })

    async def poll(cursor=None):
        return await modern_rpc(published, "events/poll", {
            "name": "notebook.revised", "cursor": cursor,
        }, route=group, bearer=grant["token"])

    start = (await poll()).raise_for_status().json()["result"]
    published.notebook.write_bytes(published.notebook.read_bytes().replace(b"450 ms", b"550 ms"))
    await asyncio.sleep(start["nextPollMs"] / 1000)
    retained = (await poll(start["cursor"])).raise_for_status().json()["result"]
    assert len(retained["events"]) == 1

    (published.barrier / "armed").touch()
    pending = asyncio.create_task(poll(start["cursor"]))
    try:
        async with asyncio.timeout(8):
            while not (published.barrier / "entered").exists():
                await asyncio.sleep(0.01)
            await published.lab.request(published.api, "DELETE", f"/api/tokens/{grant['id']}")
    finally:
        (published.barrier / "released").touch()
    refused = await pending
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == -32024
