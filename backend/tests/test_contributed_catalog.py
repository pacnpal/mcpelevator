"""An operator mounts, approves and browses an independent private directory."""

import asyncio
import hashlib
import json
from pathlib import Path

import httpx
import pytest
from app import db
from app.config import get_settings
from app.main import app
from conftest import LOOPBACK
from fastapi.testclient import TestClient

PLUGINS = "/api/settings/plugins"
CATALOG = "/api/catalog"
SOURCE = "org.example/internal"
ENDPOINT = "https://directory.example.test/catalog"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path)
    monkeypatch.setattr(get_settings(), "glama_api_key", "glama-fixture")
    monkeypatch.setattr(db, "_engine", None)
    with TestClient(app, headers=LOOPBACK, raise_server_exceptions=False) as api:
        yield api


@pytest.fixture
def mount(tmp_path):
    path = tmp_path / "plugins/org.example/handbook.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({
        "manifestVersion": 1,
        "hostApi": "^1.0.0",
        "id": "org.example",
        "name": "handbook",
        "version": "1.0.0",
        "requests": ["catalog.read"],
        "contributes": [{
            "id": "internal",
            "point": "catalog.source@1",
            "label": "Private Directory",
            "endpoint": ENDPOINT,
        }],
    }))
    return path


def approve(client):
    rows = client.get(PLUGINS).json()
    assert [row["name"] for row in rows] == ["handbook"]
    row = rows[0]
    client.put(
        f"{PLUGINS}/org.example/handbook/approval",
        json={"digest": row["digest"], "grants": ["catalog.read"]},
    ).raise_for_status()


def source_ids(client):
    return [row["id"] for row in client.get(f"{CATALOG}/sources").json()]


def test_approved_catalog_is_appended_after_existing_sources(client, mount):
    assert source_ids(client) == ["official", "glama"]
    approve(client)
    assert source_ids(client) == ["official", "glama", SOURCE]


def test_catalog_and_setup_approvals_are_independent(client, mount):
    giftful = Path(__file__).parents[1] / "sdk/examples/giftful/desktop.json"
    setup = mount.parent.parent / "giftful/desktop.json"
    setup.parent.mkdir()
    setup.write_bytes(giftful.read_bytes())

    pins = {
        f"{row['namespace']}/{row['name']}": {"digest": row["digest"], "grants": row["grants"]}
        for row in client.get(PLUGINS).raise_for_status().json()
    }
    assert set(pins) == {"org.example/handbook", "giftful/desktop"}
    approval = f"{PLUGINS}/giftful/desktop/approval"
    wrong_grant = {**pins["giftful/desktop"], "grants": ["catalog.read"]}
    assert client.put(approval, json=wrong_grant).status_code == 409
    for plugin_id, pin in pins.items():
        assert client.put(f"{PLUGINS}/{plugin_id}/approval", json=pin).status_code == 204
    assert source_ids(client) == ["official", "glama", SOURCE]

    assert client.delete(f"{PLUGINS}/org.example/handbook/approval").status_code == 204
    assert source_ids(client) == ["official", "glama"]
    assert [r["name"] for r in client.get(PLUGINS).json() if r["enabled"]] == ["desktop"]


def test_duplicate_contribution_cannot_replace_an_approved_source(client, mount):
    approve(client)
    second = mount.with_name("second.json")
    second.write_text(json.dumps({**json.loads(mount.read_text()), "name": "second"}))
    row = next(row for row in client.get(PLUGINS).json() if row["name"] == "second")
    response = client.put(
        f"{PLUGINS}/org.example/second/approval",
        json={"digest": row["digest"], "grants": row["grants"]},
    )
    assert response.status_code == 409
    assert source_ids(client) == ["official", "glama", SOURCE]


@pytest.fixture
def token(tmp_path, mount):
    digest = hashlib.sha256(mount.read_bytes()).hexdigest()
    path = tmp_path / f"plugin-bindings/org.example/handbook/internal/{digest}.token"
    path.parent.mkdir(parents=True)
    path.write_text("directory-fixture-token\n")
    path.chmod(0o600)
    return "directory-fixture-token"


