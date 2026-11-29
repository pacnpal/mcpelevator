"""A real managed stdio Server through the gateway's public serving routes."""

from concurrent.futures import ThreadPoolExecutor
import sys
import time
from pathlib import Path

import pytest

from app.config import get_settings
from app.db import get_engine
from test_contributed_tool_policy import APPROVAL, client, initialize, policy_package, rpc


@pytest.fixture
def managed(client, policy_package, monkeypatch, tmp_path):
    # The isolated plugin mount and pytest's shared test database are separate paths.
    monkeypatch.setattr(get_settings(), "db_path", Path(get_engine().url.database))
    client.put(APPROVAL, json=policy_package).raise_for_status()
    created = client.post("/api/servers", json={
        "name": "Policy lab", "runner": "command", "command": sys.executable,
        "args": [str(Path(__file__).with_name("policy_stdio_fixture.py"))],
        "env": {"POLICY_TEST_DIR": str(tmp_path)},
        "rest_openapi": True,
        "tool_overrides": {"check": {"name": "write", "aliases": ["legacy", "check"]}},
    })
    created.raise_for_status()
    row = created.json()
    path = f"/api/servers/{row['id']}"
    try:
        client.put(f"{path}/tool-policies", json={"policies": ["org.example/review"]}).raise_for_status()
        client.post(f"{path}/enable").raise_for_status()
        deadline = time.monotonic() + 45
        while True:
            detail = client.get(path).json()
            if detail["state"] == "running":
                break
            assert detail["state"] != "failed" and time.monotonic() < deadline, detail
            time.sleep(0.05)
        yield path, f"/s/{row['slug']}"
    finally:
        client.delete(path).raise_for_status()


def test_managed_openapi_applies_policy(client, managed):
    _, direct = managed
    schema = client.get(f"{direct}/rest/openapi.json")
    schema.raise_for_status()
    assert set(schema.json()["paths"]) == {"/rest/ping"}


def test_revoked_policy_clears_playground_discovery(client, managed):
    path, _ = managed
    assert client.get(path).json()["tool_names"] == ["ping"]
    client.delete(APPROVAL).raise_for_status()
    detail = client.get(path).json()
    assert (detail["tool_names"], detail["tools"]) == ([], [])


@pytest.fixture
def mounted(client, managed):
    path, direct = managed
    group = "/api/groups/review"
    client.put(group, json={"members": [path.rsplit("/", 1)[-1]]}).raise_for_status()
    try:
        yield path, direct, "/g/review/mcp"
    finally:
        client.delete(group).raise_for_status()


def test_same_tool_names_on_direct_group_rest_and_playground(client, mounted):
    path, direct, group = mounted
    assert [t["name"] for t in client.get(f"{direct}/rest").json()["tools"]] == ["ping"]
    assert client.get(path).json()["tool_names"] == ["ping"]
    for endpoint, prefix in [(f"{direct}/mcp", ""), (group, "policy-lab_")]:
        session = initialize(client, endpoint)
        listed, _ = rpc(client, endpoint, "tools/list", {}, session)
        assert [t["name"] for t in listed["result"]["tools"]] == [prefix + "ping"]
        for name in ("ping", "check", "write", "legacy"):
            result, _ = rpc(client, endpoint, "tools/call", {"name": prefix + name, "arguments": {}}, session)
            if name == "ping":
                assert result["result"]["content"][0]["text"] == "pong"
            else:
                assert result.get("result", {}).get("isError") or "error" in result, result
    for name in ("ping", "check", "write", "legacy"):
        expected = 200 if name == "ping" else 404
        assert client.post(f"{direct}/rest/{name}", json={}).status_code == expected
        assert client.post(f"{path}/tools/{name}/call", json={}).status_code == expected


def test_already_mounted_group_closes_during_an_inflight_call(client, mounted, tmp_path):
    path, direct, group = mounted
    session = initialize(client, group)
    name = "policy-lab_ping"
    listed, _ = rpc(client, group, "tools/list", {}, session)
    assert [t["name"] for t in listed["result"]["tools"]] == [name]
    load_session = initialize(client, group)
    with ThreadPoolExecutor(max_workers=1) as pool:
        held = pool.submit(rpc, client, group, "tools/call", {"name": name, "arguments": {"wait": True}}, load_session)
        try:
            deadline = time.monotonic() + 20
            while not (tmp_path / "entered").exists():
                assert not held.done() and time.monotonic() < deadline
                time.sleep(0.02)
            client.delete(APPROVAL).raise_for_status()
            assert client.post(f"{direct}/rest/ping", json={}).status_code == 503
            assert client.post(f"{path}/tools/ping/call", json={}).status_code == 404
            denied, _ = rpc(client, group, "tools/call", {"name": name, "arguments": {}}, session)
            assert denied.get("result", {}).get("isError") or "error" in denied, denied
            listing, _ = rpc(client, group, "tools/list", {}, session)
            assert "error" in listing or listing["result"]["tools"] == [], listing
        finally:
            (tmp_path / "release").touch()
        held.result(timeout=10)
