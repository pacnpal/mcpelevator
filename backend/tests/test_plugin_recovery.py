"""Recovery through the operator's real gateway endpoints."""

from pathlib import Path

import pytest
from app.config import get_settings
from app.main import create_app
from conftest import LOOPBACK
from fastapi.testclient import TestClient
from test_blueprints import install
from test_contributed_tool_policy import policy_package
from test_runbook_publication import mounted

__all__ = ["install", "mounted", "policy_package"]


RECOVERY = "/api/settings/plugins/recovery"


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr("app.db._engine", None)
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path)
    return tmp_path


def test_recovery_boot_reports_mode_and_keeps_existing_definition_editable(
    isolated, monkeypatch
):
    import sqlite3

    with sqlite3.connect(isolated / "mcpelevator.db") as db:
        db.executescript(
            (Path(__file__).parent / "fixtures/pre_plugin_server.sql").read_text()
        )
    monkeypatch.setenv("MCPE_PLUGIN_RECOVERY", "true")
    get_settings.cache_clear()
    monkeypatch.setenv("MCPE_DATA_DIR", str(isolated))
    try:
        with TestClient(create_app(), headers=LOOPBACK) as client:
            report = client.get(RECOVERY)
            assert report.status_code == 200, report.text
            assert report.json() == {
                "recovery_mode": True,
                "managed": [],
                "withdrawals": {},
                "packages": [],
                "staged_upgrades": [],
            }
            (original,) = client.get("/api/servers").raise_for_status().json()
            assert original["name"] == "Legacy"
            result = client.patch(
                f"/api/servers/{original['id']}", json={"name": "Restored"}
            )
            assert result.json()["name"] == "Restored", result.text
    finally:
        get_settings.cache_clear()


def test_recovery_suspends_approved_author_until_normal_boot(
    isolated, install, monkeypatch
):
    from test_blueprints import PREVIEW, approve, author

    install(worker=author())
    with TestClient(create_app(), headers=LOOPBACK) as client:
        approve(client).raise_for_status()
    monkeypatch.setattr(get_settings(), "plugin_recovery", True)
    with TestClient(create_app(), headers=LOOPBACK) as client:
        response = client.post(PREVIEW, json={"input": {"title": "sample"}})
        assert response.status_code == 404, response.text
    monkeypatch.setattr(get_settings(), "plugin_recovery", False)
    with TestClient(create_app(), headers=LOOPBACK) as client:
        assert (
            client.post(PREVIEW, json={"input": {"title": "sample"}}).json()["title"]
            == "SAMPLE"
        )


def test_interrupted_replacement_can_be_reviewed_and_resumed_after_boot(
    isolated, install, monkeypatch
):
    import hashlib
    import json

    from test_blueprints import PACKAGE, PLUGINS, approve

    path = install()
    old = hashlib.sha256(path.read_bytes()).hexdigest()
    with TestClient(create_app(), headers=LOOPBACK) as client:
        approve(client).raise_for_status()
    manifest = json.loads(path.read_text())
    path.write_text(json.dumps({**manifest, "version": "2.0.0"}))
    new = hashlib.sha256(path.read_bytes()).hexdigest()
    monkeypatch.setattr(get_settings(), "plugin_recovery", True)
    with TestClient(create_app(), headers=LOOPBACK) as client:
        assert client.get(RECOVERY).json()["packages"] == [
            {
                "id": PACKAGE,
                "approval": {"digest": old, "grants": []},
                "mounted": {"digest": new, "version": "2.0.0"},
                "servers": [],
            }
        ]
        client.put(
            f"{PLUGINS}/{PACKAGE}/approval", json={"digest": new, "grants": []}
        ).raise_for_status()
        assert client.get("/api/blueprints").json() == []
    monkeypatch.setattr(get_settings(), "plugin_recovery", False)
    with TestClient(create_app(), headers=LOOPBACK) as client:
        (row,) = client.get(PLUGINS).json()
        assert (row["version"], row["enabled"]) == ("2.0.0", True)


def test_missing_policy_lists_only_bound_servers_even_after_disabling(
    isolated, policy_package
):
    from conftest import create_server
    from test_contributed_tool_policy import APPROVAL, PACKAGE

    with TestClient(create_app(), headers=LOOPBACK) as client:
        client.put(APPROVAL, json=policy_package).raise_for_status()
        server = create_server(client, name="Policy target")
        create_server(client, name="Unrelated")
        binding = f"/api/servers/{server['id']}/tool-policies"
        client.put(
            binding, json={"policies": ["org.example/review"]}
        ).raise_for_status()
        (isolated / "plugins" / (PACKAGE + ".json")).unlink()
        client.delete(APPROVAL).raise_for_status()
        assert client.get(RECOVERY).json()["packages"] == [
            {
                "id": PACKAGE,
                "mounted": None,
                "approval": None,
                "servers": [
                    {
                        "id": server["id"],
                        "name": "Policy target",
                        "kind": "policy",
                        "digest": policy_package["digest"],
                    }
                ],
            }
        ]
        client.put(binding, json={"policies": []}).raise_for_status()
        assert client.get(RECOVERY).json()["packages"] == []


