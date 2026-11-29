"""Operator-provisioned, data-only bundles through the authenticated control API."""

import hashlib
import json

import pytest
from app.config import get_settings
from app.main import app
from conftest import LOOPBACK, create_server
from fastapi.testclient import TestClient

PLUGINS = "/api/settings/plugins"
GRANTS = ["endpoint.url", "credential.placeholder"]
MANIFEST = {
    "manifestVersion": 1,
    "hostApi": "^1.0.0",
    "id": "org.example",
    "version": "2.3.1",
    "contributes": [
        {
            "point": "client.recipe@1",
            "id": "studio",
            "urlField": "httpUrl",
            "credentialField": "token",
        }
    ],
    "requests": GRANTS,
}


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path)
    directory = get_settings().data_dir / "plugins" / "org.example"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "studio.json"
    path.write_text(json.dumps(MANIFEST))
    return path


def test_admin_reviews_digest_and_grants_before_enabling(bundle):
    with TestClient(app, headers=LOOPBACK) as client:
        response = client.get(PLUGINS)
        assert response.status_code == 200
        assert response.json() == [
            {
                "namespace": "org.example",
                "name": "studio",
                "version": "2.3.1",
                "digest": hashlib.sha256(bundle.read_bytes()).hexdigest(),
                "grants": GRANTS,
                "enabled": False,
            }
        ]


def test_only_the_reviewed_digest_and_grants_enable_copying(bundle):
    with TestClient(app, headers=LOOPBACK) as client:
        server = create_server(client, name="recipe target", auth="bearer")
        recipes = f"{PLUGINS}/recipes?target={server['id']}"
        approval = f"{PLUGINS}/org.example/studio/approval"
        review = client.get(PLUGINS).json()[0]
        pin = {"digest": review["digest"], "grants": GRANTS}
        assert client.get(recipes).json() == []
        assert client.put(approval, json={**pin, "grants": []}).status_code == 409
        assert client.put(approval, json=pin).status_code == 204
        assert client.get(recipes).json() == [
            {
                "id": "org.example/studio",
                "config": {"httpUrl": server["urls"]["mcp"], "token": "<YOUR_TOKEN>"},
            }
        ]
        bundle.write_text(bundle.read_text() + "\n")
        assert client.get(recipes).json() == []
        assert client.put(approval, json=pin).status_code == 409
        assert client.delete(approval).status_code == 204


def test_approved_recipe_uses_the_selected_group_endpoint(bundle):
    with TestClient(app, headers=LOOPBACK) as client:
        group = client.put("/api/groups/recipes", json={"members": []}).json()
        review = client.get(PLUGINS).json()[0]
        path = f"{PLUGINS}/org.example/studio/approval"
        try:
            client.put(
                path, json={"digest": review["digest"], "grants": GRANTS}
            ).raise_for_status()
            result = client.get(
                f"{PLUGINS}/recipes", params={"target": "group:recipes"}
            )
            assert result.json() == [
                {"id": "org.example/studio", "config": {"httpUrl": group["url"]}}
            ]
        finally:
            client.delete(path)
            client.delete("/api/groups/recipes")
