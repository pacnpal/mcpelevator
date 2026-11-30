"""Optional, revision-pinned interactive reads of a published comparison."""

from fastmcp import Context
from fastmcp.exceptions import PromptError, ResourceError
from mcp.types import ElicitRequest, ElicitRequestFormParams, InputRequiredResult
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

from app.plugins.comparison_jobs import MARKER


def units_form(message, choices=("ms", "s")):
    return ElicitRequestFormParams(
        message=message,
        requested_schema={
            "type": "object",
            "required": ["units"],
            "properties": {"units": {"type": "string", "enum": list(choices)}},
        },
    )


def register_comparison_input(mcp, revision, snapshot, compare, ask_units):
    async def review(ctx, notebook_revision, error):
        data, _ = await snapshot(notebook_revision)
        message = f"{data['lab']} {data['notebook']}: choose units (ms or s)."
        if ctx.request_context.protocol_version in MODERN_PROTOCOL_VERSIONS:
            reply = (ctx.input_responses or {}).get("units")
            if reply is None:
                return InputRequiredResult(
                    input_requests={"units": ElicitRequest(params=units_form(message))},
                    request_state=f"{revision}.{notebook_revision}",
                )
            if ctx.request_state != f"{revision}.{notebook_revision}":
                raise error("Comparison question changed")
        else:
            reply = await ask_units(ctx, message, ["ms", "s"])
        if reply is None or reply.action != "accept":
            raise error(reply.action if reply else "Comparison requires units")
        units = (reply.content or {}).get("units")
        if units not in ("ms", "s"):
            raise error("Choose ms or s")
        result = await compare(ctx, units, f"{revision}.{notebook_revision}")
        return result.content[0].text

    @mcp.resource(
        f"notebook://runs/{revision}/{{notebook_revision}}/review",
        mime_type="text/plain",
        meta={MARKER: True},
    )
    async def review_cells(notebook_revision: str, ctx: Context):
        return await review(ctx, notebook_revision, ResourceError)

    @mcp.prompt(name="cite_comparison", meta={MARKER: True})
    async def cite_comparison(notebook_revision: str, ctx: Context):
        return await review(ctx, notebook_revision, PromptError)
