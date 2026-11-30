"""Compare authored cases at the control API with real MCP wire messages."""

from uuid import uuid4

import pytest
from fastmcp import Client
from mcp import MCPError

from app.bridge.host import build_proxy
from app.db import get_engine, init_db
from test_saved_playground import create_case_target, gateway, mcp_bridge, save_sample


async def unexpected_call(_):
    raise AssertionError("Rediscovery must not execute a tool")


def check_path(case_path):
    return case_path.rsplit("/", 1)[0] + "/contract-check"


def test_output_contract_change_flags_the_authored_case(monkeypatch):
    tool = {
        "name": "exact_name",
        "inputSchema": {"type": "object"},
        "outputSchema": {"type": "object", "properties": {"sample": {"type": "string"}}},
    }
    mcp_bridge(monkeypatch, unexpected_call, tools=[tool])
    with gateway() as client:
        server, path = create_case_target(client)
    with gateway(server) as client:
        saved = save_sample(client, path)
        tool["outputSchema"] = {"type": "object", "properties": {"sample": {"type": "integer"}}}
        checked = client.post(check_path(path))
        assert checked.status_code == 200, checked.text
        case = checked.json()["cases"][saved["id"]]
        assert case["status"] == "rerun"
        assert case["changes"] == [{
            "field": "outputSchema", "source": "tools/list",
            "before": {"type": "object", "properties": {"sample": {"type": "string"}}},
            "after": {"type": "object", "properties": {"sample": {"type": "integer"}}},
        }]


def test_rename_retains_upstream_identity_and_reports_the_alias_and_override(monkeypatch):
    tool = {"name": "exact_name", "inputSchema": {"type": "object"}, "description": "Original"}
    mcp_bridge(monkeypatch, unexpected_call, tools=[tool])
    with gateway() as client:
        server, path = create_case_target(client)
    with gateway(server) as client:
        saved = save_sample(client, path)
        response = client.patch(f"/api/servers/{server['id']}", json={"tool_overrides": {
            "exact_name": {"name": "next_name", "description": "Operator label", "aliases": ["exact_name"]},
        }})
        assert response.status_code == 200, response.text
    tool.update(name="next_name", description="Operator label")
    tool["_meta"] = {"io.mcpelevator/upstream": {"name": "exact_name"}}
    with gateway(server) as client:
        report = client.post(check_path(path)).json()["cases"][saved["id"]]
        assert report["status"] == "rerun"
        assert report["upstream_name"] == "exact_name"
        changes = {change["field"]: change for change in report["changes"]}
        assert changes["name"]["after"] == "next_name"
        assert changes["description"]["after"] == "Operator label"
        assert changes["aliases"] == {
            "field": "aliases", "source": "tool_overrides", "before": [], "after": ["exact_name"],
        }
        assert changes["override"]["after"] == {
            "name": "next_name", "description": "Operator label", "aliases": ["exact_name"],
        }
        assert report["saved_name_available"]
        assert client.get(path).json()["tool_name"] == "exact_name"


def test_missing_tool_flags_only_the_saved_route_view_and_reports_a_stale_override(monkeypatch):
    tools = [{"name": "exact_name", "description": "Operator label", "inputSchema": {"type": "object"}}]
    mcp_bridge(monkeypatch, unexpected_call, tools=tools)
    with gateway() as client:
        server, path = create_case_target(client)
    with gateway(server) as client:
        assert client.patch(f"/api/servers/{server['id']}", json={
            "tool_overrides": {"exact_name": {"description": "Operator label"}},
        }).status_code == 200
    with gateway(server) as client:
        saved = save_sample(client, path)
        tools.clear()
        report = client.post(check_path(path)).json()["cases"][saved["id"]]
        assert report["status"] == "rerun"
        assert report["saved_name_available"] is False
        changes = {change["field"]: change for change in report["changes"]}
        assert changes["availability"]["after"] == "absent_from_observed_route"
        assert changes["override_status"]["after"] == "upstream_not_observed"


