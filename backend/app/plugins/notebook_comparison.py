"""Read an explicitly published pair of run durations from Notebook Studio."""

import hashlib
import html
import json
import os
import sqlite3
import stat
from contextlib import ExitStack
from pathlib import Path
from typing import Annotated, Literal, get_args

from app.db.models import Server
from app.plugins.blueprints import WireModel, approved_packages
from app.plugins.comparison_input import register_comparison_input
from app.plugins.comparison_jobs import MARKER, Action, ComparisonJobs, RequestId
from fastapi import HTTPException
from fastmcp import Context
from fastmcp.exceptions import ResourceError, ToolError
from fastmcp.tools import ToolResult
from mcp.shared.exceptions import MCPError, NoBackChannelError
from mcp.types import ResourceLink, TextContent
from pydantic import Field, FiniteFloat, model_validator
from sqlmodel import Session, create_engine

PROVIDER = "org.mcpelevator/notebook-studio"
TOOL = "compare_runs"
CHART_URI = "ui://charts/review"
MAX_NOTEBOOK_BYTES = 256 * 1024
CELL_ID = r"^[a-zA-Z0-9_-]{1,64}$"
Units = Literal["ms", "s"]


class NotebookUnavailable(Exception):
    pass


class Comparison(WireModel):
    notebook: str = Field(pattern=r"^[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,119}\.ipynb$")
    execution_target: str | None = Field(default=None, min_length=1, max_length=256, exclude_if=lambda v: v is None)
    first_cell: str = Field(pattern=CELL_ID)
    second_cell: str = Field(pattern=CELL_ID)
    step: str = Field(min_length=1, max_length=161)

    @model_validator(mode="after")
    def distinct_cells(self):
        if self.first_cell == self.second_cell:
            raise ValueError("Choose two different run cells")
        return self


class ComparisonGuide(WireModel):
    units: Units


class Finding(ComparisonGuide):
    runs: tuple[FiniteFloat, FiniteFloat]
    delta: FiniteFloat


async def reviewed_guide(worker, step):
    from app.plugins.worker import dispatch

    try:
        return await dispatch(
            worker, step,
            {"value": '{"operation":"describe"}', "prefix": ""},
            {}, None, (),
            validate=ComparisonGuide.model_validate_json,
            method="workflow.invoke",
        )
    except (ValueError, OSError, TypeError, KeyError, RecursionError):
        raise HTTPException(422, "Comparison step must describe its report units") from None


def notebook_cells(content, selection):
    notebook = json.loads(content)
    lab = notebook["metadata"]["lab"]
    if not isinstance(lab, str) or not 1 <= len(lab) <= 80:
        raise ValueError("Expected a lab name")
    cells = [selection["first_cell"], selection["second_cell"]]
    sources = []
    for cell_id in cells:
        cell, = [c for c in notebook["cells"] if c.get("id") == cell_id]
        source = cell["source"]
        if isinstance(source, list):
            source = "".join(source)
        if not isinstance(source, str):
            raise ValueError("Expected notebook cell source text")
        sources.append({"id": cell_id, "source": source})
    return {
        "lab": lab,
        "notebook": selection["notebook"],
        "revision": hashlib.sha256(content).hexdigest(),
        "cells": cells,
    }, sources


def read_notebook(root, path):
    with ExitStack() as stack:
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        stack.callback(os.close, directory)
        for name in path.parent.relative_to(root).parts:
            directory = os.open(
                name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory
            )
            stack.callback(os.close, directory)
        fd = os.open(
            path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory
        )
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("Expected a notebook file")
            content = stream.read(MAX_NOTEBOOK_BYTES + 1)
    if len(content) > MAX_NOTEBOOK_BYTES:
        raise ValueError("Notebook too large")
    return content


async def ask_units(ctx, question, choices):
    try:
        return await ctx.session.elicit_form(
            message=question,
            requested_schema={
                "type": "object",
                "required": ["units"],
                "properties": {"units": {"type": "string", "enum": choices}},
            },
            related_request_id=ctx.request_id,
        )
    except NoBackChannelError:
        return None
    except MCPError as exc:
        if (
            exc.message == "Elicitation not supported"
            or "does not support elicitation" in exc.message
        ):
            return None
        raise


