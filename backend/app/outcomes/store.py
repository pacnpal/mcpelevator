"""Best-effort, batched export of hourly counters and recent incidents."""

from __future__ import annotations

import asyncio
import math
import sqlite3
import threading
import time
from collections import Counter, defaultdict
from contextlib import asynccontextmanager, closing, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import NamedTuple

from app.config import get_settings
from app.outcomes import recent

QUEUE_SIZE = 256
TOOLS_PER_HOUR = 32
RETENTION_DAYS = 7
ROUTES = ("direct", "rest", "group", "verification", "health")
FLUSH_SECONDS = 5
TERMINAL_REPLIES = {"complete", "tool_error", "protocol_error", "deadline", "cancelled"}
FAILURES = {"tool_error", "protocol_error", "transport_failure", "deadline"}
OTHER_TOOLS = "(other tools)"


class Event(NamedTuple):
    server: str
    owner: str
    hour: int
    tool: str
    category: str
    duration: int | None
    wait: int | None
    route: str
    owner_generation: int | None
    incident: recent.Entry | None


# The hourly counters and optional incident share a queue slot and batch transaction.
# The producer lock is never held across SQLite or a worker wait.
_pending: list[Event] = []
_losses = {}  # UTC hour -> Counter[(server, owner)], independent of caller-chosen tools
_lock = threading.Lock()
_writer = threading.Lock()
_last_sweep = 0


def _bin(ms):
    if ms is None:
        return None
    return 1 << (max(1, math.ceil(ms)) - 1).bit_length()


def _hour():
    return int(time.time()) // 3600


def _lose(hour, key, count=1):
    # Always called under _lock. Only registered server/owner identities can
    # add dimensions, even if a destination stays unavailable for days.
    if hour not in _losses:
        cutoff = _hour() - RETENTION_DAYS * 24
        if hour <= cutoff:
            return
        for old in list(_losses):
            if old <= cutoff:
                del _losses[old]
        _losses[hour] = Counter()
    _losses[hour][key] += count


def drop_call(server, route="direct"):
    with _lock:
        _lose(
            _hour(),
            (server.id, server.owner_id or "", True, route, server.owner_generation),
        )


def record(
    key, category, elapsed_ms=None, activation_ms=None, *, route="direct",
    rpc_id=None, owner_generation=None, observed_ms=None,
):
    server, owner, tool = key
    hour = _hour()
    duration = _bin(elapsed_ms) if category in TERMINAL_REPLIES else None
    wait = _bin(activation_ms)
    with _lock:
        if len(_pending) >= QUEUE_SIZE:
            _lose(hour, (server, owner or "", bool(tool), route, owner_generation))
            return
        incident = None
        if tool and owner_generation is not None and (category in FAILURES or category == "unknown"):
            elapsed = elapsed_ms if elapsed_ms is not None else observed_ms
            incident = recent.Entry(
                time.time(), tool if recent.TOOL_IDENTIFIER.fullmatch(tool) else OTHER_TOOLS,
                category, round(elapsed) if elapsed is not None else None,
                recent.correlation_id(rpc_id), server, owner, owner_generation,
            )
        _pending.append(Event(
            server, owner or "", hour, tool or "", category, duration, wait, route,
            owner_generation, incident,
        ))


def _connect():
    return sqlite3.connect(get_settings().data_dir / "outcomes.db", timeout=0.15)


_SCHEMA = """CREATE TABLE IF NOT EXISTS outcome (
    server TEXT, owner TEXT, hour INTEGER, tool TEXT, metric TEXT, bin INTEGER, n INTEGER,
    PRIMARY KEY (server, owner, hour, tool, metric, bin)
) WITHOUT ROWID"""
_UPSERT = """INSERT INTO outcome VALUES (?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT DO UPDATE SET n = n + excluded.n"""


def _metric(route, metric):
    # Unqualified metrics are direct MCP, including every pre-route database.
    return metric if route == "direct" else f"{route}/{metric}"


def _write(events, losses, sweep):
    with closing(_connect()) as db, db:
        if not events and not losses and not sweep:
            recent.write(db, [])
            return []
        db.execute(_SCHEMA)
        db.execute("CREATE INDEX IF NOT EXISTS outcome_hour ON outcome(hour)")
        increments = Counter()
        export_counts = Counter()
        known = {}
        for server, owner, hour, tool, category, duration, wait, route, generation, _ in events:
            scope = server, owner, hour
            if tool:
                if scope not in known:
                    known[scope] = {row[0] for row in db.execute(
                        "SELECT DISTINCT tool FROM outcome WHERE server=? AND owner=? AND hour=? AND tool != ''",
                        scope,
                    )}
                tools = known[scope]
                if tool not in tools and len(tools) >= TOOLS_PER_HOUR:
                    tool = OTHER_TOOLS
                tools.add(tool)
            key = (*scope, tool)
            increments[(*key, _metric(route, category), 0)] += 1
            export_counts[(server, owner, generation, hour, tool or None, route, category)] += 1
            if duration is not None:
                increments[(*key, _metric(route, "duration_ms"), duration)] += 1
            if wait is not None:
                increments[(*key, _metric(route, "activation_ms"), wait)] += 1
        for hour, counts in losses.items():
            for (server, owner, was_call, route, _generation), n in counts.items():
                metric = "dropped_call" if was_call else "dropped_post"
                increments[(server, owner, hour, "", _metric(route, metric), 0)] += n
                export_counts[(server, owner, _generation, hour, None, route, metric)] += n
        db.executemany(_UPSERT, ((*key, n) for key, n in increments.items()))
        if sweep:
            db.execute("DELETE FROM outcome WHERE hour <= ?", (_hour() - RETENTION_DAYS * 24,))
        recent.write(db, [event.incident for event in events if event.incident is not None])
        return list(export_counts.items())


