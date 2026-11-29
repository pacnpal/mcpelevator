"""Direct connection checks as seen by an authenticated operator."""

import json
from datetime import timedelta

import httpx
import pytest
from app.db import get_engine, repo
from app.db.models import utcnow
from app.main import app
from app.registry import service
from app.supervisor.supervisor import Supervisor
from app.util import hash_token
from conftest import LOOPBACK, mint_token
from fastapi.testclient import TestClient
from sqlmodel import Session
from test_control_mcp import _call, _parked
from test_idle import _running_unit


@pytest.fixture
def operator(monkeypatch, request):
    monkeypatch.setattr(Supervisor, "run_forever", _parked)
    with TestClient(app, headers=LOOPBACK) as client:
        token = mint_token("control")
        client.headers["authorization"] = f"Bearer {token}"
        assert client.patch("/api/settings", json={"control_plane_auth": "always"}).is_success
        with Session(get_engine()) as session:
            server = service.create_server(
                session,
                name="Direct check",
                command="echo",
                runner="command",
                enabled=True,
                auth_provider="none",
                env=getattr(request, "param", {}),
            )
            path = f"/api/servers/{server.id}"
        try:
            yield client, server.id, path
        finally:
            client.delete(path)
            client.patch("/api/settings", json={"control_plane_auth": "auto"})
            with Session(get_engine()) as session:
                credential = repo.get_token_by_hash(session, hash_token(token))
                repo.delete_token(session, credential.id)


def test_checking_idle_server_leaves_it_idle(operator):
    client, sid, path = operator
    client.app.state.supervisor._idle.add(sid)
    with Session(get_engine()) as session:
        repo.upsert_runtime(session, sid, state="idle", tools=[])
    assert client.get(path).json()["state"] == "idle"
    response = client.post(path + "/diagnostics")
    assert response.status_code == 200
    activation = next(s for s in response.json()["stages"] if s["stage"] == "activation")
    assert (activation["status"], activation["reason"]) == ("skipped", "server_idle")
    assert client.get(path).json()["state"] == "idle"


@pytest.fixture
def bridge(operator, monkeypatch):
    client, sid, _ = operator
    with Session(get_engine()) as session:
        row = repo.get_server(session, sid)
        row.idle_timeout_s = 60
        repo.save_server(session, row)
        unit = _running_unit(row)
    unit.host = "127.0.0.1"
    supervisor = client.app.state.supervisor
    supervisor.units[sid] = unit

    methods = []
    replies = {
        "server/discover": {"supportedVersions": ["2026-07-28"], "capabilities": {"tools": {}}},
        "tools/list": {"tools": [{"name": "fixture", "inputSchema": {"type": "object"}}]},
    }

    def attach(*, quiesce_on=None, on_list=None, missing_method=None):
        async def serve(request):
            message = json.loads(request.content)
            method = message["method"]
            methods.append(method)
            assert "authorization" not in request.headers
            assert "cookie" not in request.headers
            if method == quiesce_on:
                supervisor._last_activity[sid] = utcnow() - timedelta(minutes=2)
                await supervisor.reconcile_once()
            if method == "tools/list" and on_list:
                on_list()
            reply = (
                {"error": {"code": -32601, "message": "synthetic-secret"}}
                if method == missing_method
                else {"result": replies[method]}
            )
            body = json.dumps({"jsonrpc": "2.0", "id": message["id"], **reply})
            return httpx.Response(
                404 if method == missing_method else 200,
                headers={"content-type": "application/json"},
                stream=httpx.ByteStream(body.encode()),
            )

        monkeypatch.setattr(
            client.app.state, "http", httpx.AsyncClient(transport=httpx.MockTransport(serve))
        )

    return attach, methods, replies


def test_direct_discovery_reports_the_served_tool_page(operator, bridge):
    client, _, path = operator
    attach, methods, _ = bridge
    attach()
    report = client.post(path + "/diagnostics").json()
    assert methods == ["server/discover", "tools/list"]
    discovery = next(s for s in report["stages"] if s["stage"] == "discovery")
    assert (discovery["status"], discovery["evidence"]) == ("pass", "1 tool on the first page.")


@pytest.mark.parametrize("quiesce_on", ["server/discover", "tools/list"])
def test_quiescence_during_probe_is_stale_and_does_not_wake(operator, bridge, quiesce_on):
    client, _, path = operator
    attach, methods, _ = bridge
    attach(quiesce_on=quiesce_on)
    report = client.post(path + "/diagnostics").json()
    assert any(
        s["reason"] == "generation_changed" and s["status"] == "skipped" for s in report["stages"]
    )
    assert client.get(path).json()["state"] == "idle"
    assert methods[-1] == quiesce_on


