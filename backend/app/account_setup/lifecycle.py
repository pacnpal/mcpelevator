"""Per-Server setup reservations on the control plane's event loop."""

import asyncio
from contextlib import asynccontextmanager

from fastapi import HTTPException

_transfers: set[str] = set()
_actions: dict[str, asyncio.Event] = {}
_logins: dict[str, asyncio.Task] = {}


def check_transfer(server_id):
    if server_id in _transfers:
        raise HTTPException(409, "Account transfer is in progress.")


@asynccontextmanager
async def setup_action(server_id):
    check_transfer(server_id)
    if server_id in _actions:
        raise HTTPException(409, "Another setup action is in progress for this Server.")
    finished = _actions[server_id] = asyncio.Event()
    try:
        yield
    finally:
        del _actions[server_id]
        finished.set()


async def run_login(server_id, operation):
    task = _logins[server_id] = asyncio.create_task(operation)
    try:
        return await task
    except asyncio.CancelledError:
        if server_id in _transfers:
            raise HTTPException(409, "Sign-in ended for account transfer.") from None
        raise
    finally:
        del _logins[server_id]


@asynccontextmanager
async def transferring(server_id, cancel_viewer):
    check_transfer(server_id)
    _transfers.add(server_id)
    try:
        if cancel_viewer is not None:
            await cancel_viewer(server_id)
        if login := _logins.get(server_id):
            login.cancel()
        if action := _actions.get(server_id):
            await action.wait()
        yield
    finally:
        _transfers.remove(server_id)