def test_expired_baseline_yields_unknown_even_when_the_latest_listing_is_empty(monkeypatch):
    import time

    tools = [{"name": "exact_name", "inputSchema": {"type": "object"}}]
    mcp_bridge(monkeypatch, unexpected_call, tools=tools)
    with gateway() as client:
        server, path = create_case_target(client)
    with gateway(server) as client:
        saved = save_sample(client, path)
        tools.clear()
        later = time.time() + 24 * 60 * 60 + 1
        monkeypatch.setattr(time, "time", lambda: later)
        report = client.post(check_path(path)).json()["cases"][saved["id"]]
        assert (report["status"], report["reason"], report["changes"]) == ("unknown", "expired_baseline", [])


def test_changed_direct_credential_cannot_report_an_absence_or_disclose_the_old_contract(monkeypatch):
    tools = [{
        "name": "exact_name", "inputSchema": {"type": "object"},
        "description": "Private baseline fixture",
    }]
    mcp_bridge(monkeypatch, unexpected_call, tools=tools)
    with gateway() as client:
        server, path = create_case_target(client)
        assert client.patch(f"/api/servers/{server['id']}", json={"auth_provider": "bearer"}).status_code == 200
        first = client.post("/api/tokens", json={"name": "First", "scope": server["id"]}).json()["token"]
        second = client.post("/api/tokens", json={"name": "Second", "scope": server["id"]}).json()["token"]
    with gateway(server) as client:
        client.headers["X-MCPE-Verification-Token"] = first
        saved = save_sample(client, path)
        tools.clear()
        changed = client.post(check_path(path), headers={"X-MCPE-Verification-Token": second})
        assert changed.status_code == 200, changed.text
        report = changed.json()["cases"][saved["id"]]
        assert (report["status"], report["reason"], report["changes"]) == ("unknown", "caller_changed", [])
        assert "Private baseline fixture" not in changed.text


def test_repeated_cursor_yields_an_inconclusive_report(monkeypatch):
    partial = False

    def page(params):
        if partial:
            return {"tools": [], "nextCursor": "repeated-cursor"}
        if params.get("cursor") is None:
            return {"tools": [], "nextCursor": "second-page"}
        assert params["cursor"] == "second-page"
        return {"tools": [{"name": "exact_name", "inputSchema": {"type": "object"}}]}

    mcp_bridge(monkeypatch, unexpected_call, list_page=page)
    with gateway() as client:
        server, path = create_case_target(client)
    with gateway(server) as client:
        saved = save_sample(client, path)
        partial = True
        report = client.post(check_path(path)).json()["cases"][saved["id"]]
        assert (report["status"], report["reason"], report["changes"]) == ("unknown", "incomplete_discovery", [])


@pytest.mark.asyncio
async def test_bridge_never_publishes_a_partial_upstream_list_as_complete(monkeypatch):
    mcp_bridge(monkeypatch, unexpected_call, list_page=lambda _: {
        "tools": [], "nextCursor": "repeated-cursor",
    })
    bridge = build_proxy({"transport": "streamable-http", "command": "http://fixture.invalid/mcp"})
    async with Client(bridge) as client:
        with pytest.raises(MCPError, match="Tool discovery did not reach a final page") as failed:
            await client.list_tools()
    assert failed.value.data == "io.mcpelevator/incomplete-tool-list"


def test_pre_upgrade_case_requires_an_explicit_baseline_before_comparison(monkeypatch):
    mcp_bridge(monkeypatch, unexpected_call)
    with gateway() as client:
        server, path = create_case_target(client)
    with gateway(server) as client:
        saved = save_sample(client, path)
        # Recreate the pre-upgrade on-disk table shape, then run normal migrations.
        with get_engine().begin() as connection:
            connection.exec_driver_sql("ALTER TABLE savedplaygroundcase DROP COLUMN contract_snapshot")
        init_db()
        assert client.get(path).json() == saved
        report = client.post(check_path(path)).json()["cases"][saved["id"]]
        assert (report["status"], report["reason"], report["changes"]) == ("unknown", "no_baseline", [])
        save_sample(client, path)
    with gateway(server) as client:
        assert client.post(check_path(path)).json()["cases"][saved["id"]]["status"] == "unchanged"