def test_control_mcp_reports_a_failed_activation(operator):
    client, sid, _ = operator
    with Session(get_engine()) as session:
        builtin = service.ensure_builtin(session)
        builtin_id = builtin.id if builtin else None
        repo.upsert_runtime(session, sid, state="failed", last_error="synthetic-secret", tools=[])
    try:
        error, report = _call(client, "run_server_diagnostics", {"server_id": sid})
        assert not error, report
        activation = next(s for s in report["stages"] if s["stage"] == "activation")
        assert (activation["reason"], activation["remedy"]) == (
            "server_failed",
            "Inspect the activation log.",
        )
        assert "synthetic-secret" not in str(report)
    finally:
        if builtin_id:
            with Session(get_engine()) as session:
                repo.delete_server(session, builtin_id)


def test_revoked_caller_cannot_read_report_even_if_bridge_disconnects(operator, bridge):
    client, _, path = operator
    token = mint_token("control")

    def revoked_and_disconnected():
        with Session(get_engine()) as session:
            repo.delete_token(session, repo.get_token_by_hash(session, hash_token(token)).id)
        raise httpx.ReadError("fixture disconnected")

    attach, _, _ = bridge
    attach(on_list=revoked_and_disconnected)
    response = client.post(path + "/diagnostics", headers={"authorization": f"Bearer {token}"})
    assert response.status_code == 401
    assert "stages" not in response.json()


def test_legacy_only_endpoint_reports_the_revision_actually_probed(operator, bridge):
    client, _, path = operator
    attach, methods, _ = bridge
    attach(missing_method="server/discover")
    report = client.post(path + "/diagnostics").json()
    protocol = next(s for s in report["stages"] if s["stage"] == "protocol")
    assert (protocol["status"], protocol["reason"]) == ("unsupported", "method_not_supported")
    assert "2026-07-28" in protocol["evidence"]
    assert "synthetic-secret" not in str(report)
    assert methods == ["server/discover"]


def test_idle_sweep_before_direct_dispatch_skips_without_contacting_bridge(
    operator, bridge, monkeypatch
):
    client, sid, path = operator
    attach, methods, _ = bridge
    attach()
    gateway = client.app
    next_app = gateway.middleware_stack
    supervisor = gateway.state.supervisor

    async def sweep_at_route(scope, receive, send):
        if scope["path"].startswith("/s/"):
            supervisor._last_activity[sid] = utcnow() - timedelta(minutes=2)
            await supervisor.reconcile_once()
        await next_app(scope, receive, send)

    monkeypatch.setattr(gateway, "middleware_stack", sweep_at_route)
    report = client.post(path + "/diagnostics").json()
    assert any(s["reason"] == "generation_changed" for s in report["stages"])
    assert methods == []
    assert client.get(path).json()["state"] == "idle"


def test_owner_transfer_during_listing_withholds_report(operator, bridge):
    client, sid, path = operator
    uid = client.post("/api/users", json={"name": "diagnostic owner", "role": "member"}).json()["id"]
    credential = client.post(f"/api/users/{uid}/credentials").json()["token"]
    member = {"authorization": f"Bearer {credential}"}
    try:
        assert client.post(path + "/diagnostics", headers=member).status_code == 404
        assert client.patch(path, json={"owner_id": uid}).is_success

        def transfer():
            with Session(get_engine()) as session:
                row = repo.get_server(session, sid)
                row.owner_id = None
                repo.save_server(session, row)

        attach, methods, _ = bridge
        attach(on_list=transfer)
        response = client.post(path + "/diagnostics", headers=member)
        assert methods == ["server/discover", "tools/list"]
        assert response.status_code == 404 and "stages" not in response.json()
    finally:
        client.delete(f"/api/users/{uid}")


def test_incomplete_discovery_does_not_count_as_a_success(operator, bridge):
    client, _, path = operator
    attach, _, replies = bridge
    replies["tools/list"] = {"resultType": "input_required", "tools": []}
    attach()
    report = client.post(path + "/diagnostics").json()
    discovery = next(s for s in report["stages"] if s["stage"] == "discovery")
    assert (discovery["status"], discovery["reason"]) == ("unknown", "incomplete_response")


@pytest.mark.parametrize("operator", [{"LAB_PROFILE": "mcpe-" + "1" * 32}], indirect=True)
def test_personal_server_diagnosis_discovers_tools_only(operator, bridge):
    client, _, path = operator
    attach, methods, _ = bridge
    attach()
    report = client.post(path + "/diagnostics").raise_for_status().json()
    assert methods == ["server/discover", "tools/list"]
    assert next(s for s in report["stages"] if s["stage"] == "discovery")["reason"] == "tools_listed"
