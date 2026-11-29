"""Individual failure observations retained for the operator's Usage page."""

import re
import sqlite3
import time
from datetime import UTC, datetime
from typing import NamedTuple
from uuid import UUID

from sqlmodel import Session, select

from app.config import get_settings
from app.db.models import RecentOutcome, Server
from app.usage.attribution import MAX_TOOL_NAME

TOOL_IDENTIFIER = re.compile(rf"[a-zA-Z0-9_.-]{{1,{MAX_TOOL_NAME}}}")
LIMIT = 100
MAX_AGE_SECONDS = 24 * 3600


class Entry(NamedTuple):
    observed: float
    tool: str
    category: str
    elapsed_ms: int | None
    correlation_id: str | None
    server_id: str
    owner_id: str | None
    owner_generation: int


def correlation_id(rpc_id) -> str | None:
    # Caller-controlled string IDs can contain URLs, credentials or user input.
    if type(rpc_id) is int and -(2**63) <= rpc_id < 2**63:
        return str(rpc_id)
    if isinstance(rpc_id, str) and len(rpc_id) == 36:
        try:
            parsed = UUID(rpc_id)
        except ValueError:
            return None
        if str(parsed) == rpc_id.lower():
            return str(parsed)
    return None


def write(db: sqlite3.Connection, entries: list[Entry]) -> None:
    """Share the batch transaction. Transfer and insertion serialize on the Server DB."""
    db.execute("ATTACH DATABASE ? AS control", (str(get_settings().resolved_db_path),))
    cutoff = time.time() - MAX_AGE_SECONDS
    expired = db.execute("SELECT 1 FROM control.recentoutcome WHERE observed<=? LIMIT 1", (cutoff,))
    if expired.fetchone():
        db.execute("DELETE FROM control.recentoutcome WHERE observed<=?", (cutoff,))
    if entries:
        db.executemany(
            """INSERT INTO control.recentoutcome
               (server_id, observed, tool, category, elapsed_ms, correlation_id)
               SELECT id, ?, ?, ?, ?, ? FROM control.server
               WHERE id=? AND owner_id IS ? AND owner_generation=?""",
            (entry for entry in entries if entry.observed > cutoff),
        )
        db.executemany(
            """DELETE FROM control.recentoutcome WHERE id IN (
                   SELECT id FROM control.recentoutcome WHERE server_id=?
                   ORDER BY observed DESC, id DESC LIMIT -1 OFFSET ?
               )""",
            ((server_id, LIMIT) for server_id in {entry.server_id for entry in entries}),
        )


def read(session: Session, server: Server) -> dict:
    rows = session.exec(
        select(RecentOutcome)
        .where(RecentOutcome.server_id == server.id, RecentOutcome.observed > time.time() - MAX_AGE_SECONDS)
        .order_by(RecentOutcome.observed.desc(), RecentOutcome.id.desc())
    ).all()
    unknown = sum(row.category == "unknown" for row in rows)
    return {
        "unknown": unknown,
        "failures": len(rows) - unknown,
        "entries": [
            {
                "time": datetime.fromtimestamp(row.observed, UTC).isoformat(),
                "tool": row.tool,
                "category": row.category,
                "elapsed_ms": row.elapsed_ms,
                "correlation_id": row.correlation_id,
            }
            for row in rows
        ],
    }
