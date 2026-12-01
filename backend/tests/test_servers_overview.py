"""Servers overview reads and confirmed protection, against an isolated instance."""

from datetime import UTC, datetime, timedelta


import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app import db
from app.config import get_settings
from app.db.models import Server
from app.lifecycle.store import LifecycleEvent
from app.main import create_app
from app.usage import stats
from conftest import LOOPBACK


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("MCPE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MCPE_ADMIN_TOKEN", "overview-test-admin")
    monkeypatch.setenv("MCPE_CONTROL_MCP", "true")
    monkeypatch.setattr(db, "_engine", None)
    get_settings.cache_clear()
    try:
        with TestClient(
            create_app(),
            headers={**LOOPBACK, "authorization": "Bearer overview-test-admin"},
        ) as client:
            assert (
                client.patch(
                    "/api/settings", json={"control_plane_auth": "always"}
                ).status_code
                == 200
            )
            yield client
    finally:
        get_settings.cache_clear()


def test_usage_marks_recorded_unhealthy_onsets_across_the_whole_visible_day(client, monkeypatch):
    monkeypatch.setattr(stats, "utcnow", lambda: datetime(2026, 5, 2, 12, 30, tzinfo=UTC))
    user = client.post("/api/users", json={"name": "Member"}).json()
    token = client.post(f"/api/users/{user['id']}/credentials").json()["token"]
    member = {"authorization": "Bearer " + token}
    server = client.post(
        "/api/servers",
        headers=member,
        json={
            "name": "Owned",
            "runner": "remote",
            "command": "https://example.test/mcp",
        },
    ).json()
    private = client.post(
        "/api/servers", json={"name": "Private", "command": "echo"}
    ).json()
    url = "/api/usage?days=1"
    since = datetime(2026, 5, 1, 13, tzinfo=UTC)
    first = since + timedelta(minutes=59, seconds=59, microseconds=999900)
    second = since + timedelta(hours=1)
    with Session(db.get_engine()) as session:
        generation = session.get(Server, server["id"]).owner_generation

        def event(
            at, sid=server["id"], gen=generation, state="unhealthy", previous="running"
        ):
            session.add(
                LifecycleEvent(
                    server_id=sid,
                    owner_generation=gen,
                    occurred_at=at,
                    state=state,
                    previous_state=previous,
                )
            )

        event(first)
        for i in range(105):
            event(second + timedelta(seconds=i))
        event(second, private["id"])
        event(second, gen=None)
        event(second, state="failed")
        event(second, previous="unhealthy")
        event(since - timedelta(microseconds=1))
        event(since + timedelta(days=1))
        session.commit()

    def markers(headers=None):
        response = client.get(url, headers=headers)
        assert response.status_code == 200, response.text
        return [
            (datetime.fromisoformat(m["first_at"]).astimezone(UTC), m["count"])
            for m in response.json()["unhealthy_onsets"]
        ]

    assert markers(member) == [(first, 1), (second, 105)]
    assert markers() == [(first, 1), (second, 107)]


def test_posture_reflects_current_control_enforcement_and_the_viewers_tokens(client):
    user = client.post("/api/users", json={"name": "Member"}).json()
    token = client.post(f"/api/users/{user['id']}/credentials").json()["token"]
    member = {"authorization": "Bearer " + token}
    client.post(
        "/api/tokens", json={"name": "Admin data token", "scope": "all"}
    ).raise_for_status()
    rows = client.get("/api/servers").json()
    builtin = next(s for s in rows if s["runner"] == "mcpelevator")
    path = "/api/servers/" + builtin["id"]
    client.patch(path, json={"auth_provider": "none"}).raise_for_status()
    assert client.get(path).json()["accepts_unauthenticated_requests"] is False
    url = "/api/shell/summary?overview=true"
    protected = client.get(url).json()
    assert protected["posture"] == {
        "default_server_auth": "none",
        "control_plane_auth": "always",
        "control_enforced": True,
        "public_url": None,
        "sso_enabled": False,
    }
    assert protected["token_count"] == 2
    scoped = client.get(url, headers=member).json()
    assert scoped["token_count"] == 1
    assert client.get("/api/servers", headers=member).json() == []
    client.patch(
        "/api/settings", json={"control_plane_auth": "auto"}
    ).raise_for_status()
    posture = client.get(url).json()["posture"]
    assert posture["control_enforced"] is False
    assert client.get(path).json()["accepts_unauthenticated_requests"] is True


def test_posture_follows_the_saved_and_cleared_public_url(client):
    overview = "/api/shell/summary?overview=true"
    client.patch("/api/settings", json={"public_base_url": "http://gateway.example:8080/office/"}).raise_for_status()
    assert client.get(overview).json()["posture"]["public_url"] == "http://gateway.example:8080/office"
    client.patch("/api/settings", json={"public_base_url": ""}).raise_for_status()
    assert client.get(overview).json()["posture"]["public_url"] is None


def test_reviewed_token_action_preserves_a_newer_auth_policy(client):
    server = client.post(
        "/api/servers", json={"name": "Previously unprotected", "command": "echo"}
    ).json()
    path = "/api/servers/" + server["id"]
    client.patch(path, json={"auth_provider": "oauth"}).raise_for_status()
    response = client.patch(
        path + "?if_unprotected_running=true", json={"auth_provider": "bearer"}
    )
    assert response.status_code == 409
    assert client.get(path).json()["auth_provider"] == "oauth"


def test_list_and_detail_report_personal_token_requirement(client):
    expected = {}
    for label in ("Ordinary", "Managed", "Legacy"):
        server = client.post(
            "/api/servers", json={"name": label, "runner": "command", "command": "echo", "enabled": False}
        ).json()
        with Session(db.get_engine()) as session:
            row = session.get(Server, server["id"])
            if label == "Managed":
                row.account_profile_env = "ACCOUNT_REF"
            elif label == "Legacy":
                row.env = {"LAB_PROFILE": "mcpe-" + "1" * 32}
            session.commit()
        expected[server["id"]] = label != "Ordinary"

    listing = {s["id"]: s for s in client.get("/api/servers").json()}
    for server_id, required in expected.items():
        assert listing[server_id]["requires_owner_token"] is required
        assert client.get(f"/api/servers/{server_id}").json()["requires_owner_token"] is required
