"""Operator-mounted, declarative policies at the public approval and serving boundaries."""

import hashlib
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.bridge.host import build_app, build_proxy
from app.config import get_settings
from app.main import app
from conftest import LOOPBACK

PLUGINS = "/api/settings/plugins"
PACKAGE = "org.example/workspace"
APPROVAL = f"{PLUGINS}/{PACKAGE}/approval"


@pytest.fixture
def policy_package(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path)
    folder = tmp_path / "plugins/org.example"
    folder.mkdir(parents=True)
    data = json.dumps({
        "manifestVersion": 1, "hostApi": "^1.0.0",
        "id": "org.example", "name": "workspace", "version": "1.0.0",
        "requires": {}, "requests": [],
        "contributes": [{"id": "review", "point": "tool.policy@1", "deny": ["write"]}],
    }).encode()
    (folder / "workspace.json").write_bytes(data)
    return {"digest": hashlib.sha256(data).hexdigest(), "grants": []}


@pytest.fixture
def client():
    with TestClient(app, headers=LOOPBACK) as client:
        yield client


def test_admin_can_approve_a_declarative_policy(client, policy_package):
    response = client.put(APPROVAL, json=policy_package)
    assert response.status_code == 204, response.text
    assert client.get(PLUGINS).json() == [{
        "namespace": "org.example", "name": "workspace", "version": "1.0.0",
        **policy_package, "enabled": True,
    }]


@pytest.fixture
def server(client):
    response = client.post("/api/servers", json={"name": "Policy lab", "command": "echo"})
    response.raise_for_status()
    path = f"/api/servers/{response.json()['id']}"
    try:
        yield path
    finally:
        client.delete(path).raise_for_status()


def test_admin_binds_the_reviewed_policy_revision(client, policy_package, server):
    client.put(APPROVAL, json=policy_package).raise_for_status()
    path = f"{server}/tool-policies"
    response = client.put(path, json={"policies": ["org.example/review"]})
    assert response.status_code == 200, response.text
    assert client.get(path).json() == [
        {"policy": "org.example/review", "package": PACKAGE, "digest": policy_package["digest"]}
    ]


@pytest.fixture
def bound_server(client, policy_package, server):
    client.put(APPROVAL, json=policy_package).raise_for_status()
    client.put(f"{server}/tool-policies", json={"policies": ["org.example/review"]}).raise_for_status()
    return server


def test_clone_preserves_the_required_policy_revision(client, bound_server, policy_package):
    source_hash = client.get(bound_server).json()["config_hash"]
    client.delete(APPROVAL).raise_for_status()
    response = client.post(f"{bound_server}/clone")
    assert response.status_code == 201, response.text
    path = f"/api/servers/{response.json()['id']}"
    try:
        assert client.get(f"{path}/tool-policies").json() == [
            {"policy": "org.example/review", "package": PACKAGE, "digest": policy_package["digest"]}
        ]
        assert client.get(path).json()["config_hash"] == source_hash
    finally:
        client.delete(path).raise_for_status()


def bridge_for(server, aliases):
    spec = {
        "server_id": server.rsplit("/", 1)[-1],
        "command": sys.executable,
        "args": [str(Path(__file__).with_name("health_stdio_fixture.py"))],
        "rest_openapi": True,
        "tool_overrides": {"check": {"name": "write", "aliases": aliases}},
    }
    return TestClient(build_app(spec, build_proxy(spec)))


@pytest.fixture
def bound_bridge(bound_server):
    with bridge_for(bound_server, ["legacy"]) as bridge:
        yield bridge


def test_rest_discovers_only_tools_allowed_by_the_bound_policy(bound_bridge):
    response = bound_bridge.get("/rest/openapi.json")
    assert set(response.json()["paths"]) == {"/rest/ping"}


def rpc(client, path, method, params, session=None):
    headers = {"Accept": "application/json, text/event-stream"}
    if session:
        headers["Mcp-Session-Id"] = session
    response = client.post(path, json={
        "jsonrpc": "2.0", "id": 1, "method": method, "params": params,
    }, headers=headers)
    response.raise_for_status()
    if "text/event-stream" in response.headers["content-type"]:
        message = json.loads([line[5:] for line in response.text.splitlines() if line.startswith("data:")][-1])
    else:
        message = response.json()
    return message, response.headers.get("mcp-session-id")


def initialize(client, path):
    _, session = rpc(client, path, "initialize", {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "policy-test", "version": "1"},
    })
    return session


