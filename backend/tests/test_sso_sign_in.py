"""Signing in with SSO as an existing User (#268): authorization code + PKCE against a
fake identity provider, the Sign-in session cookie and its CSRF header, and where that
session counts (only /api, never /s, /g or /api/mcp)."""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, delete, select
from starlette.responses import JSONResponse

from conftest import LOOPBACK, create_server, mint_token
from fake_idp import CLIENT_ID, ISSUER, FakeIdP

from app.auth import oidc, sign_in
from app.db import get_engine, repo
from app.db.models import Server, Setting, SignInSession, Token, User
from app.main import app, create_app
from app.registry import settings as runtime_settings
from app.registry import service
from app.supervisor.supervisor import Supervisor
from app.util import new_id

_OIDC_KEYS = [k for k in runtime_settings.DEFAULTS if k.startswith("oidc_")]


async def _parked(self):  # keep the reconciler from dialing bridges TestClient never binds
    import asyncio

    await asyncio.Event().wait()


@pytest.fixture
def idp(monkeypatch):
    fake = FakeIdP()
    monkeypatch.setattr(oidc, "TRANSPORT", fake.transport)
    monkeypatch.setattr(oidc, "_DISCOVERY", {})
    monkeypatch.setattr(Supervisor, "run_forever", _parked)
    with Session(get_engine()) as s:
        runtime_settings.write(s, {
            "oidc_enabled": True, "oidc_discovery_url": ISSUER, "oidc_client_id": CLIENT_ID,
            "oidc_label": "Acme ID",
        })
    yield fake
    with Session(get_engine()) as s:
        for key in _OIDC_KEYS:
            row = s.get(Setting, key)
            if row is not None:
                s.delete(row)
        s.commit()
        runtime_settings.write(s, {
            "control_plane_auth": "auto", "bind_mode": "local", "public_base_url": "", "groups": {},
            "default_auth_provider": "none",
        })
        for model in (SignInSession, Token, User, Server):
            s.execute(delete(model))
        s.commit()


def _user(name: str, role: str = "member") -> str:
    with Session(get_engine()) as s:
        return repo.create_user(s, User(id=new_id(), name=name, role=role)).id


def _enforce() -> dict[str, str]:
    """Enforcement on; returns admin bearer headers (a legacy user-less control token)."""
    admin = mint_token("control")
    with Session(get_engine()) as s:
        runtime_settings.write(s, {"control_plane_auth": "always"})
    return {**LOOPBACK, "authorization": f"Bearer {admin}"}


def _start(client: TestClient, next_path: str = "/servers") -> httpx.Response:
    r = client.get(
        "/api/auth/oidc/login", params={"next": next_path}, headers=LOOPBACK, follow_redirects=False
    )
    assert r.status_code == 303, r.text
    return r


def _callback(client: TestClient, query: dict) -> httpx.Response:
    return client.get(
        "/api/auth/oidc/callback", params=query, headers=LOOPBACK, follow_redirects=False
    )


def _sign_in(client: TestClient, idp: FakeIdP, next_path: str = "/servers") -> httpx.Response:
    return _callback(client, idp.authorize(_start(client, next_path).headers["location"]))


def _reason(r: httpx.Response) -> str | None:
    assert r.status_code == 303
    url = urlsplit(r.headers["location"])
    assert url.path == "/login"
    return parse_qs(url.query).get("reason", [None])[0]


def _csrf(client: TestClient) -> str:
    csrf = client.get("/api/auth/status", headers=LOOPBACK).json()["csrf"]
    assert csrf
    return csrf


def _session_headers(client: TestClient) -> dict[str, str]:
    return {**LOOPBACK, "x-mcpe-csrf": _csrf(client)}


# ---- the flow -----------------------------------------------------------------


def test_sign_in_sets_the_cookie_and_lands_on_next(idp):
    _user("Ada@Example.com")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        _enforce()
        r = _sign_in(client, idp, "/server/abc?tab=logs")
        assert r.status_code == 303
        assert r.headers["location"] == "/server/abc?tab=logs"
        cookie = next(h for h in r.headers.get_list("set-cookie") if h.startswith("mcpe_session="))
        low = cookie.lower()
        assert "httponly" in low and "samesite=strict" in low and "path=/" in low

        status = client.get("/api/auth/status", headers=LOOPBACK).json()
        assert status["authenticated"] is True
        assert status["user"]["name"] == "Ada@Example.com"
        assert status["user"]["linked"] is True
        assert status["sso"] == {"enabled": True, "label": "Acme ID"}
        assert status["csrf"]
        assert client.get("/api/servers", headers=_session_headers(client)).status_code == 200


def test_an_https_base_gets_the_host_prefixed_secure_cookie(idp):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    https = {**LOOPBACK, "x-forwarded-proto": "https"}
    with TestClient(app) as client:
        start = client.get("/api/auth/oidc/login", headers=https, follow_redirects=False)
        query = idp.authorize(start.headers["location"])
        assert "https://127.0.0.1/api/auth/oidc/callback" in start.headers["location"].replace("%3A", ":").replace("%2F", "/")
        # The flow cookie is Secure here, so the test client won't send it back over http:
        # hand it over explicitly, as the browser would over https.
        flow = next(h for h in start.headers.get_list("set-cookie") if h.startswith("mcpe_oidc_"))
        name, _, rest = flow.partition("=")
        r = client.get(
            "/api/auth/oidc/callback", params=query,
            headers={**https, "cookie": f"{name}={rest.split(';')[0]}"}, follow_redirects=False,
        )
        cookie = next(h for h in r.headers.get_list("set-cookie") if h.startswith("__Host-mcpe_session="))
        assert "secure" in cookie.lower()


def test_next_must_be_a_same_origin_path(idp):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        for bad in ("https://evil.example/", "//evil.example", "/\\evil.example"):
            assert _sign_in(client, idp, bad).headers["location"] == "/"


