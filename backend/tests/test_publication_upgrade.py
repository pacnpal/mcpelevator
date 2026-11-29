"""Exercise version switches using the owner's publication and plugin APIs."""

import json
import time
from contextlib import contextmanager

from conftest import mint_token
from test_runbook_publication import (
    API,
    PACKAGE,
    PLUGINS,
    approve,
    commit,
    inputs,
    inspect_runbook,
    preview,
)

pytest_plugins = ("test_runbook_publication",)


def publish(client, **kwargs):
    response = preview(client, **kwargs)
    response.raise_for_status()
    saved = commit(client, response.json(), kwargs.get("headers"))
    saved.raise_for_status()
    return {"server_id": saved.json()["id"], "revision": saved.json()["revision"]}


def enable_v2(client, path, admin=None):
    manifest = json.loads(path.read_text())
    manifest["version"] = "2.0.0"
    manifest["worker"]["source"] = manifest["worker"]["source"].replace(
        "search_runbooks", "search_v2"
    )
    path.write_text(json.dumps(manifest))
    row = next(
        row
        for row in client.get(PLUGINS, headers=admin).json()
        if row["name"] == "runbook-studio"
    )
    client.put(
        f"{PLUGINS}/{PACKAGE}/approval",
        headers=admin,
        json={"digest": row["digest"], "grants": row["grants"]},
    ).raise_for_status()


def test_editing_v1_after_enabling_v2_requires_an_explicit_upgrade(gateway, approved):
    old = publish(gateway)
    enable_v2(gateway, approved)
    assert preview(gateway).json()["tools"] == ["search_v2"]
    assert preview(gateway, edit=old).status_code == 409
    assert (
        gateway.get(API + "/servers/" + old["server_id"]).json()["revision"]
        == old["revision"]
    )


def test_owner_reviews_version_and_grants_before_switching_one_binding(
    gateway, approved
):
    old = publish(gateway)
    enable_v2(gateway, approved)
    candidate = preview(gateway, edit={**old, "upgrade": True})
    assert candidate.status_code == 200, candidate.text
    plan = candidate.json()
    assert (plan["version"], plan["tools"], plan["pins"][PACKAGE]["grants"]) == (
        "2.0.0",
        ["search_v2"],
        ["server.publish"],
    )
    before = gateway.get(API + "/servers/" + old["server_id"]).json()
    assert before["version"] == "1.0.0"
    commit(gateway, plan).raise_for_status()
    assert (
        gateway.get(API + "/servers/" + old["server_id"]).json()["version"] == "2.0.0"
    )


def test_rollback_reviews_exact_v1_definition_and_retains_v2_edit(gateway, approved):
    first = publish(gateway, input=inputs(body="Old pager"))
    enable_v2(gateway, approved)
    second = publish(
        gateway, edit={**first, "upgrade": True}, input=inputs(body="New pager")
    )
    path = API + "/servers/" + first["server_id"]
    rollback = preview(gateway, edit={**second, "restore": first["revision"]}, input={})
    assert rollback.status_code == 200, rollback.text
    assert rollback.json()["tools"] == ["search_runbooks"]
    commit(gateway, rollback.json()).raise_for_status()
    restored = gateway.get(path).json()
    assert (restored["version"], restored["input"]) == (
        "1.0.0",
        inputs(body="Old pager"),
    )
    recovered = preview(
        gateway,
        edit={
            "server_id": first["server_id"],
            "revision": restored["revision"],
            "restore": second["revision"],
        },
        input={},
    )
    commit(gateway, recovered.json()).raise_for_status()
    assert gateway.get(path).json()["input"] == inputs(body="New pager")


def test_restored_static_publication_can_enable_with_current_grants(gateway, approved):
    first = publish(gateway)
    enable_v2(gateway, approved)
    second = publish(gateway, edit={**first, "upgrade": True})
    publish(gateway, edit={**second, "restore": first["revision"]}, input={})

    path = "/servers/" + first["server_id"]
    response = gateway.post("/api" + path + "/enable")
    assert response.status_code == 200, response.text
    assert response.json()["enabled"] is True
    gateway.post("/api" + path + "/disable").raise_for_status()
    assert gateway.get(API + path).json()["missing_dependencies"] == []


