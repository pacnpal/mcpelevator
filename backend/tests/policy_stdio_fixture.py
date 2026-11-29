"""A writable tool and a read that can be held while a policy is revoked."""

import asyncio
import os
from pathlib import Path

from fastmcp import FastMCP

server = FastMCP("policy-fixture")
work = Path(os.environ["POLICY_TEST_DIR"])


@server.tool
async def ping(wait: bool = False) -> str:
    if wait:
        (work / "entered").touch()
        async with asyncio.timeout(30):
            while not (work / "release").exists():
                await asyncio.sleep(0.02)
    return "pong"


@server.tool
def check() -> str:
    return "checked"


server.run()
