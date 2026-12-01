"""The /api control plane is guarded by the Host/Origin allowlist in expose mode.

Per-request bearer auth on /api is a deferred v1 item; this proves the partial
hardening: when ``bind_mode=expose`` an off-allowlist Host cannot reach /api,
while allowlisted hosts and loopback can (the SPA is served same-origin).
"""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlmodel import Session

from app.db import get_engine
from app.main import app
from app.registry import settings as runtime_settings


def test_api_allowlist_enforced_in_expose_mode():
    with TestClient(app) as client:
        try:
            with Session(get_engine()) as s:
                runtime_settings.write(
                    s, {"bind_mode": "expose", "allowed_hosts": ["mcp.example.com"]}
                )
            assert client.get("/api/health", headers={"host": "evil.com"}).status_code == 403
            assert client.get("/api/health", headers={"host": "mcp.example.com"}).status_code == 200
            assert client.get("/api/health", headers={"host": "127.0.0.1"}).status_code == 200
        finally:
            with Session(get_engine()) as s:
                runtime_settings.write(s, {"bind_mode": "local", "allowed_hosts": []})


def test_api_loopback_only_in_local_mode():
    """Local mode still rejects a non-loopback Host (DNS-rebinding defense); only
    loopback — the sole legitimate way to reach a local deployment — passes."""
    with TestClient(app) as client:
        with Session(get_engine()) as s:
            runtime_settings.write(s, {"bind_mode": "local", "allowed_hosts": []})
        assert client.get("/api/health", headers={"host": "evil.example"}).status_code == 403
        assert client.get("/api/health", headers={"host": "127.0.0.1"}).status_code == 200
        assert client.get("/api/health", headers={"host": "localhost:8080"}).status_code == 200


def test_api_rejects_spoofed_loopback_host_from_remote_client():
    """P1 fix: an off-host client (e.g. a Docker 0.0.0.0 bind reachable from the
    LAN) must not pass the guard by sending Host: localhost. Loopback Hosts are
    trusted only when the peer actually connects from loopback."""
    with TestClient(app, client=("203.0.113.5", 9999)) as client:  # non-loopback peer
        with Session(get_engine()) as s:
            runtime_settings.write(s, {"bind_mode": "local", "allowed_hosts": []})
        for spoof in ("localhost", "127.0.0.1", "[::1]:8080"):
            r = client.get("/api/health", headers={"host": spoof})
            assert r.status_code == 403, (spoof, r.status_code)


def test_summary_exposes_effective_auth():
    """The card snippets need the effective auth, so the summary resolves
    `inherit` to the global default and reports `none`/`bearer`/`oauth`."""
    with TestClient(app) as client:
        h = {"host": "127.0.0.1"}
        created: list[str] = []
        try:
            r = client.post(
                "/api/servers", json={"name": "b", "command": "echo", "auth_provider": "bearer"}, headers=h
            )
            assert r.status_code == 201, r.text
            created.append(r.json()["id"])
            assert r.json()["auth"] == "bearer"
            r2 = client.post(
                "/api/servers", json={"name": "n", "command": "echo", "auth_provider": "none"}, headers=h
            )
            created.append(r2.json()["id"])
            assert r2.json()["auth"] == "none"
            r3 = client.post(
                "/api/servers", json={"name": "o", "command": "echo", "auth_provider": "oauth"}, headers=h
            )
            created.append(r3.json()["id"])
            assert r3.json()["auth"] == "oauth"
        finally:
            for sid in created:
                client.delete(f"/api/servers/{sid}", headers=h)


def test_summary_normalizes_legacy_auth_provider():
    """A legacy row with a non-canonical auth_provider (the old schema accepted any
    str) must not 500 GET /api/servers — the effective auth is coerced to the Literal."""
    from sqlalchemy import text

    with TestClient(app) as client:
        h = {"host": "127.0.0.1"}
        sid = client.post(
            "/api/servers", json={"name": "lg", "command": "echo", "auth_provider": "bearer"}, headers=h
        ).json()["id"]
        try:
            with Session(get_engine()) as s:  # simulate a legacy value the old str schema allowed
                s.execute(text("UPDATE server SET auth_provider='Bearer' WHERE id=:i"), {"i": sid})
                s.commit()
            listing = client.get("/api/servers", headers=h)
            assert listing.status_code == 200, listing.text
            row = next(x for x in listing.json() if x["id"] == sid)
            assert row["auth"] == "bearer"  # "Bearer" coerced, no response-validation 500
        finally:
            client.delete(f"/api/servers/{sid}", headers=h)


def test_create_server_rejects_unknown_auth_provider():
    """A malformed auth_provider (trailing space / wrong case / unknown) is rejected
    at the API boundary (422), not stored and later failed-closed at request time."""
    with TestClient(app) as client:
        for bad in ("bearer ", "Bearer", "basic"):
            r = client.post(
                "/api/servers",
                json={"name": "x", "command": "echo", "auth_provider": bad},
                headers={"host": "127.0.0.1"},
            )
            assert r.status_code == 422, (bad, r.status_code, r.text)


