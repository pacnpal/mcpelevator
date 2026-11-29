"""Supervisor — the single owner of runtime state.

API handlers never spawn or kill processes. They write desired state (SQLite) and
``nudge()`` this reconciler, which converges actual -> desired (Kubernetes-style).
That indirection is what makes the system idempotent and deterministic: re-running
``reconcile_once`` with unchanged desired state is a no-op, and ``config_hash`` is
the anchor that decides when a restart is actually needed.

The supervisor starts desired Servers, stops undesired ones, replaces activations
on launch-config changes, and persists observed state. Each ServerUnit owns its
bounded retry policy; this reconciler replaces it after a Stable run ends.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import datetime, timedelta
from functools import partial
from typing import Awaitable, Callable, NamedTuple, Optional

from sqlmodel import Session

from app.config import get_settings
from app.db import get_engine, repo
from app.db.models import Server, utcnow
from app.plugins.publication_activation import observe_activation
from app.registry import service as registry_service
from app.registry import settings as runtime_settings
from app.runners.docker import DOCKER_BIN, LABEL_KEY
from app.supervisor.ports import PortAllocator
from app.supervisor.unit import HealthCheck, ServerUnit

logger = logging.getLogger(__name__)

# `docker ps` Go-template that prints "<container-id> <server-id-label>" per line, so the
# boot sweep can keep only containers whose label value is a server in THIS instance's DB.
_PS_FORMAT = '{{.ID}} {{.Label "' + LABEL_KEY + '"}}'

# Backoff bounds for retrying a teardown that raised (see ``Supervisor._stop``). A
# failing stop is often instant (a missing docker binary, a refused socket), and the
# "stopping" state it sets on the way notifies the supervisor, which nudges the
# reconcile loop past its interval wait — so an unthrottled retry would spin.
_TEARDOWN_RETRY_MIN_S = 1.0
_TEARDOWN_RETRY_MAX_S = 60.0


class _Quarantine(NamedTuple):
    """A unit whose teardown failed: when its stop may be retried, and the delay that
    produced that time (doubled on each further failure, capped)."""

    retry_at: datetime
    delay: float


async def _run_docker_capture(argv: list[str], *, timeout: float) -> Optional[str]:
    """Run a docker CLI command and return its stdout (decoded), or ``None`` on any failure.

    Best-effort and non-blocking (async subprocess, not ``subprocess.run``) so a slow/wedged
    daemon can't stall the caller. On timeout the child is killed AND awaited (no zombie).
    Returns ``None`` for a missing CLI, unreachable daemon, non-zero exit, or timeout."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
    except (FileNotFoundError, OSError):
        return None
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        return None
    if proc.returncode != 0:
        return None
    return out.decode(errors="replace")


