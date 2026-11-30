"""ASGI dispatcher for group endpoints, mounted at ``/g``.

Registered BEFORE the SPA catch-all mount (registration order wins). The group name
is dynamic — the first path segment after ``/g`` — so this parses it and looks it up
in the registry. The gate sequence mirrors the per-server proxy exactly: existence
(is ``<name>`` a registered group?), then ``enforce()`` (Host/Origin allowlist +
per-group auth), then liveness — before delegating to the group's current FastMCP app.

Deterministic behavior:

- **Unknown group name** -> 404 with the same body the ``/s`` proxy returns for
  an unknown slug ("unknown group"). Never a 500.
- **Known group, nothing built yet** (transient during startup/swap) -> 503.
- **Known but empty group** (no running members) -> the hub still builds a valid
  (tool-less) bundle, so ``initialize`` succeeds and ``tools/list`` is ``[]``.

A tool called through a bundle is counted against the member that owns it, so
group traffic shows up in the same per-server / per-tool usage as a direct ``/s``
call (see :func:`_record_group_usage`).

Scope surgery: a request to ``/g/<name>/mcp`` arrives here behind the ``/g``
mount. ``root_path`` includes both an optional outer ``app_root_path`` and ``/g``,
while ``path`` may omit that app prefix when a proxy already stripped it. Deriving
the routing root relative to ``app_root_path``, then extending it to ``/g/<name>``,
makes the group's inner app (built with ``path="/mcp"``) resolve the route to
``/mcp`` in either deployment shape.
"""

from __future__ import annotations

from fastapi import HTTPException
from mcp_types.version import HANDSHAKE_PROTOCOL_VERSIONS
from sqlmodel import Session
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import get_route_path
from starlette.types import Message, Receive, Scope, Send

from app import usage
from app.plugins.notebook_revisions import EVENTS_DISPATCH
from app.account_setup.access import OWNER_HEADER, OWNER_SCOPE
from app.auth.bearer import _bearer_token
from app.util import hash_token
from app.auth.middleware import enforce
from app.auth.sign_in import BROWSER_HEADERS
from app.db import get_engine
from app.groups import registry
from app.groups.hub import GroupHub, _Counting, group_server
from app.outcomes.member import VERIFICATION_GUARD
from app.runners.builtin import GROUP_HEADER, ORIGINAL_HOST_HEADER
from app.usage import attribution


async def _record_group_usage(
    request: Request, receive: Receive, mounted: dict[str, str]
) -> Receive:
    """Count a tool called through the bundle against the MEMBER that owns it,
    and return the receive channel the inner app should read.

    A tool reached through a group is the same tool call a direct ``/s`` request
    would make, so it belongs in the same counters — the hub namespaces tools by
    slug (``<slug>_<tool>``), which is exactly the attribution this needs. Non-tool
    group traffic (``initialize``, ``tools/list``) is deliberately NOT counted: it
    fans out to every member, and charging each one would invent traffic none of
    them individually received.

    Attribution is resolved against the members the hub is CURRENTLY serving, not
    the group's configured membership: a member that is stopped, has `mcp_http`
    off, or is excluded by the anti-downgrade rule is in the registry but has no
    provider in the bundle, so a call naming its namespace gets a tool-not-found —
    crediting it would let any caller inflate a server the request never reached.

    `mounted` carries the server id with the slug, so this stays off the database:
    resolving a namespace by loading every registered server would put O(servers)
    of synchronous ORM work on the event loop for every group call, in the one
    place the design keeps deliberately in-memory.

    Reading the body consumes the ASGI stream, so every message pulled off it is
    replayed to the inner app in order — usage accounting never changes what the
    group serves.

    The stream is read directly rather than through `Content-Length`, which is
    OPTIONAL: a chunked or HTTP/2 client sends none, and gating on it meant every
    group tool call from such a client was served normally and counted nowhere.
    The parse cap does the bounding instead, and does it on what actually arrives
    rather than on what a header claims: reading stops the moment the cap is
    passed, so at most the cap plus one chunk is ever held."""
    if request.method != "POST" or not mounted:
        return receive
    # A declared length over the cap is the one case worth short-circuiting: the
    # body is known to be unparseable before a byte of it is buffered. An absent
    # or unparseable header says nothing and is NOT a reason to skip.
    raw_length = request.headers.get("content-length")
    try:
        if raw_length is not None and int(raw_length) > attribution.MAX_PARSE_BYTES:
            return receive
    except ValueError:
        pass

    buffered: list[Message] = []
    chunks: list[bytes] = []
    size = 0
    body: bytes | None = None
    try:
        while True:
            message = await receive()
            buffered.append(message)
            if message["type"] != "http.request":
                break  # http.disconnect — nothing to count, but replay what we hold
            chunk = message.get("body", b"")
            chunks.append(chunk)
            size += len(chunk)
            if size > attribution.MAX_PARSE_BYTES:
                break  # over the cap: stop READING, so the buffer stays bounded
            if not message.get("more_body", False):
                body = b"".join(chunks)
                break
    except Exception:
        # The client went away (or the stream couldn't be read). Nothing to count —
        # hand back the real channel and let the inner app see the disconnect it
        # would have seen without us.
        return receive

    index = 0

    async def replay():
        # The buffered messages in order, then back to the real channel so the
        # inner app still sees the rest of a capped body, and any http.disconnect.
        nonlocal index
        if index < len(buffered):
            message = buffered[index]
            index += 1
            return message
        return await receive()

    if body is not None:
        for name in attribution.tools_from_body(body):
            hit = attribution.split_namespaced(name, mounted)
            if hit is not None:
                usage.record(mounted[hit[0]], [hit[1]])
    return replay


