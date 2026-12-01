"""The operator-configured public URL through normal Network settings and endpoint reads."""

import asyncio
import socket
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Event

import httpx
import pytest
from app import db
from app.config import get_settings
from app.main import create_app
from conftest import LOOPBACK
from fastapi.testclient import TestClient

ADMIN = {**LOOPBACK, "authorization": "Bearer public-url-fixture"}


@pytest.fixture
def instance(monkeypatch, tmp_path):
    monkeypatch.setenv("MCPE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MCPE_PUBLIC_BASE_URL", "http://seed.example/site/")
    monkeypatch.setenv("MCPE_ADMIN_TOKEN", "public-url-fixture")
    monkeypatch.setattr(db, "_engine", None)
    get_settings.cache_clear()
    try:
        yield lambda: TestClient(create_app(), headers=ADMIN)
    finally:
        get_settings.cache_clear()


def offline_https(monkeypatch, handler, addresses=("8.8.8.8",)):
    async def dns(*args, **kwargs):
        return [
            (socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))
            for ip in addresses
        ]

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", dns)
    monkeypatch.setattr(
        httpx.AsyncHTTPTransport, "handle_async_request", lambda _, req: transport.handle_async_request(req)
    )


def test_seed_edit_and_clear_change_the_advertised_endpoint_without_a_restart(instance):
    with instance() as client:
        assert client.get("/api/settings").json()["public_base_url"] == "http://seed.example/site"
        created = client.post("/api/servers", json={"name": "Archive", "command": "echo"}).json()
        path = "/api/servers/" + created["id"]
        assert created["urls"]["mcp"] == "http://seed.example/site/s/archive/mcp"
        saved = client.patch(
            "/api/settings",
            json={"public_base_url": "http://replacement.example/prefix/"},
        )
        assert saved.status_code == 200, saved.text
        group = client.put("/api/groups/docs", json={"members": [created["id"]]})
        assert group.json()["url"] == "http://replacement.example/prefix/g/docs/mcp"
        assert saved.json()["oidc_redirect_uri"] == "http://replacement.example/prefix/api/auth/oidc/callback"
        assert client.get(path).json()["urls"]["mcp"] == "http://replacement.example/prefix/s/archive/mcp"
        assert client.get("/api/settings", headers={"host": "replacement.example"}).status_code == 200
        assert client.get("/api/settings", headers={"host": "seed.example"}).status_code == 403
        assert client.patch("/api/settings", json={"public_base_url": ""}).json()["public_base_url"] == ""
        assert client.get(path).json()["urls"]["mcp"] == "http://127.0.0.1/s/archive/mcp"
    with instance() as restarted:
        assert restarted.get("/api/settings").json()["public_base_url"] == ""
        assert restarted.get(path).json()["urls"]["mcp"] == "http://127.0.0.1/s/archive/mcp"
        assert restarted.get("/api/settings", headers={"host": "seed.example"}).status_code == 403


def test_save_checks_this_installation_over_https_and_keeps_the_evidence(instance, monkeypatch):
    with instance() as client:
        # An isolated HTTPS transport routes the request back through this instance's
        # actual public liveness endpoint. No external connection is made.
        calls = []

        async def send(request):
            calls.append(request)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=client.app)) as proxy:
                return await proxy.get("https://edge.example/api/health", headers=request.headers)

        offline_https(monkeypatch, send)
        saved = client.patch("/api/settings", json={"public_base_url": "https://edge.example/office"}).json()
        check = saved["public_url_check"]
        assert check["status"] == "reachable"
        assert datetime.fromisoformat(check["checked_at"]).tzinfo
        assert client.get("/api/settings").json()["public_url_check"] == check
        assert len(calls) == 1
        assert calls[0].url.path == "/office/api/health"
        assert calls[0].headers["host"] == "edge.example"
        assert not any(name in calls[0].headers for name in ("authorization", "cookie"))
        assert (
            client.patch("/api/settings", json={"public_base_url": "http://edge.example"}).json()[
                "public_url_check"
            ]["status"]
            == "not_https"
        )
        assert len(calls) == 1


