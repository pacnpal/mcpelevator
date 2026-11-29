"""Serve the selected layer of a local Map Studio workspace."""

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Annotated

from fastmcp import FastMCP
from fastmcp.exceptions import NotFoundError, ToolError
from fastmcp.tools import ToolResult
from mcp.types import ResourceLink, TextContent
from pydantic import Field

GEOJSON_MIME = "application/geo+json"
NATIVE = "map://workspace/layers/{layer}/{revision}"


def studio(workspace: Path, view: Path) -> FastMCP:
    server = FastMCP("Map Studio")
    view_uri = "ui://map-studio/preview-v1.html"
    database = workspace.resolve().as_uri()

    @server.resource(view_uri, mime_type="text/html;profile=mcp-app")
    def preview_view() -> str:
        try:
            return view.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            raise NotFoundError("Preview view unavailable") from None

    @server.resource(NATIVE, mime_type=GEOJSON_MIME)
    def native_source(layer: str, revision: int) -> str:
        with closing(sqlite3.connect(database + "?mode=ro", uri=True)) as db:
            row = db.execute(
                "SELECT geojson FROM layers WHERE id = ? AND revision = ?",
                (layer, revision),
            ).fetchone()
        if row is None:
            raise NotFoundError("Map layer revision unavailable")
        return row[0]

    @server.tool(meta={"ui": {"resourceUri": view_uri}})
    def preview_map() -> ToolResult:
        """Preview the point layer selected in the map workspace."""
        with closing(sqlite3.connect(database + "?mode=ro", uri=True)) as db:
            row = db.execute(
                """SELECT layers.id, revision, geojson FROM layers
                   JOIN desktop ON layers.id = desktop.selected WHERE desktop.id = 1"""
            ).fetchone()
        if row is None:
            raise ToolError("No layer selected")
        layer, revision, geojson = row
        source = json.loads(geojson)
        points = [
            {
                "name": feature["properties"]["name"],
                "longitude": feature["geometry"]["coordinates"][0],
                "latitude": feature["geometry"]["coordinates"][1],
            }
            for feature in source["features"]
            if feature["geometry"]["type"] == "Point"
        ]
        uri = NATIVE.format(layer=layer, revision=revision)
        return ToolResult(
            content=[
                TextContent(type="text", text=f"{source['name']}, layer {layer}, revision {revision}. Read the attached GeoJSON through this MCP endpoint."),
                ResourceLink(
                    type="resource_link", uri=uri, name="Native map source",
                    mime_type=GEOJSON_MIME, size=len(geojson.encode("utf-8")),
                    _meta={"mcpelevator.io/artifact": {
                        "kind": "source", "revision": str(revision), "versionedUri": uri,
                    }},
                ),
            ],
            structured_content={"preview": {
                "kind": "map",
                "title": source["name"],
                "layer": layer,
                "revision": revision,
                "points": points,
            }},
        )

    @server.tool(annotations={"destructiveHint": True})
    def rename_layer(
        layer: str,
        expected_revision: int,
        title: Annotated[str, Field(min_length=1, max_length=120)],
    ) -> dict:
        """Rename the selected layer using the layer and revision from preview_map."""
        with closing(sqlite3.connect(database + "?mode=rw", uri=True)) as db, db:
            updated = db.execute(
                """UPDATE layers SET geojson = json_set(geojson, '$.name', :title),
                                     revision = revision + 1
                   WHERE id = :layer AND revision = :revision
                     AND id = (SELECT selected FROM desktop WHERE id = 1)
                   RETURNING revision""",
                {"layer": layer, "revision": expected_revision, "title": title},
            ).fetchone()
        if updated is None:
            return {"status": "conflict", "message": "Layer selection or revision changed. Preview again."}
        return {"status": "applied", "revision": updated[0]}

    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("view", type=Path)
    args = parser.parse_args()
    studio(args.workspace, args.view).run(transport="stdio", show_banner=False)