class GroupDispatch:
    def __init__(self, hub: GroupHub) -> None:
        self._hub = hub

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":  # pragma: no cover — Mount only routes http here
            raise RuntimeError("GroupDispatch only handles http")

        # A proxy may strip app_root_path from path while Starlette still accumulates it
        # into root_path. In that shape, route against only this app's mount portion
        # ("/g"); when path retains the outer prefix, keep the accumulated root instead.
        path = scope["path"]
        root_path = scope.get("root_path", "")
        app_root_path = scope.get("app_root_path", "")
        path_includes_app_root = path == app_root_path or path.startswith(
            f"{app_root_path}/"
        )
        routing_root_path = root_path
        if app_root_path and not path_includes_app_root:
            routing_root_path = root_path.removeprefix(app_root_path)

        route_scope = dict(scope)
        route_scope["root_path"] = routing_root_path
        route_path = get_route_path(route_scope)  # -> "/<name>/<rest>"
        name, _, subpath = route_path.lstrip("/").partition("/")
        if not name:
            await Response("unknown group", status_code=404)(scope, receive, send)
            return

        request = Request(scope, receive)
        with Session(get_engine()) as session:
            known = registry.exists(session, name)
        if not known:
            # indistinguishable from a nonexistent slug (same shape as the proxy's 404)
            await Response("unknown group", status_code=404)(scope, receive, send)
            return

        try:
            await enforce(request, group_server(name))
        except HTTPException as exc:
            # raw ASGI — render the exception the way FastAPI's handler would,
            # preserving WWW-Authenticate etc.
            response = JSONResponse(
                {"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers
            )
            await response(scope, receive, send)
            return

        if subpath == "mcp" and (observe := scope.get(EVENTS_DISPATCH)):
            response = await observe(request)
            await response(scope, receive, send)
            return

        inner = self._hub.app_for(name)
        if inner is None:
            await Response("group not ready", status_code=503)(scope, receive, send)
            return

        # Delegate to the group's inner app. Extend the routing root by the group name
        # so the inner app (built with path="/mcp") resolves the remainder to "/mcp".
        # app_root_path remains on the scope for external URL generation.
        sub_scope = dict(scope)
        if owner_token := request.headers.get(OWNER_HEADER) or _bearer_token(request):
            sub_scope[OWNER_SCOPE] = hash_token(owner_token)
        sub_scope["root_path"] = routing_root_path + "/" + name
        # The built-in member's bridge forwards this request's headers to /api/mcp,
        # which names the caller's address in URLs from this header (as the /s proxy
        # sets it). Replace any client-sent copy with the Host enforce() validated.
        # GROUP_HEADER tells it the request came through a bundle, so its prompts
        # name tools with the slug prefix the bundle gives them. A Sign-in session's
        # cookie and CSRF header never reach a member.
        ours = (
            ORIGINAL_HOST_HEADER.encode(), GROUP_HEADER.encode(), OWNER_HEADER.encode(),
            *(h.encode() for h in BROWSER_HEADERS),
        )
        sub_scope["headers"] = [(k, v) for k, v in scope["headers"] if k not in ours] + [
            (ORIGINAL_HOST_HEADER.encode(), request.headers.get("host", "").encode("latin-1")),
            (GROUP_HEADER.encode(), name.encode()),
        ]

        # Idle bookkeeping: an authenticated group request counts as in-flight
        # traffic for every member for the WHOLE delegation — a long-lived
        # Streamable-HTTP/SSE stream through the bundle must not have a member
        # bridge quiesced from under it; request_finished restarts each member's
        # idle clock when the stream closes. (Group requests don't WAKE idle
        # members — the bundle mounts running members only, and remounting happens
        # on the reconcile that follows a wake.) app.state.supervisor is assigned
        # in the lifespan before any request is served — fail fast if missing.
        #
        # The window OPENS BEFORE usage buffers the body: reading a slow upload can
        # take longer than a member's idle deadline, and a request already accepted
        # must not have its bridge stopped out from under it mid-upload.
        #
        # Scoped to the MOUNTED members, not the registry's: a configured member
        # that is running but excluded from this bundle (its auth is stricter than
        # the group's) serves none of this request, so holding it in flight would
        # keep an unrelated bridge awake and reset its idle clock for traffic it
        # never saw. Snapshotted ONCE so start and finish stay balanced even if a
        # reconcile swaps the instance mid-request.
        #
        # A GET is a session's standalone stream (the bundle is stateful), and a
        # subscriptions/listen POST is a 2026-07-28 caller's equivalent: each stays open
        # for as long as the client is connected and carries the bundle's own
        # notifications, not a member's call, so it holds no member awake. Mcp-Method is
        # trusted only where the SDK checks it against the body: on a request its
        # MCP-Protocol-Version routes down the modern path (any version that isn't a
        # handshake one, the same test the SDK's session manager applies).
        mounted = self._hub.mounted_members(name)
        # Only in-process saved verification attaches a guard to the ASGI scope.
        verification = scope.get(VERIFICATION_GUARD)
        if verification is not None:
            try:
                verification.authorize()
            except HTTPException as exc:
                await JSONResponse({"detail": exc.detail}, status_code=exc.status_code)(
                    scope, receive, send
                )
                return
        app = scope.get("app")
        supervisor = app.state.supervisor if app is not None else None
        version = request.headers.get("mcp-protocol-version")
        stream = request.method == "GET" or (
            version is not None
            and version not in HANDSHAKE_PROTOCOL_VERSIONS
            and request.headers.get("mcp-method") == "subscriptions/listen"
        )
        # A gateway diagnostic carries its selected generation in-process. Check it
        # after authorization, before delegating. Its discovery does not renew idle leases.
        diagnostic = scope.get("mcpe.group_diagnostic")
        if diagnostic and request.method != "DELETE" and not diagnostic():
            await Response(status_code=409)(scope, receive, send)
            return
        leased = {} if stream or diagnostic else mounted
        for member_id in leased.values():
            if supervisor is not None:
                supervisor.request_started(member_id)
        # Hold the instance from its selection, not from when delegation starts:
        # usage may await the body first, and a swap in that window must not close
        # it. Nothing above awaits since app_for, so `mounted` is this instance's
        # own members and attribution and idle leases match the app that serves.
        held = isinstance(inner, _Counting)
        if held:
            inner.hold()
        try:
            # Count the tool calls this request carries (see _record_group_usage),
            # which may consume + replay the body. Only the bundle's own endpoint
            # counts — the inner app is mounted at "/mcp" alone, so a POST to any
            # other subpath 404s there and served nothing.
            #
            # Matched EXACTLY: "mcp/" and "mcp//" are 307s back to "/mcp", not
            # calls. Stripping slashes here counted the redirect AND the request
            # the client then followed it with, so one tool call landed twice.
            # Verification has its own outcome at the observed member dispatch.
            if subpath == "mcp" and not diagnostic and verification is None:
                receive = await _record_group_usage(request, receive, mounted)
            await inner(sub_scope, receive, send)
        finally:
            if held:
                inner.release()
            for member_id in leased.values():
                if supervisor is not None:
                    supervisor.request_finished(member_id)
