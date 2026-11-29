"""Usage export is configured and observed through public control/data APIs."""

import asyncio
import json
import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.db import get_engine, repo
from app.main import app
from app.outcomes import store
from conftest import LOOPBACK, create_server
from app.usage import exporter


@pytest.fixture(autouse=True)
def clean_export_state():
    exporter.reset()
    with Session(get_engine()) as session:
        repo.setting_set_many(session, {
            "usage_export_url": None,
            "usage_export_token": None,
        })
    yield
    exporter.reset()
    with Session(get_engine()) as session:
        repo.setting_set_many(session, {
            "usage_export_url": None,
            "usage_export_token": None,
        })


def test_admin_can_configure_destination_without_reading_back_secret():
    with TestClient(app, headers=LOOPBACK) as client:
        saved = client.put("/api/usage/export", json={
            "url": "https://observer.example/usage",
            "bearer_token": "receiver-secret",
        })
        assert saved.status_code == 200
        assert saved.json() == {"url": "https://observer.example/usage"}

        status = client.get("/api/usage/export")
        assert status.status_code == 200
        assert status.headers["cache-control"] == "no-store"
        assert status.json() == {
            "url": "https://observer.example/usage",
            "has_bearer": True,
            "lag_seconds": None,
            "dropped": 0,
        }
        assert "receiver-secret" not in status.text


def test_changing_destination_does_not_reuse_old_bearer_token():
    with TestClient(app, headers=LOOPBACK) as client:
        client.put("/api/usage/export", json={
            "url": "https://first.example/usage",
            "bearer_token": "first-secret",
        })
        client.put("/api/usage/export", json={"url": "https://second.example/usage"})
        status = client.get("/api/usage/export")
        assert status.json()["url"] == "https://second.example/usage"
        assert status.json()["has_bearer"] is False


def test_empty_bearer_token_clears_credential_for_same_destination():
    with TestClient(app, headers=LOOPBACK) as client:
        url = "https://observer.example/usage"
        client.put("/api/usage/export", json={"url": url, "bearer_token": "secret"})
        client.put("/api/usage/export", json={"url": url, "bearer_token": ""})
        assert client.get("/api/usage/export").json()["has_bearer"] is False


def test_destination_rejects_embedded_passwords():
    with TestClient(app, headers=LOOPBACK) as client:
        response = client.put("/api/usage/export", json={
            "url": "https://:url-secret@observer.example/usage",
        })
        assert response.status_code == 422


def test_destination_rejects_query_credentials():
    with TestClient(app, headers=LOOPBACK) as client:
        response = client.put("/api/usage/export", json={
            "url": "https://observer.example/usage?api_key=url-secret",
        })
        assert response.status_code == 422


def test_destination_requires_tls_for_bearer_credentials():
    with TestClient(app, headers=LOOPBACK) as client:
        response = client.put("/api/usage/export", json={
            "url": "http://observer.example/usage",
            "bearer_token": "receiver-secret",
        })
        assert response.status_code == 422


def test_destination_tls_check_is_case_insensitive():
    with TestClient(app, headers=LOOPBACK) as client:
        response = client.put("/api/usage/export", json={
            "url": "HTTP://observer.example/usage",
            "bearer_token": "receiver-secret",
        })
        assert response.status_code == 422


def test_admin_can_revoke_export_destination():
    with TestClient(app, headers=LOOPBACK) as client:
        assert client.put("/api/usage/export", json={
            "url": "https://observer.example/usage",
        }).status_code == 200
        assert client.delete("/api/usage/export").status_code == 204
        status = client.get("/api/usage/export")
        assert status.status_code == 200
        assert status.json()["url"] is None


def test_member_cannot_configure_or_read_instance_export():
    from test_ownership import _reset, _setup

    with TestClient(app, headers=LOOPBACK) as client:
        try:
            _, member, _ = _setup(client)
            url = "/api/usage/export"
            assert client.get(url, headers=member).status_code == 403
            assert client.put(url, headers=member, json={
                "url": "https://observer.example/usage",
            }).status_code == 403
        finally:
            _reset()