def test_upgrade_rechecks_original_service_binding_at_commit(gateway, mounted):
    from conftest import create_server

    manifest = json.loads(mounted.read_text())
    manifest["requests"].append("server.name")
    mounted.write_text(json.dumps(manifest))
    approve(gateway)
    source = create_server(gateway, name="Selected source")
    first = publish(gateway, target=source["id"])
    enable_v2(gateway, mounted)
    plan = preview(gateway, edit={**first, "upgrade": True}).json()
    gateway.delete("/api/servers/" + source["id"]).raise_for_status()
    assert commit(gateway, plan).status_code == 404


def test_upgrade_drops_inherited_source_when_service_grant_is_removed(gateway, mounted):
    from conftest import create_server

    manifest = json.loads(mounted.read_text())
    manifest["requests"].append("server.name")
    mounted.write_text(json.dumps(manifest))
    approve(gateway)
    source = create_server(gateway, name="Selected source")
    first = publish(gateway, target=source["id"])

    manifest["requests"].remove("server.name")
    mounted.write_text(json.dumps(manifest))
    enable_v2(gateway, mounted)
    upgrade = {**first, "upgrade": True}
    assert preview(gateway, edit=upgrade, target=source["id"]).status_code == 403
    plan = preview(gateway, edit=upgrade)
    assert plan.status_code == 200, plan.text
    gateway.delete("/api/servers/" + source["id"]).raise_for_status()
    committed = commit(gateway, plan.json())
    committed.raise_for_status()
    assert committed.json()["id"] == first["server_id"]


def wait_state(client, path, revision, headers=None, state="running"):

    until = time.monotonic() + 60
    while time.monotonic() < until:
        detail = client.get(path, headers=headers).json()
        if detail["command"] == revision and detail["state"] == state:
            return detail
        time.sleep(0.15)
    raise AssertionError((detail["state"], detail["command"], detail["last_error"]))


@contextmanager
def enabled(client, binding, headers=None):
    path = "/api/servers/" + binding["server_id"]
    client.post(path + "/enable", headers=headers).raise_for_status()
    try:
        yield path, wait_state(client, path, binding["revision"], headers)
    finally:
        client.post(path + "/disable", headers=headers).raise_for_status()


def read_page(client, detail, headers=None):
    token = client.post(
        "/api/tokens", headers=headers, json={"scope": detail["id"], "name": "reader"}
    ).json()["token"]
    route = "/s/" + detail["slug"] + "/mcp"
    return client.portal.call(
        inspect_runbook, route, {"Authorization": "Bearer " + token}
    )[1]


def test_failed_activation_recovers_serving_revision_and_leaves_sibling_live(
    gateway, approved, monkeypatch
):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "restart_budget", 1)
    first = publish(gateway, input=inputs("East", "East pager"))
    sibling = publish(gateway, input=inputs("West", "West pager"))
    gateway.patch(
        "/api/servers/" + first["server_id"],
        json={
            "health_check_tool": "search_runbooks",
            "health_check_arguments": {"query": "pager"},
        },
    ).raise_for_status()
    with (
        enabled(gateway, first) as (east, _),
        enabled(gateway, sibling) as (west, original),
    ):
        enable_v2(gateway, approved)
        pending = preview(gateway, edit={**first, "upgrade": True}).json()
        publish(gateway, edit={**first, "upgrade": True})
        wait_state(gateway, east, first["revision"])
        assert gateway.get(west).json()["pid"] == original["pid"]
        assert read_page(gateway, original) == "West pager"
        assert commit(gateway, pending).status_code == 409
        current = gateway.get(API + "/servers/" + first["server_id"]).json()
        assert current["binding_revision"] == first["revision"]
        fresh = {**first, "revision": current["revision"], "upgrade": True}
        assert preview(gateway, edit=fresh).status_code == 200
        gateway.post(east + "/disable").raise_for_status()
        wait_state(gateway, east, first["revision"], state="stopped")
        restarted = gateway.post(east + "/enable")
        assert restarted.status_code == 200, restarted.text
        assert current["missing_dependencies"] == []
        wait_state(gateway, east, first["revision"])


