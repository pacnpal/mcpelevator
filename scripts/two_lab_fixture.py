"""Independent read-only notebook publisher for the two-lab qualification."""

import hashlib
import html
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastmcp import FastMCP
from fastmcp.exceptions import ResourceError
from fastmcp.skills import Skill
from fastmcp.skills.provider import SkillCatalogProvider
from fastmcp.tools import ToolResult
from mcp.types import ResourceLink, TextContent

Units = Literal["ms", "s"]
UNITS_PER_SECOND = {"ms": 1000, "s": 1}
CHART = Path(__file__).resolve().parents[1] / "backend/app/plugins/two_lab_chart.html"


def publisher(path: Path) -> FastMCP:
    snapshot = path.read_bytes()
    notebook = json.loads(snapshot)
    lab = notebook["metadata"]["lab"]
    revision = hashlib.sha256(snapshot).hexdigest()
    cells = [cell["id"] for cell in notebook["cells"]]
    runs_seconds = []
    for cell in notebook["cells"]:
        value, units = cell["source"].split()[-2:]
        runs_seconds.append(float(value) / UNITS_PER_SECOND[units])
    preferred_units = notebook["cells"][0]["source"].split()[-1]
    server = FastMCP(lab)
    server.add_provider(
        SkillCatalogProvider(
            [
                Skill(
                    name="review",
                    description=f"Review the {lab} notebook runs",
                    instructions=(
                        "Read units.txt. Call this lab's compare tool with those units "
                        "and a request ID, then call status with the returned job. "
                        "Report the notebook revision and the two source cell IDs."
                    ),
                    files={"units.txt": f"{lab} reports comparisons in {preferred_units}.\n"},
                )
            ]
        )
    )
    csv_uri = "notebook://charts/runs/{job}"
    db_path = path.with_name(f".comparison-{revision}.sqlite3")
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS comparisons "
            "(request_id TEXT PRIMARY KEY, job TEXT UNIQUE NOT NULL, units TEXT NOT NULL)"
        )

    @server.tool
    def compare(request_id: str, units: Units | None = None) -> ToolResult:
        """Compare the two cited notebook runs in the requested units."""
        with closing(sqlite3.connect(db_path)) as db, db:
            if units is not None:
                db.execute(
                    "INSERT INTO comparisons VALUES (?, ?, ?) ON CONFLICT(request_id) DO NOTHING",
                    (request_id, uuid4().hex, units),
                )
            row = db.execute(
                "SELECT job FROM comparisons WHERE request_id = ?", (request_id,)
            ).fetchone()
        if row:
            return ToolResult(structured_content={"job": row[0]})
        return ToolResult(
            content="Choose units: ms or s",
            structured_content={"required": "units", "choices": list(UNITS_PER_SECOND)},
        )

    def finding(job: str) -> dict | None:
        with closing(sqlite3.connect(db_path)) as db:
            row = db.execute("SELECT units FROM comparisons WHERE job = ?", (job,)).fetchone()
        if row is None:
            return None
        (units,) = row
        runs = [value * UNITS_PER_SECOND[units] for value in runs_seconds]
        return {
            "job": job,
            "lab": lab,
            "notebook": path.name,
            "revision": revision,
            "cells": cells,
            "units": units,
            "runs": runs,
            "delta": round(runs[0] - runs[1], 9),
        }

    @server.resource(csv_uri, mime_type="text/csv")
    def chart_data(job: str) -> str:
        data = finding(job)
        if data is None:
            raise ResourceError("Job lost or unavailable")
        rows = (
            f"{cell},{value:g},{data['units']}\n"
            for cell, value in zip(data["cells"], data["runs"], strict=True)
        )
        return "cell,value,units\n" + "".join(rows)

    chart_uri = "ui://charts/review"

    @server.resource(chart_uri, mime_type="text/html;profile=mcp-app")
    def chart() -> str:
        template = CHART.read_text()
        return template.replace("__PUBLISHER__", html.escape(lab))

    @server.tool(meta={"ui": {"resourceUri": chart_uri}})
    def status(job: str) -> ToolResult:
        """Open the finding for a completed comparison."""
        data = finding(job)
        if data is None:
            return ToolResult(content="Job lost or unavailable")
        first, second = cells
        text = f"{lab} {path.name}: {first} − {second} = {data['delta']:g} {data['units']}"
        return ToolResult(
            content=[
                TextContent(type="text", text=text),
                ResourceLink(
                    type="resource_link",
                    name="Cited run durations",
                    uri=csv_uri.format(job=job),
                    mimeType="text/csv",
                ),
            ],
            structured_content=data,
        )

    return server


if __name__ == "__main__":
    publisher(Path(sys.argv[1])).run(transport="stdio", show_banner=False)