def register_comparison(mcp, database, mount, server_id, revision, pins, target, selection, run):
    from app.plugins.changes import workspace_directory
    from app.plugins.native_notebook import native_snapshot
    from app.plugins.publication import unavailable_pins

    engine = create_engine("sqlite://", creator=lambda: sqlite3.connect(database, uri=True))
    root = mount.parent
    notebook = selection["notebook"]
    source_uri = f"notebook://runs/{revision}/{{notebook_revision}}/source"
    csv_uri = f"notebook://runs/{revision}/{{notebook_revision}}/{{requested_units}}/csv"

    def workspace():
        with Session(engine) as session:
            published = session.get(Server, server_id)
            source = session.get(Server, target["id"])
            if (
                published is None
                or published.command != revision
                or source is None
                or source.owner_generation != target["generation"]
                or source.owner_id != published.owner_id
            ):
                raise NotebookUnavailable("Notebook workspace binding changed")
            approved = approved_packages(session, mount)
            if unavailable_pins(pins, approved):
                raise NotebookUnavailable("Notebook comparison approval changed")
            return workspace_directory(root, PROVIDER, source), approved[PROVIDER]

    async def snapshot(expected=None):
        directory, provider = workspace()
        try:
            if selection.get("execution_target"):
                data, sources = await native_snapshot(provider, directory, target["name"], selection)
            else:
                content = read_notebook(root, directory / notebook)
                data, sources = notebook_cells(content, selection)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, HTTPException):
            raise NotebookUnavailable("Selected notebook runs unavailable") from None
        workspace()
        if expected is not None and expected != data["revision"]:
            raise NotebookUnavailable("Notebook revision unavailable")
        return data, sources

    async def resource_snapshot(expected=None):
        try:
            return await snapshot(expected)
        except NotebookUnavailable as exc:
            raise ResourceError(str(exc)) from None

    from app.plugins.notebook_revisions import register_revision_poll

    register_revision_poll(mcp, resource_snapshot, revision)

    async def compare(sources, units):
        try:
            cells = [{"id": cell["id"], "source": cell["source"]} for cell in sources]
            value = await run(json.dumps({"cells": cells, "requested_units": units}))
            result = Finding.model_validate_json(value).model_dump(mode="json")
        except (ToolError, ValueError):
            raise NotebookUnavailable("Notebook comparison step failed") from None
        workspace()
        return result

    jobs = ComparisonJobs(root, server_id, revision)

    @mcp.tool(name=TOOL, meta={"ui": {"resourceUri": CHART_URI}, MARKER: True})
    async def compare_runs(
        ctx: Context,
        units: Units | None = None,
        request_id: RequestId | None = None,
        job_action: Action = "start",
        answer_for: Annotated[str, Field(max_length=100)] | None = None,
    ) -> ToolResult:
        """Compare the selected runs. Omit units for the lab's question.

        Supply a unique request_id to open a 24-hour job. Reuse it with job_action
        status, answer (with units), decline, or cancel under the same authorization.
        """
        if request_id is not None:
            try:
                data, _ = await snapshot()
                if answer_for is not None and answer_for != f"{revision}.{data['revision']}":
                    raise NotebookUnavailable("Notebook comparison question changed")
                return await jobs.call(
                    request_id, job_action, data, units,
                    lambda: synchronous(ctx, units, f"{revision}.{data['revision']}"),
                )
            except NotebookUnavailable as exc:
                raise ToolError(str(exc)) from None
        if job_action != "start":
            raise ToolError("A comparison request_id is required")
        return await synchronous(ctx, units, answer_for)

    async def synchronous(ctx, units, answer_for):
        try:
            data, sources = await snapshot()
            answer_key = f"{revision}.{data['revision']}"
            if answer_for is not None and answer_for != answer_key:
                raise NotebookUnavailable("Notebook comparison question changed")
            if units is None:
                question = f"{data['lab']} {notebook}: choose units (ms or s)."
                choices = list(get_args(Units))
                reply = await ask_units(ctx, question, choices)
                if reply is None:
                    return ToolResult(
                        content=question,
                        structured_content={
                            **data, "publication_revision": revision, "required": "units",
                            "choices": choices, "answer_for": answer_key,
                        },
                    )
                if reply.action != "accept":
                    return ToolResult(content=reply.action)
                units = (reply.content or {}).get("units")
                if units not in choices:
                    raise NotebookUnavailable("Choose ms or s")
                data, sources = await snapshot(data["revision"])
            data.update(await compare(sources, units))
        except NotebookUnavailable as exc:
            raise ToolError(str(exc)) from None
        first, second = data["cells"]
        cited_uri = source_uri.format(notebook_revision=data["revision"])
        return ToolResult(
            content=[
                TextContent(
                    type="text",
                    meta={"mcpelevator.io/run-plot": {
                        "labels": data["cells"], "values": data["runs"], "units": data["units"],
                    }},
                    text=f"{data['lab']} {notebook}: {first} − {second} = "
                    f"{data['delta']:g} {data['units']}",
                ),
                ResourceLink(
                    type="resource_link",
                    uri=cited_uri,
                    meta={"mcpelevator.io/artifact": {
                        "kind": "source", "revision": data["revision"], "versionedUri": cited_uri,
                    }},
                    name="Cited notebook cells",
                    mimeType="application/json",
                ),
                ResourceLink(
                    type="resource_link",
                    uri=csv_uri.format(notebook_revision=data["revision"], requested_units=units),
                    name="Cited run durations",
                    mimeType="text/csv",
                ),
            ],
            structured_content={
                **data, "publication_revision": revision, "requested_units": units
            },
        )

    register_comparison_input(mcp, revision, resource_snapshot, synchronous, ask_units)

    @mcp.resource(source_uri, mime_type="application/json")
    async def source_cells(notebook_revision: str) -> str:
        data, sources = await resource_snapshot(notebook_revision)
        return json.dumps(
            {"notebook": notebook, "revision": data["revision"], "cells": sources}
        )

    @mcp.resource(csv_uri, mime_type="text/csv")
    async def chart_data(notebook_revision: str, requested_units: Units) -> str:
        data, sources = await resource_snapshot(notebook_revision)
        try:
            data.update(await compare(sources, requested_units))
        except NotebookUnavailable as exc:
            raise ResourceError(str(exc)) from None
        # Keep round-trip precision and the existing integer CSV form.
        rows = (
            f"{cell},{str(value).removesuffix('.0')},{data['units']}\n"
            for cell, value in zip(data["cells"], data["runs"], strict=True)
        )
        return "cell,value,units\n" + "".join(rows)

    @mcp.resource(CHART_URI, mime_type="text/html;profile=mcp-app")
    async def chart() -> str:
        data, _ = await resource_snapshot()
        template = Path(__file__).with_name("two_lab_chart.html").read_text()
        return template.replace("__PUBLISHER__", html.escape(data["lab"]))
