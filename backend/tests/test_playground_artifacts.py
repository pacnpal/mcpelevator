"""Resource handles returned by the public tool playground remain caller-bound."""

from time import monotonic
from types import SimpleNamespace

import pytest
from app.api import library_access, tool_artifacts
from app.api import servers as servers_api
from app.main import app
from conftest import LOOPBACK, create_server, mint_token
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


def _wire_bridge(monkeypatch, upstream):
    async def call_at_bridge_boundary(url, name, arguments, timeout, *, server, headers=None):
        async with Client(upstream) as bridge:
            return await bridge.call_tool(name, arguments, timeout=timeout)

    monkeypatch.setattr(servers_api, "_call_bridge_tool", call_at_bridge_boundary)
    monkeypatch.setattr(library_access, "Client", lambda *_args, **_kwargs: Client(upstream))


def _mark_running(client, server_id, headers):
    detail = client.get(f"/api/servers/{server_id}", headers=headers)
    assert detail.status_code == 200, detail.text
    units = app.state.supervisor.units
    units[server_id] = SimpleNamespace(
        state="running", host="127.0.0.1", port=49999, proc=None,
        config_hash=detail.json()["config_hash"], tools=[{"name": "compare"}],
    )
    return units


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

    _wire_bridge(monkeypatch, upstream)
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
        units = _mark_running(client, server_id, first)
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

            authorized = client.post(read, headers=first, json=handle)
            assert authorized.status_code == 200, authorized.text
            assert authorized.json()["contents"][0]["text"] == "Revision 7 chart"

            with monkeypatch.context() as previous_activation:
                previous_activation.setattr(units[server_id], "config_hash", "previous-config")
                assert client.post(read, headers=first, json=handle).status_code == 404

            expired_at = monotonic() + 301
            with monkeypatch.context() as clock:
                clock.setattr(tool_artifacts, "monotonic", lambda: expired_at)
                assert client.post(read, headers=first, json=handle).status_code == 410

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


@pytest.mark.parametrize(
    ("size", "expected_blob", "truncated"),
    [(4, "YWFhYQ==", False), (524_289, None, True)],
)
def test_artifact_read_delivers_binary_only_within_the_preview_limit(
    monkeypatch, size, expected_blob, truncated
):
    upstream = FastMCP("notebook export")
    locator = "notebook://lab/export.csv"

    @upstream.tool
    def compare() -> types.ResourceLink:
        return types.ResourceLink(type="resource_link", uri=locator, name="Export")

    @upstream.resource(locator, mime_type="text/csv")
    def exported_bytes() -> bytes:
        return b"a" * size

    _wire_bridge(monkeypatch, upstream)
    with TestClient(app) as client:
        server_id = create_server(client, name="Binary artifact notebook")["id"]
        server = f"/api/servers/{server_id}"
        units = _mark_running(client, server_id, LOOPBACK)
        try:
            result = client.post(f"{server}/tools/compare/call", json={}, headers=LOOPBACK)
            assert result.status_code == 200, result.text
            handle = result.json()["content"][0]["artifact"]["handle"]
            response = client.post(f"{server}/library/read", json={"handle": handle}, headers=LOOPBACK)
            assert response.status_code == 200, response.text
            body = response.json()
            assert (body["contents"][0].get("blob"), body["truncated"]) == (expected_blob, truncated)
        finally:
            units.pop(server_id, None)
            client.delete(server, headers=LOOPBACK)


@pytest.mark.parametrize(
    ("locators", "handle_field", "expected_locator"),
    [
        ({"versionedUri": "https://Example.com/chart/7"}, "handle", "https://Example.com/chart/7"),
        ({"currentUri": "https://Example.com/chart/7"}, "current_handle", "https://Example.com/chart/7"),
        (
            {
                "versionedUri": "https://Example.com/chart/7",
                "currentUri": "https://example.com/chart/7",
            },
            "current_handle",
            "https://example.com/chart/7",
        ),
    ],
)
def test_artifact_read_preserves_the_publishers_locator_after_sdk_normalization(
    monkeypatch, locators, handle_field, expected_locator
):
    upstream = FastMCP("normalized notebook URI")

    @upstream.tool
    def compare() -> types.ResourceLink:
        return types.ResourceLink(
            type="resource_link",
            uri="https://Example.com/chart/7",
            name="Chart",
            _meta={"mcpelevator.io/artifact": {**locators, "revision": "7"}},
        )

    @upstream.resource("https://example.com/chart/7", mime_type="text/plain")
    def chart() -> str:
        return "Chart from revision 7"

    _wire_bridge(monkeypatch, upstream)
    with TestClient(app) as client:
        server_id = create_server(client, name="Notebook URI normalization")["id"]
        server = f"/api/servers/{server_id}"
        units = _mark_running(client, server_id, LOOPBACK)
        try:
            call = client.post(f"{server}/tools/compare/call", json={}, headers=LOOPBACK)
            assert call.status_code == 200, call.text
            artifact = call.json()["content"][0]["artifact"]
            if handle_field == "handle":
                assert artifact["uri"] == expected_locator
            else:
                assert "handle" not in artifact
                assert "revision" not in artifact
            read = client.post(
                f"{server}/library/read", json={"handle": artifact[handle_field]}, headers=LOOPBACK
            )
            assert read.status_code == 200, read.text
            assert read.json() == {
                "uri": expected_locator,
                "contents": [
                    {"uri": expected_locator, "mime_type": "text/plain", "text": "Chart from revision 7"}
                ],
                "truncated": False,
            }
        finally:
            units.pop(server_id, None)
            client.delete(server, headers=LOOPBACK)
