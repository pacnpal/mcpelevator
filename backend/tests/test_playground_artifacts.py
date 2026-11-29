"""Resource handles returned by the public tool playground remain caller-bound."""

from types import SimpleNamespace

from app.api import servers as servers_api
from app.main import app
from conftest import LOOPBACK, mint_token
from fastapi.testclient import TestClient
from fastmcp import Client, FastMCP
from mcp import types


def _bearer(token):
    return {**LOOPBACK, "authorization": f"Bearer {token}"}


def _member(client, admin, name):
    user = client.post("/api/users", json={"name": name, "role": "member"}, headers=admin)
    assert user.status_code == 201, user.text
    uid = user.json()["id"]
    credential = client.post(f"/api/users/{uid}/credentials", headers=admin)
    assert credential.status_code == 201, credential.text
    return uid, _bearer(credential.json()["token"])


def test_new_owner_cannot_redeem_previous_owners_tool_result_handle(monkeypatch):
    upstream = FastMCP("notebook")
    locator = "notebook://lab/charts/7"
    current = "notebook://lab/current"

    @upstream.tool
    def compare() -> list[types.ContentBlock]:
        return [
            types.TextContent(type="text", text=f"Run A was warmer. Source: {locator}"),
            types.ResourceLink(
                type="resource_link",
                name="Historical chart",
                uri=current,
                _meta={
                    "mcpelevator.io/artifact": {
                        "versionedUri": locator,
                        "revision": "7",
                        "currentUri": current,
                    }
                },
            ),
        ]

    @upstream.resource(locator)
    def chart() -> str:
        return "Revision 7 chart"

    async def call_at_bridge_boundary(url, name, arguments, timeout):
        async with Client(upstream) as bridge:
            return await bridge.call_tool(name, arguments, timeout=timeout)

    monkeypatch.setattr(servers_api, "_call_bridge_tool", call_at_bridge_boundary)
    with TestClient(app) as client:
        admin = _bearer(mint_token("control"))
        prior_auth = client.get("/api/settings", headers=admin).json()["control_plane_auth"]
        assert client.patch(
            "/api/settings", json={"control_plane_auth": "always"}, headers=admin
        ).status_code == 200
        first_id, first = _member(client, admin, "First chart owner")
        second_id, second = _member(client, admin, "Second chart owner")
        created = client.post(
            "/api/servers",
            headers=first,
            json={"name": "Artifact notebook", "runner": "remote", "command": "http://127.0.0.1:9/mcp"},
        )
        assert created.status_code == 201, created.text
        server_id = created.json()["id"]
        server = f"/api/servers/{server_id}"
        detail = client.get(server, headers=first)
        assert detail.status_code == 200, detail.text
        units = app.state.supervisor.units
        units[server_id] = SimpleNamespace(
            state="running",
            host="127.0.0.1",
            port=49999,
            proc=None,
            config_hash=detail.json()["config_hash"],
            tools=[{"name": "compare"}],
        )
        try:
            result = client.post(f"{server}/tools/compare/call", json={}, headers=first)
            assert result.status_code == 200, result.text
            content = result.json()["content"]
            assert content[0]["text"] == "Run A was warmer. Source: notebook://lab/charts/7"
            assert "artifact" in content[1], "Resource link returned without a caller-bound handle"
            artifact = content[1]["artifact"]
            assert artifact["uri"] == locator
            assert artifact["revision"] == "7"
            assert artifact["current_handle"] != artifact["handle"]
            handle = {"handle": artifact["handle"]}
            read = f"{server}/library/read"

            from app.api import library
            monkeypatch.setattr(library, "Client", lambda *_args, **_kwargs: Client(upstream))
            authorized = client.post(read, headers=first, json=handle)
            assert authorized.status_code == 200, authorized.text
            assert authorized.json()["contents"][0]["text"] == "Revision 7 chart"

            moved = client.patch(server, json={"owner_id": second_id}, headers=admin)
            assert moved.status_code == 200, moved.text
            assert client.get(server, headers=second).status_code == 200
            assert client.post(read, headers=second, json=handle).status_code == 404
        finally:
            units.pop(server_id, None)
            client.delete(server, headers=admin)
            client.delete(f"/api/users/{first_id}", headers=admin)
            client.delete(f"/api/users/{second_id}", headers=admin)
            client.patch("/api/settings", json={"control_plane_auth": prior_auth}, headers=admin)