def test_recovery_reports_bound_revision_after_publisher_removed(mounted):
    from test_publication_upgrade import publish
    from test_runbook_publication import PACKAGE, approve

    with TestClient(create_app(), headers=LOOPBACK) as client:
        approve(client)
        saved = publish(client)
        mounted.unlink()
        (row,) = client.get(RECOVERY).raise_for_status().json()["packages"]
        assert row["id"] == PACKAGE
        assert row["servers"] == [
            {
                "id": saved["server_id"],
                "name": "Operations",
                "kind": "publication",
                "digest": row["approval"]["digest"],
            }
        ]


def test_recovery_closes_required_policy_at_serving_boundary(
    isolated, policy_package, monkeypatch
):
    from conftest import create_server
    from test_contributed_tool_policy import APPROVAL, bridge_for

    with TestClient(create_app(), headers=LOOPBACK) as client:
        client.put(APPROVAL, json=policy_package).raise_for_status()
        row = create_server(client, name="Bound")
        path = f"/api/servers/{row['id']}"
        client.put(
            path + "/tool-policies", json={"policies": ["org.example/review"]}
        ).raise_for_status()
        monkeypatch.setattr(get_settings(), "plugin_recovery", True)
        with bridge_for(path, []) as bridge:
            response = bridge.get("/rest/openapi.json")
            assert response.status_code == 503, response.text
        assert (
            client.patch(path, json={"name": "Repairing"})
            .raise_for_status()
            .json()["name"]
            == "Repairing"
        )


def test_admin_recovers_original_staged_upgrade_receipt_after_restart(mounted):
    from test_publication_upgrade import enable_v2, publish
    from test_runbook_publication import API, PACKAGE, approve, commit, preview

    with TestClient(create_app(), headers=LOOPBACK) as client:
        approve(client)
        saved = publish(client)
        enable_v2(client, mounted)
        pending = (
            preview(client, edit={**saved, "upgrade": True}).raise_for_status().json()
        )
    with TestClient(create_app(), headers=LOOPBACK) as client:
        report = client.get(RECOVERY).raise_for_status().json()
        assert report.get("staged_upgrades") == [
            {
                "server_id": saved["server_id"],
                "name": "Operations",
                "blueprint": PACKAGE,
                "version": "2.0.0",
                "preview_id": pending["preview_id"],
            }
        ]
        receipt = commit(client, report["staged_upgrades"][0]).raise_for_status().json()
        assert (
            client.get(f"{API}/servers/{saved['server_id']}").json()["binding_revision"]
            == receipt["revision"]
        )
        assert client.get(RECOVERY).json()["staged_upgrades"] == []


def test_failed_upgrade_author_leaves_no_worker_or_descendant_holding_its_lock(
    isolated, install
):
    import fcntl

    from test_blueprints import PREVIEW, approve, author

    lock = isolated / "author.lock"
    # The child inherits the open file description, so killing only its parent
    # leaves the lock held even if the gateway already returned a sanitized error.
    worker = author(f"""
        import fcntl, os, time
        lock = open({str(lock)!r}, "w")
        fcntl.flock(lock, fcntl.LOCK_EX)
        if os.fork() == 0:
            os.close(1)
            time.sleep(20)
            os._exit(0)
        os._exit(1)
    """)
    install(worker=worker)
    with TestClient(create_app(), headers=LOOPBACK) as client:
        approve(client).raise_for_status()
        failed = client.post(PREVIEW, json={"input": {"title": "Repair"}})
        assert failed.status_code == 502, failed.text
        with lock.open() as probe:
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_required_policy_reports_why_activation_is_blocked(
    isolated, policy_package, monkeypatch
):
    from conftest import create_server
    from test_contributed_tool_policy import APPROVAL
    from test_plugin_recovery_serving import wait_terminal

    with TestClient(create_app(), headers=LOOPBACK) as client:
        client.put(APPROVAL, json=policy_package).raise_for_status()
        row = create_server(client, name="Policy-bound Server")
        path = f"/api/servers/{row['id']}"
        client.put(
            path + "/tool-policies", json={"policies": ["org.example/review"]}
        ).raise_for_status()
    monkeypatch.setattr(get_settings(), "plugin_recovery", True)
    with TestClient(create_app(), headers=LOOPBACK) as client:
        client.post(path + "/enable").raise_for_status()
        failed = wait_terminal(client, path)
        assert (
            failed["last_error"]
            == "Required tool policy suspended during plugin recovery"
        )


def test_member_cannot_inspect_instance_recovery_or_other_admin_receipts(mounted):
    from conftest import mint_token
    from test_publication_upgrade import enable_v2, publish
    from test_runbook_publication import approve, preview

    with TestClient(create_app(), headers=LOOPBACK) as client:
        admin = {"Authorization": "Bearer " + mint_token("control")}
        client.patch(
            "/api/settings", headers=admin, json={"control_plane_auth": "always"}
        ).raise_for_status()
        client.headers.update(admin)
        approve(client)
        saved = publish(client)
        enable_v2(client, mounted)
        preview(client, edit={**saved, "upgrade": True}).raise_for_status()
        for role in ("member", "admin"):
            user = (
                client.post("/api/users", json={"role": role, "name": role})
                .raise_for_status()
                .json()
            )
            token = (
                client.post(f"/api/users/{user['id']}/credentials")
                .raise_for_status()
                .json()["token"]
            )
            report = client.get(RECOVERY, headers={"Authorization": "Bearer " + token})
            if role == "member":
                assert report.status_code == 403
            else:
                assert report.raise_for_status().json()["staged_upgrades"] == []
