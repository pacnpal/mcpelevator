"""Runtime settings endpoints: bind mode, Host/Origin allowlist, default auth."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlmodel import Session
from starlette.requests import Request

from app import public_url
from app.api.schemas import SettingsInfo, SettingsUpdate
from app.api.util import oauth_public_base, resync_groups
from app.auth import oidc
from app.auth import principal as principal_mod
from app.auth.control_plane import (
    admin_credential_presented,
    enforcement_enabled,
    would_lock_out,
)
from app.auth.principal import Principal, require_admin
from app.db import get_engine, get_session, repo
from app.plugins.policy_routes import router as policy_router
from app.plugins.preview import router as blueprint_router
from app.plugins.router import router as plugins_router
from app.registry import service
from app.registry import settings as runtime_settings

router = APIRouter()
router.include_router(plugins_router)
router.include_router(blueprint_router)
router.include_router(policy_router)


def _info(values: dict, session: Session, request: Request) -> SettingsInfo:
    # SettingsInfo declares the SPA-facing subset; the group registry is served by its
    # own /api/groups router, so drop any keys (e.g. "groups") not in the model.
    info = SettingsInfo(**{k: values[k] for k in SettingsInfo.model_fields if k in values})
    # control_mcp isn't a stored setting: it IS the built-in server's enabled flag.
    builtin = service.get_builtin(session)
    info.control_mcp = bool(builtin and builtin.enabled)
    # Anchored on the same base as the upstream-OAuth callback.
    info.oidc_redirect_uri = f"{oauth_public_base(request)}/api/auth/oidc/callback"
    info.scim_base_url = f"{oauth_public_base(request)}/scim/v2"
    return info


@router.get("/settings", response_model=SettingsInfo)
async def get_settings(request: Request, session: Session = Depends(get_session)):
    return _info(runtime_settings.read_all(session), session, request)


async def _finish_public_url_check(request: Request, session: Session, pending: dict) -> dict:
    # Save and recheck both fence late results against the revision they started with.
    outcome = await public_url.check(pending["url"], request.app.state.public_url_key)
    repo.setting_replace_if_current(session, "public_url_check", pending, {**pending, **outcome})
    return runtime_settings.read_all(session)


@router.post("/settings/public-url/check", response_model=SettingsInfo)
async def recheck_public_url(request: Request, principal: Principal = Depends(require_admin)):
    with Session(get_engine()) as session:
        # Snapshot the currently saved URL and claim its new check revision together.
        session.execute(text("BEGIN IMMEDIATE"))
        if not principal_mod.admin_now(session, principal):
            raise HTTPException(status_code=403, detail="admin role required")
        url = runtime_settings.public_base_url(session)
        if url:
            pending = runtime_settings.new_public_url_check(url)
            repo.setting_set_many(session, {"public_url_check": pending})
            values = await _finish_public_url_check(request, session, pending)
        else:
            session.commit()
            values = runtime_settings.read_all(session)
        return _info(values, session, request)


# GET stays readable by any authenticated principal — the SPA's add-server form
# reads docker_runner/default_auth_provider — but writes are admin-only.
@router.patch("/settings", response_model=SettingsInfo, dependencies=[Depends(require_admin)])
async def update_settings(
    payload: SettingsUpdate,
    request: Request,
    session: Session = Depends(get_session),
    principal: Principal = Depends(require_admin),
):
    changes = {k: v for k, v in payload.model_dump().items() if v is not None}
    control_mcp = changes.pop("control_mcp", None)
    if control_mcp is not None and service.get_builtin(session) is None:
        # Checked before any write so the rest of the patch isn't committed either.
        raise HTTPException(
            status_code=409,
            detail="the built-in mcpelevator server isn't provisioned (MCPE_CONTROL_MCP=false)",
        )
    try:
        await oidc.check_settings(runtime_settings.read_all(session), changes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    toggled: list[str] = []
    # An admin's Sign-in session can turn enforcement on only when this same write
    # doesn't end it (a new provider, or SSO turned off). Read before the write stages.
    session_counts = enforcement_enabled(session) or not runtime_settings.ends_sign_in_sessions(
        session, changes
    )

    pending_check = None

    def guard(s: Session) -> None:
        nonlocal pending_check
        # control_mcp is the built-in row's enabled flag, staged in this same
        # transaction (and flushed, so even a toggle-only patch takes the write
        # lock): the checks below then cover it, and it commits or rolls back with
        # the rest of the patch.
        builtin = service.get_builtin(s)
        if control_mcp is not None and builtin is not None and builtin.enabled != control_mcp:
            builtin.enabled = control_mcp
            s.add(builtin)
            s.flush()
            toggled.append(builtin.id)
        # Both checks run inside the settings write transaction (under the write
        # lock, AFTER the staged changes flushed), so nothing can change between
        # check and commit:
        # 1) Refuse to switch enforcement on unless THIS request presents an
        #    ADMIN-resolving credential (would_lock_out) — a token delete racing
        #    this enable can't remove the last admin credential between the check
        #    and the commit, and a member login can't flip enforcement on and
        #    strand the box; the UI guards this too.
        if would_lock_out(request, s, changes, sign_in_counts=session_counts):
            raise HTTPException(
                status_code=400,
                detail="authenticate with an admin token before enabling control-plane auth",
            )
        # 2) Re-authorize the CALLER. Token-bound principals re-check their
        #    credential and role (a demotion/revocation commits under the config
        #    lock and must fail this queued write). The enforcement-off synthetic
        #    needs its own rule because enforcement_enabled here reads the STAGED
        #    values: when this very request is the one flipping enforcement on,
        #    the local operator is still the legitimate caller — provided they
        #    presented an admin credential (which check 1 already demanded). A
        #    CONCURRENT flip (committed by another request while this one queued)
        #    is caught the same way: enforcement now reads on, no admin credential
        #    on this request -> rejected.
        if principal is principal_mod.LOCAL_ADMIN:
            # Judged against the COMMITTED policy on a SEPARATE session: this
            # guard runs post-flush, so reading enforcement via ``s`` would see
            # this request's own staged values — and an anonymous pre-enable
            # request staging control_plane_auth back to "auto" could then roll
            # back a concurrently committed enable while appearing unenforced.
            with Session(get_engine()) as committed:
                enforced_before_this_write = enforcement_enabled(committed)
            if enforced_before_this_write and not admin_credential_presented(request, s):
                raise HTTPException(status_code=403, detail="admin role required")
        elif not principal_mod.admin_now(s, principal):
            raise HTTPException(status_code=403, detail="admin role required")

        if "public_base_url" in changes:
            pending_check = repo.setting_get(s, "public_url_check")
        repo.record_config_save(s, changes, defaults=runtime_settings.DEFAULTS, extra_change=bool(toggled))

    auth_changed = "default_auth_provider" in changes
    try:
        if auth_changed:
            # Hold the hub lock across the write so the reconciler cannot rebuild an
            # old bundle between invalidation and commit. Requests see 503 until the
            # new provider's member set is ready.
            async with request.app.state.groups.auth_transition():
                values = runtime_settings.write(session, changes, guard=guard)
        else:
            # Invariants (enum settings + the host allowlist) are enforced in the SSOT
            # writer; the guard runs under its write lock. Surface ValueError as a 400.
            values = runtime_settings.write(session, changes, guard=guard)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        if auth_changed:
            await resync_groups(request)
    # Gate changes apply at once instead of waiting for the next poll interval (which an
    # operator may have lengthened): docker_runner stops running docker units via the
    # nudged reconcile, and an idle_timeout_s change re-evaluates quiescence (notably,
    # dropping it to 0 resumes already-idle servers).
    if changes.keys() & {"docker_runner", "idle_timeout_s"}:
        request.app.state.supervisor.nudge()
    if toggled:
        # Same supervisor follow-up as POST /servers/{id}/enable|disable on that row.
        sup = request.app.state.supervisor
        if control_mcp:
            sup.request_activation(toggled[0])
        else:
            sup.cancel_activation_request(toggled[0])
            sup.nudge()
    if pending_check:
        # The new Host must already be committed when the health request comes back.
        # A concurrent save or clear supersedes this revision, even for the same URL.
        values = await _finish_public_url_check(request, session, pending_check)
    result = _info(values, session, request)
    # A default-auth change must converge the group hub BEFORE this returns, not on the
    # next reconcile: every /g dispatcher enforces the NEW default auth on the very next
    # request, so a bearer->none downgrade must not leave a group's OLD mounted set
    # (which may include bearer-only members) serveable in the gap. sync() is
    # lock-serialized and its lifespans run in their own tasks, so calling it here is safe.
    return result