def test_api_trusts_env_allowed_hosts(monkeypatch):
    """MCPE_ALLOWED_HOSTS declares extra trusted origins, honoured even in local mode
    (like the public host) so a headless box can name its origin via env without UI."""
    from types import SimpleNamespace

    from app.auth import middleware

    monkeypatch.setattr(
        middleware,
        "get_settings",
        lambda: SimpleNamespace(
            trusted_proxies="", public_host=None, extra_allowed_hosts=["mcp.example.com"]
        ),
    )
    with TestClient(app) as client:
        try:
            with Session(get_engine()) as s:
                runtime_settings.write(s, {"bind_mode": "local", "allowed_hosts": []})
            assert client.get("/api/health", headers={"host": "mcp.example.com"}).status_code == 200
            assert client.get("/api/health", headers={"host": "evil.com"}).status_code == 403
        finally:
            with Session(get_engine()) as s:
                runtime_settings.write(s, {"bind_mode": "local", "allowed_hosts": []})


def test_api_trusts_docker_gateway_when_configured(monkeypatch):
    """With MCPE_TRUSTED_PROXIES = the compose gateway /32, a request forwarded by
    that gateway may use Host: localhost (a fresh `docker compose up` reaching the
    loopback-published port), but a sibling container on the same network cannot."""
    from types import SimpleNamespace

    from app.auth import middleware

    public = middleware.get_settings().public_host
    monkeypatch.setattr(
        middleware,
        "get_settings",
        lambda: SimpleNamespace(
            trusted_proxies="172.20.0.1/32",
            public_host=public,
            extra_allowed_hosts=[],
            trust_docker_host=False,
        ),
    )
    with TestClient(app, client=("172.20.0.1", 5000)) as gateway:  # the gateway -> trusted
        with Session(get_engine()) as s:
            runtime_settings.write(s, {"bind_mode": "local", "allowed_hosts": []})
        assert gateway.get("/api/health", headers={"host": "localhost"}).status_code == 200
    with TestClient(app, client=("172.20.0.5", 5000)) as sibling:  # a sibling container
        assert sibling.get("/api/health", headers={"host": "localhost"}).status_code == 403


def test_create_token_rejects_unknown_scope():
    """A token scope must be 'all' or an existing server id; a dangling id is a 400."""
    with TestClient(app) as client:
        r = client.post(
            "/api/tokens",
            json={"name": "t", "scope": "no-such-server"},
            headers={"host": "127.0.0.1"},
        )
        assert r.status_code == 400, r.text


def test_create_token_rejects_explicitly_blank_scope():
    """An explicitly blank/whitespace scope is rejected, not silently widened to
    'all' — scope is the access boundary. (Omitting it still defaults to 'all'.)"""
    with TestClient(app) as client:
        for blank in ("", "   "):
            r = client.post(
                "/api/tokens",
                json={"name": "t", "scope": blank},
                headers={"host": "127.0.0.1"},
            )
            assert r.status_code == 400, (repr(blank), r.status_code, r.text)


def test_create_token_scope_defaults_to_all_and_echoes_server_scope():
    """Omitted scope defaults to 'all'; a valid server id round-trips through both
    the create response and the list endpoint."""
    with TestClient(app) as client:
        host = {"host": "127.0.0.1"}

        unscoped = client.post("/api/tokens", json={"name": "global"}, headers=host)
        assert unscoped.status_code == 201, unscoped.text
        assert unscoped.json().get("scope") == "all"

        server = client.post(
            "/api/servers", json={"name": "scoped-target", "command": "echo"}, headers=host
        ).json()
        scoped = client.post(
            "/api/tokens", json={"name": "scoped", "scope": server["id"]}, headers=host
        )
        assert scoped.status_code == 201, scoped.text
        assert scoped.json().get("scope") == server["id"]

        listed = {t["id"]: t for t in client.get("/api/tokens", headers=host).json()}
        assert listed[unscoped.json()["id"]]["scope"] == "all"
        assert listed[scoped.json()["id"]]["scope"] == server["id"]

        # cleanup so the shared test DB doesn't accumulate rows across tests
        client.delete(f"/api/tokens/{unscoped.json()['id']}", headers=host)
        client.delete(f"/api/tokens/{scoped.json()['id']}", headers=host)
        client.delete(f"/api/servers/{server['id']}", headers=host)