def test_server_detail_shows_the_last_check_for_the_advertised_url(instance):
    with instance() as client:
        created = client.post("/api/servers", json={"name": "Docs", "command": "echo"}).json()
        path = "/api/servers/" + created["id"]
        result = client.patch("/api/settings", json={"public_base_url": "http://docs.example"})
        detail = client.get(path).json()
        assert detail["public_url_check"] == result.json()["public_url_check"]
        assert detail["public_url_check"]["status"] == "not_https"
        assert detail["urls"]["mcp"] == "http://docs.example/s/docs/mcp"
        client.patch("/api/settings", json={"public_base_url": ""}).raise_for_status()
        assert client.get(path).json()["public_url_check"] is None


@pytest.mark.parametrize("recheck", [False, True], ids=["save", "recheck"])
def test_late_https_response_cannot_replace_a_clear(instance, monkeypatch, recheck):
    started, release, hold = Event(), Event(), Event()

    async def send(request):
        if hold.is_set():
            started.set()
            assert await asyncio.to_thread(release.wait, 4)
        return httpx.Response(200, json={"status": "ok"})

    offline_https(monkeypatch, send)
    with instance() as client, ThreadPoolExecutor(max_workers=1) as pool:
        setting = {"public_base_url": "https://first.example"}
        if recheck:
            client.patch("/api/settings", json=setting).raise_for_status()
        hold.set()
        if recheck:
            first = pool.submit(client.post, "/api/settings/public-url/check")
        else:
            first = pool.submit(client.patch, "/api/settings", json=setting)
        try:
            assert started.wait(3)
            later = client.patch("/api/settings", json={"public_base_url": ""}).json()
            assert later["public_url_check"] is None
        finally:
            release.set()
        assert first.result().json()["public_url_check"] is None
        assert client.get("/api/settings").json()["public_base_url"] == ""


def test_dual_stack_public_url_can_reach_this_instance_on_ipv4(instance, monkeypatch):
    with instance() as client:

        async def send(request):
            if ":" in request.url.host:
                raise httpx.ConnectError("IPv6 route unavailable", request=request)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=client.app)) as proxy:
                return await proxy.get("https://dual.example/api/health", headers=request.headers)

        offline_https(monkeypatch, send, ("2606:4700:4700::1111", "8.8.8.8"))
        saved = client.patch("/api/settings", json={"public_base_url": "https://dual.example"}).json()
        assert saved["public_url_check"]["status"] == "reachable"


def test_first_boot_without_seed_keeps_its_blank_setting(instance, monkeypatch):
    monkeypatch.delenv("MCPE_PUBLIC_BASE_URL")
    with instance() as client:
        assert client.get("/api/settings").json()["public_base_url"] == ""
        refused = client.patch(
            "/api/settings", headers={"authorization": ""}, json={"public_base_url": "http://example.test"}
        )
        assert refused.status_code == 400
        assert client.get("/api/settings").json()["public_base_url"] == ""
    monkeypatch.setenv("MCPE_PUBLIC_BASE_URL", "http://later.example")
    get_settings.cache_clear()
    with instance() as restarted:
        assert restarted.get("/api/settings").json()["public_base_url"] == ""


def test_legacy_service_alias_seeds_on_upgrade_and_reports_http(instance, monkeypatch):
    monkeypatch.setenv("MCPE_PUBLIC_BASE_URL", "http://mcp_gateway:8080")
    with instance() as client:
        assert client.get("/api/settings").json()["public_base_url"] == "http://mcp_gateway:8080"
        check = client.post("/api/settings/public-url/check").json()["public_url_check"]
        assert check["url"] == "http://mcp_gateway:8080" and check["status"] == "not_https"