@pytest.fixture
def directory(monkeypatch):
    def serve(handler):
        async def send(self, request):
            return await handler(request)

        # Keep the gateway, HTTP client, routing and JSON parsing real. Substitute
        # only the external server because the worker cannot bind a TCP socket.
        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)

    return serve


def test_private_catalog_browses_through_its_pinned_endpoint(client, mount, token, directory):
    approve(client)

    async def upstream(request):
        assert request.method == "GET"
        assert str(request.url.copy_with(query=None)) == ENDPOINT
        assert request.headers["authorization"] == f"Bearer {token}"
        assert dict(request.url.params) == {
            "action": "list", "search": "handbook", "cursor": "/opaque?next", "limit": "3",
        }
        return httpx.Response(200, json={
            "source": SOURCE,
            "servers": [{
                "source": SOURCE, "id": "handbook", "name": "internal/handbook",
                "title": "Team Handbook", "version": "2.0.0",
            }],
            "next_cursor": "next",
        })

    directory(upstream)
    response = client.get(f"{CATALOG}/servers", params={
        "source": SOURCE, "search": "handbook", "cursor": "/opaque?next", "limit": 3,
    })
    assert response.status_code == 200
    assert response.json()["servers"][0]["title"] == "Team Handbook"
    assert response.json()["next_cursor"] == "next"


def test_malformed_private_page_does_not_disable_official(client, mount, token, directory):
    approve(client)

    async def upstream(request):
        if request.url.host == "directory.example.test":
            row = {"source": SOURCE, "id": "duplicate", "name": "duplicate", "title": "Duplicate"}
            return httpx.Response(200, json={"source": SOURCE, "servers": [row, row]})
        assert request.url.host == "registry.modelcontextprotocol.io"
        assert "authorization" not in request.headers
        return httpx.Response(200, json={"servers": [
            {"server": {"name": "io.example/public", "version": "1.0.0"}}
        ]})

    directory(upstream)
    bad = client.get(f"{CATALOG}/servers", params={"source": SOURCE})
    assert (bad.status_code, bad.json()) == (
        503, {"detail": "Private Directory directory unavailable: invalid response"}
    )
    official = client.get(f"{CATALOG}/servers", params={"search": "public-fixture"})
    assert official.json()["servers"][0]["name"] == "io.example/public"


def test_private_catalog_response_cannot_echo_its_binding(client, mount, token, directory):
    approve(client)

    async def upstream(request):
        return httpx.Response(200, json={
            "source": SOURCE, "servers": [], "next_cursor": f"next/{token}",
        })

    directory(upstream)
    response = client.get(f"{CATALOG}/servers", params={"source": SOURCE})
    assert response.status_code == 503
    assert token not in response.text


