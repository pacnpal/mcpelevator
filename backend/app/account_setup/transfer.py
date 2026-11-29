"""Disconnect the old owner's account while the supervisor holds the runtime stopped."""

from app.registry import service
from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool

from .router import logout_account, prepared_desktop, required_provider


async def transfer_account(supervisor, session, server_id, authorize, commit):
    def disable():
        with service.config_write_lock():
            server = authorize()
            item = required_provider(session, server)
            service.set_enabled(session, server_id, False)
            return item

    item = await run_in_threadpool(disable)
    supervisor.cancel_activation_request(server_id)
    result = None

    async def disconnect_and_write():
        nonlocal result
        server = authorize()
        if required_provider(session, server).digest != item.digest:
            raise HTTPException(409, "Setup provider changed during transfer.")
        if item.provider.storage != "memory":
            desktop = await prepared_desktop(server, item.provider)
            await logout_account(desktop, item.provider)
        result = await run_in_threadpool(commit)

    await supervisor.stop(
        server_id, authorized=authorize, while_stopped=disconnect_and_write
    )
    return result
