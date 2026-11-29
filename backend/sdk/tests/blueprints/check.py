"""Exercise a packed blueprint in a separately configured gateway."""

import os

from app.main import create_app
from fastapi.testclient import TestClient

headers = {
    "host": "127.0.0.1",
    "authorization": "Bearer " + os.environ["MCPE_ADMIN_TOKEN"],
}
with TestClient(create_app(), headers=headers) as client:
    client.patch(
        "/api/settings", json={"control_plane_auth": "always"}
    ).raise_for_status()
    root = "/api/settings/plugins"
    (row,) = client.get(root).json()
    client.put(
        root + "/org.example/handbook/approval",
        json={
            "digest": row["digest"],
            "grants": row["grants"],
        },
    ).raise_for_status()
    result = client.post(
        "/api/blueprints/org.example/studio/preview",
        json={"input": {"title": "on call"}},
    )
    assert result.json() == {
        "title": "ON CALL",
        "tools": ["search"],
        "resources": [],
        "prompts": [],
    }, result.text
    print("Approved installed package returned ON CALL from the worker")
