"""Runtime-mutable settings, stored in the SQLite ``setting`` kv table.

Distinct from ``app.config`` (process/env bootstrap settings): these are the
security knobs the UI edits at runtime — bind mode, the Host/Origin allowlist,
and the default auth provider for servers set to ``inherit``.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlmodel import Session

from app import sealed
from app.config import get_settings
from app.db import get_engine, repo
from app.util import host_only, new_id

DEFAULTS: dict[str, Any] = {
    "bind_mode": "local",  # 'local' | 'expose'
    "public_base_url": "",
    "allowed_hosts": [],  # Host/Origin allowlist when exposed (DNS-rebinding defense)
    "default_auth_provider": "none",  # 'none' | 'bearer' — used when a server is 'inherit'
    "control_plane_auth": "auto",  # 'auto' (require iff expose) | 'always' — gates /api bearer auth
    # Allow private-IP-literal Hosts (e.g. http://192.168.1.50:8080) from a peer on a
    # private network, so a self-hosted box (Unraid, NAS) is reachable from other LAN
    # devices without per-host allowlisting. Rebinding-safe (a rebound attack sends a
    # domain, not a private-IP literal). Counts as "reachable off-host" so 'auto'
    # control-plane auth turns on when it's enabled — see app.auth.control_plane.
    "allow_private_lan": False,
    # Enable the docker runner (launch MCP servers packaged as Docker/OCI images). OFF by
    # default and ROOT-EQUIVALENT: it runs arbitrary images on the mounted Docker daemon
    # (sibling containers on the host, or an isolated dind sidecar via DOCKER_HOST). The
    # service/supervisor refuse to enable or start a docker server while this is off.
    "docker_runner": False,
    # The group registry — the single source of truth for what /g/<name>/mcp serves.
    # A mapping from group name to either "*" (every registered server, present and
    # future) or an ordered list of server ids. EMPTY by default: a group is one URL
    # that reaches many servers' tools, so exposed setups must declare each one
    # deliberately. There is no special-case name — add {"all": "*"} for a bundle of
    # everything. See app.groups.registry for the resolution + validation rules.
    "groups": {},
    # --- oauth provider (RFC 9728 resource server; see app.auth.oauth) ---
    # OIDC discovery / RFC 8414 metadata URL of the EXTERNAL authorization server
    # (a bare issuer URL also works). Empty = oauth provider unconfigured; servers
    # set to oauth then fail closed (403).
    "oauth_config_url": "",
    # ``aud`` claim required in access tokens. Empty leaves OAuth unconfigured and
    # fails closed, so a token minted for another resource is never accepted.
    "oauth_audience": "",
    # Optional identity allowlist. Friendly username/login/email claims match
    # case-insensitively; OIDC subject identifiers match exactly.
    "oauth_allowed_subjects": [],
    # Scopes advertised as ``scopes_supported`` in the Protected Resource Metadata.
    # MCP clients build their authorize request from this (per the MCP auth spec), so
    # it steers which claims the AS puts in tokens — e.g. ["openid","profile","email"]
    # makes preferred_username/email available to oauth_allowed_subjects. Empty = omit.
    "oauth_scopes": [],
    # Also accept LOCAL bearer tokens ("mcpe_..."-prefixed) on oauth-protected
    # servers, with normal bearer scope semantics — one endpoint for OAuth humans
    # and token-carrying automation. Off by default: pure-OAuth unless opted in.
    "oauth_accept_bearer": False,
    # What a provider access token that resolves to a Member reaches on "oauth" servers:
    # "additive" (their own servers, plus any the allowlist names them for) or
    # "owner_only" (only their own, whatever the allowlist says). Admins reach every
    # server and unresolved tokens follow the allowlist in both modes.
    "oauth_member_access": "additive",
    # Default idle quiescence in SECONDS for servers whose own idle_timeout_s is
    # unset: after this long with no proxy traffic the supervisor stops the bridge
    # (state "idle") and the proxy restarts it on the next request. 0 (the default)
    # disables idling, so existing installs keep today's always-running behavior.
    "idle_timeout_s": 0,
    # How long per-server / per-tool usage counters are kept, in DAYS. Buckets older
    # than this are pruned hourly by the usage recorder, so counters stay bounded
    # without operator sweeps. 0 keeps them forever (the explicit opt-out); the
    # window a stats view can show never reaches further back than this.
    "usage_retention_days": 30,
    # --- upstream oauth (this instance as an OAuth CLIENT of remote servers) ---
    # How sign-ins to a remote server identify this instance to the provider when no
    # static client id is configured. 'auto' (the default) self-probes the CIMD
    # client-metadata document and offers the URL-based client id only when the
    # document is confirmed publicly fetchable, falling back to Dynamic Client
    # Registration otherwise. The probe can be wrong in both directions (it errs
    # toward offering on transport errors; a middlebox could feed it a bad answer
    # while the provider fetches fine), so the operator can override it explicitly:
    # 'dcr' never offers the URL client id, 'cimd' always offers it, probe-free.
    # A per-server static client id bypasses all three.
    "upstream_oauth_client_mode": "auto",  # 'auto' | 'cimd' | 'dcr'
    # --- single sign-on (this instance as an OIDC relying party; see app.auth.oidc) ---
    # Enabling (or editing an oidc_* key while enabled) through PATCH /api/settings
    # fetches the discovery document first and refuses the save when that fails.
    "oidc_enabled": False,
    # The provider's discovery URL; a bare issuer gets the OIDC well-known path appended.
    "oidc_discovery_url": "",
    "oidc_client_id": "",
    # Stored sealed (app.sealed) and read back as "<hidden>"; MCPE_OIDC_CLIENT_SECRET,
    # when set, wins over it (see oidc_client_secret()).
    "oidc_client_secret": "",
    # The sign-in button's label.
    "oidc_label": "",
    # Scopes requested beyond "openid email profile", which are always requested.
    "oidc_scopes": [],
    # The ID token claim that names the user: 'email' | 'preferred_username' | 'sub'.
    "oidc_identity_claim": "email",
    # Entra ID tenant GUIDs (lowercase) whose people may sign in when the discovery
    # issuer is multi-tenant (contains "{tenantid}"); required then, ignored otherwise.
    "oidc_allowed_tenants": [],
    # With the email identity claim, refuse an ID token whose email_verified is false.
    "oidc_require_verified_email": True,
    # Group mapping. The claim holding the person's groups: tried as a literal key first
    # (Auth0's URL-shaped names), then as a dotted path (Keycloak's realm_access.roles).
    "oidc_groups_claim": "groups",
    # Non-empty: only people in at least one of these groups may sign in.
    "oidc_allowed_groups": [],
    # Non-empty: every sign-in sets the role (admin when in one of these groups, else
    # member) and the role is locked against manual edits. Empty leaves it manual.
    "oidc_admin_groups": [],
    # The same for the local-runner permission.
    "oidc_local_runner_groups": [],
    # Non-empty: only people whose verified email domain (email_verified true, never
    # assumed) or Google's hd claim is listed may sign in. Lowercase domains.
    "oidc_allowed_domains": [],
    # On: a sign-in that matches no User creates one, named by the identity claim, a
    # Member with local runners off, linked at once. The gates above still run first.
    "oidc_provisioning": False,
    # Hard cap on a Sign-in session's length in SECONDS, refresh or not (minimum 300).
    # Applies to sessions started after a change.
    "oidc_session_max_age_s": 43200,
}

# The user fields a group list manages, and the setting that manages each.
MANAGED_USER_FIELDS = {"role": "oidc_admin_groups", "local_runners": "oidc_local_runner_groups"}


def read_all(session: Session) -> dict[str, Any]:
    """Every setting as the API shows it: the client secret reads ``HIDDEN`` when one
    is configured (stored or from the env), never its value."""
    values = {key: repo.setting_get(session, key, default) for key, default in DEFAULTS.items()}
    values["public_url_check"] = repo.setting_get(session, "public_url_check")
    if values["oidc_client_secret"] or get_settings().oidc_client_secret:
        values["oidc_client_secret"] = sealed.HIDDEN
    return values


# Ceiling for `usage_retention_days` (a century). Retention is turned into a
# `timedelta` to build the prune cutoff, so the stored value must stay inside what
# `datetime` arithmetic can represent — see the validation in write().
MAX_USAGE_RETENTION_DAYS = 36500
# The longest Sign-in session (30 days); far above it, created_at + the cap overflows.
MAX_OIDC_SESSION_AGE_S = 2592000

_MODES = {"local", "expose"}
_PROVIDERS = {"none", "bearer", "oauth"}
_CONTROL_PLANE_AUTH_MODES = {"auto", "always"}
_UPSTREAM_OAUTH_CLIENT_MODES = {"auto", "cimd", "dcr"}
_OAUTH_MEMBER_ACCESS_MODES = {"additive", "owner_only"}
_OIDC_IDENTITY_CLAIMS = {"email", "preferred_username", "sub"}
_OIDC_BOOLS = ("oidc_enabled", "oidc_require_verified_email", "oidc_provisioning")
GUID_PATTERN = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_GUID = re.compile(GUID_PATTERN)
_OIDC_GROUP_LISTS = ("oidc_allowed_groups", "oidc_admin_groups", "oidc_local_runner_groups")
_DOMAIN = re.compile(r"(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9-]{2,63}")
# The settings that say which provider signs people in. Changing one ends every Sign-in
# session, and a login started under other values can't finish.
SESSION_ENDING_KEYS = ("oidc_enabled", "oidc_discovery_url", "oidc_client_id")
# Every setting an SSO callback decides with. A login is bound to their values as it
# began: a change to any of them before it finishes refuses it (expired), so one
# sign-in never mixes two snapshots.
SIGN_IN_KEYS = SESSION_ENDING_KEYS + (
    "oidc_identity_claim", "oidc_require_verified_email", "oidc_allowed_tenants",
    "oidc_groups_claim", "oidc_allowed_groups", "oidc_admin_groups",
    "oidc_local_runner_groups", "oidc_allowed_domains", "oidc_provisioning",
)


# Group names are the routing key in /g/<name>/mcp, so they must be URL-safe: lowercase
# alphanumerics and single hyphens (the slugify() vocabulary), non-empty. Validated here
# so a name that couldn't be routed can never be stored.
_GROUP_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def is_valid_oauth_endpoint_url(value: Any) -> bool:
    """OAuth metadata and JWKS endpoints require HTTPS, except for loopback dev."""
    if not isinstance(value, str) or not value or any(c.isspace() for c in value):
        return False
    try:
        parsed = urlsplit(value)
        _ = parsed.port  # accessing .port rejects malformed values such as ":bad"
    except ValueError:
        return False
    if not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
        return False
    if parsed.scheme == "https":
        return True
    if parsed.scheme != "http":
        return False
    if parsed.hostname.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(parsed.hostname).is_loopback
    except ValueError:
        return False


def normalize_public_url(value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    try:
        parsed = urlsplit(value)
        port = parsed.port
        host = parsed.hostname
        valid = (
            parsed.scheme in ("https", "http") and host and parsed.username is None
            and parsed.password is None and not any(c in value for c in ("?", "#", "\\"))
            and not any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value)
            and "%" not in parsed.netloc and port != 0
        )
        if valid and not (":" in host or all(
            re.fullmatch(r"[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?", label, re.I)
            for label in host.encode("idna").decode().rstrip(".").split(".")
        )):
            valid = False
        if valid:
            value = str(httpx.URL(value))
    except (ValueError, UnicodeError, httpx.InvalidURL):
        valid = False
    if not valid:
        raise ValueError("Enter an absolute HTTP or HTTPS public URL without credentials, query or fragment.")
    return value.rstrip("/")


def new_public_url_check(url: str) -> dict:
    return {"revision": new_id(), "url": url, "status": "unchecked"}


def public_base_url(session: Session | None = None) -> str:
    if session is not None:
        return repo.setting_get(session, "public_base_url", "")
    with Session(get_engine()) as own:
        return public_base_url(own)


def normalize_config_url(config_url: str) -> str:
    """Accept either a full metadata URL or a bare issuer; issuers get the OIDC
    well-known path appended (the common case for operators pasting an issuer)."""
    url = config_url.rstrip("/")
    if "/.well-known/" in urlsplit(url).path:
        return url
    return f"{url}/.well-known/openid-configuration"


def _normalize_group_members(name: str, value: Any) -> Any:
    """Validate one group's member value: the literal ``"*"`` (every registered
    server) or a list of server-id strings (deduped, order kept). Structural only —
    referential validation (ids must be registered servers) lives in
    ``app.groups.registry`` so create/delete can prune without a circular import."""
    if value == "*":
        return "*"
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise ValueError(f"invalid members for group {name!r}: {value!r}")
    out: list[str] = []
    for v in value:
        if v not in out:
            out.append(v)
    return out


def _normalize_groups(value: Any) -> dict[str, Any]:
    """Validate the group registry: a mapping from a URL-safe group name to a member
    value (see ``_normalize_group_members``). Rejects a malformed name or member shape
    so a value that couldn't be routed or resolved can never be stored."""
    if not isinstance(value, dict):
        raise ValueError(f"groups must be an object, got {value!r}")
    out: dict[str, Any] = {}
    for name, members in value.items():
        if not isinstance(name, str) or not _GROUP_NAME_RE.match(name):
            raise ValueError(f"invalid group name {name!r} (use lowercase letters, digits, hyphens)")
        out[name] = _normalize_group_members(name, members)
    return out


