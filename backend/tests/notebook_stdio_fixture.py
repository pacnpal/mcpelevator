"""A standalone notebook MCP Server over two immutable revision-7 cells."""

import asyncio
import sys
from typing import Literal
from uuid import uuid4

from fastmcp import Context, FastMCP
from fastmcp.tools import ToolResult
from mcp.shared.exceptions import MCPError
from mcp.types import ElicitRequest, ElicitRequestFormParams, InputRequiredResult


def publisher(lab: str, *, tasks: bool = False):
    notebook = FastMCP(lab)
    if tasks:
        from fastmcp_tasks import TasksExtension
        from fastmcp_tasks.context import get_task_context

        notebook.add_extension(TasksExtension(url="memory://", name=lab))
    receipts = {}
    findings = {}

    @notebook.tool(task=tasks)
    async def compare(
        ctx: Context,
        units: Literal["ms", "s"] | None = None,
        request_id: str | None = None,
    ) -> ToolResult | InputRequiredResult:
        if request_id in receipts:
            return receipts[request_id]
        if units is None:
            question = ElicitRequestFormParams(
                message=f"{lab}: compare revision 7 in which units?",
                requested_schema={
                    "type": "object",
                    "required": ["units"],
                    "properties": {"units": {"type": "string", "enum": ["ms", "s"]}},
                },
            )
            if tasks and get_task_context() is not None:
                if not ctx.input_responses:
                    return InputRequiredResult(
                        input_requests={"units": ElicitRequest(params=question)}
                    )
                reply = ctx.input_responses["units"]
            else:
                try:
                    reply = await ctx.session.elicit(
                        message=question.message, requested_schema=question.requested_schema
                    )
                except MCPError as exc:
                    if "does not support elicitation" not in str(exc):
                        raise
                    return ToolResult(content="Choose units: ms or s")
            if reply.action != "accept":
                return ToolResult(content=reply.action)
            if request_id in receipts:  # A retry may have finished while this call awaited input.
                return receipts[request_id]
            units = reply.content["units"]
        cell_a_ms, cell_b_seconds = 450, 0.2
        delta_ms = cell_a_ms - round(cell_b_seconds * 1000)
        value = delta_ms if units == "ms" else delta_ms / 1000
        finding = f"{lab} cells A–B: {value} {units}"
        job = uuid4().hex
        findings[job] = finding
        result = ToolResult(
            content=finding, structured_content={"job": job, "sequence": len(findings)}
        )
        if request_id is not None:
            receipts[request_id] = result
        return result

    @notebook.tool
    def status(job: str) -> str:
        return findings.get(job, "Job lost or unavailable")

    async def selection(ctx, question, options):
        reply = await ctx.session.elicit(
            message=question,
            requested_schema={
                "type": "object",
                "required": ["choice"],
                "properties": {"choice": {"type": "string", "enum": options}},
            },
        )
        if reply.action != "accept":
            raise ValueError(reply.action)
        return reply.content["choice"]

    @notebook.resource("notebook://revision/7")
    async def selected_cells(ctx: Context) -> str:
        cells = await selection(ctx, "Which cells?", ["A–B", "B–A"])
        units = await selection(ctx, "Which units?", ["ms", "s"])
        return f"{lab} rev 7: {cells} in {units}"

    @notebook.prompt
    async def cite(ctx: Context) -> str:
        return "Cite " + await selected_cells(ctx)

    return notebook


async def serve_push_notebook(lab):
    from mcp.server.runner import serve_loop
    from mcp.server.stdio import stdio_server

    # These ordinary handlers push elicitation/create for a reply. Advertise the
    # handshake protocol they implement, including when a modern client probes.
    server = publisher(lab)._mcp_server
    async with server.lifespan(server) as state, stdio_server() as (reader, writer):
        await serve_loop(
            server, reader, writer, lifespan_state=state,
            init_options=server.create_initialization_options(),
        )


if __name__ == "__main__":
    asyncio.run(serve_push_notebook(sys.argv[1]))
