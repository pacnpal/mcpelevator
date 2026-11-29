"""Start on an OS-allocated port and publish its URL after app startup."""

import asyncio
import socket
import sys
from pathlib import Path

import uvicorn
from app.main import create_app


async def serve():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(create_app(), log_level="warning"))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        while not server.started and not task.done():
            await asyncio.sleep(0.01)
        if server.started:
            Path(sys.argv[1]).write_text(f"http://127.0.0.1:{sock.getsockname()[1]}")
        await task


asyncio.run(serve())
