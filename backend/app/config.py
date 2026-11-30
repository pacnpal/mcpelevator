"""Bootstrap settings (process-level, from environment).

These are read once at startup and cannot change at runtime. Runtime-mutable
settings (bind_mode, allowed_hosts, auth defaults, docker-runner enable) live in
the SQLite ``setting`` table so the UI can edit them — see app.registry.settings.
"""

from __future__ import annotations

import math

from functools import lru_cache
from pathlib import Path

from pydantic import AnyHttpUrl, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.util import host_only

# The env namespace the control plane reads ALL of its own settings from (admin token,
# session/signing secrets, DB/data dir, …). Kept as an SSOT so the bridge can strip these before
# handing an environment to a local-exec child — a passthrough server (npx/uvx/command) must never
# inherit the elevator's own secrets, matching the docker runner's minimal-env guarantee.
CONTROL_PLANE_ENV_PREFIX = "MCPE_"


def is_control_plane_env_var(key: str) -> bool:
    """True for an env var in the control plane's own ``MCPE_*`` config namespace (case-insensitive)
    — i.e. one that may hold the elevator's secrets and must not leak into an untrusted child."""
    return key.upper().startswith(CONTROL_PLANE_ENV_PREFIX)


# The subset of the control plane's own config that is actually secret-bearing. Stripped from the
# (trusted) bridge process's inherited environment too, so an untrusted child can't recover it by
# reading its immediate parent's ``/proc/<ppid>/environ`` on a same-UID host. Non-secret ``MCPE_*``
# config (data dir, base URL, host allowlist) is left for the bridge's own ``get_settings()``.
CONTROL_PLANE_SECRET_ENV = frozenset({
    "MCPE_ADMIN_TOKEN", "MCPE_OIDC_CLIENT_SECRET", "MCPE_LIFECYCLE_SUBSCRIBER_TOKEN",
})


