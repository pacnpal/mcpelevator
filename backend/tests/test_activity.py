import sqlite3
import time
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app import db
from app.config import get_settings
from app.main import create_app
from conftest import LOOPBACK

ADMIN = {"authorization": "Bearer activity-test-admin"}


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("MCPE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MCPE_ADMIN_TOKEN", "activity-test-admin")
    monkeypatch.setenv("MCPE_MAX_RUNNING", "0")
    monkeypatch.setattr(db, "_engine", None)
    get_settings.cache_clear()
    try:
        with TestClient(create_app(), headers={**LOOPBACK, **ADMIN}) as client:
            assert (
                client.patch("/api/settings", json={"control_plane_auth": "always"}).status_code
                == 200
            )
            yield client
    finally:
        get_settings.cache_clear()


def server(client, name, headers=None):
    response = client.post(
        "/api/servers",
        json={
            "name": name,
            "runner": "remote",
            "command": "https://example.test/mcp",
        },
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_activity_pages_before_a_stable_cursor_without_a_subscriber(client):
    ids = [server(client, name) for name in ("First", "Second", "Third")]
    for id in ids:
        assert client.delete("/api/servers/" + id).status_code == 204
    first = client.get("/api/activity", params={"category": "lifecycle", "limit": 2})
    assert first.status_code == 200, first.text
    result = first.json()
    assert [e["server_id"] for e in result["events"]] == [ids[2], ids[1]]
    assert [e["label"] for e in result["events"]] == ["Server deleted", "Server deleted"]
    assert "no-store" in first.headers["cache-control"]
    newest = result["events"][0]
    assert (
        newest["id"]
        and datetime.fromisoformat(newest["occurred_at"]).utcoffset().total_seconds() == 0
    )
    assert client.delete("/api/servers/" + server(client, "Fourth")).status_code == 204
    older = client.get(
        "/api/activity",
        params={
            "category": "lifecycle",
            "before": result["next_before"],
            "limit": 2,
        },
    ).json()
    assert [e["server_id"] for e in older["events"]] == [ids[0]]
    assert older["next_before"] is None
    new = client.get(
        "/api/activity", params={"after": newest["cursor"], "category": "lifecycle"}
    ).json()
    assert [e["label"] for e in new["events"]] == ["Server deleted"]
    assert client.get("/api/lifecycle-subscriber").json()["pending"] == 0


def test_config_history_belongs_only_to_the_current_ownership_period(client):
    user = client.post("/api/users", json={"name": "Activity member", "role": "member"}).json()
    credential = client.post(f"/api/users/{user['id']}/credentials").json()["token"]
    member = {"authorization": f"Bearer {credential}"}
    sid = server(client, "Shared later")
    path = "/api/servers/" + sid

    def rename(name, headers=None):
        assert client.patch(path, json={"name": name}, headers=headers).status_code == 200

    def history(headers=None):
        return client.get(
            "/api/activity", params={"server_id": sid, "category": "config"}, headers=headers
        ).json()["events"]

    rename("Before transfer")
    assert [e["label"] for e in history()] == ["Configuration saved"]
    assert client.patch(path, json={"owner_id": user["id"]}).status_code == 200
    assert history(member) == []
    rename("Owned", member)
    assert [e["label"] for e in history(member)] == ["Configuration saved"]
    assert client.patch(path, json={"owner_id": None}).status_code == 200
    assert client.patch(path, json={"owner_id": user["id"]}).status_code == 200
    assert history(member) == []
    assert len(history()) == 2


def test_health_filter_contains_recorded_failure_and_its_server(client):
    sid = server(client, "At capacity")
    assert client.post(f"/api/servers/{sid}/enable").status_code == 200
    until = time.monotonic() + 5
    while client.get(f"/api/servers/{sid}").json()["state"] != "failed":
        assert time.monotonic() < until
        time.sleep(0.02)
    result = client.get("/api/activity", params={"category": "health", "server_id": sid}).json()
    assert [
        (e["category"], e["label"], e["previous_state"], e["state"]) for e in result["events"]
    ] == [("health", "Server failed", "stopped", "failed")]
    assert (
        client.get("/api/activity", params={"category": "lifecycle", "server_id": sid}).json()[
            "events"
        ]
        == []
    )


def test_access_activity_records_changed_subject_without_credential_or_identity_values(client):
    user = client.post("/api/users", json={"name": "Private fixture name", "role": "member"}).json()
    credential = client.post(f"/api/users/{user['id']}/credentials").json()
    member = {"authorization": "Bearer " + credential["token"]}
    assert client.get("/api/activity?category=access", headers=member).json()["events"] == []
    token = client.post(
        "/api/tokens", json={"name": "Private fixture token", "scope": "all"}
    ).json()
    assert client.delete("/api/tokens/" + token["id"]).status_code == 204
    assert (
        client.patch("/api/users/" + user["id"], json={"name": "Changed name"}).status_code == 200
    )
    assert client.delete("/api/users/" + user["id"]).status_code == 204
    result = client.get("/api/activity?category=access")
    events = result.json()["events"]
    expected = [
        ("User deleted", user["id"]),
        ("User updated", user["id"]),
        ("Token revoked", token["id"]),
        ("Token created", token["id"]),
        ("Token created", credential["token_id"]),
        ("User created", user["id"]),
    ]
    assert [
        (e["label"], e["subject_id"])
        for e in events
        if e["subject_id"] in {user["id"], token["id"], credential["token_id"]}
    ] == expected
    assert all(e["server_id"] is None and e["category"] == "access" for e in events)
    for private in (credential["token"], token["token"], "Private fixture", "Changed name"):
        assert private not in result.text


def test_instance_configuration_save_is_atomic_and_admin_only(client):
    baseline = client.get("/api/activity?category=config").json()["events"]
    assert client.patch("/api/settings", json={"idle_timeout_s": 120}).status_code == 200
    assert client.patch("/api/settings", json={"idle_timeout_s": -1}).status_code == 400
    result = client.get("/api/activity?category=config").json()["events"]
    assert len(result) == len(baseline) + 1
    assert (result[0]["label"], result[0]["server_id"]) == ("Configuration saved", None)


def test_incremental_reader_can_invalidate_cached_rows_when_owned_servers_change(client):
    user = client.post("/api/users", json={"name": "Reader", "role": "member"}).json()
    token = client.post(f"/api/users/{user['id']}/credentials").json()["token"]
    member = {"authorization": "Bearer " + token}
    sid = server(client, "Reader's server", member)
    path = "/api/servers/" + sid
    assert client.patch(path, json={"name": "New name"}, headers=member).status_code == 200
    snapshot = client.get("/api/activity", headers=member).json()
    cursor = snapshot["events"][0]["cursor"]
    assert client.patch(path, json={"owner_id": None}).status_code == 200
    update = client.get("/api/activity", params={"after": cursor}, headers=member).json()
    assert update["events"] == []
    assert update["scope_key"] != snapshot["scope_key"]


def test_legacy_outbox_survives_local_history_pruning(monkeypatch, tmp_path):
    # Start an older installation at its last subscriber cursor. A cursor gap
    # simulates a long-lived installation without inserting 10,000 fixture rows.
    monkeypatch.setenv("MCPE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "_engine", None)
    get_settings.cache_clear()
    database = tmp_path / "mcpelevator.db"
    with sqlite3.connect(database) as connection:
        connection.executescript("""
            CREATE TABLE lifecycle_event (
                cursor INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL,
                server_id TEXT NOT NULL, previous_state TEXT NOT NULL,
                state TEXT NOT NULL, occurred_at DATETIME NOT NULL
            );
            INSERT INTO lifecycle_event VALUES
                (1, 'legacy-id', 'old-server', 'starting', 'running', '2026-01-01 00:00:00');
        """)
    try:
        with TestClient(create_app(), headers=LOOPBACK) as local:
            oldest = server(local, "Old local")
            assert local.delete("/api/servers/" + oldest).status_code == 204
            with sqlite3.connect(database) as connection:
                connection.execute(
                    "UPDATE sqlite_sequence SET seq=10239 WHERE name='lifecycle_event'"
                )
            latest = server(local, "New local")
            assert local.delete("/api/servers/" + latest).status_code == 204
            rows = local.get("/api/activity?category=lifecycle").json()["events"]
            assert [(row["server_id"], row["cursor"]) for row in rows] == [
                (latest, 10240),
                ("old-server", 1),
            ]
            assert rows[-1]["id"] == "legacy-id"
            assert local.get("/api/lifecycle-subscriber").json()["pending"] == 1
    finally:
        get_settings.cache_clear()
