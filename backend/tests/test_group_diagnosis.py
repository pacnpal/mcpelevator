"""Selected-group connection checks at the authenticated control API."""

from datetime import timedelta

import pytest
from fastmcp.client.transports import FastMCPTransport
from fastmcp.server.middleware import Middleware
from sqlmodel import Session
from starlette.responses import JSONResponse, Response
from test_control_mcp import _call
from test_groups import _make_upstream
from test_idle import _running_unit

from app.db import get_engine, repo
from app.db.models import utcnow
from app.registry import service

pytest_plugins = ("test_direct_diagnosis",)


def test_configured_group_excludes_the_selected_server(operator):
    client, _, path = operator
    assert client.put("/api/groups/team", json={"members": []}).is_success
    try:
        report = client.post(path + "/diagnostics?group=team").json()
        assert report["route"] == "/g/team/mcp"
        assert "group_excluded" in [stage["reason"] for stage in report["stages"]]
    finally:
        client.delete("/api/groups/team")


def test_protected_group_refuses_credential_free_discovery(operator, bridge):
    client, sid, path = operator
    assert client.patch("/api/settings", json={"default_auth_provider": "bearer"}).is_success
    try:
        assert client.put("/api/groups/team", json={"members": [sid]}).is_success
        report = client.post(path + "/diagnostics?group=team").json()
        route = next(s for s in report["stages"] if s["stage"] == "route")
        assert (report["route_credential"], route["reason"]) == (
            "anonymous",
            "client_authentication_untested",
        )
    finally:
        client.delete("/api/groups/team")
        client.patch("/api/settings", json={"default_auth_provider": "none"})


@pytest.fixture
def team(operator, bridge, monkeypatch):
    client, sid, path = operator
    upstream = _make_upstream("member", "hello")
    monkeypatch.setattr(
        client.app.state.groups, "_transport_factory", lambda url: FastMCPTransport(upstream)
    )
    assert client.put("/api/groups/team", json={"members": [sid]}).is_success
    try:
        yield client, sid, path + "/diagnostics?group=team"
    finally:
        client.delete("/api/groups/team")


def test_modern_group_lists_selected_members_tools(team):
    client, _, path = team
    report = client.post(path).json()
    discovery = next(s for s in report["stages"] if s["stage"] == "discovery")
    assert (report["protocol_revision"], discovery["evidence"]) == (
        "2026-07-28",
        "1 tool from direct-check on the first group page.",
    )


def test_handshake_group_lists_tools_in_its_negotiated_session(team):
    client, _, path = team
    report = client.post(path + "&protocol_revision=2025-11-25").json()
    discovery = next(s for s in report["stages"] if s["stage"] == "discovery")
    assert (report["protocol_revision"], discovery["evidence"]) == (
        "2025-11-25",
        "1 tool from direct-check on the first group page.",
    )


def test_group_excludes_member_with_stricter_auth(operator, bridge):
    client, sid, path = operator
    assert client.patch(path, json={"auth_provider": "bearer"}).is_success
    # Reconcile to the newly configured running generation.
    with Session(get_engine()) as db:
        client.app.state.supervisor.unit(sid).config_hash = repo.get_server(db, sid).config_hash
    assert client.put("/api/groups/team", json={"members": [sid]}).is_success
    try:
        report = client.post(path + "/diagnostics?group=team").json()
        assert "group_excluded" in [s["reason"] for s in report["stages"]]
    finally:
        client.delete("/api/groups/team")


@pytest.mark.parametrize("revision", ["2026-07-28", "2025-11-25"])
def test_idle_sweep_at_group_dispatch_preserves_idle(team, monkeypatch, revision):

    client, sid, path = team
    gateway = client.app
    serve = gateway.middleware_stack
    sup = gateway.state.supervisor

    async def sweep_at_group(scope, receive, send):
        if scope["path"] == "/g/team/mcp" and not sup.is_idle(sid):
            sup._last_activity[sid] = utcnow() - timedelta(minutes=2)
            await sup.reconcile_once()
        await serve(scope, receive, send)

    monkeypatch.setattr(gateway, "middleware_stack", sweep_at_group)
    report = client.post(path + "&protocol_revision=" + revision).json()
    assert "generation_changed" in [s["reason"] for s in report["stages"]]
    assert client.get(f"/api/servers/{sid}").json()["state"] == "idle"


