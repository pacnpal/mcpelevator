"""Source attribution through the serving routes and authorized Usage read."""

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import app
from conftest import LOOPBACK
from test_direct_outcomes import Chunks


@pytest.fixture
def gateway(monkeypatch):
    from app.supervisor.supervisor import Supervisor
    from test_control_mcp import _parked

    # These cases supply their own bridge. Live readiness tests start their own app.
    monkeypatch.setattr(Supervisor, "run_forever", _parked)
    with TestClient(app, headers=LOOPBACK) as client:
        created = client.post("/api/servers", json={
            "name": "route-sample", "command": "echo", "auth_provider": "none",
            "rest_openapi": True,
        })
        assert created.status_code == 201, created.text
        server = created.json()
        try:
            yield client, server
        finally:
            client.delete(f"/api/servers/{server['id']}")


def outcomes(client, server):
    response = client.get("/api/usage/outcomes", params={"server_id": server["id"]})
    assert response.status_code == 200
    return response.json()


def test_rest_tool_error_is_attributed_to_serving_server(gateway, monkeypatch):
    client, server = gateway
    envelope = b'{"is_error":true,"content":[],"structured_content":null}'
    monkeypatch.setattr(app.state.supervisor, "endpoint", lambda _: ("bridge", 80))
    monkeypatch.setitem(app.state._state, "http", httpx.AsyncClient(transport=httpx.MockTransport(
        lambda _: httpx.Response(200, headers={"content-type": "application/json"},
                                 stream=Chunks([envelope]))
    )))
    response = client.post(f"/s/{server['slug']}/rest/sample", json={})
    assert response.content == envelope
    rows = outcomes(client, server)["hours"]
    assert [(r["route"], r["tool"], r["counts"]) for r in rows] == [
        ("rest", "sample", {"tool_error": 1})
    ]


def test_unavailable_rest_server_reports_only_a_refusal(gateway):
    client, server = gateway
    response = client.post(f"/s/{server['slug']}/rest/sample")
    assert response.status_code == 503
    rows = outcomes(client, server)["hours"]
    assert [(r["route"], r["tool"], r["attempts"], r["counts"]) for r in rows] == [
        ("rest", None, 0, {"refused": 1})
    ]


@pytest.fixture
def mounted_member(gateway, monkeypatch):
    from app.db import get_engine, repo
    from app.supervisor.unit import ServerUnit
    from sqlmodel import Session

    client, server = gateway
    with Session(get_engine()) as session:
        unit = ServerUnit(repo.get_server(session, server["id"]))
    unit.state, unit.host, unit.port = "running", "bridge", 80
    monkeypatch.setitem(app.state.supervisor.units, unit.id, unit)
    return client, server


def test_group_counts_only_the_tool_dispatched_to_its_member(mounted_member, monkeypatch):
    from fastmcp.client.transports import FastMCPTransport
    from test_groups import _INIT_PARAMS, _make_upstream

    client, server = mounted_member
    upstream = _make_upstream("member", "sample")
    monkeypatch.setattr(app.state.groups, "_transport_factory", lambda _: FastMCPTransport(upstream))
    group = "/api/groups/outcome-test"
    assert client.put(group, json={"members": [server["id"]]}).status_code == 200
    try:
        def call_on(path, include_missing=False):
            headers = {"accept": "application/json, text/event-stream"}

            def rpc(method, params):
                return client.post(path, headers=headers, json={
                    "jsonrpc": "2.0", "id": 7, "method": method, "params": params,
                })

            init = rpc("initialize", _INIT_PARAMS)
            assert init.status_code == 200, init.text
            headers["mcp-session-id"] = init.headers["mcp-session-id"]
            prefix = server["slug"] + "_" if include_missing else ""
            reply = rpc("tools/call", {"name": prefix + "sample", "arguments": {"q": "ok"}})
            assert "member:ok" in reply.text
            if include_missing:
                rpc("tools/call", {"name": prefix + "missing", "arguments": {}})

        from app.bridge.host import build_app
        bridge = build_app({"rest_openapi": True}, upstream)
        monkeypatch.setitem(app.state._state, "http", httpx.AsyncClient(transport=httpx.ASGITransport(app=bridge)))
        with client.portal.wrap_async_context_manager(bridge.router.lifespan_context(bridge)):
            direct = f"/s/{server['slug']}"
            call_on(direct + "/mcp")
            assert "member:ok" in client.post(direct + "/rest/sample", json={"q": "ok"}).text
            call_on("/g/outcome-test/mcp", include_missing=True)
        rows = outcomes(client, server)["hours"]
        assert sorted((r["route"], r["tool"], r["counts"]) for r in rows) == [
            ("direct", "sample", {"complete": 1}),
            ("group", "sample", {"complete": 1}),
            ("rest", "sample", {"complete": 1}),
        ]
    finally:
        client.delete(group)


