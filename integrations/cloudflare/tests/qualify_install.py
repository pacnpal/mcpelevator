"""Run with the host pytest environment. The packed worker talks to an offline API fixture."""

import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from app.config import get_settings
from app.main import create_app
from app.plugins import worker
from conftest import LOOPBACK, mint_token
from cryptography.hazmat.primitives.asymmetric import rsa
from fake_cloud import CONFIG, HOST, FakeCloud
from fastapi.testclient import TestClient
from test_groups import _INIT_PARAMS

PLUGIN = Path(__file__).resolve().parents[1]
ROOT = PLUGIN.parents[1]
API = "/api/settings/plugins"
PACKAGE = API + "/org.mcpelevator/cloudflare"
CONTROL = PACKAGE + "/controller"


def fixture_worker(tmp_path, monkeypatch, cloud):
    class Handler(BaseHTTPRequestHandler):
        def request_api(self):
            try:
                url = urlsplit(self.path)
                params = {k: v[0] for k, v in parse_qs(url.query).items()}
                assert self.headers.get("authorization") == "Bearer installer-fixture"
                if "page" in params:
                    data = cloud.listing(url.path, **params)
                else:
                    raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                    data = cloud.call(
                        self.command, url.path, json.loads(raw) if raw else None
                    )
                payload = json.dumps(
                    {"success": True, "result": data, "result_info": {"total_pages": 1}}
                ).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(payload)
            except (AssertionError, KeyError, TypeError, ValueError):
                self.send_error(500)

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = request_api

        def log_message(self, *args):
            pass

    api = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=api.serve_forever, daemon=True)
    thread.start()
    # Override only the test worker's network transport. The mount, digest, SDK
    # handshake, provider client, HTTP request bodies and subprocess are real.
    shim = tmp_path / "worker-python"
    replacement = f"""import urllib.request as u
normal = u.OpenerDirector.open
def local(self, request, *args, **kwargs):
    prefix = 'https://api.cloudflare.com/client/v4'
    assert request.full_url.startswith(prefix + '/')
    request.full_url = 'http://127.0.0.1:{api.server_port}' + request.full_url[len(prefix):]
    return normal(self, request, *args, **kwargs)
u.OpenerDirector.open = local
"""
    shim.write_text(
        f"#!{sys.executable}\nimport os, sys\nargs = sys.argv[1:]\nargs[-1] = {replacement!r} + args[-1]\nos.execv({sys.executable!r}, [{sys.executable!r}, *args])\n"
    )
    shim.chmod(0o700)
    monkeypatch.setattr(worker, "sys", SimpleNamespace(executable=str(shim)))
    return api


@pytest.mark.parametrize("account_oauth", [False, True], ids=["api-token", "account-oauth"])
def test_clean_install_same_bridge_and_removal(tmp_path, monkeypatch, account_oauth):
    monkeypatch.setattr("app.db._engine", None)
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path)
    folder = tmp_path / "plugins" / "org.mcpelevator"
    folder.mkdir(parents=True)
    bundle = folder / "cloudflare.json"
    sdk = Path(os.environ["MCPE_AUTHOR_CLI"])
    bundle.write_bytes(
        subprocess.check_output(
            [sdk, "pack-blueprint", PLUGIN / "manifest.json", PLUGIN / "plugin.py"]
        )
    )
    cloud = FakeCloud()
    api = fixture_worker(tmp_path, monkeypatch, cloud)
    try:
        exercise(tmp_path, monkeypatch, bundle, cloud, account_oauth)
    finally:
        api.shutdown()
        api.server_close()


