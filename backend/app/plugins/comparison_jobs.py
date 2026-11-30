"""Revision-bound receipts for the published notebook comparison."""

import hashlib
import hmac
import json
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Literal

from fastmcp.exceptions import ToolError
from fastmcp.tools import ToolResult
from mcp.types import CallToolResult
from pydantic import Field

from app.config import get_settings
from app.util import secret_file

RequestId = Annotated[str, Field(min_length=1, max_length=128)]
Action = Literal["start", "status", "answer", "cancel", "decline"]
MARKER = "mcpelevator.io/published-comparison-job"
MISSING = "Comparison job lost or unavailable"


def comparison_key(*binding) -> str:
    secret = secret_file(
        get_settings().data_dir / "comparison-scope.key",
        lambda: secrets.token_bytes(32), lambda data: len(data) == 32,
    )
    return hmac.new(secret, json.dumps(binding).encode(), hashlib.sha256).hexdigest()


class ComparisonJobs:
    def __init__(self, root: Path, server_id: str, publication: str):
        self.path = root / "comparison-jobs" / (server_id + ".sqlite3")
        self.publication = publication

    @contextmanager
    def transaction(self):
        self.path.parent.mkdir(mode=0o700, exist_ok=True)
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("""CREATE TABLE IF NOT EXISTS job (
                    publication TEXT, request_id TEXT, revision TEXT, status TEXT,
                    created TEXT, updated TEXT, result TEXT, starts INTEGER DEFAULT 0,
                    PRIMARY KEY (publication, request_id))""")
                yield db
        finally:
            db.close()

    async def call(self, request_id, action, data, units, finish):
        key = (self.publication, request_id)
        now = datetime.now(timezone.utc).isoformat()
        select = "SELECT * FROM job WHERE publication=? AND request_id=?"
        with self.transaction() as db:
            db.execute("DELETE FROM job WHERE julianday(created) <= julianday('now') - 1")
            row = db.execute(select, key).fetchone()
            if row is None:
                if action != "start":
                    raise ToolError(MISSING)
                if db.execute("SELECT count(*) FROM job").fetchone()[0] >= 1024:
                    raise ToolError("Comparison job capacity reached")
                row = db.execute(
                    """
                    INSERT INTO job(publication,request_id,revision,status,created,updated)
                    VALUES (?,?,?,'input_required',?,?) RETURNING *
                """,
                    (*key, data["revision"], now, now),
                ).fetchone()
            if row["revision"] != data["revision"]:
                raise ToolError(MISSING)
            pending = row["status"] == "input_required"
            execute = pending and action in ("start", "answer") and units is not None
            if execute:
                db.execute(
                    """UPDATE job SET status='working', starts=starts+1, updated=?
                              WHERE publication=? AND request_id=?""",
                    (now, *key),
                )
            elif pending and action == "answer":
                raise ToolError("Choose ms or s")
            elif (pending or row["status"] == "working") and action in ("cancel", "decline"):
                status = "cancelled" if action == "cancel" else "declined"
                db.execute(
                    "UPDATE job SET status=?, updated=? WHERE publication=? AND request_id=?",
                    (status, now, *key),
                )
            elif row["status"] == "working":
                # A killed publisher cannot finish its claim. The selected worker
                # has a 5s handshake and a 15s dispatch deadline.
                db.execute(
                    """UPDATE job SET status='failed', updated=?
                              WHERE publication=? AND request_id=?
                              AND julianday(updated) < julianday('now','-5 minutes')""",
                    (now, *key),
                )
            row = db.execute(select, key).fetchone()

        if execute:
            stored = None
            try:
                finding = await finish()
                stored = json.dumps(
                    {
                        "content": [
                            b.model_dump(mode="json", by_alias=True) for b in finding.content
                        ],
                        "structuredContent": finding.structured_content,
                    }
                )
            finally:
                with self.transaction() as db:
                    db.execute(
                        """UPDATE job SET status=?, updated=?, result=?
                                  WHERE publication=? AND request_id=? AND status='working'
                                  AND created=?""",
                        (
                            "completed" if stored else "failed",
                            datetime.now(timezone.utc).isoformat(),
                            stored,
                            *key,
                            row["created"],
                        ),
                    )
                    row = db.execute(
                        select + " AND created=?", (*key, row["created"])
                    ).fetchone()
                    if row is None:
                        raise ToolError(MISSING)
        meta = dict(
            status=row["status"],
            created_at=row["created"],
            updated_at=row["updated"],
            starts=row["starts"],
        )
        if row["result"]:
            finding = CallToolResult.model_validate_json(row["result"])
            return ToolResult(
                content=finding.content, structured_content={**finding.structured_content, **meta}
            )
        info = {**data, **meta, "publication_revision": self.publication}
        message = row["status"]
        if message == "input_required":
            info.update(required="units", choices=["ms", "s"])
            message = f"{data['lab']}: choose ms or s"
        return ToolResult(content=message, structured_content=info)