def test_login_on_a_non_canonical_host_goes_to_the_public_base_first(idp, monkeypatch):
    with Session(get_engine()) as s:
        runtime_settings.write(s, {"public_base_url": "https://mcp.example.com"})
    with TestClient(app) as client:
        r = client.get(
            "/api/auth/oidc/login", params={"next": "/users"}, headers=LOOPBACK,
            follow_redirects=False,
        )
        assert r.status_code == 303
        assert r.headers["location"] == "https://mcp.example.com/api/auth/oidc/login?next=%2Fusers"


def test_two_tabs_signing_in_at_once_both_finish(idp):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        first = idp.authorize(_start(client, "/a").headers["location"])
        second = idp.authorize(_start(client, "/b").headers["location"])
        assert _callback(client, second).headers["location"] == "/b"
        assert _callback(client, first).headers["location"] == "/a"


def test_unknown_state_is_expired(idp):
    with TestClient(app) as client:
        assert _reason(_callback(client, {"code": "x", "state": "nope"})) == "expired"


def test_sso_off_refuses_login(idp):
    with Session(get_engine()) as s:
        runtime_settings.write(s, {"oidc_enabled": False})
    with TestClient(app) as client:
        r = client.get("/api/auth/oidc/login", headers=LOOPBACK, follow_redirects=False)
        assert _reason(r) == "sso_disabled"
        assert client.get("/api/auth/status", headers=LOOPBACK).json()["sso"] is None


def test_provider_error_maps_to_our_code(idp):
    with TestClient(app) as client:
        state = parse_qs(urlsplit(_start(client).headers["location"]).query)["state"][0]
        r = _callback(client, {"error": "access_denied", "state": state,
                               "error_description": "<script>"})
        assert _reason(r) == "provider_denied"
        assert "script" not in r.headers["location"]


@pytest.mark.parametrize(
    "spoil",
    ["bad_nonce", "wrong_audience", "hs256", "userinfo_sub", "wrong_iss_param", "expired_token"],
)
def test_an_id_token_that_fails_a_check_is_refused(idp, spoil):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        start = _start(client)
        query = idp.authorize(start.headers["location"])
        nonce = parse_qs(urlsplit(start.headers["location"]).query)["nonce"][0]
        if spoil == "bad_nonce":
            idp.id_token_override = idp.id_token("someone-elses-nonce")
        elif spoil == "wrong_audience":
            idp.id_token_override = idp.id_token(nonce, aud="another-client")
        elif spoil == "hs256":
            claims = jwt_claims(idp, nonce)
            idp.id_token_override = idp.sign(claims, alg="HS256", key="a-shared-secret-of-32-bytes!!!!!")
        elif spoil == "userinfo_sub":
            idp.userinfo = {"sub": "someone-else", "email": "ada@example.com"}
        elif spoil == "wrong_iss_param":
            query["iss"] = "https://other-idp.example.com"
        elif spoil == "expired_token":
            idp.id_token_override = idp.id_token(nonce, exp=1, iat=0)
        r = _callback(client, query)
        assert _reason(r) == "provider_rejected"
        assert not any("mcpe_session" in h for h in r.headers.get_list("set-cookie"))


def jwt_claims(idp: FakeIdP, nonce: str) -> dict:
    import time

    now = int(time.time())
    return {"iss": idp.issuer, "aud": idp.client_id, "sub": "sub-1", "iat": now,
            "exp": now + 300, "nonce": nonce, **idp.claims}


def test_matching_userinfo_is_merged(idp):
    _user("ada")
    with Session(get_engine()) as s:
        runtime_settings.write(s, {"oidc_identity_claim": "preferred_username"})
    idp.userinfo = {"sub": "sub-1", "preferred_username": "ada"}
    with TestClient(app) as client:
        assert _sign_in(client, idp).headers["location"] == "/servers"


def test_no_user_with_that_name_is_no_match(idp):
    idp.claims = {"email": "nobody@example.com"}
    with TestClient(app) as client:
        assert _reason(_sign_in(client, idp)) == "no_match"


def test_sign_in_matches_names_by_the_rule_cloudflare_access_shares(idp):
    """repo.match_user_by_name's rule, the one Cloudflare Access uses: trimmed and
    casefolded, so both paths agree on who a name is."""
    uid = _user(" Straße@Example.com")
    idp.claims = {"email": "strasse@example.com"}
    with TestClient(app) as client:
        _enforce()
        assert _sign_in(client, idp).status_code == 303
        assert client.get("/api/auth/status", headers=LOOPBACK).json()["user"]["id"] == uid


def test_two_users_with_the_same_name_is_ambiguous(idp):
    _user("ada@example.com")
    _user("ADA@example.com")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        assert _reason(_sign_in(client, idp)) == "ambiguous_match"


# ---- where the session counts ---------------------------------------------------


def test_the_cookie_without_the_csrf_header_is_refused(idp):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        _enforce()
        _sign_in(client, idp)
        assert client.get("/api/servers", headers=LOOPBACK).status_code == 401
        wrong = {**LOOPBACK, "x-mcpe-csrf": "0" * 64}
        assert client.get("/api/servers", headers=wrong).status_code == 401


def test_a_wrong_origin_is_refused_by_the_host_guard(idp):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        _enforce()
        _sign_in(client, idp)
        headers = {**_session_headers(client), "origin": "https://evil.example"}
        assert client.get("/api/servers", headers=headers).status_code == 403


def test_the_cookie_alone_opens_nothing_on_the_data_plane_or_the_control_mcp(idp):
    _user("ada@example.com", role="admin")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        admin = _enforce()
        with Session(get_engine()) as s:
            service.ensure_builtin(s)
            runtime_settings.write(s, {"default_auth_provider": "bearer", "groups": {"team": "*"}})
        srv = client.post(
            "/api/servers", json={"name": "px", "command": "echo", "auth_provider": "bearer"},
            headers=admin,
        ).json()
        _sign_in(client, idp)
        headers = {**_session_headers(client), "accept": "application/json, text/event-stream"}
        body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        for path in (f"/s/{srv['slug']}/mcp", "/g/team/mcp", "/api/mcp"):
            assert client.post(path, json=body, headers=headers).status_code == 401, path