def exercise(tmp_path, monkeypatch, bundle, cloud, account_oauth):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    issuer = "https://" + CONFIG["team"]

    def signing_key(url, token):
        assert url == issuer + "/cdn-cgi/access/certs"
        return key.public_key()

    monkeypatch.setattr("app.auth.jwks.signing_key", signing_key)
    public = {"host": HOST, "accept": "application/json, text/event-stream"}
    app = create_app()
    with TestClient(app, headers=LOOPBACK) as client:

        def command(action, body=None):
            return (
                client.post(CONTROL + "/" + action, json=body or {})
                .raise_for_status()
                .json()
            )

        (item,) = client.get(API).raise_for_status().json()
        assert not item["enabled"] and item["controller"]
        pin = {k: item[k] for k in ("digest", "grants")}
        client.put(PACKAGE + "/approval", json=pin).raise_for_status()
        server = (
            client.post(
                "/api/servers",
                json={
                    "name": "example",
                    "runner": "command",
                    "command": sys.executable,
                    "args": [str(ROOT / "backend/tests/policy_stdio_fixture.py")],
                    "env": {"POLICY_TEST_DIR": str(tmp_path)},
                    "enabled": True,
                    "auth_provider": "none",
                },
            )
            .raise_for_status()
            .json()
        )
        client.put(
            "/api/groups/lab", json={"members": [server["id"]]}
        ).raise_for_status()
        group = next(
            k
            for k in client.get(CONTROL).json()["registry"]
            if k.startswith("group:lab:")
        )
        settings = {
            "hostname": HOST,
            "config": {
                **CONFIG,
                "newToken": "test worker",
                "singleHeader": "X-Machine-Credentials",
            },
            "targets": {server["id"]: "both", group: "both"},
            "credentials": {} if account_oauth else {"apiToken": "installer-fixture"},
        }
        saved = client.put(CONTROL, json=settings).raise_for_status().json()
        assert "installer-fixture" not in json.dumps(saved)
        if account_oauth:
            from app.auth.oidc import pkce_challenge
            from app.plugins import controller_oauth

            def authorize():
                return client.post(
                    CONTROL + "/oauth/start", headers={"origin": "http://127.0.0.1"},
                    json={"revision": saved["revision"], "clientId": "fixture-client",
                          "optionalScopes": ["dns.write", "access-service-token.write"]},
                ).raise_for_status().json()

            attempt = authorize()
            mixed = {"state": attempt["state"], "code": "wrong-provider", "issuer": "https://other.example"}
            assert client.post(CONTROL + "/oauth/finish", json=mixed).status_code == 400
            start = authorize()
            url = urlsplit(start["url"])
            params = parse_qs(url.query)
            assert (url.scheme, url.netloc, url.path) == ("https", "dash.cloudflare.com", "/oauth2/auth")
            assert params["redirect_uri"] == ["http://127.0.0.1/settings/plugin-oauth"]
            assert params["state"] == [start["state"]] and params["response_mode"] == ["fragment"]
            assert params["code_challenge_method"] == ["S256"] and "offline_access" in params["scope"][0].split()
            grants = []

            def token_endpoint(req):
                assert str(req.url) == "https://dash.cloudflare.com/oauth2/token" and req.method == "POST"
                data = parse_qs(req.content.decode())
                assert data["client_id"] == ["fixture-client"] and "client_secret" not in data
                grant = data["grant_type"][0]
                grants.append(grant)
                if grant == "authorization_code":
                    assert data["code"] == ["fixture-code"] and data["redirect_uri"] == params["redirect_uri"]
                    assert pkce_challenge(data["code_verifier"][0]) == params["code_challenge"][0]
                    return httpx.Response(200, json={"access_token": "expired-fixture", "token_type": "Bearer",
                                          "refresh_token": "first-private-refresh", "expires_in": 1})
                assert grant == "refresh_token" and data["refresh_token"] == ["first-private-refresh"]
                return httpx.Response(200, json={"access_token": "installer-fixture", "token_type": "Bearer",
                                      "refresh_token": "rotated-private-refresh", "expires_in": 3600})

            mock = httpx.MockTransport(token_endpoint)
            monkeypatch.setattr(controller_oauth, "httpx", SimpleNamespace(
                AsyncClient=lambda **kwargs: httpx.AsyncClient(transport=mock, **kwargs)))
            finish = {"state": start["state"], "code": "fixture-code", "issuer": "https://dash.cloudflare.com"}
            assert client.post(CONTROL + "/oauth/finish", json={**finish, "state": "a"*43}).status_code == 409
            assert client.post(CONTROL + "/oauth/finish", json=finish).raise_for_status().json() == {"connected": True}
            assert client.post(CONTROL + "/oauth/finish", json=finish).status_code == 409
        assert command("discover")["choices"]["tunnel"]
        if account_oauth:
            assert grants == ["authorization_code", "refresh_token"]
            status = client.get(CONTROL).json()
            assert status["oauthConnected"] is True and "apiToken" not in status["bound"]
            for entry in ("rotated-private-refresh", "first-private-refresh", "installer-fixture"):
                assert entry not in json.dumps(status)
                assert entry.encode() not in (tmp_path / "mcpelevator.db").read_bytes()
        plan = command("preview")
        assert plan["review"] and not cloud.writes
        status = plan
        for _ in range(32):
            if status.get("review"):
                status = command("approve", {"approval": status["review"]})
            else:
                status = command("sync")
            if status["status"] == "ready":
                break
            assert status["status"] in ("progress", "review", "pending"), status[
                "message"
            ]
        assert status["status"] == "ready"
        assert "fixture-secret" not in json.dumps(status)
        output_path = CONTROL + "/outputs/" + status["outputs"][0]
        output = client.post(output_path).raise_for_status()
        assert output.headers["cache-control"] == "no-store"
        machine = json.loads(output.json()["value"])
        assert client.post(output_path).status_code == 404

        def assertion(path, signer=key, **changes):
            audience = next(
                a["aud"]
                for a in cloud.collections[
                    "/accounts/" + CONFIG["account"] + "/access/apps"
                ].values()
                if a["domain"] == HOST + path
            )
            now = int(time.time())
            claims = {
                "aud": [audience],
                "iss": issuer,
                "iat": now,
                "exp": now + 120,
                "type": "app",
                "email": "admin@example.test",
            }
            return jwt.encode({**claims, **changes}, signer, algorithm="RS256")

        def rpc(path, headers, method="initialize", params=_INIT_PARAMS):
            return client.post(
                path,
                headers={**public, **headers},
                json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
            )

        def ping(path, headers, prefix=""):
            init = rpc(path, headers)
            assert init.status_code == 200, init.text
            reply = rpc(
                path,
                {**headers, "mcp-session-id": init.headers["mcp-session-id"]},
                "tools/call",
                {"name": prefix + "ping", "arguments": {}},
            )
            assert reply.status_code == 200 and "pong" in reply.text, reply.text

        native, alias = "/s/example/mcp", "/access/s/example/mcp"
        oauth = {"cf-access-jwt-assertion": assertion(alias)}
        bearer = {"authorization": "Bearer " + mint_token(server["id"])}
        unit = app.state.supervisor.unit(server["id"])
        deadline = time.monotonic() + 50
        while (
            not app.state.supervisor.endpoint("example") and time.monotonic() < deadline
        ):
            time.sleep(0.1)
        assert unit.pid, list(unit.logs.snapshot())
        pid = unit.pid
        ping(native, bearer)
        ping(alias, oauth)
        ping(
            alias,
            {
                "cf-access-jwt-assertion": assertion(
                    alias, email=None, common_name=machine["client_id"]
                )
            },
        )
        assert unit.pid == pid and len(app.state.supervisor.units) == 1
        for changes in (
            {"exp": 1},
            {"nbf": time.time() + 600},
            {"aud": "different"},
            {"iss": "https://other.example"},
            {"type": "org"},
            {"email": "denied@example.test"},
        ):
            assert (
                rpc(
                    alias, {"cf-access-jwt-assertion": assertion(alias, **changes)}
                ).status_code
                == 401
            )
        other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        assert (
            rpc(
                alias, {"cf-access-jwt-assertion": assertion(alias, signer=other)}
            ).status_code
            == 401
        )
        assert rpc(native, oauth).status_code == 401
        assert rpc(alias, bearer).status_code == 401
        assert (
            rpc(
                native, {"authorization": "Bearer " + mint_token("elsewhere")}
            ).status_code
            == 403
        )
        assert (
            rpc(alias, {**oauth, "origin": "https://foreign.example"}).status_code
            == 403
        )
        assert client.get("/api/settings", headers=public).status_code == 404
        ga = "/access/g/lab/mcp"
        assert rpc(ga, oauth).status_code == 401
        ping(
            "/g/lab/mcp",
            {"authorization": "Bearer " + mint_token("group:lab")},
            "example_",
        )
        ping(ga, {"cf-access-jwt-assertion": assertion(ga)}, "example_")
        assert "installer-fixture" not in (
            tmp_path / "mcpelevator.db"
        ).read_bytes().decode("latin1")
    before = len(cloud.writes)
    with TestClient(create_app(), headers=LOOPBACK) as client:
        assert client.post(CONTROL + "/sync", json={}).json()["status"] == "ready"
        assert len(cloud.writes) == before
        if account_oauth:
            from app.db import get_engine
            from app.plugins import controllers, controller_oauth
            from sqlmodel import Session

            # Force renewal after restart and simulate provider-side revocation.
            with Session(get_engine()) as session:
                row = controllers.read(session, "org.mcpelevator/cloudflare")
                from app import sealed
                grant = json.loads(sealed.unseal(row["oauthGrant"]))
                assert grant["refresh"] == "rotated-private-refresh"
                grant["expires"] = 0
                controller_oauth.seal_grant(row, grant)
                controllers.store(session, "org.mcpelevator/cloudflare", row)

            def rejected(req):
                assert parse_qs(req.content.decode())["refresh_token"] == ["rotated-private-refresh"]
                return httpx.Response(400, json={"error": "invalid_grant"})
            monkeypatch.setattr(controller_oauth, "httpx", SimpleNamespace(
                AsyncClient=lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(rejected), **kw)))
            blocked = client.post(CONTROL + "/sync", json={}).raise_for_status().json()
            assert blocked["status"] == "blocked" and not blocked["oauthConnected"]
            assert client.post(native, headers={**public, **bearer}).status_code != 200
            assert client.post(CONTROL + "/discover", json={}).json()["status"] == "blocked"
            settings["revision"] = blocked["revision"]
            settings["credentials"] = {"apiToken": "installer-fixture"}
            client.put(CONTROL, json=settings).raise_for_status()
            restored = client.post(CONTROL + "/sync", json={}).raise_for_status().json()
            assert restored["status"] == "ready" and not restored["oauthConnected"]
        original = bundle.read_bytes()
        bundle.write_bytes(original + b" ")
        assert client.post(native, headers={**public, **bearer}).status_code in (404, 409, 503)
        assert client.post(CONTROL + "/sync", json={}).status_code == 409
        bundle.write_bytes(original)
        monkeypatch.setattr(get_settings(), "plugin_recovery", True)
        assert client.post(alias, headers={**public, **oauth}).status_code == 404
        monkeypatch.setattr(get_settings(), "plugin_recovery", False)
        client.delete(PACKAGE + "/approval").raise_for_status()
        assert client.post(native, headers={**public, **bearer}).status_code in (
            404,
            409,
        )
        bundle.unlink()
        assert client.post(alias, headers={**public, **oauth}).status_code in (404, 409)
        client.delete(CONTROL).raise_for_status()
        assert client.get("/api/settings", headers=public).status_code == 404
        assert client.get("/api/servers").status_code == 200
