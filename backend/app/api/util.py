"""Shared API helpers."""

from __future__ import annotations

import logging

from starlette.requests import Request

from app.config import get_settings
from app.registry.settings import public_base_url

logger = logging.getLogger(__name__)


async def resync_groups(request: Request) -> None:
    """Converge the group hub NOW instead of on the next reconcile, so a membership- or
    auth-affecting change (a server delete/edit, a group write, a default-auth change)
    takes effect before the handler returns rather than leaving a stale mounted set
    serveable in the gap. Shared fail-safe used by the server, group, and settings
    routers: ``sync()`` isolates per-group failures internally (a bad group fails closed
    to 503 without blocking the rest), so a raised exception here is a broader failure —
    fail every group closed, log the traceback, and let the reconciler re-converge on its
    next pass; never fail the already-committed write. ``sync()`` is lock-serialized and
    task-safe."""
    try:
        await request.app.state.groups.sync(request.app.state.supervisor)
    except Exception:  # the registry write already committed; don't fail the call
        logger.exception("group resync failed")
        await request.app.state.groups.close()


def base_url(request: Request, *, forwarded_https: bool = False) -> str:
    """Base URL for copyable links (server copy menu, group endpoints). Prefer the
    operator-declared public URL; otherwise use the host the client actually reached
    us on — so a LAN device (with ``allow_private_lan``) copies
    ``http://192.168.1.50:8080/...`` rather than the ``0.0.0.0``→``127.0.0.1`` rewrite
    baked into ``settings.local_base_url``. The Host header is already validated by the
    control-plane allowlist before any handler runs, so it's a trusted value here.
    Falls back to the derived settings URL when there's no Host."""
    configured = public_base_url()
    if configured:
        return configured
    host = request.headers.get("host", "").strip()
    if host:
        scheme = "https" if forwarded_https else request.url.scheme or "http"
        return f"{scheme}://{host}"
    return get_settings().local_base_url


def copy_base_url(request: Request) -> str:
    """Base URL for the copyable endpoint links the UI hands out (``urls`` on server
    summaries, group endpoints). ``base_url`` plus one display-only step: behind an
    HTTPS-terminating reverse proxy without a configured public URL, the app hop is
    plain ``http``, and an ``http://`` link is refused by hosted clients (Claude
    web/mobile, ChatGPT) even though the box is reachable over https. Honoring
    ``X-Forwarded-Proto: https`` here only changes the scheme of a URL shown back to
    the same requester, so it is trusted from any client. Security-relevant URLs
    (inbound-OAuth resource metadata, ``auth/oauth.py``) keep their own stricter
    rule and do not use this."""
    return base_url(request, forwarded_https=request_scheme(request) == "https")


def oauth_public_base(request: Request) -> str:
    """The base URL upstream-OAuth artifacts are anchored on: the redirect callback
    the provider sends the browser back to, and the client metadata document (CIMD)
    the provider fetches. Same derivation as ``base_url``, with one extra step: behind
    an HTTPS-terminating reverse proxy without a configured public URL, the ASGI
    request scheme is the plain ``http`` of the proxy→app hop; honor
    ``X-Forwarded-Proto`` so the advertised URLs are ``https`` (OAuth providers reject
    non-loopback http redirect URIs, and CIMD client ids must be https). The
    operator-declared public URL still wins when set."""
    return base_url(request, forwarded_https=request_scheme(request) == "https")


def request_scheme(request: Request) -> str:
    """The scheme this request arrived over at the edge: the ASGI scheme, or
    ``X-Forwarded-Proto: https`` from a TLS-terminating proxy."""
    forwarded = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return "https" if forwarded == "https" or request.url.scheme == "https" else "http"
