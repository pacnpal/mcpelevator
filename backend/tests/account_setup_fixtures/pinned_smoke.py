"""Offline qualification: python pinned_smoke.py /path/to/built/pinned/giftful-mcp."""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from fastmcp import Client
from fastmcp.client.transports import StdioTransport


def qualify(root, store):
    sha = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=root, text=True
    ).strip()
    assert sha == "9f689754a308b6050c208efbea4ebfa18432c090"
    env = {
        "GIFTFUL_AUTH_STORAGE": "file",
        "GIFTFUL_AUTH_FILE": str(store),
        "GIFTFUL_PROFILE": "synthetic-owner",
        "NODE_OPTIONS": f"--import={Path(__file__).with_name('giftful-api.mjs').resolve().as_uri()}",
    }

    def cli(*args, **extra):
        return subprocess.check_output(
            ["node", "dist/cli.js", *args],
            cwd=root,
            text=True,
            env={**os.environ, **env, **extra},
        )

    async def read():
        async with Client(
            StdioTransport(command="node", args=["dist/index.js"], cwd=root, env=env)
        ) as client:
            return await client.call_tool(
                "giftful_list_lists", {}, raise_on_error=False
            )

    cli("login", "fixture-owner", GIFTFUL_PASSWORD="synthetic")
    assert json.loads(cli("status", "--validate"))["validated"] is True
    result = asyncio.run(read())
    assert json.loads(result.content[0].text)["lists"] == [
        {"id": 83, "name": "Synthetic owner list"}
    ]
    cli("logout")
    assert asyncio.run(read()).is_error
    print(
        f"{sha}: synthetic CLI login, verified, fresh MCP read, logout, fresh MCP read refused"
    )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        qualify(Path(sys.argv[1]).resolve(), Path(temp) / "store.json")
