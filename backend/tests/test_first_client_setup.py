"""Public setup eligibility for a new or upgraded installation."""

import pytest
from fastapi.testclient import TestClient

from app import db
from app.config import get_settings
from app.main import app
from conftest import LOOPBACK


@pytest.fixture
def installation(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path)
    monkeypatch.setattr(db, "_engine", None)
    return tmp_path


def setup(client):
    response = client.get("/api/shell/summary", headers=LOOPBACK)
    assert response.status_code == 200
    return response.json().get("first_client_setup")


def test_new_local_admin_can_begin_setup(installation):
    with TestClient(app) as client:
        assert setup(client) == {"server_id": None, "started": False}


def test_upgraded_database_without_retained_history_skips_setup(installation):
    # Before this feature there was no permanent client evidence. A quiet DB,
    # including one whose last server was deleted, cannot establish freshness.
    import sqlite3

    with sqlite3.connect(get_settings().resolved_db_path) as connection:
        connection.execute("CREATE TABLE setting (key VARCHAR PRIMARY KEY, value VARCHAR NOT NULL)")
    with TestClient(app) as client:
        assert setup(client) is None


def add_server(client, **overrides):
    import sys
    from pathlib import Path

    response = client.post("/api/servers", headers=LOOPBACK, json={
        "name": "Fixture", "runner": "command", "command": sys.executable,
        "args": [str(Path(__file__).with_name("stderr_stdio_server_fixture.py").resolve())],
        "rest_openapi": True, **overrides,
    })
    assert response.status_code == 201, response.text
    return response.json()


def start_server(client, server):
    import time

    path = f"/api/servers/{server['id']}"
    assert client.post(path + "/enable", headers=LOOPBACK).is_success
    deadline = time.monotonic() + 25
    while (status := client.get(path, headers=LOOPBACK).json())["state"] != "running":
        assert status["state"] != "failed" and time.monotonic() < deadline, status["last_error"]
        time.sleep(.1)


def test_setup_tracks_operator_added_and_running_server(installation):
    with TestClient(app) as client:
        server = add_server(client)
        assert setup(client) == {"server_id": server["id"], "started": False}
        start_server(client, server)
        assert setup(client) == {"server_id": server["id"], "started": True}


def test_setup_prefers_a_usable_mcp_endpoint(installation):
    with TestClient(app) as client:
        older = add_server(client, name="REST only", mcp_http=False)
        start_server(client, older)
        assert setup(client) == {"server_id": older["id"], "started": True}
        mcp = add_server(client)
        start_server(client, mcp)
        assert setup(client) == {"server_id": mcp["id"], "started": True}


def initialize(client, path):
    result = client.post(path, headers={**LOOPBACK, "accept": "application/json, text/event-stream"}, json={
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                   "clientInfo": {"name": "fixture", "version": "1"}},
    })
    assert result.is_success and '"serverInfo"' in result.text, result.text


def test_initialization_retires_setup_after_deletion_and_restart(installation):
    with TestClient(app) as client:
        server = add_server(client)
        start_server(client, server)
        path = f"/api/servers/{server['id']}"
        assert client.put("/api/groups/demo", json={"members": "*"}, headers=LOOPBACK).is_success
        for query in ("", "?group=demo"):
            report = client.post(path + "/diagnostics" + query, headers=LOOPBACK).json()
            assert any(stage["reason"] == "tools_listed" for stage in report["stages"]), report
        assert setup(client)["started"]
        initialize(client, f"/s/{server['slug']}/mcp")
        assert client.delete(path, headers=LOOPBACK).is_success
    with TestClient(app) as restarted:
        assert setup(restarted) is None