def test_failed_activation_keeps_candidate_when_checkpoint_guide_tool_was_renamed(
    gateway, approved, monkeypatch
):
    first = publish(gateway)
    with enabled(gateway, first) as (path, _):
        gateway.post(path + "/disable").raise_for_status()
        wait_state(gateway, path, first["revision"], state="stopped")
        gateway.patch(
            path, json={"tool_overrides": {"search_runbooks": {"name": "find_guides"}}}
        ).raise_for_status()
        plan = preview(gateway, edit=first).raise_for_status().json()
        assert plan["skills"][0]["tools"] == ["find_guides"]
        candidate = commit(gateway, plan).raise_for_status().json()

        def unavailable_port(host, port):
            raise OSError("port unavailable")

        monkeypatch.setattr("app.supervisor.ports.listen", unavailable_port)
        gateway.post(path + "/enable").raise_for_status()
        deadline = time.monotonic() + 30
        while (detail := gateway.get(path).json())["state"] != "failed":
            assert time.monotonic() < deadline, detail["state"]
            time.sleep(0.1)
        assert "no free port" in detail["last_error"]
        assert detail["command"] == candidate["revision"]


def test_owner_can_find_revisions_for_only_their_server(gateway, approved, owners):
    ada, bea = owners
    first = publish(gateway, headers=ada)
    second = publish(gateway, edit=first, headers=ada, input=inputs("Edit"))
    path = API + "/servers/" + first["server_id"] + "/revisions"
    assert gateway.get(path, headers=bea).status_code == 404
    response = gateway.get(path, headers=ada)
    assert response.status_code == 200, response.text
    assert [(row["revision"], row["title"]) for row in response.json()] == [
        (second["revision"], "Edit"),
        (first["revision"], "Operations"),
    ]


def test_edit_offers_current_approved_input_schema_when_pin_differs(gateway, approved):
    first = publish(gateway)
    path = API + "/servers/" + first["server_id"]
    assert gateway.get(path).json().get("upgrade") is None
    enable_v2(gateway, approved)
    candidate = gateway.get(path).json().get("upgrade")
    assert candidate and candidate["version"] == "2.0.0"
    assert candidate["inputSchema"]["required"] == ["title", "pages"]


def test_mcp_owner_can_select_a_revision_for_restore(
    control_enabled, gateway, approved, owners
):
    from test_control_mcp import _call

    ada, _ = owners
    first = publish(gateway, headers=ada)
    args = {
        "namespace": "org.mcpelevator",
        "name": "runbook-studio",
        "server_id": first["server_id"],
    }
    error, rows = _call(gateway, "list_blueprint_revisions", args, ada)
    assert not error, rows
    assert rows["items"][0]["revision"] == first["revision"]


def test_live_manual_rollback_preserves_edited_v2_and_sibling(
    gateway, approved, owners
):
    ada, bea = owners
    admin = {"Authorization": "Bearer " + mint_token("control")}
    first = publish(gateway, headers=ada, input=inputs("East", "Original pager"))
    sibling = publish(gateway, headers=bea, input=inputs("West", "West pager"))
    with (
        enabled(gateway, first, ada) as (east, original),
        enabled(gateway, sibling, bea) as (west, other),
    ):
        gateway.patch(east, headers=ada, json={"idle_timeout_s": 1}).raise_for_status()
        wait_state(gateway, east, first["revision"], ada, state="idle")
        gateway.patch(
            east, headers=ada, json={"idle_timeout_s": 600}
        ).raise_for_status()
        enable_v2(gateway, approved, admin)
        upgraded = publish(gateway, headers=ada, edit={**first, "upgrade": True})
        edited = publish(
            gateway, headers=ada, edit=upgraded, input=inputs("Changed", "New pager")
        )
        wait_state(gateway, east, edited["revision"], ada)
        restored = publish(
            gateway,
            headers=ada,
            edit={**edited, "restore": first["revision"]},
            input={},
        )
        wait_state(gateway, east, restored["revision"], ada)
        assert read_page(gateway, original, ada) == "Original pager"
        assert read_page(gateway, other, bea) == "West pager"
        assert gateway.get(west, headers=bea).json()["pid"] == other["pid"]
        assert (
            preview(
                gateway,
                headers=ada,
                edit={**restored, "restore": edited["revision"]},
                input={},
            ).json()["title"]
            == "Changed"
        )