def flush():
    """Never retry individual observations. A failed batch becomes a loss count."""
    global _pending, _losses, _last_sweep
    with _writer:
        with _lock:
            events, _pending = _pending, []
            losses, _losses = _losses, {}
        hour = _hour()
        try:
            persisted = _write(events, losses, sweep=hour != _last_sweep)
        except (sqlite3.Error, OSError, UnicodeError):
            with _lock:
                for event in events:
                    _lose(event.hour, (
                        event.server, event.owner, bool(event.tool), event.route,
                        event.owner_generation,
                    ))
                for hour, counts in losses.items():
                    for key, n in counts.items():
                        _lose(hour, key, n)
        else:
            _last_sweep = hour
            # Export is a background consumer of the persisted batch. It never
            # runs in the serving request and has no effect when no destination
            # is configured.
            from app.usage import exporter

            exporter.offer(persisted)


@asynccontextmanager
async def lifespan(app):
    async def periodically():
        while True:
            await asyncio.sleep(FLUSH_SECONDS)
            await asyncio.to_thread(flush)

    task = asyncio.create_task(periodically())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        await asyncio.to_thread(flush)


def _percentile(hist, fraction):
    target = math.ceil(sum(hist.values()) * fraction)
    for ms, n in sorted(hist.items()):
        target -= n
        if target <= 0:
            return ms
    return None


@dataclass
class Hour:
    counts: Counter = field(default_factory=Counter)
    duration_ms: Counter = field(default_factory=Counter)
    activation_ms: Counter = field(default_factory=Counter)

    def add(self, metric, bucket, n):
        if metric == "duration_ms":
            self.duration_ms[bucket] += n
        elif metric == "activation_ms":
            self.activation_ms[bucket] += n
        else:
            self.counts[metric] += n

    def row(self, hour, route, tool=None):
        counts = self.counts
        non_calls = {"refused", "cancellation_requested", "uninspected", "dropped_post"}
        return {
            "hour": datetime.fromtimestamp(hour * 3600, UTC).isoformat(),
            "route": route, "tool": tool or None, "counts": dict(counts),
            "attempts": sum(n for k, n in counts.items() if k not in non_calls),
            "confirmed": sum(self.duration_ms.values()),
            "failures": sum(counts[k] for k in FAILURES),
            "p50_ms": _percentile(self.duration_ms, .5),
            "p95_ms": _percentile(self.duration_ms, .95),
            "activation_p95_ms": _percentile(self.activation_ms, .95),
        }


def report(server, days):
    owner = server.owner_id or ""
    window_days = min(days, RETENTION_DAYS)
    cutoff = _hour() - window_days * 24
    detail = defaultdict(Hour)
    summary = defaultdict(Hour)
    # Serialize the disk snapshot and pending loss snapshot against commits.
    # Neither the producer nor proxy cleanup ever acquires this lock.
    with _writer:
        with _lock:
            # Look up only this Server while holding the producer lock.
            pending = [
                (hour, route, kind, n)
                for hour, counts in _losses.items() if hour > cutoff
                for route in ROUTES
                for call, kind in ((True, "dropped_call"), (False, "dropped_post"))
                if (n := counts.get((
                    server.id, owner, call, route, server.owner_generation,
                )))
            ]
        history_available = True
        try:
            with closing(_connect()) as db:
                for hour, tool, metric, bucket, n in db.execute(
                    """SELECT hour, tool, metric, bin, n FROM outcome
                       WHERE server=? AND owner=? AND hour>? ORDER BY hour DESC, tool""",
                    (server.id, owner, cutoff),
                ):
                    route, _, metric = metric.rpartition("/")
                    route = route or "direct"
                    summary[hour, route].add(metric, bucket, n)
                    if metric not in ("dropped_call", "dropped_post"):
                        detail[hour, route, tool].add(metric, bucket, n)
        except (sqlite3.Error, OSError):
            history_available = False
            detail.clear()
            summary.clear()
        for hour, route, kind, n in pending:
            summary[hour, route].counts[kind] += n
    return {
        "window_days": window_days, "history_available": history_available,
        "dropped": sum(h.counts["dropped_call"] + h.counts["dropped_post"] for h in summary.values()),
        "hours": [row.row(*key) for key, row in detail.items()],
        "summary": [summary[h].row(*h) for h in sorted(summary, reverse=True)],
    }
