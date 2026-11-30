"""Read-only polling for the source bound to a published notebook comparison."""

import json
from collections import deque
from typing import Annotated
from uuid import uuid4

from fastmcp.exceptions import ResourceError, ToolError
from pydantic import Field

EVENTS_DISPATCH = "mcpe.notebook_events_dispatch"
TOOL = "check_notebook_revision"
REVISION_PATTERN = r"^[0-9a-f]{64}$"
Revision = Annotated[str, Field(pattern=REVISION_PATTERN)]


def revision_uri(publication, *, slug=None):
    path = f"{slug}/runs" if slug is not None else "runs"
    return f"notebook://{path}/{publication}/current-revision"


def register_revision_poll(mcp, snapshot, publication):
    @mcp.resource(revision_uri(publication), mime_type="application/json")
    async def current_revision() -> str:
        data, _ = await snapshot()
        return json.dumps({"revision": data["revision"]})

    @mcp.tool(name=TOOL)
    async def check_notebook_revision(since_revision: Revision | None = None) -> dict[str, str]:
        """Check the bound notebook's current source revision without running the comparison."""
        try:
            data, _ = await snapshot()
        except ResourceError as exc:
            raise ToolError(str(exc)) from None
        current = data["revision"]
        status = "current"
        if since_revision is not None:
            status = "unchanged" if since_revision == current else "history_unavailable"
        return {"status": status, "revision": current}


class RevisionReceipts:
    """A bounded history of observed revisions within one publication activation."""

    def __init__(self):
        self.epoch = uuid4().hex
        self.position = 0
        self.revision = None
        self.last_sample = None
        self.entries = deque(maxlen=32)

    @property
    def cursor(self):
        return f"{self.epoch}:{self.position}"

    def observe(self, revision, observed_at, finished):
        # Waiters reauthorize independently and can return out of sample order.
        if self.last_sample is not None and finished <= self.last_sample:
            return
        if self.revision is not None and revision != self.revision:
            self.position += 1
            self.entries.append((self.position, observed_at, revision))
        self.revision = revision
        self.last_sample = finished

    def since(self, cursor, now, max_age_ms):
        if cursor is None:
            return self.cursor, False, []
        epoch, separator, position = cursor.partition(":")
        if not separator or not position.isascii() or not position.isdecimal():
            raise ValueError("Invalid Events cursor")
        position = int(position)
        if epoch == self.epoch and position > self.position:
            raise ValueError("Invalid Events cursor")
        if epoch != self.epoch or (self.entries and position < self.entries[0][0] - 1):
            return self.cursor, True, []
        entries = [
            (f"{self.epoch}:{sequence}", observed, revision)
            for sequence, observed, revision in self.entries
            if sequence > position
        ]
        if max_age_ms is None:
            return self.cursor, False, entries
        retained = [
            entry for entry in entries
            if (now - entry[1]).total_seconds() * 1000 <= max_age_ms
        ]
        return self.cursor, len(retained) != len(entries), retained
