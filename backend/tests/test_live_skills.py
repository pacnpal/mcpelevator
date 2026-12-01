import asyncio
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import httpx2
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.skills import SkillsClientExtension

from app.bridge.host import build_app, build_proxy

PEER = Path(__file__).with_name("skill_peer.py")
SKILLS = "io.modelcontextprotocol/skills"


@asynccontextmanager
async def direct_bridge(*args, serialized=False):
    spec = {"command": sys.executable, "args": [str(PEER), *map(str, args)]}
    spec["serialize_client_requests"] = serialized
    app = build_app(spec, build_proxy(spec))

    def http_client(**kwargs):
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), **kwargs)

    transport = StreamableHttpTransport(
        "http://localhost/mcp", httpx_client_factory=http_client
    )
    async with app.router.lifespan_context(app):
        yield transport


@asynccontextmanager
async def direct_client(*args, skills=True):
    async with (
        direct_bridge(*args) as transport,
        Client(transport, extensions=[SkillsClientExtension()] if skills else []) as client,
    ):
        yield client


async def test_direct_skill_server_negotiates_resources_and_skills():
    async with direct_client() as client:
        assert client.protocol_version == "2026-07-28"
        assert client.server_capabilities.resources is not None
        assert SKILLS in (client.server_capabilities.extensions or {})


async def test_serialized_skill_server_keeps_its_catalog_after_ordinary_readiness():
    async with direct_bridge(serialized=True) as transport:
        async with Client(transport) as readiness:
            assert await readiness.list_tools() == []
        async with Client(transport, extensions=[SkillsClientExtension()]) as client:
            assert [entry.uri for entry in await client.list_skills()] == [
                "skill://lab/review/SKILL.md",
                "skill://lab/units/SKILL.md",
            ]


async def test_both_pages_are_available_without_fetching_any_file_body(tmp_path):
    reads = tmp_path / "reads"
    async with direct_client(reads) as client:
        entries = await client.list_skills()
        assert [entry.uri for entry in entries] == [
            "skill://lab/review/SKILL.md",
            "skill://lab/units/SKILL.md",
        ]
        assert not reads.exists()


async def test_private_catalog_page_preserves_cursor_and_expiry():
    async with direct_client() as client:
        page = await client.list_skills_mcp()
        assert (page.next_cursor, page.cache_scope, page.ttl_ms) == (
            "page-two",
            "private",
            1500,
        )
        assert [entry.frontmatter.name for entry in page.skills] == ["review"]


async def test_legacy_resource_peer_does_not_advertise_skills():
    async with direct_client("legacy") as client:
        assert SKILLS not in (client.server_capabilities.extensions or {})


async def test_lookup_by_root_includes_unlisted_skill():
    async with direct_client() as client:
        skill = await client.get_skill("skill://lab/appendix/SKILL.md")
        assert skill.frontmatter.name == "appendix"


async def test_resource_client_reads_unlisted_supporting_file_byte_exact():
    async with direct_client(skills=False) as client:
        blocks = await client.read_resource("skill://lab/appendix/units.bin")
        assert blocks[0].blob == "AP8NCg=="


async def test_skill_listing_and_resource_read_can_overlap():
    async with direct_client() as client:
        page, blocks = await asyncio.gather(
            client.list_skills_mcp(),
            client.read_resource("skill://lab/review/units.bin"),
        )
        assert page.skills[0].frontmatter.name == "review"
        assert blocks[0].blob == "AP8NCg=="


async def test_directory_read_is_forwarded_when_advertised():
    from mcp_types import ListResourcesResult, PaginatedRequestParams, Request

    class DirectoryQuery(PaginatedRequestParams):
        uri: str

    async with direct_client("directory") as client:
        assert client.server_capabilities.extensions[SKILLS] == {"directoryRead": True}
        result = await client.session.send_request(
            Request(
                method="resources/directory/read",
                params=DirectoryQuery(uri="skill://lab/review"),
            ),
            ListResourcesResult,
        )
        assert [str(child.uri) for child in result.resources] == [
            "skill://lab/review/units.bin"
        ]


async def test_directory_method_is_unavailable_on_file_only_peer():
    import pytest
    from mcp.shared.exceptions import MCPError
    from mcp_types import ListResourcesResult, ReadResourceRequestParams, Request

    async with direct_client() as client:
        assert "directoryRead" not in client.server_capabilities.extensions[SKILLS]
        with pytest.raises(MCPError) as error:
            await client.session.send_request(
                Request(
                    method="resources/directory/read",
                    params=ReadResourceRequestParams(uri="skill://lab/review"),
                ),
                ListResourcesResult,
            )
        assert error.value.error.code == -32601


async def test_direct_private_server_does_not_offer_a_shared_catalog_cache():
    async with direct_client("public") as client:
        assert (await client.list_skills_mcp()).cache_scope == "private"