@pytest.mark.parametrize("revision", ["2026-07-28", "2025-11-25"])
def test_restart_while_member_lists_tools_discards_old_result(team, monkeypatch, revision):

    client, sid, path = team

    class RestartDuringList(Middleware):
        async def on_list_tools(self, context, call_next):
            result = await call_next(context)
            await client.app.state.supervisor.restart(sid)
            return result

    changed = _make_upstream("rotating", "original")
    changed.add_middleware(RestartDuringList())
    # Reinstall a bundle connected to this fixture.
    monkeypatch.setattr(
        client.app.state.groups, "_transport_factory", lambda _: FastMCPTransport(changed)
    )
    client.put("/api/groups/team", json={"members": []})
    client.put("/api/groups/team", json={"members": [sid]})
    report = client.post(path + "&protocol_revision=" + revision).json()
    discovery = next(s for s in report["stages"] if s["stage"] == "discovery")
    assert (discovery["status"], discovery["reason"]) == ("skipped", "generation_changed")


def group_response(client, monkeypatch, payload, *, method=None):
    """Supply a protocol fixture at the selected group's HTTP boundary."""
    gateway = client.app
    serve = gateway.middleware_stack

    async def fixture(scope, receive, send):
        headers = dict(scope.get("headers", []))
        if scope["path"] == "/g/team/mcp" and (
            method is None or headers.get(b"mcp-method") == method
        ):
            await JSONResponse({"jsonrpc": "2.0", "id": 1, **payload})(scope, receive, send)
        else:
            await serve(scope, receive, send)

    monkeypatch.setattr(gateway, "middleware_stack", fixture)


def test_group_without_tools_capability_reports_unsupported(team, monkeypatch):
    client, _, path = team
    group_response(
        client, monkeypatch, {"result": {"supportedVersions": ["2026-07-28"], "capabilities": {}}}
    )
    report = client.post(path).json()
    stage = next(s for s in report["stages"] if s["stage"] == "discovery")
    assert (stage["status"], stage["reason"]) == ("unsupported", "tools_not_advertised")


def test_group_check_of_disabled_member_reports_activation(operator):
    client, sid, path = operator
    assert client.post(path + "/disable").is_success
    assert client.put("/api/groups/team", json={"members": [sid]}).is_success
    try:
        report = client.post(path + "/diagnostics?group=team").json()
        stage = next(s for s in report["stages"] if s["stage"] == "activation")
        assert (stage["status"], stage["reason"]) == ("skipped", "server_stopped")
    finally:
        client.delete("/api/groups/team")


def test_missing_group_method_has_a_sanitized_protocol_remedy(team, monkeypatch):
    client, _, path = team
    group_response(client, monkeypatch, {"error": {"code": -32601, "message": "private-fixture"}})
    report = client.post(path).json()
    stage = next(s for s in report["stages"] if s["stage"] == "protocol")
    assert (stage["status"], stage["reason"]) == ("unsupported", "method_not_supported")
    assert "private-fixture" not in str(report)


def test_control_mcp_checks_selected_group_and_revision(team):

    client, sid, _ = team
    with Session(get_engine()) as db:
        builtin = service.ensure_builtin(db)
        created = builtin.id if builtin else None
    try:
        error, report = _call(
            client,
            "run_server_diagnostics",
            {"server_id": sid, "group": "team", "protocol_revision": "2025-11-25"},
        )
        assert not error, report
        assert (report["route"], report["protocol_revision"]) == ("/g/team/mcp", "2025-11-25")
    finally:
        if created:
            with Session(get_engine()) as db:
                repo.delete_server(db, created)


def test_group_does_not_discover_through_an_oauth_sibling(team):

    client, sid, path = team
    sibling = client.post(
        "/api/servers",
        json={
            "name": "OAuth sibling",
            "runner": "remote",
            "command": "https://example.invalid/mcp",
            "oauth": True,
            "enabled": True,
        },
    )
    assert sibling.is_success, sibling.text
    other = sibling.json()["id"]
    try:
        with Session(get_engine()) as db:
            unit = _running_unit(repo.get_server(db, other))
        unit.host, unit.port = "127.0.0.1", 49322
        client.app.state.supervisor.units[other] = unit
        assert client.put("/api/groups/team", json={"members": [sid, other]}).is_success
        report = client.post(path).json()
        stage = next(s for s in report["stages"] if s["stage"] == "discovery")
        assert (stage["status"], stage["reason"]) == ("skipped", "oauth_refresh_possible")
    finally:
        client.delete(f"/api/servers/{other}")