class Supervisor:
    def __init__(self) -> None:
        settings = get_settings()
        self.ports = PortAllocator(
            settings.port_range_start, settings.port_range_end, settings.bridge_host
        )
        self.max_running = settings.max_running
        self.interval = settings.health_interval_s
        self.units: dict[str, ServerUnit] = {}
        self._activation_requests: dict[str, datetime] = {}
        # Idle quiescence (wake-on-request): last proxy traffic per server, the
        # set of enabled servers deliberately stopped for inactivity, and the
        # count of proxied requests currently in flight (a long-lived SSE stream
        # holds one — it must keep its bridge alive even with no new requests).
        # An id in ``_idle`` is DESIRED-but-quiesced — reconcile skips starting it
        # until an activation request (the proxy's wake, or an operator action)
        # clears it.
        self._last_activity: dict[str, datetime] = {}
        self._idle: set[str] = set()
        self._in_flight: dict[str, int] = {}
        # Units whose ``stop()`` RAISED and were put back (see ``_stop``). The unit is
        # registered but its process may still be alive, and its state ("stopping")
        # matches none of the re-derive branches in the sweep — so the id is quarantined
        # here and reconcile retries the teardown, on a backoff, until it succeeds.
        self._teardown_failed: dict[str, _Quarantine] = {}
        self._unit_lock = asyncio.Lock()
        self._stopped_work: dict[str, asyncio.Event] = {}
        self._nudge = asyncio.Event()
        self._stopping = False
        # Fired after each reconcile pass so a dependent (the group hub) can
        # converge on the new topology. The supervisor stays group-unaware.
        self.on_converged: Optional[Callable[[], Awaitable[None]]] = None
        self.cancel_account_viewer: Optional[Callable[[str], Awaitable[bool]]] = None
        # The last start refusal logged per server (forbidden docker, max_running, no
        # free port). Reconcile re-derives these every pass; logging each once until it
        # changes or clears keeps the log readable.
        self._logged_start_errors: dict[str, str] = {}

    # --- lookups (used by the reverse proxy + API) ----------------------- #

    def unit(self, server_id: str) -> Optional[ServerUnit]:
        return self.units.get(server_id)

    def unit_by_slug(self, slug: str) -> Optional[ServerUnit]:
        return next((u for u in self.units.values() if u.slug == slug), None)

    def endpoint(self, slug: str) -> Optional[tuple[str, int]]:
        u = self.unit_by_slug(slug)
        if u is not None and u.state == "running" and u.port is not None:
            return (u.host, u.port)
        return None

    def running_endpoints(self) -> list[tuple[str, str, str, int]]:
        """``(server_id, slug, host, port)`` for every unit currently running —
        the live topology the group hub mounts from."""
        return [
            (server_id, u.slug, u.host, u.port)
            for server_id, u in self.units.items()
            if u.state == "running" and u.port is not None
        ]

    def rename_slug(self, server_id: str, slug: str) -> None:
        """Update a live unit's routing slug in place (no restart).

        The slug is only a proxy routing key — the bridge subprocess doesn't use it
        and ``config_hash`` excludes it, so the reconciler won't re-derive the unit on
        a rename. Point the running unit at the new slug here so ``/s/<new>/`` resolves
        immediately; if the server isn't running this is a no-op (a later start
        snapshots the persisted slug)."""
        unit = self.units.get(server_id)
        if unit is not None:
            unit.slug = slug

    def activation_requested_at(self, server_id: str):
        return self._activation_requests.get(server_id)

    def teardown_error(self, server_id: str) -> Optional[str]:
        """Why this server's stop is being retried, or None if it isn't.

        A quarantined unit sits in "stopping" while the sweep retries its teardown on a
        backoff, and the API renders an enabled server in that state as an ordinary
        queued restart — so without this the operator watches a spinner that never
        resolves and never says why."""
        if server_id not in self._teardown_failed:
            return None
        unit = self.units.get(server_id)
        return (getattr(unit, "last_error", None) if unit is not None else None) or (
            "stop failed"
        )

    def request_activation(self, server_id: str) -> None:
        self._activation_requests[server_id] = utcnow()
        self.nudge()

    def cancel_activation_request(self, server_id: str) -> None:
        self._activation_requests.pop(server_id, None)

    # --- idle quiescence (wake-on-request) -------------------------------- #

    def mark_activity(self, server_id: str) -> None:
        """Record proxy traffic for a server so the idle sweep doesn't quiesce it.
        Called on every proxied /s request (and for each member on /g requests)."""
        self._last_activity[server_id] = utcnow()

    def request_started(self, server_id: str) -> None:
        """A proxied request/stream to this server is now in flight. While any is
        open, the idle sweep must not stop the bridge — a Streamable-HTTP/SSE
        client can legitimately hold one response stream open past the idle
        window without issuing another request."""
        self._in_flight[server_id] = self._in_flight.get(server_id, 0) + 1

    def request_finished(self, server_id: str) -> None:
        """The matching end of ``request_started``. Restarts the idle clock: the
        window is measured from when the last stream CLOSED, not when it began."""
        remaining = self._in_flight.get(server_id, 0) - 1
        if remaining > 0:
            self._in_flight[server_id] = remaining
        else:
            self._in_flight.pop(server_id, None)
        self.mark_activity(server_id)

    def is_idle(self, server_id: str) -> bool:
        return server_id in self._idle

    def wake(self, server_id: str) -> bool:
        """Reactivate an idle server (the proxy's wake-on-request path). Returns
        True when a wake was actually initiated — the caller may then await the
        endpoint; False means the server wasn't idle (nothing to wake here)."""
        if server_id not in self._idle:
            return False
        self.mark_activity(server_id)  # the wake IS activity — restart the idle clock
        self.request_activation(server_id)
        return True

    # --- start/stop a single unit ---------------------------------------- #

    async def _start(self, server, *, activation_started_at=None) -> None:
        if get_settings().plugin_recovery:
            if server.runner == "publication":
                raise RuntimeError("Required publication runtime suspended during plugin recovery")
            if server.tool_policies:
                raise RuntimeError("Required tool policy suspended during plugin recovery")
        if sum(unit.port is not None for unit in self.units.values()) >= self.max_running:
            raise RuntimeError(f"max_running ({self.max_running}) reached")
        unit = ServerUnit(
            server,
            on_state_change=self.nudge,
            on_ready=partial(observe_activation, server, ready=True) if server.runner == "publication" else None,
            release_port=self.ports.release,
        )
        sock = self.ports.allocate()
        port = sock.getsockname()[1]
        self.units[server.id] = unit
        # A fresh activation starts the idle clock: with no traffic ever, "idle since
        # start" is measured from here, not from a stale pre-restart timestamp.
        self._last_activity[server.id] = utcnow()
        try:
            await unit.start(port, sock=sock, activation_started_at=activation_started_at)
        except BaseException:
            self.units.pop(server.id, None)
            sock.close()
            self.ports.release(port)
            raise

    async def _stop(self, server_id: str) -> None:
        unit = self.units.pop(server_id, None)
        if unit is None:
            self._teardown_failed.pop(server_id, None)
            return
        try:
            await unit.stop()
        except BaseException:
            # A teardown that RAISED may have left the process (or container) alive.
            # Dropping the unit here would make the next reconcile see "no unit" for a
            # still-desired server and launch a second copy beside the first. Put it
            # back so the id stays accounted for — and quarantine it, because a
            # registered unit is otherwise invisible to the sweep: a still-desired
            # server with an unchanged config_hash and a "stopping" unit matches no
            # re-derive branch, so without the marker it would sit there unreachable
            # until an operator acted on it by hand.
            self.units[server_id] = unit
            previous = self._teardown_failed.get(server_id)
            delay = (
                _TEARDOWN_RETRY_MIN_S
                if previous is None
                else min(previous.delay * 2, _TEARDOWN_RETRY_MAX_S)
            )
            self._teardown_failed[server_id] = _Quarantine(
                retry_at=utcnow() + timedelta(seconds=delay), delay=delay
            )
            raise
        self._teardown_failed.pop(server_id, None)

    async def _stop_quietly(self, server_id: str) -> bool:
        """:meth:`_stop` that reports a failed teardown instead of raising it.

        Returns True when the unit is gone. Every stop the reconcile sweep performs goes
        through here: a raise there would abandon the rest of the pass (no other server
        started, no runtime row written) for as long as the one unit stays wedged, which
        is exactly when the others most need converging. The unit stays quarantined by
        :meth:`_stop`, so a later pass retries it.

        A quarantined unit is retried on a backoff, and this is the one place that owns
        it — an operator's own stop/restart goes through :meth:`_stop` and is never
        throttled. Without it a fast-failing teardown spins: ``unit.stop()`` sets
        "stopping" before it fails, and that state notification nudges the loop past its
        interval wait, straight into the next identical attempt. Returns False without
        attempting anything while the backoff is unspent.
        """
        quarantined = self._teardown_failed.get(server_id)
        if quarantined is not None and utcnow() < quarantined.retry_at:
            return False
        try:
            await self._stop(server_id)
        except Exception as exc:
            logger.warning("server %s: stop failed: %s", server_id, exc)
            unit = self.units.get(server_id)
            if unit is not None:
                unit.last_error = f"stop failed: {str(exc)[:280]}"
            return False
        return True

    @contextlib.asynccontextmanager
    async def _lock_unit(self, server_id: str):
        """Take the topology lock once this Server's stopped work has finished."""
        while True:
            async with self._unit_lock:
                finished = self._stopped_work.get(server_id)
                if finished is None:
                    yield
                    return
            await finished.wait()

    async def stop(self, server_id: str, while_stopped=None, authorized=None) -> None:
        """Stop the unit and reserve it for optional work on its files or credentials."""
        async with self._lock_unit(server_id):
            if authorized is not None:
                authorized()
            self._idle.discard(server_id)
            self._last_activity.pop(server_id, None)
            await self._stop(server_id)
            if while_stopped is None:
                return
            finished = asyncio.Event()
            self._stopped_work[server_id] = finished

        try:
            await while_stopped()
        finally:
            del self._stopped_work[server_id]
            finished.set()
            self.nudge()

    async def restart(self, server_id: str, authorized=None, while_stopped=None) -> None:
        """Bounce one desired server: stop its unit now, then queue a fresh activation.

        The single restart primitive — the ``/servers/{id}/restart`` endpoint and a
        group restart (which calls this per member) both go through here, so "restart"
        means exactly one thing everywhere. Unlike :meth:`retry` it carries no state
        precondition: it is the operator's "re-run the launch / pick up the upstream's
        new tools" action and is valid from running, idle, starting, or failed. The
        caller owns the desired-state check (an enabled server) — this never writes the
        registry, so a restart leaves ``config_hash`` and ``updated_at`` untouched.

        ``authorized`` follows :meth:`retry`: a zero-arg callable (it may raise) run
        inside the unit lock both before and after the stop, so an ownership
        reassignment committing in that gap can't have a former owner's queued
        activation bounce the new owner's server.

        ``while_stopped`` (an optional zero-arg coroutine function, may raise) runs
        between the stop and the queued activation, inside the same lock — the window in
        which nothing runs for the server, which a cache clear uses to delete its files.
        A raise leaves the server stopped with no activation queued; the reconciler then
        converges it as usual.
        """
        async with self._lock_unit(server_id):
            if authorized is not None:
                authorized()
            if self.cancel_account_viewer and await self.cancel_account_viewer(server_id):
                if authorized is not None:
                    authorized()
            await self._stop(server_id)
            if authorized is not None:
                authorized()
            if while_stopped is not None:
                await while_stopped()
            # A quiesced server is desired-but-stopped; the activation request clears the
            # marker in reconcile, but discard it here too so nothing observes the id as
            # idle (i.e. wakeable but not starting) in the gap before the sweep runs.
            self._idle.discard(server_id)
            # Queue INSIDE the lock. A delete cancels the activation request and then
            # waits for this lock to stop the unit; queueing after releasing it would
            # land the request in that wait — after the cancel, before the row is gone.
            self.request_activation(server_id)

    async def retry(self, server_id: str, authorized=None) -> bool:
        async with self._lock_unit(server_id):
            # ``authorized`` (a zero-arg callable, may raise) runs INSIDE the unit
            # lock at BOTH decision points: before the stop (the API's entry check
            # precedes awaits, so an ownership reassignment can land in that gap)
            # and again after it — the stop itself awaits process teardown, and a
            # reassignment commits under the independent config lock, so the fresh
            # activation must be re-judged on committed state right before it is
            # queued. A post-stop denial leaves the (already-failed) unit stopped
            # with desired state untouched; it does not touch the new owner's
            # server beyond that already-terminal unit.
            if authorized is not None:
                authorized()
            unit = self.units.get(server_id)
            if unit is not None and (
                unit.state not in ("failed", "unhealthy")
                or unit.startup_status is not None
            ):
                return False
            await self._stop(server_id)
            if authorized is not None:
                authorized()
        self.request_activation(server_id)
        return True

    # --- reconcile ------------------------------------------------------- #

    async def reconcile_once(self) -> None:
        async with self._unit_lock:
            await self._reconcile_once_unlocked()
        if self.on_converged is not None:
            try:
                await self.on_converged()
            except Exception as exc:  # a hub bug must never kill the reconcile loop
                logger.exception("post-reconcile hook failed: %s", exc)

    async def _reconcile_once_unlocked(self) -> None:
        # Snapshot desired state under a short-lived session, then RELEASE it before the slow
        # start/stop/reap I/O below. A single docker ``_stop`` can spend tens of seconds
        # reaping containers off a wedged daemon; holding this session open across the whole
        # sweep would pin a pooled connection (and, mid-transaction, the SQLite write lock) for
        # that entire time and stall API writers. Each runtime write below opens its own tiny
        # session (``_write_runtime``) so a lock is only ever held for the duration of one row.
        with Session(get_engine()) as session:
            docker_on = runtime_settings.docker_runner(session)
            default_idle = runtime_settings.idle_timeout_s(session)
            servers = list(repo.list_servers(session))
            disabled_runtime_stale = {}
            for server in servers:
                if server.enabled:
                    continue
                runtime = repo.get_runtime(session, server.id)
                disabled_runtime_stale[server.id] = runtime is not None and (
                    runtime.state != "stopped"
                    or runtime.pid is not None
                    or runtime.port is not None
                    or runtime.last_error is not None
                    or runtime.restart_count != 0
                    or runtime.last_health is not None
                    or bool(runtime.tools)
                )

        desired: dict[str, Server] = {}
        disabled: list[Server] = []
        forbidden_docker: list[tuple[Server, str]] = []
        for sv in servers:
            if not sv.enabled:
                disabled.append(sv)
                self.cancel_activation_request(sv.id)
                continue
            # The docker runner is root-equivalent and opt-in: if it's off, an enabled docker
            # server must not run — collect it for a stop pass below (this also catches the
            # setting being turned off while a docker server is running, within one interval).
            if not docker_on and sv.runner == "docker":
                forbidden_docker.append(
                    (sv, "Docker runner is disabled (enable it in Settings)")
                )
                continue
            # A shell-wrapped docker CLI invocation on a passthrough runner can NEVER be routed
            # through the hardened docker runner (only real ``docker`` launchers canonicalize), so
            # starting it would spawn an ungated, unhardened container with the control plane's full
            # environment. Forbid it regardless of the docker_runner setting — even a legacy row that
            # predates this guard, and even while the runner is on.
            if registry_service.local_exec_invokes_docker(
                sv.runner, sv.command, sv.args
            ) or registry_service.scripts_invoke_docker(
                sv.runner, sv.setup_script, sv.post_clone_script, sv.health_check_command
            ):
                forbidden_docker.append(
                    (sv, "Docker CLI invocations require the docker runner")
                )
                continue
            desired[sv.id] = sv

        # gate: stop any docker unit now forbidden (runner off, or an unhardenable shell wrapper),
        # and surface why
        for sv, reason in forbidden_docker:
            self._log_start_error(sv.id, sv.slug, reason)
            self.cancel_activation_request(sv.id)
            if sv.id in self.units:
                await self._stop_quietly(sv.id)
            self._write_runtime(
                sv.id, state="failed", pid=None, port=None,
                last_error=reason, restart_count=0, last_health=None, tools=[], tools_config_hash="",
            )

        # stop anything running that is no longer desired
        registered = {sv.id for sv in servers}
        stopped_runtime: set[str] = set()
        for server_id in list(self.units):
            if server_id not in desired:
                self.cancel_activation_request(server_id)
                if not await self._stop_quietly(server_id):
                    # Not stopped, so don't record it as stopped: the unit stays
                    # quarantined and this loop retries it on the next pass.
                    continue
                if server_id not in registered:
                    # A DELETED server, reached here because its own teardown failed
                    # earlier and the unit was quarantined. Its runtime row went with the
                    # delete; writing one now would resurrect an orphan nothing reads and
                    # nothing cleans up (foreign keys are off).
                    continue
                self._write_runtime(
                    server_id, state="stopped", pid=None, port=None,
                    last_error=None, restart_count=0, last_health=None, tools=[], tools_config_hash="",
                )
                stopped_runtime.add(server_id)

        # A queued activation may have no unit yet. Disabling it still has to
        # converge a stale persisted runtime row to stopped — unless the unit is STILL
        # registered, which now means only one thing: its teardown failed and it was
        # quarantined. Its process may be alive, so "stopped" would be a lie; the retry
        # writes the truth once the stop succeeds.
        for sv in disabled:
            if sv.id in self.units:
                continue
            if sv.id not in stopped_runtime and disabled_runtime_stale.get(sv.id, False):
                self._write_runtime(
                    sv.id,
                    state="stopped",
                    pid=None,
                    port=None,
                    last_error=None,
                    restart_count=0,
                    last_health=None,
                    tools=[], tools_config_hash="",
                )

        # Forget queued activations for ids that have no row at all. Reconcile only
        # consumes a request while iterating servers that EXIST, so one queued against a
        # server being deleted (an operator restart racing the delete's own teardown)
        # would otherwise sit in the map forever. Deriving this from the row set makes it
        # self-healing rather than dependent on every caller's cancel ordering.
        for server_id in list(self._activation_requests):
            if server_id not in registered:
                self._activation_requests.pop(server_id, None)

        # Quiescence bookkeeping only tracks desired servers: an id that left the
        # desired set (disabled, deleted, forbidden) must not resume a stale idle
        # marker on a later re-enable.
        desired_ids = set(desired)
        self._idle &= desired_ids
        for server_id in list(self._last_activity):
            if server_id not in desired_ids:
                self._last_activity.pop(server_id, None)

        # start / restart desired
        now = utcnow()
        # Requested activations go FIRST. A restart frees the slot it is about to reuse,
        # and this loop starts every unitless enabled row in created_at order — so at
        # max_running an older row that has been starved (it failed at the limit before)
        # would claim that slot, leaving the server the operator just restarted down with
        # "max_running reached" after an endpoint that reported it starting. A wake, a
        # start, and a retry have the same claim: someone asked for THIS server now.
        # Stable sort, so everything else keeps its created_at order.
        ordered = sorted(
            desired.items(), key=lambda item: item[0] not in self._activation_requests
        )
        for server_id, server in ordered:
            # Keep this activation queued until the stopped callback releases the
            # checkout or credential store. Other Servers still get their turn.
            if server_id in self._stopped_work:
                continue
            unit = self.units.get(server_id)
            requested_at = self._activation_requests.pop(server_id, None)
            if requested_at is not None:
                # Any activation request (proxy wake, operator start/retry, config
                # change) clears quiescence — the start path below takes over.
                self._idle.discard(server_id)

            # Idle sweep: a RUNNING unit whose idle window (per-server override, else
            # the global default; 0 = never) has passed with no proxy traffic AND no
            # request/stream still in flight is quiesced — bridge stopped, state
            # "idle", tools kept for the UI. The proxy wakes it on the next /s request.
            timeout = (
                server.idle_timeout_s if server.idle_timeout_s is not None else default_idle
            )
            if timeout <= 0:
                # Idling is (now) disabled for this server. A previously quiesced
                # server must RESUME — the operator turning idling off (per-server 0,
                # or the global default dropping to 0) means "always running", and
                # idle_timeout_s is excluded from config_hash so no activation
                # request accompanies that edit.
                self._idle.discard(server_id)
            if (
                requested_at is None
                and timeout > 0
                and unit is not None
                and (
                    unit.state == "running"
                    # A live bridge failing its periodic health check is still up and
                    # still checked: unused, it must sleep like a running one (waking
                    # re-runs the check at readiness), not stay up forever.
                    or (unit.state == "unhealthy" and getattr(unit, "health_failing", False))
                )
                and self._in_flight.get(server_id, 0) == 0
            ):
                last = self._last_activity.get(server_id)
                if last is not None and (now - last).total_seconds() >= timeout:
                    tools, tools_hash = unit.tools, unit.config_hash
                    # A failed quiesce must not read as "idle" — an idle server is one
                    # the proxy may wake, and waking a unit whose process never died
                    # would start a second one. Leave it quarantined and try next pass.
                    if await self._stop_quietly(server_id):
                        logger.info(
                            "server %s: idle for %ds; stopped until the next request",
                            server.slug, timeout,
                        )
                        self._idle.add(server_id)
                        self._write_runtime(
                            server_id, state="idle", pid=None, port=None,
                            last_error=None, restart_count=0, last_health=None, tools=tools,
                            tools_config_hash=tools_hash,
                        )
                    continue

            if server_id in self._idle:
                continue  # desired but quiesced — stays down until a wake request

            start_error: Optional[str] = None
            if unit is None:
                start_error = await self._try_start(server, activation_started_at=requested_at)
            elif (
                requested_at is not None
                # A quarantined unit (its ``stop()`` raised, so it was put back) is
                # desired-but-unreachable: retry the teardown here, since nothing else
                # in this sweep looks at a unit whose config still matches.
                or server_id in self._teardown_failed
                or unit.config_hash != server.config_hash
                # A crashed bridge's unhealthy, not one whose bridge still runs but fails
                # its periodic health check: that one only reports (no auto-restart), is
                # re-checked below, and returns to running when a check passes.
                or (unit.state == "unhealthy" and not getattr(unit, "health_failing", False))
            ):
                # Start only if the teardown actually succeeded: a failed one leaves the
                # unit quarantined (the next pass retries it), and launching a second
                # copy beside a process that may still be alive is the one outcome worth
                # avoiding here.
                if await self._stop_quietly(server_id):
                    start_error = await self._try_start(
                        server, activation_started_at=requested_at or utcnow()
                    )

            unit = self.units.get(server_id)
            if unit is not None:
                # Converge the routing key from fresh desired state. slug is
                # excluded from config_hash (a rename must not bounce the bridge),
                # so the branches above never re-derive the unit on a rename. The
                # in-place ``rename_slug`` fast-path can also miss a rename that
                # races this loop (the unit didn't exist yet when it ran, then got
                # started here from a pre-rename snapshot). Re-reading the slug each
                # pass guarantees ``endpoint(<new>)`` resolves within one interval.
                unit.slug = server.slug
                # Periodic health check: the CURRENT config each pass (it's outside
                # config_hash, so an edit lands on the next check without a restart). The
                # unit starts a check only when one is due against a live, running bridge;
                # it runs off this sweep and never counts as traffic, so it can't hold an
                # idle window open (and an idle server has no unit to check).
                tick = getattr(unit, "tick_health_check", None)
                if tick is not None:
                    tick(HealthCheck.from_server(server))
                self._write_runtime(
                    server_id,
                    state=unit.state, pid=unit.pid, port=unit.port,
                    last_error=unit.last_error, tools=unit.tools,
                    tools_config_hash=unit.config_hash,
                    restart_count=getattr(unit, "restart_count", 0),
                    last_health=getattr(unit, "last_health", None),
                )
                if server.runner == "publication" and unit.state == "failed" and unit.config_hash == server.config_hash:
                    await asyncio.to_thread(observe_activation, server, ready=False)
            elif start_error is not None:
                if server.runner == "publication":
                    await asyncio.to_thread(observe_activation, server, ready=False)
                self._log_start_error(server_id, server.slug, start_error)
                # _start raised before creating a unit (port exhaustion / max_running). On the
                # restart path _stop() doesn't write runtime, so the row still carries the prior
                # RUNNING pid/port — clear them here (matching the other failure writes) so a
                # failed server never advertises a pid/port it no longer owns.
                self._write_runtime(
                    server_id, state="failed", pid=None, port=None,
                    last_error=start_error, restart_count=0, last_health=None, tools=[], tools_config_hash="",
                )

    def _log_start_error(self, server_id: str, slug: str, error: str) -> None:
        if self._logged_start_errors.get(server_id) != error:
            self._logged_start_errors[server_id] = error
            logger.error("server %s: cannot start: %s", slug, error)

    def _write_runtime(self, server_id: str, **fields) -> None:
        """Persist one runtime row in its own short-lived session/transaction, so a slow
        reconcile never holds the SQLite write lock across an ``await`` on docker I/O."""
        with Session(get_engine()) as session:
            repo.upsert_runtime(session, server_id, **fields)

    async def _try_start(self, server, *, activation_started_at=None) -> Optional[str]:
        """Start a unit; return a truncated error string on failure (the caller persists it),
        or ``None`` on success. Kept free of any DB session so the slow spawn stays off the
        reconcile write lock."""
        try:
            await self._start(server, activation_started_at=activation_started_at)
            self._logged_start_errors.pop(server.id, None)
            return None
        except Exception as exc:  # port exhaustion, max_running, spawn failure
            return str(exc)[:300]

    # --- loop ------------------------------------------------------------ #

    async def boot_reset(self) -> None:
        """Observed runtime from a previous process is stale on startup. Reset it
        to stopped so the API reflects reality; reconcile brings servers back."""
        with Session(get_engine()) as session:
            repo.reset_all_runtime(session)
            # The set of docker server ids THIS instance owns. Scoping the sweep to these
            # is what keeps two mcpelevator instances sharing one host daemon from reaping
            # each other's containers. Runs regardless of the docker_runner setting, so a
            # container left running when the runner was turned off is still cleaned up.
            docker_ids = {s.id for s in repo.list_servers(session) if s.runner == "docker"}
        if docker_ids:
            await self._reap_docker_orphans(docker_ids)

    async def _reap_docker_orphans(self, known_ids: set[str]) -> None:
        """Remove containers a prior control-plane process left behind, for servers in
        ``known_ids`` only.

        Graceful stop and the per-unit ``stop()`` reap cover the normal paths; this
        backstops a hard crash, where a container keeps running with no unit to stop it.
        We list our own labelled containers with their server-id label value and remove
        only those whose id is in ``known_ids`` — so a sibling instance sharing the daemon
        (whose server ids live in a different DB) is never touched. Runs on the event loop at
        startup — uses async subprocess (never a blocking ``subprocess.run``) so a slow/wedged
        docker daemon can't stall the whole app's boot — and is silent on any failure (docker
        missing, no daemon reachable, etc.)."""
        out = await _run_docker_capture(
            [DOCKER_BIN, "ps", "-a", "--filter", f"label={LABEL_KEY}", "--format", _PS_FORMAT],
            timeout=8,
        )
        if out is None:
            return  # daemon unreachable / CLI error / timeout — nothing to reap
        ids = []
        for line in out.splitlines():
            parts = line.split()
            # "<container-id> <server-id>"; keep only containers this instance owns.
            if len(parts) == 2 and parts[1] in known_ids:
                ids.append(parts[0])
        if not ids:
            return
        await _run_docker_capture([DOCKER_BIN, "rm", "-f", *ids], timeout=20)

    async def run_forever(self) -> None:
        while not self._stopping:
            try:
                await self.reconcile_once()
            except Exception as exc:  # never let the loop die
                logger.exception("reconcile failed: %s", exc)
            try:
                await asyncio.wait_for(self._nudge.wait(), timeout=self.interval)
            except asyncio.TimeoutError:
                pass
            self._nudge.clear()

    def nudge(self) -> None:
        """Ask the reconciler to converge now (call from the event-loop thread)."""
        self._nudge.set()

    async def shutdown(self) -> None:
        self._stopping = True
        self.nudge()
        self._activation_requests.clear()
        async with self._unit_lock:
            for server_id in list(self.units):
                await self._stop(server_id)
