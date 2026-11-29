"""Best-effort, batched outcome persistence. No data-plane SQLite I/O."""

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

from app.config import get_settings
from app.outcomes import recent

QUEUE_SIZE = 256
TOOLS_PER_HOUR = 32
RETENTION_DAYS = 7
FLUSH_SECONDS = 5
TERMINAL_REPLIES = {"complete", "tool_error", "protocol_error", "deadline", "cancelled"}
FAILURES = {"tool_error", "protocol_error", "transport_failure", "deadline"}
OTHER_TOOLS = "(other tools)"

# Each event contains bounded dimensions and integer histogram bins only. The
# producer lock is never held across SQLite, sorting, aggregation or a worker wait.
_pending = []
_recent_entries: list[recent.Entry] = []  # A subset of the same bounded batch.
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


def drop_call(server):
    with _lock:
        _lose(_hour(), (server.id, server.owner_id or "", True))


def record(
    key, category, elapsed_ms=None, activation_ms=None, *,
    rpc_id=None, owner_generation=None, observed_ms=None,
):
    server, owner, tool = key
    hour = _hour()
    duration = _bin(elapsed_ms) if category in TERMINAL_REPLIES else None
    wait = _bin(activation_ms)
    with _lock:
        if len(_pending) >= QUEUE_SIZE:
            _lose(hour, (server, owner or "", bool(tool)))
        else:
            _pending.append((server, owner or "", hour, tool or "", category, duration, wait))
            if tool and owner_generation is not None and (category in FAILURES or category == "unknown"):
                safe_tool = tool if recent.TOOL_IDENTIFIER.fullmatch(tool) else OTHER_TOOLS
                elapsed = elapsed_ms if elapsed_ms is not None else observed_ms
                _recent_entries.append(recent.Entry(
                    time.time(), safe_tool, category, round(elapsed) if elapsed is not None else None,
                    recent.correlation_id(rpc_id), server, owner, owner_generation,
                ))


def _connect():
    return sqlite3.connect(get_settings().data_dir / "outcomes.db", timeout=0.15)


_SCHEMA = """CREATE TABLE IF NOT EXISTS outcome (
    server TEXT, owner TEXT, hour INTEGER, tool TEXT, metric TEXT, bin INTEGER, n INTEGER,
    PRIMARY KEY (server, owner, hour, tool, metric, bin)
) WITHOUT ROWID"""
_UPSERT = """INSERT INTO outcome VALUES (?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT DO UPDATE SET n = n + excluded.n"""


def _write(events, losses, sweep, recent_entries):
    with closing(_connect()) as db, db:
        if not events and not losses and not sweep:
            recent.write(db, recent_entries)
            return
        db.execute(_SCHEMA)
        db.execute("CREATE INDEX IF NOT EXISTS outcome_hour ON outcome(hour)")
        increments = Counter()
        known = {}
        for server, owner, hour, tool, category, duration, wait in events:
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
            increments[(*key, category, 0)] += 1
            if duration is not None:
                increments[(*key, "duration_ms", duration)] += 1
            if wait is not None:
                increments[(*key, "activation_ms", wait)] += 1
        for hour, counts in losses.items():
            for (server, owner, was_call), n in counts.items():
                metric = "dropped_call" if was_call else "dropped_post"
                increments[(server, owner, hour, "", metric, 0)] += n
        db.executemany(_UPSERT, ((*key, n) for key, n in increments.items()))
        if sweep:
            db.execute("DELETE FROM outcome WHERE hour <= ?", (_hour() - RETENTION_DAYS * 24,))
        recent.write(db, recent_entries)


def flush():
    """Never retry individual observations. A failed batch becomes a loss count."""
    global _pending, _recent_entries, _losses, _last_sweep
    with _writer:
        with _lock:
            events, _pending = _pending, []
            entries, _recent_entries = _recent_entries, []
            losses, _losses = _losses, {}
        hour = _hour()
        try:
            _write(events, losses, sweep=hour != _last_sweep, recent_entries=entries)
        except (sqlite3.Error, OSError, UnicodeError):
            with _lock:
                for server, owner, hour, tool, *_ in events:
                    _lose(hour, (server, owner, bool(tool)))
                for hour, counts in losses.items():
                    for key, n in counts.items():
                        _lose(hour, key, n)
        else:
            _last_sweep = hour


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

    def row(self, hour, tool=None):
        counts = self.counts
        non_calls = {"refused", "cancellation_requested", "uninspected", "dropped_post"}
        return {
            "hour": datetime.fromtimestamp(hour * 3600, UTC).isoformat(),
            "tool": tool or None, "counts": dict(counts),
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
            pending = [(h, kind, c[(server.id, owner, is_call)])
                       for h, c in _losses.items() if h > cutoff
                       for is_call, kind in ((True, "dropped_call"), (False, "dropped_post"))]
        history_available = True
        try:
            with closing(_connect()) as db:
                for hour, tool, metric, bucket, n in db.execute(
                    """SELECT hour, tool, metric, bin, n FROM outcome
                       WHERE server=? AND owner=? AND hour>? ORDER BY hour DESC, tool""",
                    (server.id, owner, cutoff),
                ):
                    summary[hour].add(metric, bucket, n)
                    if metric not in ("dropped_call", "dropped_post"):
                        detail[hour, tool].add(metric, bucket, n)
        except (sqlite3.Error, OSError):
            history_available = False
            detail.clear()
            summary.clear()
        for hour, kind, n in pending:
            if n:
                summary[hour].counts[kind] += n
    return {
        "window_days": window_days, "history_available": history_available,
        "dropped": sum(h.counts["dropped_call"] + h.counts["dropped_post"] for h in summary.values()),
        "hours": [row.row(hour, tool) for (hour, tool), row in detail.items()],
        "summary": [summary[h].row(h) for h in sorted(summary, reverse=True)],
    }