def test_copy_urls_honor_forwarded_proto():
    """Behind an HTTPS-terminating proxy the app hop is plain http; the copyable URLs
    must still be https, or Claude web/mobile refuse the connector."""
    with TestClient(app) as client:
        h = {"host": "127.0.0.1"}
        a = client.post("/api/servers", json={"name": "Proto", "command": "echo"}, headers=h).json()
        try:
            plain = client.get(f"/api/servers/{a['id']}", headers=h).json()
            assert plain["urls"]["mcp"].startswith("http://127.0.0.1/")
            proxied = client.get(
                f"/api/servers/{a['id']}", headers={**h, "x-forwarded-proto": "https"}
            ).json()
            assert proxied["urls"]["mcp"].startswith("https://127.0.0.1/")
            listed = client.get("/api/servers", headers={**h, "x-forwarded-proto": "https"}).json()
            assert all(s["urls"]["mcp"].startswith("https://") for s in listed if s["urls"]["mcp"])
        finally:
            client.delete(f"/api/servers/{a['id']}", headers=h)


def test_patch_renames_slug_and_repoints_urls():
    """PATCH {slug} normalizes and re-points the server's public URLs; a conflicting
    or reserved slug is a 400."""
    with TestClient(app) as client:
        h = {"host": "127.0.0.1"}
        created: list[str] = []
        try:
            a = client.post("/api/servers", json={"name": "Memory", "command": "echo"}, headers=h).json()
            created.append(a["id"])
            assert a["slug"] == "memory"
            assert a["urls"]["mcp"].endswith("/s/memory/mcp")

            r = client.patch(f"/api/servers/{a['id']}", json={"slug": "My Brain!!"}, headers=h)
            assert r.status_code == 200, r.text
            assert r.json()["slug"] == "my-brain"
            assert r.json()["urls"]["mcp"].endswith("/s/my-brain/mcp")

            # a second server can't take a slug already in use
            b = client.post("/api/servers", json={"name": "Other", "command": "echo"}, headers=h).json()
            created.append(b["id"])
            conflict = client.patch(f"/api/servers/{b['id']}", json={"slug": "my-brain"}, headers=h)
            assert conflict.status_code == 400, conflict.text

            # reserved slugs are rejected too
            reserved = client.patch(f"/api/servers/{b['id']}", json={"slug": "summary"}, headers=h)
            assert reserved.status_code == 400, reserved.text
        finally:
            for sid in created:
                client.delete(f"/api/servers/{sid}", headers=h)


def test_clone_endpoint_creates_disabled_copy():
    """POST {id}/clone duplicates config into a new, disabled server with a fresh
    id + unique slug; a custom name is honoured."""
    with TestClient(app) as client:
        h = {"host": "127.0.0.1"}
        created: list[str] = []
        try:
            src = client.post(
                "/api/servers",
                json={"name": "Memory", "command": "echo", "args": ["-y", "pkg"], "auth_provider": "bearer"},
                headers=h,
            ).json()
            created.append(src["id"])

            r = client.post(f"/api/servers/{src['id']}/clone", headers=h)
            assert r.status_code == 201, r.text
            copy = r.json()
            created.append(copy["id"])
            assert copy["id"] != src["id"]
            assert copy["slug"] != src["slug"]
            assert copy["name"] == "Memory copy"
            assert copy["enabled"] is False
            assert copy["auth"] == "bearer"

            named = client.post(
                f"/api/servers/{src['id']}/clone", json={"name": "Memory staging"}, headers=h
            )
            assert named.status_code == 201, named.text
            created.append(named.json()["id"])
            assert named.json()["name"] == "Memory staging"
            assert named.json()["slug"] == "memory-staging"

            assert client.post("/api/servers/nope/clone", headers=h).status_code == 404
        finally:
            for sid in created:
                client.delete(f"/api/servers/{sid}", headers=h)


def test_base_url_prefers_request_host_for_copy_links(monkeypatch):
    """Copy-menu URLs use the host the client reached us on (so a LAN device gets LAN
    URLs), unless an operator-declared public URL is set, which always wins."""
    from types import SimpleNamespace

    from app.api import util as api_util

    def req(host: str | None, scheme: str = "http"):
        headers = {"host": host} if host is not None else {}
        return SimpleNamespace(headers=headers, url=SimpleNamespace(scheme=scheme))

    # No public URL: use the request Host (LAN address, port preserved).
    monkeypatch.setattr(api_util, "get_settings", lambda: SimpleNamespace(local_base_url="http://127.0.0.1:8080"))
    assert api_util.base_url(req("192.168.1.50:8080")) == "http://192.168.1.50:8080"
    # No Host header -> fall back to the derived settings URL.
    assert api_util.base_url(req(None)) == "http://127.0.0.1:8080"
    # A configured public URL always wins, regardless of the request Host.
    with Session(get_engine()) as session:
        try:
            runtime_settings.write(session, {"public_base_url": "https://mcp.example.com"})
            assert api_util.base_url(req("192.168.1.50:8080")) == "https://mcp.example.com"
        finally:
            runtime_settings.write(session, {"public_base_url": ""})
