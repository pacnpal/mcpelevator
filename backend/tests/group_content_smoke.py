"""Run from backend with .venv/bin/python tests/group_content_smoke.py (requires TCP)."""

import asyncio
import base64
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx
from fastmcp import Client, FastMCP
from fastmcp.skills import SkillsClientExtension
from mcp import types


def serve_lab(label):
    from fastmcp.skills import Skill
    from fastmcp.skills.provider import SkillCatalogProvider

    lab = FastMCP(label)
    lab.add_provider(
        SkillCatalogProvider(
            [
                Skill(
                    name="review",
                    description=label,
                    instructions="Read the units guide.",
                    files={"units.txt": f"{label} units"},
                )
            ]
        )
    )

    @lab.tool
    def plot() -> list[types.ContentBlock]:
        return [
            types.ResourceLink(type="resource_link", name="chart", uri="chart://lab/7")
        ]

    @lab.resource("chart://lab/7")
    def chart() -> str:
        return f"{label} chart"

    lab.run(transport="stdio")


async def qualify(gateway):
    base = "http://127.0.0.1:8351"
    async with httpx.AsyncClient(base_url=base) as http:
        async with asyncio.timeout(60):
            while True:
                if gateway.poll() is not None:
                    raise RuntimeError("Gateway exited")
                try:
                    if (await http.get("/api/health")).is_success:
                        break
                except httpx.ConnectError:
                    pass
                await asyncio.sleep(0.2)

            ids = []
            for label in ("west", "east"):
                response = await http.post(
                    "/api/servers",
                    json={
                        "name": label,
                        "runner": "command",
                        "enabled": True,
                        "command": sys.executable,
                        "args": [str(Path(__file__).resolve()), label],
                        "auth_provider": "none",
                    },
                )
                response.raise_for_status()
                sid = response.json()["id"]
                ids.append(sid)
                while (await http.get(f"/api/servers/{sid}")).json()[
                    "state"
                ] != "running":
                    await asyncio.sleep(0.2)
        route = "/api/groups/labs"
        (await http.put(route, json={"members": ids})).raise_for_status()
        async with Client(
            base + "/g/labs/mcp", extensions=[SkillsClientExtension()]
        ) as client:
            entries = await client.list_skills()
            assert [s.frontmatter.name for s in entries] == ["review", "review"]
            charts = {
                label: (await client.call_tool(label + "_plot", {})).content[0].uri
                for label in ("west", "east")
            }
            (await http.put(route, json={"members": ids[::-1]})).raise_for_status()
            for entry in entries:
                label = entry.frontmatter.description
                guide = next(f for f in entry.resources if f.uri.endswith("/units.txt"))
                (block,) = await client.read_resource(guide.uri)
                units = (
                    block.text
                    if isinstance(block, types.TextResourceContents)
                    else base64.b64decode(block.blob).decode()
                )
                assert units == f"{label} units"
                assert (await client.read_resource(charts[label]))[
                    0
                ].text == f"{label} chart"
                print(
                    f"{label}: saved guide and chart resolved after reorder", flush=True
                )


if __name__ == "__main__":
    if len(sys.argv) > 1:
        serve_lab(sys.argv[1])
    else:
        with tempfile.TemporaryDirectory() as data:
            env = dict(
                os.environ,
                MCPE_DATA_DIR=data,
                MCPE_CONTROL_MCP="false",
                MCPE_CATALOG_MIRROR="false",
                MCPE_PORT_RANGE_START="24510",
                MCPE_PORT_RANGE_END="24519",
            )
            gateway = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "app.main:app",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "8351",
                    "--log-level",
                    "warning",
                ],
                env=env,
            )
            try:
                asyncio.run(qualify(gateway))
            finally:
                gateway.terminate()
                gateway.wait(timeout=30)