def test_contract_provenance_identifies_which_revisions_changed_without_a_config_edit(monkeypatch):
    tool = {
        "name": "exact_name", "description": "Former wording",
        "inputSchema": {"type": "object", "properties": {"sample": {"type": "string"}}},
        "annotations": {"readOnlyHint": False},
    }
    mcp_bridge(monkeypatch, unexpected_call, tools=[tool])
    with gateway() as client:
        server, path = create_case_target(client)
    with gateway(server) as client:
        saved = save_sample(client, path)
        tool.update(
            description="Current wording", annotations={"readOnlyHint": True},
            inputSchema={"type": "object", "properties": {"sample": {"type": "integer"}}},
        )
        case = client.post(check_path(path)).json()["cases"][saved["id"]]
        assert case["baseline"]["contract_revision"] == saved["contract_revision"]
        assert case["current"]["contract_revision"] != saved["contract_revision"]
        assert case["current"]["config_revision"] == case["baseline"]["config_revision"]
        assert case["current"]["route"] == saved["route"]
        changes = {change["field"]: change["after"] for change in case["changes"]}
        assert changes == {
            "description": "Current wording", "annotations": {"readOnlyHint": True},
            "inputSchema": {"type": "object", "properties": {"sample": {"type": "integer"}}},
        }


def test_mounted_group_exposure_changes_flag_the_direct_case(monkeypatch):
    mcp_bridge(monkeypatch, unexpected_call)
    with gateway() as client:
        server, path = create_case_target(client)
    name = f"lab-{uuid4().hex[:8]}"
    with gateway(server) as client:
        saved = save_sample(client, path)
        group = client.put(f"/api/groups/{name}", json={"members": [server["id"]]})
        assert group.status_code == 200, group.text
        try:
            case = client.post(check_path(path)).json()["cases"][saved["id"]]
            assert case["status"] == "rerun"
            assert case["changes"] == [{
                "field": "group_exposure", "source": "group_hub", "before": {},
                "after": {f"/g/{name}/mcp": f"{server['slug']}_exact_name"},
            }]
        finally:
            client.delete(f"/api/groups/{name}")


def test_group_not_yet_mounted_makes_the_saved_group_comparison_inconclusive(monkeypatch):
    tool = {"name": "exact_name", "inputSchema": {"type": "object"}, "description": "Original"}
    mcp_bridge(monkeypatch, unexpected_call, tools=[tool])
    with gateway() as client:
        server, path = create_case_target(client)
    name = f"lab-{uuid4().hex[:8]}"
    group_path = f"/api/groups/{name}"
    with gateway(server) as client:
        group = client.put(group_path, json={"members": [server["id"]]})
        assert group.status_code == 200, group.text
        saved = save_sample(client, path)
    # The registry survives a gateway restart. Its fresh hub has yet to mount the group.
    with gateway(server) as client:
        try:
            assert client.post(f"/g/{name}/mcp").status_code == 503
            checked = client.post(check_path(path))
            assert checked.status_code == 200, checked.text
            report = checked.json()["cases"][saved["id"]]
            assert (report["status"], report["reason"], report["changes"]) == (
                "unknown", "group_exposure_unavailable", [],
            )
            tool["description"] = "Updated"
            report = client.post(check_path(path)).json()["cases"][saved["id"]]
            assert (report["status"], report["reason"]) == ("rerun", "group_exposure_unavailable")
            assert report["changes"] == [{
                "field": "description", "source": "tools/list", "before": "Original", "after": "Updated",
            }]
        finally:
            client.delete(group_path)