def _normalize_hosts(hosts: Any) -> list[str]:
    """Validate + normalize allowlist entries to bare hostnames, rejecting empties
    and malformed values (e.g. an unmatched IPv6 bracket) so a bad entry can never
    be stored and later crash the allowlist check. A pasted URL/host:port is
    reduced to its hostname."""
    if not isinstance(hosts, list):
        raise ValueError("allowed_hosts must be a list")
    out: list[str] = []
    for h in hosts:
        host = host_only(h) if isinstance(h, str) else ""
        if not host:
            raise ValueError(f"invalid allowed host: {h!r}")
        if host not in out:  # dedupe post-normalization (e.g. host vs host:port); keep order
            out.append(host)
    return out


def write(
    session: Session, changes: dict[str, Any], *, guard: Callable[[Session], None] | None = None
) -> dict[str, Any]:
    """Persist setting changes. Validates + normalizes the WHOLE patch first, then
    commits it in one step (the SSOT write path), so a bad value can never reach
    storage and a multi-field patch never *partially* applies — a partial write
    could e.g. flip bind_mode and lock out the control plane while still erroring."""
    pending: dict[str, Any] = {}
    for key, value in changes.items():
        if key not in DEFAULTS:
            continue
        if key == "bind_mode" and value not in _MODES:
            raise ValueError(f"invalid bind_mode: {value!r}")
        if key == "default_auth_provider" and value not in _PROVIDERS:
            raise ValueError(f"invalid default_auth_provider: {value!r}")
        if key == "control_plane_auth" and value not in _CONTROL_PLANE_AUTH_MODES:
            raise ValueError(f"invalid control_plane_auth: {value!r}")
        if key == "allow_private_lan" and not isinstance(value, bool):
            raise ValueError(f"invalid allow_private_lan: {value!r}")
        if key == "docker_runner" and not isinstance(value, bool):
            raise ValueError(f"invalid docker_runner: {value!r}")
        if key == "groups":
            value = _normalize_groups(value)
            # A newly created group must never inherit a deleted group's public route.
            previous = groups(session)
            if previous.keys() != value.keys():
                from uuid import uuid4
                generations = repo.setting_get(session, "group.generations", {})
                pending["group.generations"] = {
                    name: generations.get(name, "legacy") if name in previous else uuid4().hex
                    for name in value
                }
        if key == "oauth_config_url":
            if not isinstance(value, str):
                raise ValueError(f"invalid oauth_config_url: {value!r}")
            value = value.strip()
            if value and not is_valid_oauth_endpoint_url(value):
                raise ValueError(f"invalid oauth_config_url: {value!r}")
        if key == "oauth_audience":
            if not isinstance(value, str):
                raise ValueError(f"invalid oauth_audience: {value!r}")
            value = value.strip()
        if key == "oauth_allowed_subjects":
            if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
                raise ValueError(f"invalid oauth_allowed_subjects: {value!r}")
            deduped: list[str] = []
            for v in (x.strip() for x in value):
                if v not in deduped:
                    deduped.append(v)
            value = deduped
        if key == "oauth_accept_bearer" and not isinstance(value, bool):
            raise ValueError(f"invalid oauth_accept_bearer: {value!r}")
        if key == "oauth_member_access" and value not in _OAUTH_MEMBER_ACCESS_MODES:
            raise ValueError(f"invalid oauth_member_access: {value!r} (additive or owner_only)")
        if key == "upstream_oauth_client_mode" and value not in _UPSTREAM_OAUTH_CLIENT_MODES:
            raise ValueError(f"invalid upstream_oauth_client_mode: {value!r}")
        if key == "idle_timeout_s":
            # bool is an int subclass — reject it explicitly so `true` can't store as 1.
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"invalid idle_timeout_s: {value!r} (seconds, ≥ 0)")
        if key == "usage_retention_days":
            # Bounded above, not just below: the prune builds `utcnow() -
            # timedelta(days=value)`, and a value big enough to underflow datetime
            # raises OverflowError there — which would break every flush (and the
            # usage endpoints, which flush) until the setting was changed back.
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or not 0 <= value <= MAX_USAGE_RETENTION_DAYS
            ):
                raise ValueError(
                    f"invalid usage_retention_days: {value!r} "
                    f"(days, 0–{MAX_USAGE_RETENTION_DAYS}; 0 keeps forever)"
                )
        if key == "oidc_session_max_age_s" and (
            isinstance(value, bool) or not isinstance(value, int)
            or not 300 <= value <= MAX_OIDC_SESSION_AGE_S
        ):
            raise ValueError(
                f"invalid oidc_session_max_age_s: {value!r} "
                f"(seconds, 300–{MAX_OIDC_SESSION_AGE_S})"
            )
        if key in _OIDC_BOOLS and not isinstance(value, bool):
            raise ValueError(f"invalid {key}: {value!r}")
        if key == "oidc_discovery_url":
            if not isinstance(value, str):
                raise ValueError(f"invalid oidc_discovery_url: {value!r}")
            value = value.strip()
            if value and not is_valid_oauth_endpoint_url(normalize_config_url(value)):
                raise ValueError(f"invalid oidc_discovery_url: {value!r}")
        if key in ("oidc_client_id", "oidc_label"):
            if not isinstance(value, str):
                raise ValueError(f"invalid {key}: {value!r}")
            value = value.strip()
        if key == "oidc_client_secret":
            if not isinstance(value, str):
                raise ValueError("invalid oidc_client_secret")
            if value == sealed.HIDDEN:
                continue  # keep what's stored
            if value and sealed.unseal(repo.setting_get(session, key, "")) == value:
                continue  # re-entering the same secret keeps its ciphertext
            value = sealed.seal(value) if value else ""
        if key == "oidc_identity_claim" and value not in _OIDC_IDENTITY_CLAIMS:
            raise ValueError(
                f"invalid oidc_identity_claim: {value!r} (email, preferred_username or sub)"
            )
        if key == "oidc_allowed_tenants":
            if not isinstance(value, list) or not all(
                isinstance(v, str) and _GUID.fullmatch(v.strip()) for v in value
            ):
                raise ValueError(f"invalid oidc_allowed_tenants: {value!r} (tenant GUIDs)")
            value = list(dict.fromkeys(v.strip().lower() for v in value))
        if key == "oidc_groups_claim":
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"invalid oidc_groups_claim: {value!r}")
            value = value.strip()
        if key in _OIDC_GROUP_LISTS:
            if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
                raise ValueError(f"invalid {key}: {value!r} (group names)")
            value = list(dict.fromkeys(v.strip() for v in value))
        if key == "oidc_allowed_domains":
            if not isinstance(value, list) or not all(
                isinstance(v, str) and _DOMAIN.fullmatch(v.strip().lower()) for v in value
            ):
                raise ValueError(f"invalid oidc_allowed_domains: {value!r} (domains, e.g. example.com)")
            value = list(dict.fromkeys(v.strip().lower() for v in value))
        if key in ("oauth_scopes", "oidc_scopes"):
            if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
                raise ValueError(f"invalid {key}: {value!r}")
            scopes: list[str] = []
            for v in (x.strip() for x in value):
                if v not in scopes:
                    scopes.append(v)
            value = scopes
        if key == "public_base_url":
            value = normalize_public_url(value)
            pending["public_url_check"] = new_public_url_check(value) if value else None
        if key == "allowed_hosts":
            value = _normalize_hosts(value)
        pending[key] = value
    # Changing which provider signs people in (or turning SSO off) ends every Sign-in
    # session in this same transaction.
    ends_sessions = ends_sign_in_sessions(session, pending)

    def staged(s: Session) -> None:
        if guard is not None:
            guard(s)
        if ends_sessions:
            repo.delete_sign_in_sessions(s)

    repo.setting_set_many(session, pending, guard=staged if guard or ends_sessions else None)
    return read_all(session)


