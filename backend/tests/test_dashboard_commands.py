"""Run an independently mounted, worker-free Runbook Studio detail contribution."""

import json

import pytest
from test_runbook_publication import (
    PLUGINS,
    SDK,
    approve,
    commit,
    inputs,
    preview,
)

pytest_plugins = ("test_runbook_publication",)

EXAMPLE = SDK / "examples/runbook-index/manifest.json"


@pytest.fixture
def companion(approved):
    path = approved.parents[1] / "org.shift/runbook-index.json"
    path.parent.mkdir()
    path.write_bytes(EXAMPLE.read_bytes())
    return path


def test_operator_can_review_resource_command_grant(gateway, companion):
    offers = gateway.get(PLUGINS).json()
    assert [
        (p["name"], p["grants"], p["enabled"])
        for p in offers
        if p["namespace"] == "org.shift"
    ] == [("runbook-index", ["publication.resources"], False)]


@pytest.mark.parametrize(
    "invalid", ["missing grant", "missing peer", "unknown command"]
)
def test_invalid_command_binding_refuses_approval(gateway, companion, invalid):
    package = json.loads(companion.read_bytes())
    if invalid == "missing grant":
        package["requests"] = []
    elif invalid == "missing peer":
        package["requires"] = {}
    else:
        package["contributes"][0]["action"]["command"] = "unregistered"
    companion.write_text(json.dumps(package))
    row = next(p for p in gateway.get(PLUGINS).json() if p["namespace"] == "org.shift")
    response = gateway.put(
        PLUGINS + "/org.shift/runbook-index/approval",
        json={k: row[k] for k in ("digest", "grants")},
    )
    assert response.status_code == 409


@pytest.fixture
def enabled(gateway, companion):
    approve(gateway, "org.shift")
    return companion


def create(gateway, caller=None, slug="on-call"):
    draft = inputs()
    draft["pages"][0]["slug"] = slug
    return commit(
        gateway, preview(gateway, headers=caller, input=draft).json(), caller
    ).json()


def dashboard(receipt):
    return "/api/blueprints/servers/" + receipt["id"] + "/dashboard"


def test_owner_resolves_only_the_active_approved_detail_slot(gateway, enabled, owners):
    ada, bea = owners
    path = dashboard(create(gateway, ada))
    assert gateway.get(path, headers=bea).status_code == 404
    response = gateway.get(path, headers=ada)
    assert response.status_code == 200
    (slot,) = response.json()
    assert (slot["id"], slot["title"], slot["control"], slot["action"]) == (
        "org.shift/guides",
        "Published guides",
        {"type": "text", "field": "query", "label": "Filter guide URIs"},
        {"command": "org.shift/find-guides", "label": "Find guides"},
    )
    assert slot["binding"]


def invoke(gateway, path, slot, caller=None, **arguments):
    return gateway.post(
        path + "/commands/" + slot["action"]["command"],
        headers=caller,
        json={"binding": slot["binding"], "arguments": arguments},
    )


def test_dispatch_reads_only_each_owners_published_uris(gateway, enabled, owners):
    from conftest import mint_token

    ada, bea = owners
    admin = {"Authorization": "Bearer " + mint_token("control")}
    for caller, other, slug in [(ada, bea, "alpha"), (bea, ada, "beta")]:
        path = dashboard(create(gateway, caller, slug))
        (slot,) = gateway.get(path, headers=caller).json()
        reply = invoke(gateway, path, slot, caller, query=slug.upper())
        assert reply.status_code == 200
        assert reply.json() == {"resources": [f"runbook://guides/{slug}"]}
        assert invoke(gateway, path, slot, admin, query="").json() == reply.json()
        assert invoke(gateway, path, slot, other, query="").status_code == 404
        assert (
            invoke(gateway, path, slot, caller, query="", extra=True).status_code == 422
        )


def test_open_panel_rechecks_approval_and_digest_at_dispatch(gateway, enabled):
    path = dashboard(create(gateway))
    (slot,) = gateway.get(path).json()
    gateway.delete(PLUGINS + "/org.shift/runbook-index/approval").raise_for_status()
    assert gateway.get(path).json() == []
    assert invoke(gateway, path, slot, query="").status_code == 404
    enabled.write_bytes(enabled.read_bytes() + b"\n")
    approve(gateway, "org.shift")
    assert invoke(gateway, path, slot, query="").status_code == 409
    (fresh,) = gateway.get(path).json()
    assert invoke(gateway, path, fresh, query="draft").json() == {"resources": []}
    gateway.delete(
        PLUGINS + "/org.mcpelevator/runbook-studio/approval"
    ).raise_for_status()
    assert gateway.get(path).json() == []
    assert invoke(gateway, path, fresh, query="").status_code == 404


def test_detail_orders_by_order_then_qualified_id(gateway, companion):
    package = json.loads(companion.read_bytes())
    slot = package["contributes"][0]
    package["contributes"].extend(
        [{**slot, "id": "first", "order": -1}, {**slot, "id": "alpha"}]
    )
    companion.write_text(json.dumps(package))
    approve(gateway, "org.shift")
    path = dashboard(create(gateway))
    assert [panel["id"] for panel in gateway.get(path).json()] == [
        "org.shift/first",
        "org.shift/alpha",
        "org.shift/guides",
    ]


def test_control_mcp_discovers_and_invokes_same_owner_command(
    control_enabled, gateway, enabled, owners
):
    from test_control_mcp import _call

    ada, bea = owners
    receipt = create(gateway, ada)
    args = {"server_id": receipt["id"]}
    error, panels = _call(gateway, "list_server_dashboard_slots", args, ada)
    assert not error, panels
    (slot,) = panels["items"]
    assert [slot] == gateway.get(dashboard(receipt), headers=ada).json()
    args.update(
        command=slot["action"]["command"], binding=slot["binding"], query="on-call"
    )
    error, result = _call(gateway, "invoke_server_dashboard_command", args, ada)
    assert not error and result == {"resources": ["runbook://guides/on-call"]}
    error, denied = _call(gateway, "invoke_server_dashboard_command", args, bea)
    assert error and "404" in denied


def test_previous_server_revision_cannot_drive_current_panel(gateway, enabled):
    receipt = create(gateway)
    path = dashboard(receipt)
    (slot,) = gateway.get(path).json()
    edit = {"server_id": receipt["id"], "revision": receipt["revision"]}
    draft = inputs()
    draft["pages"][0]["slug"] = "second"
    commit(gateway, preview(gateway, edit=edit, input=draft).json()).raise_for_status()
    assert invoke(gateway, path, slot, query="").status_code == 409
    (current,) = gateway.get(path).json()
    assert invoke(gateway, path, current, query="").json() == {
        "resources": ["runbook://guides/second"]
    }
