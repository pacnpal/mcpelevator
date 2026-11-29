"""Ephemeral dashboard sign-in attempts, addressed through the gated control API."""

import asyncio
import base64
import secrets
from contextlib import ExitStack
from dataclasses import dataclass, field, replace

from app.db import get_engine
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlmodel import Session
from starlette.concurrency import run_in_threadpool

from .display import display_command, private_display
from .router import (
    Caller,
    Db,
    Owned,
    binding,
    failure,
    prepared_desktop,
    recheck,
    required_provider,
    reserve_profile,
)

ATTEMPT_SECONDS = 600
RECEIPT_SECONDS = 60

router = APIRouter(prefix="/servers/{server_id}/account-setup/viewer")


@dataclass
class Attempt:
    expected: tuple
    id: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    result: dict = field(default_factory=lambda: {"state": "opening"})
    display: dict | None = None
    task: asyncio.Task | None = None

    async def run(self, desktop, provider, authorize):
        try:
            async with asyncio.timeout(ATTEMPT_SECONDS), private_display() as env:
                desktop = replace(desktop, env={**desktop.env, **env})
                await run_in_threadpool(authorize)
                login = asyncio.create_task(
                    desktop.run(provider.login, timeout=ATTEMPT_SECONDS + 1)
                )
                self.display = env
                self.result = {"state": "open"}
                try:
                    while not (await asyncio.wait({login}, timeout=0.5))[0]:
                        await run_in_threadpool(authorize)
                    code, _, err = login.result()
                finally:
                    # Retire the capture/input target before Xvfb starts shutting down.
                    self.display = None
                    login.cancel()
                    await asyncio.gather(login, return_exceptions=True)
                self.result = failure(err) if code else {"state": "signed-in"}
        except TimeoutError:
            self.result = {"state": "expired"}
        except (OSError, HTTPException):
            self.result = {
                "state": "unavailable",
                "remedy": "Check the browser and private display on the serving machine.",
            }


attempts: dict[str, Attempt] = {}


@router.post("", status_code=201)
async def open_viewer(request: Request, session: Db, principal: Caller, server: Owned):
    item = required_provider(session, server)
    provider = item.provider
    if provider.login_method != "browser":
        raise HTTPException(409, "This provider uses a different sign-in method.")
    expected = binding(server, item)
    server_id = server.id

    def authorize():
        with Session(get_engine()) as fresh:
            recheck(fresh, server_id, principal, expected)

    with ExitStack() as stack:
        stack.enter_context(reserve_profile(server))
        attempt = Attempt(expected)

        def forget():
            if attempts.get(server_id) is attempt:
                attempts.pop(server_id)

        # Restart/transfer can retire this reservation while git checks the checkout.
        attempts[server_id] = attempt
        try:
            desktop = await prepared_desktop(server, provider)
            if attempts.get(server_id) is not attempt:
                raise HTTPException(409, "Sign-in attempt ended before launch.")
            recheck(session, server_id, principal, expected)
            if check_transfer := getattr(
                request.app.state, "check_account_transfer", None
            ):
                check_transfer(server_id)
            attempt.task = asyncio.create_task(
                attempt.run(desktop, provider, authorize)
            )
        except BaseException:
            forget()
            raise
        lease = stack.pop_all()

        def finished(_):
            lease.close()
            asyncio.get_running_loop().call_later(RECEIPT_SECONDS, forget)

        attempt.task.add_done_callback(finished)
    return {"attempt": attempt.id}


def current(session, server):
    expected = binding(server, required_provider(session, server))
    attempt = attempts.get(server.id)
    return attempt if attempt and attempt.expected == expected else None


@router.get("")
async def reconnect(session: Db, server: Owned):
    attempt = current(session, server)
    if attempt is None:
        return {"state": "idle"}
    return {"attempt": attempt.id, **attempt.result}


def by_id(session, server, attempt_id):
    attempt = current(session, server)
    if not attempt or attempt.id != attempt_id:
        raise HTTPException(404, "Sign-in attempt ended.")
    return attempt


async def cancel_server(server_id: str) -> bool:
    attempt = attempts.pop(server_id, None)
    if attempt and attempt.task:
        attempt.task.cancel()
        await asyncio.gather(attempt.task, return_exceptions=True)
    return attempt is not None


@router.delete("/{attempt_id}", status_code=204)
async def cancel(attempt_id: str, session: Db, server: Owned):
    by_id(session, server, attempt_id)
    await cancel_server(server.id)


async def shutdown():
    await asyncio.gather(*(cancel_server(server_id) for server_id in list(attempts)))


@router.get("/{attempt_id}/frame")
async def frame(attempt_id: str, session: Db, server: Owned, principal: Caller):
    attempt = by_id(session, server, attempt_id)
    result = attempt.result.copy()
    if attempt.display:
        try:
            jpeg = await display_command(
                attempt.display,
                ["import", "-window", "root", "-quality", "65", "jpeg:-"],
            )
        except (OSError, TimeoutError):
            if attempt.display:
                raise HTTPException(503, "Private display unavailable.") from None
        else:
            recheck(session, server.id, principal, attempt.expected)
            by_id(session, server, attempt_id)
            if attempt.display:
                result["jpeg"] = base64.b64encode(jpeg).decode()
        result.update(attempt.result)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


SPECIAL_KEYS = {
    "Enter": "Return",
    "Tab": "Tab",
    "Backspace": "BackSpace",
    "Delete": "Delete",
    "Escape": "Escape",
    "ArrowLeft": "Left",
    "ArrowRight": "Right",
    "ArrowUp": "Up",
    "ArrowDown": "Down",
}


@router.post("/{attempt_id}/input", status_code=204)
async def send_input(attempt_id: str, event: dict, session: Db, server: Owned):
    attempt = by_id(session, server, attempt_id)
    if not attempt.display:
        raise HTTPException(409, "Private display is closed.")
    data = None
    match event:
        case {"key": str(key)} if len(event) == 1 and key in SPECIAL_KEYS:
            args = ["key", "--clearmodifiers", SPECIAL_KEYS[key]]
        case {"key": str(key)} if (
            len(event) == 1 and len(key) == 1 and key.isprintable()
        ):
            args = ["type", "--clearmodifiers", "--file", "/dev/stdin"]
            data = key.encode()
        case {"click": [int(x), int(y)]} if (
            len(event) == 1 and 0 <= x < 1024 and 0 <= y < 768
        ):
            args = ["mousemove", str(x), str(y), "click", "1"]
        case _:
            raise HTTPException(
                422, "Use a single printable key, navigation key or click."
            )
    try:
        await display_command(attempt.display, ["xdotool", *args], data=data)
    except (OSError, TimeoutError):
        raise HTTPException(503, "Private display unavailable.") from None