def test_configured_readiness_check_has_its_own_outcome_route():
    import sys
    import time
    from pathlib import Path

    with TestClient(app, headers=LOOPBACK) as client:
        created = client.post("/api/servers", json={
            "name": "route-health", "runner": "command", "command": sys.executable,
            "args": [str(Path(__file__).with_name("health_stdio_fixture.py").resolve())],
            "health_check_tool": "check", "enabled": True,
        })
        assert created.status_code == 201, created.text
        server = created.json()
        path = f"/api/servers/{server['id']}"
        try:
            deadline = time.monotonic() + 30
            while (state := client.get(path).json()["state"]) not in ("running", "failed"):
                assert time.monotonic() < deadline, state
                time.sleep(.05)
            assert state == "running", client.get(path).text
            rows = outcomes(client, server)["hours"]
            assert [(r["route"], r["tool"], r["counts"]) for r in rows] == [
                ("health", "check", {"complete": 1})
            ]
        finally:
            client.delete(path)


@pytest.mark.parametrize(("arguments", "outcome"), [({"q": "verified"}, "complete"), ({}, "tool_error")])
def test_playground_run_reports_verification_separately(gateway, monkeypatch, arguments, outcome):
    from fastmcp.client.transports import FastMCPTransport, StreamableHttpTransport
    from test_groups import _make_upstream
    from test_playground import _running_unit

    client, server = gateway
    upstream = FastMCPTransport(_make_upstream("member", "sample"))
    monkeypatch.setattr(StreamableHttpTransport, "connect_session", lambda *a, **kw: upstream.connect_session(**kw))
    monkeypatch.setitem(app.state.supervisor.units, server["id"], _running_unit([{"name": "sample"}]))
    response = client.post(f"/api/servers/{server['id']}/tools/sample/call",
                           json={"arguments": arguments})
    assert response.status_code == 200, response.text
    assert response.json()["is_error"] == (outcome == "tool_error")
    rows = outcomes(client, server)["hours"]
    assert [(r["route"], r["tool"], r["counts"]) for r in rows] == [
        ("verification", "sample", {outcome: 1})
    ]

    entries = client.get("/api/usage/outcomes/recent", params={"server_id": server["id"]}).json()["entries"]
    assert [e["category"] for e in entries] == (["tool_error"] if outcome == "tool_error" else [])


