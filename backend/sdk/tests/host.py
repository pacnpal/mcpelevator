"""Accept the two external bundles in an isolated host with a real control-plane login."""

import os
import sys

from app.main import create_app
from fastapi.testclient import TestClient

launches = []


def observe(event, args):
    if event in {
        "subprocess.Popen",
        "os.posix_spawn",
        "os.fork",
        "os.system",
        "os.exec",
    }:
        launches.append(event)
        raise AssertionError(f"Static recipe flow started a child via {event}")


sys.addaudithook(observe)
root = "/api/settings/plugins"
admin = {
    "host": "127.0.0.1",
    "authorization": f"Bearer {os.environ['MCPE_ADMIN_TOKEN']}",
}
with TestClient(create_app(), headers=admin) as client:
    client.patch(
        "/api/settings", json={"control_plane_auth": "always"}
    ).raise_for_status()
    server = client.post(
        "/api/servers",
        json={"name": "Recipe target", "command": "echo", "auth_provider": "bearer"},
    ).json()
    rows = client.get(root).json()
    assert [row["namespace"] for row in rows] == ["net.independent", "org.example"]
    for index, row in enumerate(rows, 1):
        assert row["name"] == "studio" and not row["enabled"]
        client.put(
            f"{root}/{row['namespace']}/studio/approval",
            json={"digest": row["digest"], "grants": row["grants"]},
        ).raise_for_status()
        enabled = [
            item["namespace"] for item in client.get(root).json() if item["enabled"]
        ]
        assert enabled == [r["namespace"] for r in rows[:index]]

with TestClient(create_app(), headers=admin) as client:
    recipes = f"{root}/recipes?target={server['id']}"
    config = {
        "httpUrl": "http://127.0.0.1/s/recipe-target/mcp",
        "token": "<YOUR_TOKEN>",
    }
    assert client.get(recipes).json() == [
        {"id": "net.independent/studio", "config": config},
        {"id": "org.example/studio", "config": config},
    ]
    member = client.post("/api/users", json={"name": "Reader", "role": "member"}).json()
    login = client.post(f"/api/users/{member['id']}/credentials").json()["token"]
    headers = {"authorization": f"Bearer {login}"}
    assert client.get(root, headers=headers).status_code == 403
    assert (
        client.delete(
            f"{root}/org.example/studio/approval", headers=headers
        ).status_code
        == 403
    )
    assert client.get(recipes, headers=headers).status_code == 404
    assert (
        client.get(f"{root}/recipes?target=group:private", headers=headers).status_code
        == 403
    )

assert not launches, launches
print(
    "Both installed SDK bundles rendered after restart. Member access checks passed. Zero child launches."
)