def test_an_expired_session_is_refused(idp, monkeypatch):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        _enforce()
        _sign_in(client, idp)
        with Session(get_engine()) as s:  # past its hard expiry
            row = s.exec(select(SignInSession)).one()
            row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            s.add(row)
            s.commit()
        status = client.get("/api/auth/status", headers=LOOPBACK).json()
        assert status["authenticated"] is False and status["csrf"] is None


def test_a_bearer_header_is_judged_alone(idp):
    _user("ada@example.com", role="admin")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        _enforce()
        _sign_in(client, idp)
        headers = {**_session_headers(client), "authorization": "Bearer not-a-token"}
        assert client.get("/api/servers", headers=headers).status_code == 401
        member = mint_token("all")  # a valid token, but not a login
        headers["authorization"] = f"Bearer {member}"
        assert client.get("/api/servers", headers=headers).status_code == 403


# ---- when the session ends ------------------------------------------------------


def test_logout_ends_the_session(idp):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        _enforce()
        _sign_in(client, idp)
        headers = _session_headers(client)
        assert client.post("/api/auth/logout", headers=headers).status_code == 200
        assert client.get("/api/servers", headers=headers).status_code == 401


def test_changing_the_client_id_ends_sessions(idp):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        _enforce()
        _sign_in(client, idp)
        headers = _session_headers(client)
        with Session(get_engine()) as s:
            runtime_settings.write(s, {"oidc_label": "Renamed"})  # not an ending key
        assert client.get("/api/servers", headers=headers).status_code == 200
        with Session(get_engine()) as s:
            runtime_settings.write(s, {"oidc_client_id": "another"})
        assert client.get("/api/servers", headers=headers).status_code == 401


def test_deleting_the_user_ends_the_session(idp):
    uid = _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        admin = _enforce()
        _sign_in(client, idp)
        headers = _session_headers(client)
        assert client.delete(f"/api/users/{uid}", headers=admin).status_code == 204
        assert client.get("/api/servers", headers=headers).status_code == 401


def test_a_demotion_applies_on_the_next_request(idp):
    uid = _user("ada@example.com", role="admin")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        admin = _enforce()
        _sign_in(client, idp)
        headers = _session_headers(client)
        assert client.get("/api/users", headers=headers).status_code == 200
        r = client.patch(f"/api/users/{uid}", json={"role": "member"}, headers=admin)
        assert r.status_code == 200
        assert client.get("/api/users", headers=headers).status_code == 403


# ---- guards and the built-in server ---------------------------------------------


def test_an_admin_session_passes_the_lock_out_guard_but_is_no_admin_credential(idp):
    _user("ada@example.com", role="admin")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        _sign_in(client, idp)  # enforcement is off here
        r = client.patch(
            "/api/settings", json={"control_plane_auth": "always"}, headers=_session_headers(client)
        )
        assert r.status_code == 200, r.text
        with Session(get_engine()) as s:
            assert repo.admin_credential_exists(s) is False


def test_a_member_session_does_not_pass_the_lock_out_guard(idp):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        _sign_in(client, idp)
        r = client.patch(
            "/api/settings", json={"control_plane_auth": "always"}, headers=_session_headers(client)
        )
        assert r.status_code == 400


def test_the_playground_refuses_the_built_in_server_to_a_session(idp):
    _user("ada@example.com", role="admin")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        _enforce()
        with Session(get_engine()) as s:
            builtin = service.ensure_builtin(s) or service.get_builtin(s)
        _sign_in(client, idp)
        r = client.post(
            f"/api/servers/{builtin.id}/tools/whoami/call", json={}, headers=_session_headers(client)
        )
        assert r.status_code == 400
        assert "login token" in r.json()["detail"]


# ---- the proxies drop the cookie ------------------------------------------------


async def _echo_headers(scope, receive, send):
    await JSONResponse({"headers": [k.decode() for k, _ in scope["headers"]]})(scope, receive, send)


def test_the_s_proxy_and_the_group_hub_drop_the_cookie_and_csrf_header(idp):
    browser = {**LOOPBACK, "cookie": "mcpe_session=abc", "x-mcpe-csrf": "def"}
    with TestClient(create_app()) as client:
        srv = create_server(client, name="px", auth="none")
        client.app.state.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=_echo_headers))
        client.app.state.supervisor.endpoint = lambda slug: ("backend", 9000)
        seen = client.get(f"/s/{srv['slug']}/mcp", headers=browser).json()["headers"]
        assert "cookie" not in seen and "x-mcpe-csrf" not in seen

        with Session(get_engine()) as s:
            runtime_settings.write(s, {"groups": {"team": "*"}})
        client.app.state.supervisor.on_converged = None
        hub = client.app.state.groups
        prev = hub.app_for
        hub.app_for = lambda n: _echo_headers if n == "team" else prev(n)
        seen = client.post("/g/team/mcp", headers=browser).json()["headers"]
        assert "cookie" not in seen and "x-mcpe-csrf" not in seen


# ---- identity-provider quirks (each one a FakeIdP setting) -----------------------

TENANT = "9188040d-6c67-4c5b-b112-36a304b66dad"
ENTRA = "https://login.microsoftonline.com/{tenantid}/v2.0"
GOOGLE = "https://accounts.google.com"


def _settings(**values) -> None:
    with Session(get_engine()) as s:
        runtime_settings.write(s, values)


def _linked_issuer(name: str) -> str | None:
    with Session(get_engine()) as s:
        return s.exec(select(User).where(User.name == name)).one().oidc_issuer


def _signed_in(r) -> bool:
    return r.status_code == 303 and r.headers["location"] == "/servers"


# ---- signing algorithms ---------------------------------------------------------


def test_an_eddsa_id_token_signs_in(idp):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    idp.alg = "EdDSA"
    with TestClient(app) as client:
        assert _signed_in(_sign_in(client, idp))


def test_a_shared_secret_id_token_is_refused_and_says_why(idp, caplog):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    idp.client_secret = "a-shared-secret-of-32-bytes!!!!!"
    _settings(oidc_client_secret=idp.client_secret)
    idp.alg = "HS256"
    with TestClient(app) as client, caplog.at_level(logging.WARNING, logger="app"):
        assert _reason(_sign_in(client, idp)) == "provider_rejected"
    assert "shared secret" in caplog.text and "signing key" in caplog.text


