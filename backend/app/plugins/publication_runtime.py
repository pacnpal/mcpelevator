"""Serve one pinned document collection over stdio. Only the host supplies argv."""

import hashlib
import json
import sqlite3
import sys
from pathlib import Path

from fastmcp import FastMCP
from fastmcp.tools import ToolResult
from mcp.types import ResourceLink, TextContent


def constant(text):
    def read() -> str:
        return text

    return read


def approved_pin(db, mount, key, pin):
    row = db.execute(
        "SELECT value FROM setting WHERE key = ?", ("plugin.recipe:" + key,)
    ).fetchone()
    current = json.loads(row[0]) if row else None
    if not current or not set(pin["grants"]) <= set(current["grants"]):
        return False
    path = mount / (key + ".json")
    try:
        if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
            return False
        with path.open("rb") as stream:
            data = stream.read(131_073)
        return (
            len(data) <= 131_072
            and hashlib.sha256(data).hexdigest() == current["digest"]
        )
    except OSError:
        return False


def tool_bindings(names, disabled, overrides):
    return {
        name: None
        if name in disabled
        else (overrides.get(name) or {}).get("name") or name
        for name in names
    }


def reviewed_provider(database, mount, server_id, skills):
    from fastmcp.skills import Skill
    from fastmcp.skills.provider import SkillCatalogProvider

    catalog = {s["name"]: Skill.from_files(s["files"]) for s in skills}
    pins = {key: pin for s in skills for key, pin in s["pins"].items()}

    class ReviewedSkills(SkillCatalogProvider):
        async def load_skills(self):
            with sqlite3.connect(database, uri=True) as db:
                db.execute("BEGIN")
                row = db.execute(
                    "SELECT disabled_tools, tool_overrides FROM server WHERE id = ?",
                    (server_id,),
                ).fetchone()
                if not row:
                    return {}
                disabled, overrides = (json.loads(value or "null") for value in row)
                allowed = {
                    key
                    for key, pin in pins.items()
                    if approved_pin(db, mount, key, pin)
                }
            return {
                s["name"]: catalog[s["name"]]
                for s in skills
                if allowed.issuperset(s["pins"])
                and tool_bindings(s["bindings"], disabled or [], overrides or {})
                == s["bindings"]
            }

    return ReviewedSkills()


def serve(database, server_id, revision, plugin_dir=None):
    mount = Path(plugin_dir) if plugin_dir else Path(database).parent / "plugins"
    database_uri = Path(database).as_uri() + "?mode=ro"
    with sqlite3.connect(database_uri, uri=True) as db:
        row = db.execute(
            "SELECT plan, blueprint, pins, target FROM publishedrevision WHERE server_id = ? AND id = ?",
            (server_id, revision),
        ).fetchone()
    if row is None:
        raise ValueError("Published revision unavailable")
    plan = json.loads(row[0])
    mcp = FastMCP(plan["title"])
    if skills := plan.get("skills"):
        mcp.add_provider(reviewed_provider(database_uri, mount, server_id, skills))
    pages = plan["publication"]["pages"]
    artifacts = plan["publication"].get("artifacts", {})

    def search(query: str) -> list[str]:
        """Find published pages containing the query. Read a result URI for the full text."""
        needle = query.casefold()
        return [
            uri
            for uri, body in pages.items()
            if needle in uri.casefold() or needle in body.casefold()
        ]

    def find_artifacts(query: str) -> ToolResult:
        """Find published passages by title, citation or resource URI."""
        needle = query.casefold()
        blocks = []
        for uri, artifact in artifacts.items():
            title = artifact["title"]
            citation = artifact["citation"]
            if not any(needle in value.casefold() for value in (uri, title, citation)):
                continue
            blocks.append(TextContent(type="text", text=f"{citation}\n{uri}"))
            blocks.append(
                ResourceLink(
                    type="resource_link",
                    uri=uri,
                    name=uri,
                    title=title,
                    description=citation,
                    mimeType="text/markdown",
                    _meta={
                        "mcpelevator.io/artifact": {"kind": artifact["kind"]},
                        "mcpelevator.io/publication-citation": True,
                    },
                )
            )
        return ToolResult(
            content=blocks or [TextContent(type="text", text="No matching passages.")]
        )

    tool = find_artifacts if artifacts else search
    if plan["publication"].get("workflow"):
        # Isolated interpreter: only add the installed backend containing this file.
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from app.plugins.workflow_runtime import workflow_tool

        tool = workflow_tool(
            database,
            mount,
            row[1],
            json.loads(row[2]),
            plan["publication"]["workflow"],
            server_id,
            revision,
        )
        if plan.get("procedure"):
            from app.plugins.procedures import review_tool

            tool = review_tool(
                tool, server_id, revision, plan["procedure"].get("input_name", "text")
            )
    comparison = (plan.get("procedure") or {}).get("comparison")
    if comparison:
        from app.plugins.notebook_comparison import TOOL, register_comparison

        pins = json.loads(row[2])
        compare = workflow_tool(
            database, mount, row[1], pins, comparison["workflow"], server_id, revision
        )
        register_comparison(
            mcp, database_uri, mount, server_id, revision, pins,
            json.loads(row[3]), comparison, compare,
        )
    for name in plan["tools"]:
        if not comparison or name != TOOL:
            mcp.tool(tool, name=name)
    for uri, body in pages.items():
        artifact = artifacts.get(uri, {})
        mcp.resource(
            uri,
            name=uri,
            title=artifact.get("title"),
            description=artifact.get("citation"),
            mime_type="text/markdown",
        )(constant(body))
    for name, message in plan["publication"]["messages"].items():
        mcp.prompt(constant(message), name=name)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    serve(*sys.argv[1:])