@pytest.mark.parametrize("media", ["application/json", "text/event-stream"])
def test_only_successful_rpc_replies_retire_setup(installation, media):
    import json
    import httpx
    from test_direct_outcomes import Chunks

    with TestClient(app, headers=LOOPBACK) as client:
        server = add_server(client)
        start_server(client, server)
        endpoint = f"/s/{server['slug']}/mcp"

        def handshake(reply):
            data = json.dumps({"jsonrpc": "2.0", "id": 1, **reply}).encode()
            if media == "text/event-stream":
                data = b": keepalive\r\n\r\ndata: " + data + b"\r\n\r\n"
            def upstream(_):
                return httpx.Response(200, headers={"content-type": media},
                                      stream=Chunks([data[:20], data[20:]]))
            client.app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
            response = client.post(endpoint, json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                           "clientInfo": {"name": "fixture", "version": "1"}}})
            assert response.status_code == 200 and response.content == data

        handshake({"error": {"code": -32602, "message": "Invalid params"}})
        assert setup(client) == {"server_id": server["id"], "started": True}
        handshake({"result": {"protocolVersion": "2025-11-25", "capabilities": {},
                              "serverInfo": {"name": "fixture", "version": "1"}}})
        assert setup(client) is None


def test_opening_a_plain_mcp_event_stream_retires_setup(installation):
    import httpx
    from test_direct_outcomes import Chunks

    with TestClient(app, headers=LOOPBACK) as client:
        server = add_server(client)
        start_server(client, server)
        def upstream(_):
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  stream=Chunks([b": connected\n\n"]))
        client.app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        response = client.get(f"/s/{server['slug']}/mcp", headers={"Accept": "text/event-stream"})
        assert response.content == b": connected\n\n"
        assert setup(client) is None


def test_group_handshake_without_member_calls_retires_setup(installation):
    with TestClient(app, headers=LOOPBACK) as client:
        assert client.put("/api/groups/demo", json={"members": "*"}).is_success
        initialize(client, "/g/demo/mcp")
        assert setup(client) is None


def test_served_rest_tool_retires_setup_beyond_usage_retention(installation, monkeypatch):
    from datetime import timedelta
    from types import SimpleNamespace
    import time

    from app.usage import recorder, stats

    with TestClient(app, headers=LOOPBACK) as client:
        server = add_server(client)
        start_server(client, server)
        rest = f"/s/{server['slug']}/rest"
        assert client.post(rest + "/missing", json={}).status_code == 404
        assert setup(client)["started"]
        result = client.post(rest + "/ok", json={})
        assert result.is_success and "fine" in result.text, result.text
        # Usage counts both REST dispatches. Only the accepted one retired setup.
        assert client.get("/api/usage?days=1").json()["tool_calls"] == 2
        # Let a real scheduled prune run with the clock past the default 30 days.
        future = stats.utcnow() + timedelta(days=31)
        with monkeypatch.context() as clock:
            clock.setattr(stats, "utcnow", lambda: future)
            clock.setattr(recorder, "utcnow", lambda: future)
            clock.setattr(recorder, "time", SimpleNamespace(monotonic=lambda: time.monotonic() + 31 * 86400))
            assert client.get("/api/usage?days=30").json()["tool_calls"] == 0
        recorder.reset()  # Return the process-wide prune timer to the real clock.
        assert client.get("/api/usage?days=1").json()["tool_calls"] == 0
        assert setup(client) is None


def test_external_control_mcp_handshake_retires_setup(installation, monkeypatch):
    monkeypatch.setattr(get_settings(), "control_mcp", True)
    with TestClient(app, headers=LOOPBACK) as client:
        assert setup(client) == {"server_id": None, "started": False}
        initialize(client, "/api/mcp")
        assert setup(client) is None


def test_fresh_setup_follows_the_shell_principal(installation, monkeypatch):
    monkeypatch.setattr(get_settings(), "allowed_hosts", "fixture.example")
    monkeypatch.setattr(get_settings(), "admin_token", "checklist-fixture")
    with TestClient(app, headers=LOOPBACK) as client:
        assert client.get("/api/shell/summary").status_code == 401
        admin = {"authorization": "Bearer checklist-fixture"}
        assert client.get("/api/shell/summary", headers=admin).json()["first_client_setup"] == {
            "server_id": None, "started": False,
        }
        user = client.post("/api/users", headers=admin, json={"name": "Checklist member"}).json()
        token = client.post(f"/api/users/{user['id']}/credentials", headers=admin).json()["token"]
        member = client.get("/api/shell/summary", headers={"authorization": f"Bearer {token}"})
        assert member.status_code == 200
        assert "first_client_setup" not in member.json()
