"""Serve a reviewed workflow. The calling client supplies only the input text."""

import json
import sqlite3
from functools import partial
from pathlib import Path

from app.db.models import Server
from app.plugins.blueprints import approved_packages, catalog, package_pins
from app.plugins.worker import VERSION, IncompatibleHandshake, dispatch
from app.plugins.workflow import Graph, ordered_nodes, resolve_steps, scalar
from fastapi import HTTPException
from fastmcp.exceptions import ToolError
from pydantic import TypeAdapter
from sqlmodel import Session, create_engine


def step_result(provider_id, qualified_step, output_type, value):
    try:
        return scalar(output_type, value)
    except ValueError:
        raise ToolError(
            f"{provider_id}: workflow.step@1 {qualified_step} returned an incompatible result. "
            f"Return the declared portable {output_type} value."
        ) from None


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
            provider, step = resolve_steps(graph, selected[0], approved, selected[1])[
                node.step
            ]
            if step.target and any(
                pins.get(key) != pin
                for key, pin in package_pins(provider, approved).items()
            ):
                raise ToolError(f"Workflow step approval changed: {node.step}")
            return provider, step

    async def run(text: str) -> str:
        """Pass text through the published workflow."""
        values = {"": scalar("string", text)}
        for node in order:
            provider, step = current_worker(node)
            try:
                values[node.id] = await dispatch(
                    provider.package.worker,
                    node.step,
                    {
                        "value": scalar(step.input, values[node.source]),
                        "prefix": node.prefix,
                    },
                    {},
                    None,
                    (),
                    validate=partial(step_result, provider.id, node.step, step.output),
                    method="workflow.invoke",
                )
            except IncompatibleHandshake:
                raise ToolError(
                    f"{provider.id}: workflow.step@1 {node.step} could not negotiate {VERSION}. "
                    "Pack the provider with a compatible SDK."
                ) from None
            except (ValueError, KeyError, OSError, HTTPException, RecursionError):
                raise ToolError("Workflow step failed") from None
        results = [values[key] for key in leaves]
        return "\n".join(
            value if isinstance(value, str) else json.dumps(value) for value in results
        )

    return run