def test_late_rest_reply_after_disconnect_leaves_one_unknown(gateway, monkeypatch):
    import asyncio

    client, server = gateway
    monkeypatch.setattr(app.state.supervisor, "endpoint", lambda _: ("bridge", 80))
    path = f"/s/{server['slug']}/rest/sample"

    async def exchange():
        disconnected = asyncio.Event()
        late_reply = asyncio.Future()
        # The client receives this prefix while the member is still working.
        prefix = b'{"is_error":false,'
        class SlowBridge(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield prefix
                yield await asyncio.shield(late_reply)

        async def upstream(request):
            return httpx.Response(200, headers={"content-type": "application/json"}, stream=SlowBridge())

        first_request = True

        async def receive():
            nonlocal first_request
            if first_request:
                first_request = False
                return {"type": "http.request", "body": b"{}"}
            await disconnected.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message.get("body") == prefix:
                disconnected.set()

        http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        monkeypatch.setitem(app.state._state, "http", http)
        scope = {"type": "http", "method": "POST", "path": path, "query_string": b"",
                 "scheme": "http", "server": ("127.0.0.1", 80), "client": ("127.0.0.1", 1),
                 "headers": [(b"host", b"127.0.0.1")], "http_version": "1.1"}
        await asyncio.wait_for(app(scope, receive, send), timeout=3)
        assert disconnected.is_set()
        late_reply.set_result(b'"content":[],"structured_content":null}')
        await asyncio.sleep(0)

    client.portal.call(exchange)
    rows = outcomes(client, server)["hours"]
    assert [(r["counts"], r["attempts"], r["confirmed"], r["p95_ms"]) for r in rows] == [
        ({"unknown": 1}, 1, 0, None)
    ]


def test_rest_mirror_refusing_an_unknown_tool_has_no_attempt(gateway, monkeypatch):
    from app.bridge.host import build_app
    from test_rest_bridge import _upstream

    client, server = gateway
    bridge = build_app({"rest_openapi": True}, _upstream())
    monkeypatch.setattr(app.state.supervisor, "endpoint", lambda _: ("bridge", 80))
    monkeypatch.setitem(app.state._state, "http", httpx.AsyncClient(transport=httpx.ASGITransport(app=bridge)))
    response = client.post(f"/s/{server['slug']}/rest/missing", json={})
    assert response.status_code == 404
    rows = outcomes(client, server)["hours"]
    assert [(r["tool"], r["attempts"], r["counts"]) for r in rows] == [(None, 0, {"refused": 1})]


def test_rest_report_keeps_only_the_measured_activation_wait(gateway, monkeypatch):
    from app.bridge.host import build_app
    from test_rest_bridge import _upstream

    client, server = gateway
    sup = app.state.supervisor
    ready = iter([None, None])
    monkeypatch.setattr(sup, "endpoint", lambda _: next(ready, ("bridge", 80)))
    monkeypatch.setattr(sup, "wake", lambda _: True)
    bridge = build_app({"rest_openapi": True}, _upstream())
    monkeypatch.setitem(app.state._state, "http", httpx.AsyncClient(transport=httpx.ASGITransport(app=bridge)))
    response = client.post(f"/s/{server['slug']}/rest/add", json={"a": 2, "b": 3})
    assert response.json()["structured_content"] == {"result": 5}
    row, = outcomes(client, server)["hours"]
    assert row["route"] == "rest"
    assert row["confirmed"] == row["attempts"] == 1
    assert row["p95_ms"] >= row["activation_p95_ms"] >= 250


def test_playground_connection_refusal_records_no_tool_attempt(gateway, monkeypatch):
    from fastmcp.client.transports import StreamableHttpTransport
    from test_playground import _running_unit

    client, server = gateway
    def refuse(*args, **kwargs):
        raise ConnectionRefusedError("bridge unavailable")

    monkeypatch.setattr(StreamableHttpTransport, "connect_session", refuse)
    monkeypatch.setitem(app.state.supervisor.units, server["id"], _running_unit([{"name": "sample"}]))
    response = client.post(f"/api/servers/{server['id']}/tools/sample/call", json={})
    assert response.status_code == 502
    assert outcomes(client, server)["hours"] == []


@pytest.mark.parametrize(("path", "route"), [("rest/sample", "rest"), ("mcp", "direct")])
def test_closed_bridge_listener_cannot_receive_a_tool(gateway, monkeypatch, path, route):
    client, server = gateway
    monkeypatch.setattr(app.state.supervisor, "endpoint", lambda _: ("bridge", 80))

    def closed(request):
        raise httpx.ConnectError("connection refused", request=request)

    monkeypatch.setitem(app.state._state, "http", httpx.AsyncClient(transport=httpx.MockTransport(closed)))
    caller = TestClient(app, headers=LOOPBACK, raise_server_exceptions=False)
    response = caller.post(f"/s/{server['slug']}/{path}", json={
        "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "sample"},
    })
    assert response.is_server_error
    row, = outcomes(client, server)["hours"]
    assert (row["route"], row["attempts"], row["tool"], row["counts"]) == (route, 0, None, {"refused": 1})


def test_group_keeps_only_failures_dispatched_after_owner_transfer(mounted_member, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from fastmcp import FastMCP
    from fastmcp.client.transports import FastMCPTransport
    from test_groups import _INIT_PARAMS

    client, server = mounted_member
    member = client.post("/api/users", json={"name": "group-outcome-owner", "role": "member"})
    assert member.status_code == 201
    uid = member.json()["id"]
    upstream = FastMCP("member")
    dispatched, release = Event(), Event()

    @upstream.tool
    def fail(delay: bool):
        if delay:
            dispatched.set()
            assert release.wait(10)
        raise ValueError("test member error")

    monkeypatch.setattr(app.state.groups, "_transport_factory", lambda _: FastMCPTransport(upstream))
    group_path = "/api/groups/incident-test"
    try:
        assert client.put(group_path, json={"members": [server["id"]]}).status_code == 200
        headers = {"accept": "application/json, text/event-stream"}
        def rpc(method, params):
            return client.post("/g/incident-test/mcp", headers=headers, json={
                "jsonrpc": "2.0", "method": method, "id": 7, "params": params,
            })
        headers["mcp-session-id"] = rpc("initialize", _INIT_PARAMS).headers["mcp-session-id"]
        def fail_call(delay):
            return rpc("tools/call", {"name": server["slug"] + "_fail", "arguments": {"delay": delay}})
        with ThreadPoolExecutor(1) as pool:
            old = pool.submit(fail_call, True)
            try:
                assert dispatched.wait(5)
                for owner in (uid, None):
                    assert client.patch(f"/api/servers/{server['id']}", json={"owner_id": owner}).is_success
            finally:
                release.set()
            assert 'test member error' in old.result().text
        url = "/api/usage/outcomes/recent"
        params = {"server_id": server["id"]}
        assert client.get(url, params=params).json()["entries"] == []
        assert 'test member error' in fail_call(False).text
        entries = client.get(url, params=params).json()["entries"]
        assert [(e["tool"], e["category"]) for e in entries] == [("fail", "tool_error")]
    finally:
        client.delete(group_path)
        client.delete(f"/api/users/{uid}")


def test_configured_health_deadline_is_a_failure_without_a_confirmed_reply(monkeypatch):
    import sys
    import time
    from pathlib import Path
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "restart_budget", 1)
    with TestClient(app, headers=LOOPBACK) as client:
        response = client.post("/api/servers", json={
            "name": "deadline-health", "runner": "command", "command": sys.executable,
            "args": [str(Path(__file__).with_name("stderr_stdio_server_fixture.py").resolve())],
            "health_check_tool": "ok", "health_check_arguments": {"delay": 60},
            "start_timeout_s": 8, "enabled": True,
        })
        assert response.status_code == 201, response.text
        server = response.json()
        path = f"/api/servers/{server['id']}"
        try:
            limit = time.monotonic() + 30
            while (detail := client.get(path).json())["state"] != "failed":
                assert time.monotonic() < limit, detail
                time.sleep(.05)
            assert "health check failed: timed out" in detail["last_error"]
            row, = outcomes(client, server)["hours"]
            assert (row["route"], row["counts"], row["failures"], row["confirmed"]) == (
                "health", {"deadline": 1}, 1, 0,
            )
            entries = client.get("/api/usage/outcomes/recent", params={"server_id": server["id"]}).json()["entries"]
            assert [(e["tool"], e["category"]) for e in entries] == [("ok", "deadline")]
        finally:
            client.delete(path)


def test_usage_reads_untagged_hourly_metrics_from_an_older_gateway(gateway):
    import sqlite3
    import time
    from app.config import get_settings

    client, server = gateway
    # The original writer stored one unqualified metric per row in outcomes.db.
    with sqlite3.connect(get_settings().data_dir / "outcomes.db") as db:
        db.execute("""CREATE TABLE IF NOT EXISTS outcome (
            server TEXT, owner TEXT, hour INTEGER, tool TEXT, metric TEXT, bin INTEGER, n INTEGER,
            PRIMARY KEY (server, owner, hour, tool, metric, bin)
        ) WITHOUT ROWID""")
        key = server["id"], server["owner_id"] or "", int(time.time()) // 3600, "old_tool"
        db.executemany("INSERT INTO outcome VALUES (?, ?, ?, ?, ?, ?, ?)", [
            (*key, "tool_error", 0, 2), (*key, "duration_ms", 16, 2),
        ])
    row, = outcomes(client, server)["hours"]
    assert (row["route"], row["tool"], row["counts"], row["confirmed"], row["p95_ms"]) == (
        "direct", "old_tool", {"tool_error": 2}, 2, 16,
    )