def ends_sign_in_sessions(session: Session, changes: dict[str, Any]) -> bool:
    """Would writing ``changes`` end every Sign-in session?"""
    return any(
        key in changes and changes[key] != repo.setting_get(session, key, DEFAULTS[key])
        for key in SESSION_ENDING_KEYS
    )


def sign_in_digest(values: dict[str, Any]) -> str:
    """A fixed-size digest of the ``SIGN_IN_KEYS`` values in ``values`` (SHA-256 of
    canonical JSON): a login is bound to it. Fixed size so the flow cookie stays
    under the browser's cookie limit however long the group and tenant lists get."""
    canonical = json.dumps(
        {key: values[key] for key in SIGN_IN_KEYS}, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def sign_in_settings(session: Session) -> str:
    """``sign_in_digest`` of the current settings."""
    return sign_in_digest(
        {key: repo.setting_get(session, key, DEFAULTS[key]) for key in SIGN_IN_KEYS}
    )


def bind_mode(session: Session) -> str:
    return repo.setting_get(session, "bind_mode", DEFAULTS["bind_mode"])


def allowed_hosts(session: Session) -> list[str]:
    return repo.setting_get(session, "allowed_hosts", DEFAULTS["allowed_hosts"])


def default_auth_provider(session: Session) -> str:
    return repo.setting_get(session, "default_auth_provider", DEFAULTS["default_auth_provider"])


def control_plane_auth(session: Session) -> str:
    return repo.setting_get(session, "control_plane_auth", DEFAULTS["control_plane_auth"])


def oauth_config_url(session: Session) -> str:
    return repo.setting_get(session, "oauth_config_url", DEFAULTS["oauth_config_url"])


def oauth_audience(session: Session) -> str:
    return repo.setting_get(session, "oauth_audience", DEFAULTS["oauth_audience"])


def oauth_allowed_subjects(session: Session) -> list[str]:
    return repo.setting_get(session, "oauth_allowed_subjects", DEFAULTS["oauth_allowed_subjects"])


def oauth_scopes(session: Session) -> list[str]:
    return repo.setting_get(session, "oauth_scopes", DEFAULTS["oauth_scopes"])


def oauth_accept_bearer(session: Session) -> bool:
    return repo.setting_get(session, "oauth_accept_bearer", DEFAULTS["oauth_accept_bearer"])


def oauth_member_access(session: Session) -> str:
    return repo.setting_get(session, "oauth_member_access", DEFAULTS["oauth_member_access"])


def upstream_oauth_client_mode(session: Session) -> str:
    """How upstream-OAuth sign-ins identify this instance: 'auto' (probe, offer CIMD
    when confirmed, else DCR), 'cimd' (always offer, probe-free), 'dcr' (never offer)."""
    return repo.setting_get(
        session, "upstream_oauth_client_mode", DEFAULTS["upstream_oauth_client_mode"]
    )


def allow_private_lan(session: Session) -> bool:
    return repo.setting_get(session, "allow_private_lan", DEFAULTS["allow_private_lan"])


def docker_runner(session: Session) -> bool:
    return repo.setting_get(session, "docker_runner", DEFAULTS["docker_runner"])


def idle_timeout_s(session: Session) -> int:
    """Global default idle-quiescence window in seconds (0 = idling disabled)."""
    return repo.setting_get(session, "idle_timeout_s", DEFAULTS["idle_timeout_s"])


def usage_retention_days(session: Session) -> int:
    """How long usage counters are kept, in days (0 = keep forever)."""
    return repo.setting_get(session, "usage_retention_days", DEFAULTS["usage_retention_days"])


def groups(session: Session) -> dict[str, Any]:
    """The group registry: ``{name: "*" | [server_id, ...]}`` (see DEFAULTS)."""
    return repo.setting_get(session, "groups", DEFAULTS["groups"])


def managed_user_fields(session: Session) -> dict[str, bool]:
    """Which user fields provider groups set at sign-in, and so are locked: those whose
    group list is non-empty while SSO is on."""
    on = repo.setting_get(session, "oidc_enabled", False)
    return {
        field: bool(on and repo.setting_get(session, key, []))
        for field, key in MANAGED_USER_FIELDS.items()
    }


def oidc_client_secret(session: Session) -> str:
    """The OIDC client secret in plaintext: ``MCPE_OIDC_CLIENT_SECRET`` when set, else the
    stored one ("" when neither). Raises ``ValueError`` when the stored one can't be
    decrypted (``env.key`` lost)."""
    from_env = get_settings().oidc_client_secret
    if from_env:
        return from_env
    stored = repo.setting_get(session, "oidc_client_secret", "")
    if not stored:
        return ""
    return sealed.unseal_env({"oidc_client_secret": stored})["oidc_client_secret"]