def test_plugin_free_mcp_call_does_not_invoke_external_destination():
    observed = []

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"jsonrpc":"2.0","id":1,"result":{"content":[]}}'

    async def receive(request):
        observed.append(request.url.host)
        return httpx.Response(200, headers={"content-type": "application/json"}, stream=Body())

    with TestClient(app, headers=LOOPBACK) as client:
        server = create_server(client, name="plugin free", auth="none")
        app.state.supervisor.endpoint = lambda slug: ("bridge", 80)
        app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(receive))
        try:
            call = {
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "lookup", "arguments": {"private": "payload"}},
            }
            assert client.post(f"/s/{server['slug']}/mcp", json=call).status_code == 200
            assert client.get("/api/usage/outcomes", params={"server_id": server["id"]}).status_code == 200
            assert observed == ["bridge"]
        finally:
            client.delete(f"/api/servers/{server['id']}")


def test_stalled_destination_does_not_hold_up_mcp_traffic(monkeypatch):
    monkeypatch.setattr(exporter, "QUEUE_SIZE", 1)
    entered = threading.Event()
    release = threading.Event()
    received = []

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"jsonrpc":"2.0","id":1,"result":{"content":[]}}'

    async def receive(request):
        if request.url.host == "bridge":
            return httpx.Response(200, headers={"content-type": "application/json"}, stream=Body())
        received.append((await request.aread(), request.headers.get("authorization")))
        entered.set()
        await asyncio.to_thread(release.wait, 2)
        return httpx.Response(204)

    with TestClient(app, headers=LOOPBACK) as client:
        server = create_server(client, name="exported usage", auth="none")
        app.state.supervisor.endpoint = lambda slug: ("bridge", 80)
        app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(receive))
        try:
            assert client.put("/api/usage/export", json={
                "url": "https://observer.example/usage",
                "bearer_token": "receiver-secret",
            }).status_code == 200
            call = {
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "lookup", "arguments": {"private": "payload"}},
            }
            assert client.post(f"/s/{server['slug']}/mcp", json=call).status_code == 200
            assert client.get("/api/usage/outcomes", params={"server_id": server["id"]}).status_code == 200
            assert entered.wait(1), "approved receiver did not receive the hourly export"
            lag = client.get("/api/usage/export").json()
            assert lag["lag_seconds"] is not None
            assert received[0][1] == "Bearer receiver-secret"
            assert b"private" not in received[0][0]
            assert b"receiver-secret" not in received[0][0]
            assert b"owner_id" not in received[0][0]

            response = client.post(f"/s/{server['slug']}/mcp", json=call)
            assert response.status_code == 200
            assert client.get("/api/usage/outcomes", params={"server_id": server["id"]}).status_code == 200
            assert client.post(f"/s/{server['slug']}/mcp", json=call).status_code == 200
            assert client.get("/api/usage/outcomes", params={"server_id": server["id"]}).status_code == 200
            assert client.get("/api/usage/export").json()["dropped"] == 1
        finally:
            release.set()
            client.delete(f"/api/servers/{server['id']}")


def test_failed_destination_counts_dropped_hourly_rows():
    delivered = threading.Event()

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"jsonrpc":"2.0","id":1,"result":{"content":[]}}'

    async def receive(request):
        if request.url.host == "bridge":
            return httpx.Response(200, headers={"content-type": "application/json"}, stream=Body())
        delivered.set()
        return httpx.Response(503)

    with TestClient(app, headers=LOOPBACK) as client:
        server = create_server(client, name="failed export", auth="none")
        app.state.supervisor.endpoint = lambda slug: ("bridge", 80)
        app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(receive))
        try:
            assert client.put("/api/usage/export", json={
                "url": "https://observer.example/usage",
            }).status_code == 200
            call = {
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "lookup", "arguments": {}},
            }
            assert client.post(f"/s/{server['slug']}/mcp", json=call).status_code == 200
            assert client.get("/api/usage/outcomes", params={"server_id": server["id"]}).status_code == 200
            assert delivered.wait(1)
            deadline = time.monotonic() + 1
            while client.get("/api/usage/export").json()["dropped"] == 0:
                assert time.monotonic() < deadline, "failed export was not reflected in status"
                time.sleep(0.01)
            assert client.get("/api/usage/export").json()["dropped"] == 1
        finally:
            client.delete(f"/api/servers/{server['id']}")


