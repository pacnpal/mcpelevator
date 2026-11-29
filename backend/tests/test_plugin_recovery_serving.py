"""Boot the managed gateway with a durable revision and an interrupted upgrade."""

import time

from app.config import get_settings
from app.main import create_app
from conftest import LOOPBACK
from fastapi.testclient import TestClient
from test_publication_upgrade import enable_v2, publish, wait_state
from test_runbook_publication import API, approve, commit, mounted, preview

__all__ = ["mounted"]


def wait_terminal(client, path):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        row = client.get(path).raise_for_status().json()
        if row["state"] in ("running", "failed"):
            return row
        time.sleep(0.1)
    raise AssertionError(row)


def test_interrupted_upgrade_blocks_runtime_and_preserves_review(mounted, monkeypatch):
    settings = get_settings()
    monkeypatch.setenv("MCPE_DATA_DIR", str(settings.data_dir))
    with TestClient(create_app(), headers=LOOPBACK) as gateway:
        approve(gateway)
        first = publish(gateway)
        path = "/api/servers/" + first["server_id"]
        gateway.post(path + "/enable").raise_for_status()
        running = wait_state(gateway, path, first["revision"])
        enable_v2(gateway, mounted)
        pending = (
            preview(gateway, edit={**first, "upgrade": True}).raise_for_status().json()
        )

    monkeypatch.setattr(settings, "plugin_recovery", True)
    monkeypatch.setenv("MCPE_PLUGIN_RECOVERY", "true")
    with TestClient(create_app(), headers=LOOPBACK) as gateway:
        blocked = wait_terminal(gateway, path)
        assert blocked["state"] == "failed", blocked["state"]
        assert blocked["pid"] is None
        token = gateway.post(
            "/api/tokens", json={"scope": running["id"], "name": "reader"}
        ).json()["token"]
        response = gateway.post(
            f"/s/{running['slug']}/mcp",
            headers={"Authorization": "Bearer " + token},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert response.status_code == 503, response.text
        definition = (
            gateway.get(API + "/servers/" + running["id"]).raise_for_status().json()
        )
        assert definition["binding_revision"] == first["revision"]
        assert commit(gateway, pending).status_code == 409
    monkeypatch.setattr(settings, "plugin_recovery", False)
    monkeypatch.setenv("MCPE_PLUGIN_RECOVERY", "false")
    with TestClient(create_app(), headers=LOOPBACK) as gateway:
        assert (
            commit(gateway, pending).raise_for_status().json()["revision"]
            == pending["preview_id"]
        )
        wait_state(gateway, path, pending["preview_id"])