def test_private_catalog_stream_is_cancelled_at_its_deadline(client, mount, token, directory):
    approve(client)

    class SlowPage(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"source": "org.example/internal",'
            await asyncio.sleep(16)
            yield b'"servers": []}'

    async def upstream(request):
        return httpx.Response(200, stream=SlowPage())

    directory(upstream)
    result = client.get(f"{CATALOG}/servers", params={"source": SOURCE})
    assert (result.status_code, result.json()) == (
        503, {"detail": "Private Directory directory unavailable: discovery deadline exceeded"}
    )


def test_private_catalog_returns_selectable_versions(client, mount, token, directory):
    approve(client)

    async def upstream(request):
        assert str(request.url.copy_with(query=None)) == ENDPOINT
        assert dict(request.url.params) == {"action": "versions", "id": "handbook"}
        return httpx.Response(200, json={"versions": ["2.0.0", "1.0.0"]})

    directory(upstream)
    result = client.get(f"{CATALOG}/server/versions", params={"source": SOURCE, "id": "handbook"})
    assert result.status_code == 200
    assert result.json() == {"versions": ["2.0.0", "1.0.0"]}


def test_installing_reviewed_version_uses_current_runner_permissions(
    client, mount, token, directory, monkeypatch
):
    approve(client)
    monkeypatch.setattr(get_settings(), "admin_token", "admin-fixture-token")
    admin = {"Authorization": "Bearer admin-fixture-token"}
    client.patch("/api/settings", headers=admin, json={"control_plane_auth": "always"}).raise_for_status()
    user = client.post("/api/users", headers=admin, json={
        "name": "Catalog member", "local_runners": True,
    }).raise_for_status().json()
    user_url = f"/api/users/{user['id']}"
    login = client.post(f"{user_url}/credentials", headers=admin).raise_for_status().json()["token"]
    member = {"Authorization": f"Bearer {login}"}

    async def upstream(request):
        assert request.headers["authorization"] == f"Bearer {token}"
        assert dict(request.url.params) == {
            "action": "detail", "id": "handbook", "version": "1.0.0",
        }
        return httpx.Response(200, json={
            "source": SOURCE,
            "server": {"name": "internal/handbook", "title": "Team Handbook", "version": "1.0.0"},
            "drafts": [{
                "package_index": 0, "registry_type": "npm", "runner": "npx",
                "command": "npx", "args": ["-y", "@example/handbook@1.0.0"],
                "installable": True,
            }],
        })

    directory(upstream)
    reviewed = client.get(f"{CATALOG}/server", headers=member, params={
        "source": SOURCE, "id": "handbook", "version": "1.0.0",
    }).raise_for_status().json()
    draft = reviewed["drafts"][0]
    payload = {
        "name": reviewed["server"]["title"],
        "runner": draft["runner"], "command": draft["command"], "args": draft["args"],
        "env": draft["env"], "enabled": False, "source": "catalog:internal/handbook@1.0.0",
    }

    client.patch(user_url, headers=admin, json={"local_runners": False}).raise_for_status()
    assert client.post("/api/servers", headers=member, json=payload).status_code == 403
    assert client.get("/api/servers", headers=member).json() == []

    client.patch(user_url, headers=admin, json={"local_runners": True}).raise_for_status()
    created = client.post("/api/servers", headers=member, json=payload).raise_for_status().json()
    persisted = client.get(f"/api/servers/{created['id']}", headers=member).raise_for_status()
    assert token not in persisted.text
    assert (persisted.json()["source"], persisted.json()["args"], persisted.json()["env"]) == (
        "catalog:internal/handbook@1.0.0", ["-y", "@example/handbook@1.0.0"], {},
    )


def test_catalog_redirect_cannot_move_its_binding(client, mount, token, directory):
    approve(client)

    async def upstream(request):
        assert str(request.url.copy_with(query=None)) == ENDPOINT
        assert request.headers["authorization"] == f"Bearer {token}"
        return httpx.Response(307, headers={"location": "https://elsewhere.example.test/catalog"})

    directory(upstream)
    result = client.get(f"{CATALOG}/servers", params={"source": SOURCE})
    assert (result.status_code, result.json()) == (
        503, {"detail": "Private Directory directory unavailable: upstream request failed"}
    )


def test_reapproval_cannot_use_a_previous_digest_binding(client, mount, token, directory):
    approve(client)
    mount.write_text(mount.read_text() + "\n")
    assert source_ids(client) == ["official", "glama"]
    approve(client)

    async def upstream(request):
        pytest.fail("the catalog used a credential from a different manifest digest")

    directory(upstream)
    result = client.get(f"{CATALOG}/servers", params={"source": SOURCE})
    assert (result.status_code, result.json()) == (
        503, {"detail": "Private Directory directory unavailable: credential binding unavailable"}
    )


def test_catalog_rejects_duplicate_version_choices(client, mount, token, directory):
    approve(client)

    async def upstream(request):
        return httpx.Response(200, json={"versions": ["1.0.0", "1.0.0"]})

    directory(upstream)
    result = client.get(f"{CATALOG}/server/versions", params={"source": SOURCE, "id": "handbook"})
    assert result.status_code == 503
