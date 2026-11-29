"""One authenticated Unix-only X server per browser attempt."""

import asyncio
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory


@asynccontextmanager
async def private_display():
    with TemporaryDirectory(prefix="mcpe-sign-in-") as directory:
        authority = Path(directory) / "Xauthority"
        # Xauthority FamilyWild with an empty display number: Xvfb chooses a free
        # number atomically via -displayfd. Only this attempt knows the cookie.
        fields = [b"", b"", b"MIT-MAGIC-COOKIE-1", secrets.token_bytes(16)]
        authority.write_bytes(
            b"\xff\xff" + b"".join(len(v).to_bytes(2, "big") + v for v in fields)
        )
        process = await asyncio.create_subprocess_exec(
            "Xvfb",
            "-displayfd",
            "1",
            "-nolisten",
            "tcp",
            "-auth",
            str(authority),
            "-screen",
            "0",
            "1024x768x24",
            "-noreset",
            env={"PATH": os.environ["PATH"], "HOME": directory},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            async with asyncio.timeout(10):
                number = (await process.stdout.readline()).strip()
            if not number.isdigit():
                raise OSError("Private display could not start")
            yield {
                "DISPLAY": ":" + number.decode(),
                "XAUTHORITY": str(authority),
                "WAYLAND_DISPLAY": "",
                "XDG_SESSION_TYPE": "x11",
                "GDK_BACKEND": "x11",
                "TMPDIR": directory,
            }
        finally:
            if process.returncode is None:
                try:
                    process.terminate()
                    try:
                        await asyncio.wait_for(process.wait(), timeout=2)
                    except TimeoutError:
                        process.kill()
                except ProcessLookupError:
                    pass
            await process.wait()


async def display_command(display, argv, *, data=None):
    process = await asyncio.create_subprocess_exec(
        *argv,
        env={
            "PATH": os.environ["PATH"],
            "HOME": display["TMPDIR"],
            "LANG": "C.UTF-8",
            **display,
        },
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(3):
            output, _ = await process.communicate(data)
        if process.returncode:
            raise OSError("Private display unavailable")
        return output
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