def test_an_unsigned_id_token_is_refused(idp):
    _user("ada@example.com")
    with TestClient(app) as client:
        start = _start(client)
        query = idp.authorize(start.headers["location"])
        nonce = parse_qs(urlsplit(start.headers["location"]).query)["nonce"][0]
        now = int(time.time())
        idp.id_token_override = jwt.encode(
            {"iss": idp.issuer, "aud": idp.client_id, "sub": "sub-1", "iat": now,
             "exp": now + 300, "nonce": nonce, "email": "ada@example.com"},
            None, algorithm="none",
        )
        assert _reason(_callback(client, query)) == "provider_rejected"


# ---- issuers --------------------------------------------------------------------


def _entra(idp, *, tid: str = TENANT, iss_tenant: str = TENANT, key_issuer: str | None = ENTRA):
    idp.discovery_issuer = ENTRA
    idp.jwks_issuer = key_issuer
    idp.claims = {"email": "ada@example.com", "tid": tid,
                  "iss": ENTRA.replace("{tenantid}", iss_tenant)}
    _settings(oidc_allowed_tenants=[TENANT])


def test_entra_refuses_a_valid_token_from_a_tenant_not_listed(idp):
    other = "00000000-0000-0000-0000-000000000001"
    _user("ada@example.com")
    _entra(idp, tid=other, iss_tenant=other, key_issuer=ENTRA)
    with TestClient(app) as client:
        assert _reason(_sign_in(client, idp)) == "tenant_not_allowed"
    assert _linked_issuer("ada@example.com") is None


def test_entra_multi_tenant_signs_in_and_links_the_concrete_issuer(idp):
    _user("ada@example.com")
    _entra(idp)
    with TestClient(app) as client:
        assert _signed_in(_sign_in(client, idp))
    assert _linked_issuer("ada@example.com") == ENTRA.replace("{tenantid}", TENANT)


@pytest.mark.parametrize(
    "spoil",
    [
        {"tid": "not-a-guid", "iss_tenant": "not-a-guid"},
        {"iss_tenant": "00000000-0000-0000-0000-000000000001"},
        {"key_issuer": "https://login.microsoftonline.com/00000000-0000-0000-0000-000000000001/v2.0"},
    ],
    ids=["tid_not_a_guid", "iss_names_another_tenant", "key_issuer_differs"],
)
def test_entra_refuses_a_token_whose_tenant_does_not_fit(idp, spoil):
    _user("ada@example.com")
    _entra(idp, **spoil)
    idp.iss_param = False
    with TestClient(app) as client:
        assert _reason(_sign_in(client, idp)) == "provider_rejected"


def test_google_scheme_less_issuer_signs_in_and_links_the_https_form(idp):
    _user("ada@example.com")
    idp.discovery_issuer = GOOGLE
    idp.claims = {"email": "ada@example.com", "iss": "accounts.google.com"}
    with TestClient(app) as client:
        assert _signed_in(_sign_in(client, idp))
    assert _linked_issuer("ada@example.com") == GOOGLE


def test_a_scheme_less_issuer_is_google_only(idp):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com", "iss": "idp.example.com"}
    idp.iss_param = False
    with TestClient(app) as client:
        assert _reason(_sign_in(client, idp)) == "provider_rejected"


# ---- client authentication -------------------------------------------------------


def test_a_public_client_sends_its_client_id_and_no_secret(idp):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    idp.auth_methods = ["none"]
    with TestClient(app) as client:
        assert _signed_in(_sign_in(client, idp))


@pytest.mark.parametrize("methods", [["client_secret_post"], ["client_secret_basic"]])
def test_a_confidential_client_uses_the_method_the_provider_lists(idp, methods):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    idp.client_secret = "s3cret"
    idp.auth_methods = methods
    _settings(oidc_client_secret="s3cret")
    with TestClient(app) as client:
        assert _signed_in(_sign_in(client, idp))


# ---- scopes and claims -----------------------------------------------------------


def test_default_scopes_are_requested_with_the_extras_once(idp):
    _settings(oidc_scopes=["email", "read:things", "openid"])
    with TestClient(app) as client:
        idp.authorize(_start(client).headers["location"])
    assert idp.last_authorize["scope"] == "openid email profile read:things"


def test_a_missing_identity_claim_is_its_own_reason(idp):
    _user("ada@example.com")
    with TestClient(app) as client:
        r = _sign_in(client, idp)
    assert _reason(r) == "missing_claim"
    assert parse_qs(urlsplit(r.headers["location"]).query)["claim"] == ["email"]


def test_an_email_only_in_userinfo_signs_in(idp):
    _user("ada@example.com")
    idp.userinfo = {"sub": "sub-1", "email": "ada@example.com"}
    with TestClient(app) as client:
        assert _signed_in(_sign_in(client, idp))


# ---- verified email ------------------------------------------------------------


@pytest.mark.parametrize(
    "verified", [False, "false", "FALSE", "yes", 0, None, ["true"]],
    ids=["false", "string_false", "string_false_caps", "garbage_string", "zero", "null", "list"],
)
def test_an_unverified_email_is_refused_before_matching(idp, verified):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com", "email_verified": verified}
    with TestClient(app) as client:
        assert _reason(_sign_in(client, idp)) == "unverified_email"
    assert _linked_issuer("ada@example.com") is None


@pytest.mark.parametrize("verified", [True, "true", "True", "absent"])
def test_a_verified_or_unstated_email_signs_in(idp, verified):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    if verified != "absent":
        idp.claims["email_verified"] = verified
    with TestClient(app) as client:
        assert _signed_in(_sign_in(client, idp))


def test_turning_the_verified_email_rule_off_lets_false_through(idp):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com", "email_verified": False}
    _settings(oidc_require_verified_email=False)
    with TestClient(app) as client:
        assert _signed_in(_sign_in(client, idp))


