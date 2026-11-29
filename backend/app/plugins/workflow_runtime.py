"""Serve a reviewed workflow. The calling client supplies only the input text."""

import json
import sqlite3
from functools import partial
from pathlib import Path

from app.db.models import Server
from app.plugins.blueprints import approved_packages, catalog, package_pins
from app.plugins.worker import dispatch
from app.plugins.workflow import Graph, ordered_nodes, resolve_steps
from fastapi import HTTPException
from fastmcp.exceptions import ToolError
from pydantic import TypeAdapter
from sqlmodel import Session, create_engine


def scalar(kind, value):
    expected = {"string": str, "integer": int, "boolean": bool}[kind]
    if type(value) is not expected:
        raise ValueError("Unexpected workflow value type")
    if kind == "string" and len(value) > 32768:
        raise ValueError("Workflow text too long")
    if kind == "integer" and abs(value) > (2**53 - 1):
        raise ValueError("Workflow integer outside portable range")
    return value


def workflow_tool(database, plugins, blueprint, pins, definition, server_id, revision):
    graph = TypeAdapter(Graph).validate_python(definition)
    order = ordered_nodes(graph)
    leaves = sorted({n.id for n in graph} - {n.source for n in graph})
    uri = Path(database).as_uri() + "?mode=ro"
    engine = create_engine("sqlite://", creator=lambda: sqlite3.connect(uri, uri=True))

    def current_worker(node):
        with Session(engine) as session:
            server = session.get(Server, server_id)
            approved = approved_packages(session, plugins)
            selected = catalog(session, approved).get(blueprint)
            if not server or server.command != revision:
                raise ToolError("Workflow revision changed")
            # Skill packs can add independent pins to the same publication.
            # Recheck the exact builder and all of its execution dependencies.
            if selected is None or any(
                pins.get(key) != pin
                for key, pin in package_pins(selected[0], approved).items()
            ):
                raise ToolError(f"Workflow step approval changed: {node.step}")
            return resolve_steps(graph, selected[0], approved)[node.step]

    async def run(text: str) -> str:
        """Pass text through the published workflow."""
        values = {"": scalar("string", text)}
        for node in order:
            worker, step = current_worker(node)
            try:
                values[node.id] = await dispatch(
                    worker,
                    node.step,
                    {
                        "value": scalar(step.input, values[node.source]),
                        "prefix": node.prefix,
                    },
                    {},
                    None,
                    (),
                    validate=partial(scalar, step.output),
                    method="workflow.invoke",
                )
            except (ValueError, KeyError, OSError, HTTPException, RecursionError):
                raise ToolError("Workflow step failed") from None
        results = [values[key] for key in leaves]
        return "\n".join(
            value if isinstance(value, str) else json.dumps(value) for value in results
        )

    return run
