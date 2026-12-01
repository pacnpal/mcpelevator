from fastapi.testclient import TestClient

from app.main import app
from conftest import LOOPBACK, create_server


def test_shell_counts_enabled_direct_servers_and_resolves_inherited_auth():
    with TestClient(app) as client:
        path = "/api/shell/summary"
        response = client.get(path, headers=LOOPBACK)
        assert response.status_code == 200
        assert response.json()["off_host_allowed"] is False
        baseline = response.json()["no_auth"]
        server = create_server(client, name="shell", auth="inherit")
        server_path = f"/api/servers/{server['id']}"
        try:
            assert client.get(path, headers=LOOPBACK).json()["no_auth"] == baseline
            assert client.post(f"{server_path}/enable", headers=LOOPBACK).status_code == 200
            assert client.get(path, headers=LOOPBACK).json()["no_auth"] == baseline + 1
            updated = client.patch(server_path, headers=LOOPBACK, json={"auth_provider": "bearer"})
            assert updated.status_code == 200
            assert client.get(path, headers=LOOPBACK).json()["no_auth"] == baseline
        finally:
            client.delete(server_path, headers=LOOPBACK)


def test_off_host_summary_requires_control_auth_and_only_counts_visible_servers(monkeypatch):
    # A local fixture instance with an explicit non-loopback host allowed.
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "allowed_hosts", "shell.example")
    monkeypatch.setattr(get_settings(), "admin_token", "shell-fixture")
    admin = {**LOOPBACK, "authorization": "Bearer shell-fixture"}
    with TestClient(app) as client:
        path = "/api/shell/summary"
        assert client.get(path, headers=LOOPBACK).status_code == 401
        user = client.post("/api/users", headers=admin, json={"name": "Shell member"}).json()
        user_path = f"/api/users/{user['id']}"
        server = client.post("/api/servers", headers=admin, json={
            "name": "Admin shell fixture", "command": "echo", "enabled": True, "auth_provider": "none"
        }).json()
        group_path = "/api/groups/shell-bundle"
        try:
            assert client.put(group_path, headers=admin, json={"members": "*"}).status_code == 200
            cred = client.post(user_path + "/credentials", headers=admin).json()["token"]
            member = {**LOOPBACK, "authorization": f"Bearer {cred}"}
            admin_token = client.post("/api/tokens", headers=admin, json={
                "name": "Admin only", "scope": "all"
            }).json()
            summary = client.get(path, headers=admin).json()
            assert summary["user_count"] == len(client.get("/api/users", headers=admin).json())
            assert summary["token_count"] == len(client.get("/api/tokens", headers=admin).json())
            assert summary["token_count"] >= 2
            assert summary["no_auth"] >= 1
            assert summary["group_count"] == 1
            scoped = client.get(path, headers=member)
            assert scoped.json() == {"off_host_allowed": True, "no_auth": 0, "attention": 0, "token_count": 1}
            assert "no-store" in scoped.headers["Cache-Control"]
            client.delete(f"/api/tokens/{admin_token['id']}", headers=admin)
        finally:
            client.delete(group_path, headers=admin)
            client.delete(f"/api/servers/{server['id']}", headers=admin)
            client.delete(user_path, headers=admin)


def test_shell_counts_enabled_unprotected_servers_when_transport_flags_are_off(monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "allowed_hosts", "shell.example")
    monkeypatch.setattr(get_settings(), "admin_token", "shell-fixture")
    with TestClient(app, headers={"authorization": "Bearer shell-fixture"}) as client:
        path = "/api/shell/summary"
        baseline = client.get(path, headers=LOOPBACK).json()["no_auth"]
        server = create_server(client, name="shell transport flags", auth="inherit")
        server_path = f"/api/servers/{server['id']}"
        try:
            assert client.get(path, headers=LOOPBACK).json()["no_auth"] == baseline
            assert client.post(f"{server_path}/enable", headers=LOOPBACK).status_code == 200
            assert client.get(path, headers=LOOPBACK).json()["no_auth"] == baseline + 1
            flags = {"mcp_http": False, "rest_openapi": False}
            updated = client.patch(server_path, headers=LOOPBACK, json=flags)
            assert updated.status_code == 200
            assert updated.json()["transports"] == flags
            assert updated.json()["no_auth_when_exposed"] is True
            assert client.get(path, headers=LOOPBACK).json()["no_auth"] == baseline + 1
            protected = client.patch(server_path, headers=LOOPBACK, json={"auth_provider": "bearer"})
            assert protected.status_code == 200
            assert protected.json()["no_auth_when_exposed"] is False
            assert client.get(path, headers=LOOPBACK).json()["no_auth"] == baseline
        finally:
            client.delete(server_path, headers=LOOPBACK)