def test_the_verified_email_rule_applies_only_to_the_email_claim(idp):
    _user("ada")
    idp.claims = {"preferred_username": "ada", "email": "x@example.com", "email_verified": False}
    _settings(oidc_identity_claim="preferred_username")
    with TestClient(app) as client:
        assert _signed_in(_sign_in(client, idp))


# ---- an existing Linked identity is never overwritten ------------------------------


def _link(name: str) -> tuple[str | None, str | None]:
    with Session(get_engine()) as s:
        user = s.exec(select(User).where(User.name == name)).one()
        return user.oidc_issuer, user.oidc_subject


def test_a_reassigned_email_with_a_new_subject_is_refused(idp):
    _user("ada@example.com", role="admin")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        assert _signed_in(_sign_in(client, idp))
        idp.claims = {"email": "ada@example.com", "sub": "sub-2"}  # the email moved on
        assert _reason(_sign_in(client, idp)) == "identity_conflict"
        assert _link("ada@example.com") == (ISSUER, "sub-1")
        idp.claims = {"email": "ada@example.com"}  # the original subject still signs in
        assert _signed_in(_sign_in(client, idp))


def test_the_linked_subject_signs_in_after_its_name_changed(idp):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        assert _signed_in(_sign_in(client, idp))
        idp.claims = {"email": "ada.lovelace@example.com"}
        assert _signed_in(_sign_in(client, idp))


def test_a_name_match_on_a_user_linked_at_another_issuer_is_refused(idp):
    uid = _user("ada@example.com")
    with Session(get_engine()) as s:
        user = s.get(User, uid)
        user.oidc_issuer, user.oidc_subject = "https://old-idp.example.com", "sub-1"
        repo.save_user(s, user)
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        assert _reason(_sign_in(client, idp)) == "identity_conflict"
    assert _link("ada@example.com") == ("https://old-idp.example.com", "sub-1")


def test_a_successful_sign_in_marks_the_landing_for_the_spa(idp):
    """The SPA clears any stored login token when it sees this marker, so a token set
    in another tab can't shadow the new session. A failed sign-in sets no marker."""
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        r = _sign_in(client, idp)
        marker = next(h for h in r.headers.get_list("set-cookie") if h.startswith("mcpe_sso_landed="))
        assert "httponly" not in marker.lower()
        idp.claims = {"email": "nobody@example.com", "sub": "sub-9"}
        r = _sign_in(client, idp)
        assert not any(h.startswith("mcpe_sso_landed=") for h in r.headers.get_list("set-cookie"))


# ---- client secrets with reserved characters ----------------------------------


@pytest.mark.parametrize("methods", [["client_secret_basic"], ["client_secret_post"]])
def test_a_secret_with_reserved_characters_authenticates(idp, methods):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    idp.client_id = "mcp:elevator+1"
    idp.client_secret = "a+b%c:d e"
    idp.auth_methods = methods
    _settings(oidc_client_secret=idp.client_secret, oidc_client_id=idp.client_id)
    with TestClient(app) as client:
        assert _signed_in(_sign_in(client, idp))


# ---- stale logins, logout, the lock-out guard, the cookie name --------------------

_ENDING_CHANGES = [
    {"oidc_client_id": "another"},
    {"oidc_enabled": False},
    {"oidc_discovery_url": "https://other-idp.example.com"},
]
_ENDING_IDS = ["client_id", "sso_off", "discovery_url"]


def _sessions() -> int:
    with Session(get_engine()) as s:
        return len(s.exec(select(SignInSession)).all())


@pytest.mark.parametrize("change", _ENDING_CHANGES, ids=_ENDING_IDS)
def test_a_login_whose_sso_settings_changed_mid_flight_is_expired(idp, monkeypatch, change):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    real_finish = oidc.finish

    async def finish_then_change(*args, **kwargs):
        result = await real_finish(*args, **kwargs)
        _settings(**change)  # an admin saves new SSO settings while the provider answers
        return result

    monkeypatch.setattr(oidc, "finish", finish_then_change)
    with TestClient(app) as client:
        assert _reason(_sign_in(client, idp)) == "expired"
    assert _sessions() == 0


def test_a_login_started_before_the_client_id_changed_is_expired(idp):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        query = idp.authorize(_start(client).headers["location"])
        _settings(oidc_client_id="another")
        assert _reason(_callback(client, query)) == "expired"
    assert _sessions() == 0


def test_a_login_whose_client_id_changed_during_the_token_exchange_is_refused(idp):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    answer = idp._token

    def slow_token(request):  # the settings write lands while the token response is pending
        _settings(oidc_client_id="another")
        return answer(request)

    idp._token = slow_token
    with TestClient(app) as client:
        assert _reason(_sign_in(client, idp)) == "expired"
    assert _sessions() == 0


@pytest.mark.parametrize("extra", [{}, {"authorization": "Bearer x"}], ids=["plain", "bearer"])
def test_logout_without_the_csrf_header_still_ends_the_session(idp, extra):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        _sign_in(client, idp)
        r = client.post("/api/auth/logout", headers={**LOOPBACK, **extra})
        assert r.status_code == 200
        assert _sessions() == 0


def test_a_logout_whose_delete_fails_is_not_success(idp, monkeypatch):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}

    def broken_delete(self, instance):
        raise RuntimeError("database is locked")

    with TestClient(app, raise_server_exceptions=False) as client:
        _sign_in(client, idp)
        monkeypatch.setattr(Session, "delete", broken_delete)
        r = client.post("/api/auth/logout", headers=_session_headers(client))
        monkeypatch.undo()
        assert r.status_code == 500
        assert not any("mcpe_session" in h for h in r.headers.get_list("set-cookie"))
        assert _sessions() == 1


