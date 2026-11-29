"""Bounded background delivery of aggregate hourly usage observations."""

from __future__ import annotations

import asyncio
import time
from collections import Counter, deque
from contextlib import asynccontextmanager, suppress
from threading import Lock

from sqlmodel import Session

from app import sealed
from app.db import get_engine, repo

QUEUE_SIZE = 24
MAX_ROWS_PER_EXPORT = 512
POLL_SECONDS = 0.25
REQUEST_TIMEOUT_SECONDS = 3
_lock = Lock()
_pending: deque[tuple[float, int, list[tuple[dict, str, int | None]], int]] = deque()
_dropped = 0
_inflight: float | None = None


def _destination() -> tuple[str | None, str | None]:
    with Session(get_engine()) as session:
        url = repo.setting_get(session, "usage_export_url")
        token = repo.setting_get(session, "usage_export_token")
    if token:
        opened = sealed.unseal(token)
        if opened is None:
            raise ValueError("stored usage export credential cannot be decrypted")
        token = opened
    return url, token


def offer(events, losses) -> None:
    """Aggregate a successfully persisted flush without retaining request data."""
    global _dropped
    try:
        url, _ = _destination()
    except Exception:
        _failed(len(events) + sum(n for batch in losses.values() for n in batch.values()))
        return
    if not url or not (events or losses):
        return
    grouped = {}
    unqualified = 0
    for event in events:
        if event.owner_generation is None:
            unqualified += 1
            continue
        key = (
            event.server, event.owner, event.owner_generation, event.hour,
            event.tool or None, event.route,
        )
        grouped.setdefault(key, Counter())[event.category] += 1
    for hour, counts in losses.items():
        for loss_key, n in counts.items():
            server, owner, is_call, route, generation = loss_key
            if generation is None:
                unqualified += n
                continue
            key = (server, owner, generation, hour, None, route)
            grouped.setdefault(key, Counter())[
                "dropped_call" if is_call else "dropped_post"
            ] += n
    by_hour = {}
    for (server, owner, generation, hour, tool, route), counts in grouped.items():
        by_hour.setdefault(hour, []).append(({
            "server_id": server,
            "route": route,
            "tool": tool,
            "counts": dict(counts),
        }, owner, generation))
    with _lock:
        _dropped += unqualified
        for hour, scoped_rows in by_hour.items():
            if len(scoped_rows) > MAX_ROWS_PER_EXPORT:
                _dropped += sum(
                    sum(row[0]["counts"].values())
                    for row in scoped_rows[MAX_ROWS_PER_EXPORT:]
                )
                scoped_rows = scoped_rows[:MAX_ROWS_PER_EXPORT]
            amount = sum(sum(row[0]["counts"].values()) for row in scoped_rows)
            if len(_pending) >= QUEUE_SIZE:
                _dropped += amount
            else:
                _pending.append((time.time(), hour, scoped_rows, amount))


def status() -> dict:
    """Return export lag and dropped count without destination credentials."""
    with _lock:
        oldest = min(
            [value for value in (_inflight, _pending[0][0] if _pending else None)
             if value is not None],
            default=None,
        )
        lag = None if oldest is None else max(0, int(time.time() - oldest))
        return {"lag_seconds": lag, "dropped": _dropped}


def _take():
    global _inflight
    with _lock:
        if not _pending:
            return None
        item = _pending.popleft()
        _inflight = item[0]
        return item


def _current_rows(scoped_rows):
    """Keep only rows whose dispatch-time owner generation is still current."""
    with Session(get_engine()) as session:
        servers = {server.id: server for server in repo.list_servers(session)}
    return [
        row for row, owner, generation in scoped_rows
        if generation is not None
        and (server := servers.get(row["server_id"])) is not None
        and (server.owner_id or "") == owner
        and server.owner_generation == generation
    ]


def _failed(amount):
    global _dropped
    with _lock:
        _dropped += amount


def _settle():
    global _inflight
    with _lock:
        _inflight = None


async def run(app):
    while True:
        item = _take()
        if item is None:
            await asyncio.sleep(POLL_SECONDS)
            continue
        _created, hour, scoped_rows, amount = item
        try:
            url, token = _destination()
            if not url:
                _failed(amount)
                continue
            rows = await asyncio.to_thread(_current_rows, scoped_rows)
            if not rows:
                continue
            payload = {
                "hour": time.strftime("%Y-%m-%dT%H:00:00Z", time.gmtime(hour * 3600)),
                "counts": rows,
            }
            amount = sum(sum(row["counts"].values()) for row in rows)
            headers = {"Authorization": f"Bearer {token}"} if token else {}
            async with asyncio.timeout(REQUEST_TIMEOUT_SECONDS):
                response = await app.state.http.post(url, json=payload, headers=headers)
            if response.status_code >= 300:
                _failed(amount)
        except Exception:
            _failed(amount)
        finally:
            _settle()


@asynccontextmanager
async def lifespan(app):
    task = asyncio.create_task(run(app))
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


def reset() -> None:
    """Reset process-local queue state for a freshly initialized application/test."""
    global _dropped, _inflight
    with _lock:
        _pending.clear()
        _dropped = 0
        _inflight = None


def disable() -> None:
    """Discard queued observations when an administrator revokes the destination."""
    global _dropped
    with _lock:
        _dropped += sum(item[3] for item in _pending)
        _pending.clear()
