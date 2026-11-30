"""Exercise the shipped dashboard against the installed package and a simulated OAuth provider."""

import json
import os
import shutil
import socket
import subprocess
import threading
import time
from html import escape
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import uvicorn
from app.config import get_settings
from app.main import create_app
from app.plugins import controller_oauth
from playwright.sync_api import sync_playwright

PLUGIN = Path(__file__).resolve().parents[1]


def test_dashboard_account_consent(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr("app.db._engine", None)
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "frontend_dir", PLUGIN.parents[1] / "frontend/build")
    folder = tmp_path / "plugins/org.mcpelevator"
    folder.mkdir(parents=True)
    bundle = subprocess.check_output([os.environ["MCPE_AUTHOR_CLI"], "pack-blueprint",
                                      PLUGIN / "manifest.json", PLUGIN / "plugin.py"])
    (folder / "cloudflare.json").write_bytes(bundle)
    profile = json.loads(bundle)["contributes"][0]["oauth"]

    def exchange(req):
        assert str(req.url) == profile["token"]
        fields = parse_qs(req.content.decode())
        assert fields["code"] == ["browser-code"] and fields["client_id"] == ["browser-client"]
        assert "code_verifier" in fields
        return httpx.Response(200, json={"token_type": "Bearer", "access_token": "test-access",
                                        "refresh_token": "test-refresh", "expires_in": 3600})

    mock = httpx.MockTransport(exchange)
    monkeypatch.setattr(controller_oauth, "httpx", SimpleNamespace(
        AsyncClient=lambda **kwargs: httpx.AsyncClient(transport=mock, **kwargs)))
    server = uvicorn.Server(uvicorn.Config(create_app(), log_level="warning", access_log=False))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 30
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.05)
            assert server.started
            api = "/api/settings/plugins"
            control = api + "/org.mcpelevator/cloudflare"
            with httpx.Client(base_url=origin, trust_env=False) as client:
                item, = client.get(api).raise_for_status().json()
                client.put(control + "/approval",
                           json={k: item[k] for k in ("digest", "grants")}).raise_for_status()
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(executable_path=shutil.which("google-chrome") or None)
                    page = browser.new_page()

                    def consent(route):
                        query = parse_qs(urlsplit(route.request.url).query)
                        assert query["response_mode"] == ["fragment"] and query["code_challenge_method"] == ["S256"]
                        assert query["redirect_uri"] == [origin + "/settings/plugin-oauth"]
                        fragment = urlencode({"state": query["state"][0], "code": "browser-code", "iss": profile["issuer"]})
                        callback = escape(query["redirect_uri"][0] + "#" + fragment, quote=True)
                        route.fulfill(content_type="text/html", body=f'<a href="{callback}">Approve test account</a>')

                    page.route(profile["authorize"] + "**", consent)
                    page.goto(origin + "/settings?tab=runtime")
                    page.get_by_role("button", name="Manage integration").click()
                    page.get_by_label("Public hostname").fill("published.example.test")
                    page.get_by_label("OAuth client ID").fill("browser-client")
                    page.get_by_role("button", name="Connect with Cloudflare").click()
                    page.get_by_text("Approve test account").click()
                    page.get_by_text("Account connected. The integration will synchronize automatically.").wait_for()
                    assert "#" not in page.url and "?" not in page.url
                    assert client.get(control + "/controller").json()["oauthConnected"]
                    browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=10)