def test_upgrade_commit_refuses_revocation_after_preview(gateway, approved):
    first = publish(gateway)
    enable_v2(gateway, approved)
    plan = preview(gateway, edit={**first, "upgrade": True}).json()
    gateway.delete(f"{PLUGINS}/{PACKAGE}/approval").raise_for_status()
    assert commit(gateway, plan).status_code == 409
    assert (
        gateway.get(API + "/servers/" + first["server_id"]).json()["revision"]
        == first["revision"]
    )


def test_upgrade_commit_refuses_former_owner(gateway, approved, owners):
    ada, _ = owners
    admin = {"Authorization": "Bearer " + mint_token("control")}
    first = publish(gateway, headers=ada)
    enable_v2(gateway, approved, admin)
    plan = preview(gateway, headers=ada, edit={**first, "upgrade": True}).json()
    bea = next(
        u for u in gateway.get("/api/users", headers=admin).json() if u["name"] == "Bea"
    )
    gateway.patch(
        "/api/servers/" + first["server_id"],
        headers=admin,
        json={"owner_id": bea["id"]},
    ).raise_for_status()
    assert commit(gateway, plan, ada).status_code == 404


def test_rollback_preview_shows_the_exact_authored_input(gateway, approved):
    first = publish(gateway, input=inputs(body="Original note"))
    edited = publish(gateway, edit=first, input=inputs(body="Revised note"))
    plan = preview(
        gateway, edit={**edited, "restore": first["revision"]}, input={}
    ).json()
    assert plan.get("input") == inputs(body="Original note")


def test_rollback_cannot_restore_a_grant_removed_by_the_admin(gateway, mounted):
    manifest = json.loads(mounted.read_text())
    manifest["requests"].append("server.name")
    mounted.write_text(json.dumps(manifest))
    approve(gateway)
    first = publish(gateway)
    manifest["requests"].remove("server.name")
    mounted.write_text(json.dumps(manifest))
    enable_v2(gateway, mounted)
    second = publish(gateway, edit={**first, "upgrade": True})
    denied = preview(gateway, edit={**second, "restore": first["revision"]}, input={})
    assert denied.status_code == 409


def test_a_sibling_revision_cannot_supply_a_rollback(gateway, approved, owners):
    ada, bea = owners
    first = publish(gateway, headers=ada)
    other = publish(gateway, headers=bea)
    denied = preview(
        gateway, headers=ada, edit={**first, "restore": other["revision"]}, input={}
    )
    assert denied.status_code == 404


def test_edit_refreshes_an_inherited_source_after_rename(gateway, mounted):
    from conftest import create_server

    manifest = json.loads(mounted.read_text())
    manifest["requests"].append("server.name")
    mounted.write_text(json.dumps(manifest))
    approve(gateway)
    source = create_server(gateway, name="Original source")
    edit = publish(gateway, target=source["id"])
    path = "/api/servers/" + source["id"]

    gateway.patch(path, json={"name": "Renamed source"}).raise_for_status()
    reviewed = preview(gateway, edit=edit)
    assert reviewed.status_code == 200, reviewed.text
    gateway.patch(path, json={"name": "Final name"}).raise_for_status()
    assert commit(gateway, reviewed.json()).status_code == 409
    assert publish(gateway, edit=edit)["server_id"] == edit["server_id"]