def test_mcp_refuses_a_denied_tools_unlisted_alias(bound_bridge):
    session = initialize(bound_bridge, "/mcp")
    message, _ = rpc(bound_bridge, "/mcp", "tools/call", {"name": "legacy", "arguments": {}}, session)
    assert message.get("result", {}).get("isError") or "error" in message, message


def test_revocation_closes_the_already_serving_bridge(client, bound_bridge):
    assert bound_bridge.post("/rest/ping").json()["content"][0]["text"] == "pong"
    client.delete(APPROVAL).raise_for_status()
    response = bound_bridge.post("/rest/ping")
    assert response.status_code == 503, response.text


def test_changed_policy_bytes_close_the_serving_revision(bound_bridge, tmp_path):
    path = tmp_path / "plugins/org.example/workspace.json"
    path.write_bytes(path.read_bytes() + b"\n")
    response = bound_bridge.post("/rest/ping")
    assert response.status_code == 503, response.text


def test_stopped_server_hides_revoked_tools_from_its_saved_playground_catalog(client, policy_package, server):
    from sqlmodel import Session

    from app.db import get_engine, repo

    client.put(APPROVAL, json=policy_package).raise_for_status()
    client.put(f"{server}/tool-policies", json={"policies": ["org.example/review"]}).raise_for_status()
    # An observed tool list retained from an earlier activation.
    with Session(get_engine()) as db:
        repo.upsert_runtime(db, server.rsplit("/", 1)[-1], state="stopped", tools=[{"name": "ping"}])
    assert client.get(server).json()["tool_names"] == ["ping"]
    client.delete(APPROVAL).raise_for_status()
    assert client.get(server).json()["tools"] == []


def test_allowed_native_tool_keeps_its_name_when_a_denied_tool_has_that_alias(bound_server):
    with bridge_for(bound_server, ["ping"]) as bridge:
        response = bridge.post("/rest/ping")
        assert response.status_code == 200, response.text
        assert response.json()["content"][0]["text"] == "pong"


@pytest.mark.parametrize("denied", ["check", "legacy"])
def test_deny_by_original_or_alias_wins_across_bound_policies(client, policy_package, tmp_path, server, denied):
    path = tmp_path / "plugins/org.example/workspace.json"
    manifest = json.loads(path.read_bytes())
    manifest["contributes"] = [
        {"id": "permissive", "point": "tool.policy@1", "deny": []},
        {"id": "review", "point": "tool.policy@1", "deny": [denied]},
    ]
    path.write_text(json.dumps(manifest))
    pin = {"digest": hashlib.sha256(path.read_bytes()).hexdigest(), "grants": []}
    client.put(APPROVAL, json=pin).raise_for_status()
    client.put(f"{server}/tool-policies", json={
        "policies": ["org.example/permissive", "org.example/review"],
    }).raise_for_status()
    with bridge_for(server, ["legacy", "check"]) as bridge:
        session = initialize(bridge, "/mcp")
        listed, _ = rpc(bridge, "/mcp", "tools/list", {}, session)
        assert [t["name"] for t in listed["result"]["tools"]] == ["ping"]
        for name in ("check", "write", "legacy"):
            called, _ = rpc(bridge, "/mcp", "tools/call", {"name": name, "arguments": {}}, session)
            assert called.get("result", {}).get("isError") or "error" in called, called


def test_activity_records_only_changes_to_bound_policies(client, policy_package, server):
    client.put(APPROVAL, json=policy_package).raise_for_status()
    path = f"{server}/tool-policies"
    for policies in (["org.example/review"], ["org.example/review"], []):
        client.put(path, json={"policies": policies}).raise_for_status()
    history = client.get("/api/activity", params={
        "server_id": server.rsplit("/", 1)[-1], "category": "config",
    }).json()
    assert [row["label"] for row in history["events"]] == ["Configuration saved"] * 2


def test_plugin_approval_config_activity_ignores_unchanged_pins(client, policy_package):
    client.delete(APPROVAL).raise_for_status()
    first = client.get("/api/activity", params={"limit": 1}).json()["events"]
    cursor = first[0]["cursor"] if first else 0
    for _ in range(2):
        client.put(APPROVAL, json=policy_package).raise_for_status()
    client.delete(APPROVAL).raise_for_status()
    history = client.get("/api/activity", params={"category": "config", "after": cursor}).json()
    assert [(e["label"], e["server_id"]) for e in history["events"]] == [("Configuration saved", None)] * 2