def test_group_rejects_oversized_protocol_evidence(team, monkeypatch):
    client, _, path = team
    group_response(
        client,
        monkeypatch,
        {
            "result": {
                "supportedVersions": ["2026-07-28"],
                "capabilities": {},
                "padding": "a" * (256 * 1024),
            }
        },
    )
    report = client.post(path).json()
    stage = next(s for s in report["stages"] if s["stage"] == "protocol")
    assert (stage["status"], stage["reason"]) == ("unknown", "response_limit")


def test_invalid_group_protocol_returns_sanitized_failure(team, monkeypatch):
    client, _, path = team
    group_response(client, monkeypatch, {"result": {"supportedVersions": "private-fixture"}})
    report = client.post(path).json()
    stage = next(s for s in report["stages"] if s["stage"] == "protocol")
    assert (stage["status"], stage["reason"]) == ("fail", "protocol_failed")
    assert "private-fixture" not in str(report)


def test_group_timeout_returns_a_bounded_report(team, monkeypatch):
    client, _, path = team
    serve = client.app.middleware_stack

    async def timeout_at_group(scope, receive, send):
        if scope["path"] == "/g/team/mcp":
            raise TimeoutError
        await serve(scope, receive, send)

    monkeypatch.setattr(client.app, "middleware_stack", timeout_at_group)
    report = client.post(path).json()
    assert "transport_failed" in [s["reason"] for s in report["stages"]]


def test_demoted_group_operator_cannot_read_a_failed_report(team, monkeypatch):

    client, sid, path = team
    uid = client.post("/api/users", json={"name": "group operator", "role": "admin"}).json()["id"]
    token = client.post(f"/api/users/{uid}/credentials").json()["token"]
    client.patch(f"/api/servers/{sid}", json={"owner_id": uid})
    serve = client.app.middleware_stack

    async def demote_at_discovery(scope, receive, send):
        if scope["path"] != "/g/team/mcp":
            return await serve(scope, receive, send)
        with Session(get_engine()) as db:
            user = repo.get_user(db, uid)
            user.role = "member"
            db.add(user)
            db.commit()
        await JSONResponse({"error": "broken response"})(scope, receive, send)

    monkeypatch.setattr(client.app, "middleware_stack", demote_at_discovery)
    try:
        response = client.post(path, headers={"authorization": f"Bearer {token}"})
        assert response.status_code == 403
        assert "stages" not in response.json()
    finally:
        client.patch(f"/api/servers/{sid}", json={"owner_id": None})
        client.delete(f"/api/users/{uid}")


def test_empty_selected_namespace_does_not_confirm_tool_exposure(team, monkeypatch):
    client, _, path = team
    group_response(
        client,
        monkeypatch,
        {"result": {"tools": [{"name": "sibling_hello", "inputSchema": {"type": "object"}}]}},
        method=b"tools/list",
    )
    stage = next(s for s in client.post(path).json()["stages"] if s["stage"] == "discovery")
    assert (stage["status"], stage["reason"]) == ("unknown", "no_member_tools_observed")


def test_unavailable_group_reports_route_failure(team, monkeypatch):

    client, _, path = team
    serve = client.app.middleware_stack

    async def unavailable(scope, receive, send):
        if scope["path"] == "/g/team/mcp":
            return await Response("group not ready", status_code=503)(scope, receive, send)
        await serve(scope, receive, send)

    monkeypatch.setattr(client.app, "middleware_stack", unavailable)
    stage = next(s for s in client.post(path).json()["stages"] if s["stage"] == "route")
    assert (stage["status"], stage["reason"]) == ("fail", "group_unavailable")


def test_incomplete_group_page_does_not_confirm_tool_exposure(team, monkeypatch):
    client, _, path = team
    group_response(
        client,
        monkeypatch,
        {
            "result": {
                "resultType": "input_required",
                "tools": [{"name": "direct-check_fixture", "inputSchema": {"type": "object"}}],
            }
        },
        method=b"tools/list",
    )
    stage = next(s for s in client.post(path).json()["stages"] if s["stage"] == "discovery")
    assert (stage["status"], stage["reason"]) == ("unknown", "incomplete_response")


def test_group_protocol_option_cannot_silently_select_a_different_direct_check(operator):
    client, _, path = operator
    response = client.post(path + "/diagnostics?protocol_revision=2025-11-25")
    assert response.status_code == 422


def test_group_evidence_labels_the_independent_bridge_check(team):
    client, _, path = team
    stage = next(s for s in client.post(path).json()["stages"] if s["stage"] == "bridge")
    assert (stage["status"], stage["reason"]) == ("skipped", "group_route_only")