def test_export_contains_only_successfully_persisted_route_and_loss_counts(monkeypatch):
    monkeypatch.setattr(store, "QUEUE_SIZE", 1)
    delivered = threading.Event()
    received = []

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"jsonrpc":"2.0","id":1,"result":{"content":[]}}'

    async def receive(request):
        if request.url.host == "bridge":
            return httpx.Response(200, headers={"content-type": "application/json"}, stream=Body())
        received.append(await request.aread())
        delivered.set()
        return httpx.Response(204)

    with TestClient(app, headers=LOOPBACK) as client:
        server = create_server(client, name="persisted export", auth="none")
        app.state.supervisor.endpoint = lambda slug: ("bridge", 80)
        app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(receive))
        try:
            assert client.put("/api/usage/export", json={
                "url": "https://observer.example/usage",
            }).status_code == 200
            call = {
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "lookup", "arguments": {}},
            }
            assert client.post(f"/s/{server['slug']}/mcp", json=call).status_code == 200
            assert client.post(f"/s/{server['slug']}/mcp", json=call).status_code == 200
            report = client.get("/api/usage/outcomes", params={"server_id": server["id"]})
            assert report.status_code == 200
            assert report.json()["summary"][0]["counts"] == {
                "complete": 1,
                "dropped_call": 1,
            }
            assert delivered.wait(1)
            payload = json.loads(received[0])
            assert payload["counts"] == [
                {
                    "server_id": server["id"],
                    "route": "direct",
                    "tool": "lookup",
                    "counts": {"complete": 1},
                },
                {
                    "server_id": server["id"],
                    "route": "direct",
                    "tool": None,
                    "counts": {"dropped_call": 1},
                },
            ]
        finally:
            client.delete(f"/api/servers/{server['id']}")


def test_transfer_back_does_not_export_old_owner_generation():
    from test_ownership import _reset, _setup

    delivered = threading.Event()

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"jsonrpc":"2.0","id":1,"result":{"content":[]}}'

    async def receive(request):
        if request.url.host == "bridge":
            return httpx.Response(200, headers={"content-type": "application/json"}, stream=Body())
        delivered.set()
        return httpx.Response(204)

    with TestClient(app, headers=LOOPBACK) as client:
        server = create_server(client, name="transferred export", auth="none")
        try:
            admin, _, member_id = _setup(client)
            app.state.supervisor.endpoint = lambda slug: ("bridge", 80)
            app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(receive))
            assert client.put("/api/usage/export", headers=admin, json={
                "url": "https://observer.example/usage",
            }).status_code == 200
            call = {
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "lookup", "arguments": {}},
            }
            assert client.post(f"/s/{server['slug']}/mcp", json=call).status_code == 200
            assert client.patch(f"/api/servers/{server['id']}", headers=admin,
                                json={"owner_id": member_id}).status_code == 200
            assert client.patch(f"/api/servers/{server['id']}", headers=admin,
                                json={"owner_id": None}).status_code == 200
            report = client.get("/api/usage/outcomes", headers=admin,
                                params={"server_id": server["id"]})
            assert report.status_code == 200
            assert report.json()["summary"][0]["counts"] == {"complete": 1}
            assert not delivered.wait(0.5), "an earlier owner generation reached the destination"
        finally:
            _reset()
