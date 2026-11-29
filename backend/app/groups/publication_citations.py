"""Make published citations readable at the group member's namespace."""

from fastmcp.server.middleware import Middleware
from mcp.types import ResourceLink, TextContent

_CITATION = "mcpelevator.io/publication-citation"


class PublicationCitations(Middleware):
    def __init__(self, slug: str):
        self.slug = slug

    async def on_call_tool(self, context, call_next):
        result = await call_next(context)
        if result.is_error:
            return result

        locators = {}
        for block in result.content:
            if isinstance(block, ResourceLink) and (block.meta or {}).get(_CITATION) is True:
                uri = str(block.uri)
                scheme, separator, path = uri.partition("://")
                if separator:
                    # Match the namespace assigned to this publisher's resources.
                    locators[uri] = f"{scheme}://{self.slug}/{path}"
        if not locators:
            return result

        content = []
        for block in result.content:
            if isinstance(block, ResourceLink) and (target := locators.get(str(block.uri))):
                name = target if block.name == str(block.uri) else block.name
                block = block.model_copy(update={"uri": target, "name": name})
            elif isinstance(block, TextContent):
                citation, newline, uri = block.text.rpartition("\n")
                if newline and (target := locators.get(uri)):
                    block = block.model_copy(update={"text": f"{citation}\n{target}"})
            content.append(block)
        return result.model_copy(update={"content": content})