def test_login_over_http_on_an_https_public_host_moves_to_https_first(idp, monkeypatch):
    with Session(get_engine()) as s:
        runtime_settings.write(s, {"public_base_url": "https://mcp.example.com"})
    host = {"host": "mcp.example.com"}
    with TestClient(app) as client:
        r = client.get(
            "/api/auth/oidc/login", params={"next": "/users"}, headers=host,
            follow_redirects=False,
        )
        assert r.status_code == 303
        assert r.headers["location"] == "https://mcp.example.com/api/auth/oidc/login?next=%2Fusers"
        assert not r.headers.get_list("set-cookie")  # no flow cookie on the http origin
        other_port = client.get(
            "/api/auth/oidc/login", headers={"host": "mcp.example.com:8443", "x-forwarded-proto": "https"},
            follow_redirects=False,
        )
        assert other_port.headers["location"].startswith("https://mcp.example.com/api/auth/oidc/login?")

        r = client.get(
            "/api/auth/oidc/login", headers={**host, "x-forwarded-proto": "https"},
            follow_redirects=False,
        )
        assert r.headers["location"].startswith(f"{ISSUER}/authorize")


def test_logout_with_a_bearer_header_still_ends_the_session(idp):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        _sign_in(client, idp)
        headers = {**_session_headers(client), "authorization": "Bearer x"}
        assert client.post("/api/auth/logout", headers=headers).status_code == 200
        assert _sessions() == 0


def test_logout_without_a_session_succeeds_and_clears_the_cookie(idp):
    with TestClient(app) as client:
        r = client.post("/api/auth/logout", headers=LOOPBACK)
        assert r.status_code == 200
        assert any(h.startswith("mcpe_session=") for h in r.headers.get_list("set-cookie"))


@pytest.mark.parametrize("change", _ENDING_CHANGES, ids=_ENDING_IDS)
def test_the_lock_out_guard_refuses_a_session_the_same_patch_ends(idp, monkeypatch, change):
    _user("ada@example.com", role="admin")
    idp.claims = {"email": "ada@example.com"}

    async def no_provider_check(*_args, **_kwargs):  # the provider probe isn't under test
        return None

    monkeypatch.setattr(oidc, "check_settings", no_provider_check)
    with TestClient(app) as client:
        _sign_in(client, idp)  # enforcement is off here
        r = client.patch(
            "/api/settings", json={"control_plane_auth": "always", **change},
            headers=_session_headers(client),
        )
        assert r.status_code == 400, r.text
        with Session(get_engine()) as s:
            assert runtime_settings.control_plane_auth(s) == "auto"
        # Sending the stored values back changes nothing, so the session still counts.
        same = {"oidc_enabled": True, "oidc_client_id": CLIENT_ID, "oidc_discovery_url": ISSUER}
        r = client.patch(
            "/api/settings", json={"control_plane_auth": "always", **same},
            headers=_session_headers(client),
        )
        assert r.status_code == 200, r.text


def test_an_https_instance_ignores_the_plain_cookie(idp):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        _enforce()
        _sign_in(client, idp)  # over http: the plain mcpe_session cookie
        headers = _session_headers(client)
        assert client.get("/api/servers", headers=headers).status_code == 200
        https = {**headers, "x-forwarded-proto": "https"}
        assert client.get("/api/servers", headers=https).status_code == 401


# ---- provider (RP-initiated) logout (#272) -----------------------------------------


def _provider_logout(client: TestClient) -> str | None:
    r = client.post("/api/auth/logout", headers=LOOPBACK)
    assert r.status_code == 200
    assert _sessions() == 0  # the local session ends first, whatever the provider does
    return r.json()["provider_logout_url"]


def _logout_query(url: str) -> dict[str, str]:
    parts = urlsplit(url)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == f"{ISSUER}/logout"
    return {k: v[0] for k, v in parse_qs(parts.query).items()}


def _login_page(idp: FakeIdP) -> str:
    return idp.last_authorize["redirect_uri"].replace("/api/auth/oidc/callback", "/login")


def test_logout_returns_the_providers_end_session_url(idp):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    idp.end_session = True
    with TestClient(app) as client:
        _sign_in(client, idp)
        q = _logout_query(_provider_logout(client))
    hint = jwt.decode(q["id_token_hint"], options={"verify_signature": False})
    assert hint["nonce"] == idp.last_authorize["nonce"]  # the ID token this sign-in got
    assert q["client_id"] == CLIENT_ID
    assert q["post_logout_redirect_uri"] == _login_page(idp)


def test_a_provider_without_an_end_session_endpoint_ends_locally(idp):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        _sign_in(client, idp)
        assert _provider_logout(client) is None


@pytest.mark.parametrize("down", [True, False], ids=["provider_down", "provider_up"])
def test_logout_without_cached_discovery_ends_locally_and_calls_no_one(idp, monkeypatch, down):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    idp.end_session = True
    with TestClient(app) as client:
        _sign_in(client, idp)
        monkeypatch.setattr(oidc, "_DISCOVERY", {})  # as after a restart
        idp.down = down
        idp.seen.clear()
        assert _provider_logout(client) is None
    assert idp.seen == []


def test_a_session_without_an_id_token_gets_the_url_with_client_id_only(idp):
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    idp.end_session = True
    with TestClient(app) as client:
        _sign_in(client, idp)
        with Session(get_engine()) as s:
            for row in s.exec(select(SignInSession)).all():
                row.id_token = ""
                s.add(row)
            s.commit()
        q = _logout_query(_provider_logout(client))
    assert "id_token_hint" not in q
    assert q["client_id"] == CLIENT_ID
    assert q["post_logout_redirect_uri"] == _login_page(idp)


def test_logout_without_a_session_returns_no_provider_url(idp):
    idp.end_session = True
    with TestClient(app) as client:
        r = client.post("/api/auth/logout", headers=LOOPBACK)
        assert r.json()["provider_logout_url"] is None


# ---- linked identity rules (#269) ------------------------------------------------


def _unlink(client: TestClient, uid: str, headers: dict[str, str]) -> httpx.Response:
    return client.delete(f"/api/users/{uid}/identity", headers=headers)


def _listed_issuer(client: TestClient, uid: str, headers: dict[str, str]) -> str | None:
    users = client.get("/api/users", headers=headers).json()
    return next(u for u in users if u["id"] == uid)["linked_issuer"]