def is_control_plane_secret_env_var(key: str) -> bool:
    """True for a control-plane env var that carries a secret."""
    return key.upper() in CONTROL_PLANE_SECRET_ENV


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix=CONTROL_PLANE_ENV_PREFIX, env_file=".env", extra="ignore")

    @field_validator("*", mode="before")
    @classmethod
    def _strip_env_whitespace(cls, v: object) -> object:
        # Env values often carry stray surrounding whitespace — a trailing space on
        # a compose/.env line, a newline from a mounted secret file. Pydantic's
        # strict scalar parsers reject e.g. "true " as a bool, so trim before coercion.
        return v.strip() if isinstance(v, str) else v

    # --- control plane / edge ---
    host: str = "127.0.0.1"  # socket bind for the control plane (in Docker: 0.0.0.0)
    port: int = 8080
    # Absolute base URL clients use to reach this instance. If unset, derived from
    # host:port. Set MCPE_PUBLIC_BASE_URL to e.g. https://mcp.example.com behind a tunnel.
    public_base_url: str | None = None
    # Comma-separated CIDRs whose peer IPs are treated as loopback for the Host/Origin
    # guard — e.g. a reverse proxy or the Docker bridge gateway forwarding a
    # loopback-published port. Empty by default; a bare bind trusts only real loopback.
    trusted_proxies: str = ""
    # Treat the container's default gateway — the Docker host as seen from inside a
    # bridge-networked container — as a trusted proxy, without hardcoding the per-network
    # gateway CIDR in MCPE_TRUSTED_PROXIES. Lets a *loopback*-published port
    # (-p 127.0.0.1:8080:8080) reaching the container via the host's docker-proxy pass the
    # Host/Origin guard. OPT-IN (default off): under userland-proxy a 0.0.0.0 publish
    # (-p 8080:8080) also presents the gateway as the peer, so enabling this trusts LAN
    # traffic as loopback — only turn it on when the port is published on loopback. The
    # gateway is trusted for the loopback allowance only (the bearer-token gate still
    # applies) and never satisfies the LAN peer gate.
    trust_docker_host: bool = False
    # Comma-separated extra hostnames the Host/Origin guard always trusts, exactly like
    # the host of MCPE_PUBLIC_BASE_URL but for additional origins (a reverse proxy, a
    # tunnel, a second domain). Lets a headless box declare its allowed origins via env
    # without UI access; the runtime allowed_hosts setting still applies under expose.
    allowed_hosts: str = ""
    # Break-glass control-plane admin token: if set, it's always accepted on /api
    # (constant-time compared). Recovers a lost minted token; handy for CI/automation.
    admin_token: str | None = None
    # Force-mint a fresh control (admin) token on boot even when one already exists, then
    # print it — the recovery hatch for a headless box whose admin token was lost. Mints
    # a NEW token (existing ones keep working); unset it after grabbing the token from the
    # logs, or a new one is minted on every restart.
    mint_admin_token: bool = False
    # First-boot seed for the `allow_private_lan` runtime setting. Lets a headless box
    # (no loopback browser to reach the UI) enable LAN access declaratively: set this
    # true and, because LAN access turns control-plane auth on, the startup bootstrap
    # mints an admin token and prints it to the logs. Seeds only when the setting has
    # never been written; the Settings UI is authoritative afterwards.
    allow_private_lan: bool = False
    # First-boot seed for the `docker_runner` runtime setting (root-equivalent — see
    # registry.settings). Lets a headless box enable the docker runner declaratively via
    # MCPE_DOCKER_RUNNER=true. Seeds only when the setting has never been written; the
    # Settings UI is authoritative afterwards.
    docker_runner: bool = False
    # Provision the built-in mcpelevator MCP server (the control plane as MCP, at
    # /s/mcpelevator/mcp) on boot when it's missing. MCPE_CONTROL_MCP=false skips that;
    # an existing one is left as is. Turn it off in Settings instead.
    control_mcp: bool = True
    experimental_workbook_uploads: bool = False
    experimental_notebook_events_server: str = ""
    plugin_discovery: bool = True
    plugin_recovery: bool = False
    # Optional instance-wide lifecycle event destination and its dedicated credential.
    lifecycle_subscriber_url: AnyHttpUrl | None = None
    lifecycle_subscriber_token: SecretStr | None = None

    @field_validator("lifecycle_subscriber_url", mode="before")
    @classmethod
    def _empty_lifecycle_subscriber_url(cls, value: object) -> object:
        return (value.strip() or None) if isinstance(value, str) else value

    @field_validator("lifecycle_subscriber_url")
    @classmethod
    def _subscriber_url_without_credentials(cls, url: AnyHttpUrl | None) -> AnyHttpUrl | None:
        if url is not None and (url.username is not None or url.password is not None):
            raise ValueError("set the subscriber token separately from the URL")
        return url
    # Cloudflare Access in front of this instance: the team domain
    # (e.g. "myteam.cloudflareaccess.com") and the Access application's AUD tag
    # (comma-separated for several apps). With both set, the built-in mcpelevator server
    # accepts the edge's signed Cf-Access-Jwt-Assertion and runs calls as the user whose
    # name is the signed-in email (see app.auth.cf_access).
    cf_access_team_domain: str = ""
    cf_access_aud: str = ""
    # First-boot seeds for the oidc_* runtime settings (single sign-on), each written only
    # when that setting has never been written; the Settings UI is authoritative after.
    # oidc_scopes and oidc_allowed_tenants are comma-separated. The client secret is no
    # seed: when set it always wins over the stored one, and bridges never inherit it
    # (CONTROL_PLANE_SECRET_ENV).
    oidc_enabled: bool = False
    oidc_discovery_url: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: str = ""
    oidc_label: str = ""
    oidc_scopes: str = ""
    oidc_identity_claim: str = ""
    oidc_allowed_tenants: str = ""
    # Unset (None) leaves the default (on); unlike the other seeds, false is a value.
    oidc_require_verified_email: bool | None = None
    # Group mapping seeds; the lists are comma-separated.
    oidc_groups_claim: str = ""
    oidc_allowed_groups: str = ""
    oidc_admin_groups: str = ""
    oidc_local_runner_groups: str = ""
    oidc_allowed_domains: str = ""
    # Seed for oauth_member_access ("additive" or "owner_only"); empty leaves the default.
    oauth_member_access: str = ""
    # Seed for just-in-time provisioning of a User on a first sign-in that matches none.
    oidc_provisioning: bool = False
    # Seed for oidc_session_max_age_s, the hard cap on a Sign-in session (seconds, 300 to 2592000).
    oidc_session_max_age_s: int = 0
    # Catalog: keep a local copy of each directory (data_dir/catalog-mirror.db), synced
    # in the background, so browsing doesn't depend on the upstream being up. The MCP
    # Registry promises no uptime and asks consumers to sync about hourly.
    catalog_mirror: bool = True
    # Glama's directory API requires a key (https://glama.ai/settings/api-keys). Without
    # one the Glama directory isn't offered at all.
    glama_api_key: str = ""
    # Debug mode: DEBUG logging everywhere (bridges too), a one-line trace of every
    # request with credentials fingerprinted, and an admin-only diagnostics bundle at
    # GET /api/debug. Off by default; see app.debug.
    debug: bool = False
    # Level for the control plane's own logs when debug mode is off (server starts,
    # failures and why, stops). DEBUG, INFO, WARNING or ERROR; see app.logconfig.
    log_level: str = "INFO"
    # uvicorn's one-line-per-request access log ("GET /api/servers/… 200 OK") in the
    # container log when debug mode is off. Off by default: the UI polls, so it buries
    # the lines that matter. Debug mode always shows requests (and traces them).
    access_log: bool = False

    # --- data / persistence ---
    data_dir: Path = Path("./data")
    db_path: Path | None = None  # derived from data_dir if unset

    # --- frontend static build (served by FastAPI in prod) ---
    frontend_dir: Path = Path("../frontend/build")

    # --- bridge / supervisor ---
    bridge_host: str = "127.0.0.1"  # loopback host for per-server bridge processes
    # Below the OS ephemeral ranges (macOS 49152-65535, Linux 32768-60999), so an outbound
    # connection never sits on a port a bridge needs.
    port_range_start: int = 20000
    port_range_end: int = 20200
    max_running: int = 50
    start_timeout_s: float = 120.0  # generous: covers npx/uvx cold-start install
    # Deadline for a repository server's checkout + post-clone build (app.runners.repo);
    # a first clone-and-build can take minutes, far past start_timeout_s.
    repo_build_timeout_s: float = 900.0
    health_interval_s: float = 10.0
    restart_budget: int = 5  # consecutive failed (re)starts before -> FAILED
    restart_stable_s: float = 60.0

    @field_validator("start_timeout_s")
    @classmethod
    def _positive_start_timeout(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("start_timeout_s must be greater than zero")
        return value

    @field_validator("repo_build_timeout_s")
    @classmethod
    def _positive_repo_build_timeout(cls, value: float) -> float:
        # `nan <= 0` is False and `inf` overflows the deadline's timedelta, so neither
        # may pass: both would fail every checkout with an opaque error.
        if not math.isfinite(value) or value <= 0:
            raise ValueError("repo_build_timeout_s must be a finite number greater than zero")
        return value

    @field_validator("restart_budget")
    @classmethod
    def _positive_restart_budget(cls, value: int) -> int:
        if value < 1:
            raise ValueError("restart_budget must be at least one")
        return value

    @field_validator("restart_stable_s")
    @classmethod
    def _nonnegative_restart_stable(cls, value: float) -> float:
        if value < 0:
            raise ValueError("restart_stable_s must not be negative")
        return value

    @property
    def resolved_db_path(self) -> Path:
        return self.db_path or (self.data_dir / "mcpelevator.db")

    @property
    def base_url(self) -> str:
        if self.public_base_url:
            return self.public_base_url.rstrip("/")
        # 0.0.0.0 / :: are bind addresses, not reachable hosts — a client following
        # such a URL would send Host: 0.0.0.0 and fail the allowlist. Advertise
        # loopback instead; set MCPE_PUBLIC_BASE_URL for a real off-host URL.
        host = "127.0.0.1" if self.host in ("0.0.0.0", "::", "") else self.host
        if ":" in host:  # bracket an IPv6 literal so the URL is well-formed
            host = f"[{host}]"
        return f"http://{host}:{self.port}"

    @property
    def public_host(self) -> str | None:
        """Hostname of MCPE_PUBLIC_BASE_URL, if set — an operator-declared trusted
        host that the Host/Origin guard always allows (so the advertised public URL
        doesn't 403 itself before the operator can add it to the allowlist)."""
        return host_only(self.public_base_url) if self.public_base_url else None

    @property
    def extra_allowed_hosts(self) -> list[str]:
        """Hostnames from MCPE_ALLOWED_HOSTS, normalized and de-duped — the Host/Origin
        guard always trusts these (see ``app.auth.middleware.request_allowlist``)."""
        seen: list[str] = []
        for raw in self.allowed_hosts.split(","):
            host = host_only(raw)
            if host and host not in seen:
                seen.append(host)
        return seen

    @property
    def backend_root(self) -> Path:
        # .../backend (parent of the app package) — the cwd/PYTHONPATH for child
        # bridge processes so `python -m app.bridge.host` resolves.
        return Path(__file__).resolve().parents[1]


@lru_cache
def get_settings() -> Settings:
    return Settings()