def test_two_first_sign_ins_at_the_same_moment_link_once(idp):
    uid = _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    idp.token_barrier = threading.Barrier(2, timeout=10)  # both wait at the provider
    with TestClient(app):  # the app's lifespan; each racer request runs its own loop
        racers = [TestClient(app), TestClient(app)]
        queries = [idp.authorize(_start(c).headers["location"]) for c in racers]
        results: list[httpx.Response] = []
        threads = [
            threading.Thread(target=lambda c=c, q=q: results.append(_callback(c, q)))
            for c, q in zip(racers, queries)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
    assert len(results) == 2
    assert all(_signed_in(r) for r in results), [r.headers.get("location") for r in results]
    with Session(get_engine()) as s:
        holders = s.exec(select(User).where(User.oidc_subject == "sub-1")).all()
        assert [u.id for u in holders] == [uid]
        assert [row.user_id for row in s.exec(select(SignInSession)).all()] == [uid, uid]


def test_a_link_written_by_another_sign_in_first_resolves_by_its_pair(idp, monkeypatch):
    """Another writer links this person between our check and our write (a second
    instance on the same database, or a provisioning sign-in): the unique index
    refuses ours, and the sign-in resolves to the row that holds the pair."""
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    real_list_users = repo.list_users
    winner = new_id()

    def list_users_then_race(session):
        users = real_list_users(session)
        with Session(get_engine()) as other:
            other.add(User(id=winner, name="ada (provisioned)", oidc_issuer=ISSUER,
                           oidc_subject="sub-1"))
            other.commit()
        return users

    monkeypatch.setattr(repo, "list_users", list_users_then_race)
    with TestClient(app) as client:
        _enforce()
        assert _signed_in(_sign_in(client, idp))
        monkeypatch.setattr(repo, "list_users", real_list_users)
        assert client.get("/api/auth/status", headers=LOOPBACK).json()["user"]["id"] == winner
    assert _link("ada@example.com") == (None, None)


def test_unlink_clears_the_link_and_ends_the_users_sessions(idp):
    uid = _user("ada@example.com")
    other = _user("bob@example.com")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        admin = _enforce()
        assert _signed_in(_sign_in(client, idp))
        session_headers = _session_headers(client)
        with Session(get_engine()) as s:  # another User's session survives
            now = datetime.now(timezone.utc)
            s.add(SignInSession(id=new_id(), token_hash="x" * 64, user_id=other,
                                created_at=now, expires_at=now + timedelta(hours=1)))
            s.commit()
        assert _listed_issuer(client, uid, admin) == ISSUER
        assert _unlink(client, uid, admin).status_code == 204
        assert _listed_issuer(client, uid, admin) is None
        assert client.get("/api/servers", headers=session_headers).status_code == 401
    assert _link("ada@example.com") == (None, None)
    with Session(get_engine()) as s:
        assert [row.user_id for row in s.exec(select(SignInSession)).all()] == [other]


def test_unlink_answers_404_for_an_unknown_user_and_204_without_a_link(idp):
    uid = _user("ada@example.com")
    with TestClient(app) as client:
        admin = _enforce()
        assert _unlink(client, "nope", admin).status_code == 404
        assert _unlink(client, uid, admin).status_code == 204


def test_unlink_is_admin_only(idp):
    uid = _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        _enforce()
        assert _signed_in(_sign_in(client, idp))
        assert _unlink(client, uid, _session_headers(client)).status_code == 403
    assert _link("ada@example.com") == (ISSUER, "sub-1")


def test_moving_to_a_new_issuer_goes_through_unlink(idp):
    uid = _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    new_issuer = "https://new-idp.example.com"
    with TestClient(app) as client:
        admin = _enforce()
        assert _signed_in(_sign_in(client, idp))
        # The admin moves SSO to another provider, which names the same person anew.
        idp.issuer = new_issuer
        _settings(oidc_discovery_url=new_issuer)
        idp.claims = {"email": "ada@example.com", "sub": "new-sub"}
        assert _reason(_sign_in(client, idp)) == "identity_conflict"
        assert _unlink(client, uid, admin).status_code == 204
        assert _signed_in(_sign_in(client, idp))
        assert _listed_issuer(client, uid, admin) == new_issuer
    assert _link("ada@example.com") == (new_issuer, "new-sub")


def _blocked_count(client: TestClient, uid: str, headers: dict[str, str]) -> int:
    users = client.get("/api/users", headers=headers).json()
    return next(u for u in users if u["id"] == uid)["blocked_identities_count"]


def test_unlink_with_block_keeps_a_wrong_match_from_relinking(idp):
    uid = _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        admin = _enforce()
        assert _signed_in(_sign_in(client, idp))  # the wrong person matched by name
        r = client.delete(f"/api/users/{uid}/identity?block=true", headers=admin)
        assert r.status_code == 204
        assert _blocked_count(client, uid, admin) == 1
        assert _reason(_sign_in(client, idp)) == "identity_blocked"
        assert _listed_issuer(client, uid, admin) is None
    assert _link("ada@example.com") == (None, None)


def test_unlink_without_block_relinks_on_the_next_sign_in(idp):
    uid = _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        admin = _enforce()
        assert _signed_in(_sign_in(client, idp))
        assert client.delete(f"/api/users/{uid}/identity?block=false", headers=admin).status_code == 204
        assert _blocked_count(client, uid, admin) == 0
        assert _signed_in(_sign_in(client, idp))
    assert _link("ada@example.com") == (ISSUER, "sub-1")


def test_a_block_leaves_other_identities_free_to_match_the_user(idp):
    uid = _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        admin = _enforce()
        assert _signed_in(_sign_in(client, idp))
        assert client.delete(f"/api/users/{uid}/identity?block=true", headers=admin).status_code == 204
        idp.claims = {"email": "ada@example.com", "sub": "the-real-ada"}
        assert _signed_in(_sign_in(client, idp))
    assert _link("ada@example.com") == (ISSUER, "the-real-ada")


def test_clearing_the_blocks_lets_the_identity_match_again(idp):
    uid = _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    with TestClient(app) as client:
        admin = _enforce()
        assert _signed_in(_sign_in(client, idp))
        member = _session_headers(client)  # admin only
        assert client.delete(f"/api/users/{uid}/identity/blocks", headers=member).status_code == 403
        assert client.delete(f"/api/users/{uid}/identity?block=true", headers=admin).status_code == 204
        assert _reason(_sign_in(client, idp)) == "identity_blocked"
        assert client.delete("/api/users/nope/identity/blocks", headers=admin).status_code == 404
        assert client.delete(f"/api/users/{uid}/identity/blocks", headers=admin).status_code == 204
        assert _blocked_count(client, uid, admin) == 0
        assert _signed_in(_sign_in(client, idp))
    assert _link("ada@example.com") == (ISSUER, "sub-1")


def test_entra_tenants_with_the_same_sub_are_different_users(idp):
    second = "00000000-0000-0000-0000-000000000002"
    ada, bob = _user("ada@example.com"), _user("bob@example.com")
    _entra(idp)
    _settings(oidc_allowed_tenants=[TENANT, second])
    idp.claims["sub"] = "same-sub"
    with TestClient(app) as client:
        _enforce()
        assert _signed_in(_sign_in(client, idp))
        idp.claims = {"email": "bob@example.com", "tid": second, "sub": "same-sub",
                      "iss": ENTRA.replace("{tenantid}", second)}
        assert _signed_in(_sign_in(client, idp))
        assert client.get("/api/auth/status", headers=LOOPBACK).json()["user"]["id"] == bob
    with Session(get_engine()) as s:
        assert s.get(User, ada).oidc_issuer == ENTRA.replace("{tenantid}", TENANT)
        assert s.get(User, bob).oidc_issuer == ENTRA.replace("{tenantid}", second)


def test_an_unlink_while_a_sign_in_finishes_leaves_no_session(idp, monkeypatch):
    uid = _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    real_finish = oidc.finish

    async def finish_then_unlink(*args, **kwargs):
        result = await real_finish(*args, **kwargs)
        with Session(get_engine()) as s:  # the admin's unlink lands as the provider answers
            user = s.get(User, uid)
            user.oidc_issuer = user.oidc_subject = None
            s.add(user)
            s.commit()
        return result

    monkeypatch.setattr(oidc, "finish", finish_then_unlink)
    with TestClient(app) as client:
        assert _reason(_sign_in(client, idp)) == "expired"
    assert _sessions() == 0


def test_an_unlink_after_the_link_commits_leaves_no_session(idp, monkeypatch):
    # Another instance's unlink lands between _link's commit and its refresh: the
    # refreshed row holds no pair, which must not pass as the validated one (#291).
    uid = _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    real_commit = Session.commit
    unlinked = []

    def commit_then_unlink(self):
        real_commit(self)
        if unlinked:
            return
        with Session(get_engine()) as s:
            user = s.get(User, uid)
            if user is None or user.oidc_subject is None:
                return
            unlinked.append(True)
            user.oidc_issuer = user.oidc_subject = None
            s.add(user)
            real_commit(s)

    monkeypatch.setattr(Session, "commit", commit_then_unlink)
    with TestClient(app) as client:
        assert _reason(_sign_in(client, idp)) == "expired"
    assert unlinked
    assert _sessions() == 0


def test_a_deactivation_while_a_sign_in_finishes_leaves_no_session(idp, monkeypatch):
    uid = _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    real_finish = oidc.finish

    async def finish_then_deactivate(*args, **kwargs):
        result = await real_finish(*args, **kwargs)
        with Session(get_engine()) as s:  # the deactivation lands after the link
            user = s.get(User, uid)
            user.active = False
            s.add(user)
            s.commit()
        return result

    monkeypatch.setattr(oidc, "finish", finish_then_deactivate)
    with TestClient(app) as client:
        admin = _enforce()
        assert _reason(_sign_in(client, idp)) == "deactivated"
        assert _sessions() == 0
        r = client.patch(f"/api/users/{uid}", json={"active": True}, headers=admin)
        assert r.status_code == 200
        assert _sessions() == 0


def test_sign_in_through_a_public_path_prefix_completes_and_cleans_up(idp):
    """Exercise the cookie jar on the browser URL before a proxy strips /office."""
    idp.end_session = True
    _user("ada@example.com")
    idp.claims = {"email": "ada@example.com"}
    with Session(get_engine()) as session:
        runtime_settings.write(session, {"public_base_url": "https://edge.example/office"})

    async def proxy(scope, receive, send):
        if scope["type"] == "http":
            path = scope["path"].removeprefix("/office")
            scope = {**scope, "path": path, "raw_path": path.encode()}
        await app(scope, receive, send)

    with TestClient(proxy, base_url="https://edge.example") as browser:
        start = browser.get("/office/api/auth/oidc/login", params={"next": "/users"}, follow_redirects=False)
        query = idp.authorize(start.headers["location"])
        callback = idp.last_authorize["redirect_uri"]
        assert callback == "https://edge.example/office/api/auth/oidc/callback"
        cookie = next(c for c in browser.cookies.jar if c.name.startswith("mcpe_oidc_"))
        assert cookie.path == "/office/api/auth/oidc" and cookie.secure
        done = browser.get(callback, params=query, follow_redirects=False)
        assert done.headers["location"] == "/users"
        assert browser.get("/office/api/auth/status").json()["user"]["name"] == "ada@example.com"
        assert not any(c.name.startswith("mcpe_oidc_") for c in browser.cookies.jar)
        session_cookie = next(c for c in browser.cookies.jar if c.name == "__Host-mcpe_session")
        assert session_cookie.path == "/" and session_cookie.secure
        logout = browser.post("/office/api/auth/logout").json()["provider_logout_url"]
        assert parse_qs(urlsplit(logout).query)["post_logout_redirect_uri"] == ["https://edge.example/login"]

        again = browser.get("/office/api/auth/oidc/login", follow_redirects=False)
        denied = idp.authorize(again.headers["location"])
        error = browser.get(callback, params={"error": "access_denied", "state": denied["state"]}, follow_redirects=False)
        assert urlsplit(error.headers["location"]).path == "/login"
        assert not any(c.name.startswith("mcpe_oidc_") for c in browser.cookies.jar)
