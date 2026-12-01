"""A private, one-preview stdio conversation with an approved authoring worker."""

import asyncio
import json
import os
import re
import shutil
import signal
import sys
from collections import Counter
from contextlib import contextmanager
from tempfile import TemporaryDirectory
from threading import Lock

from app.plugins.blueprints import WireModel
from app.plugins.detached import Launch
from app.plugins.publication import Publication
from fastapi import HTTPException
from pydantic import Field, model_validator

FRAME = 1024 * 1024
VERSION = "blueprint/1"
CONFIG_FEATURE = "workflow.config@1"


class IncompatibleHandshake(ValueError):
    """The peer did not select the protocol offered by this host."""


_active = Counter()
_capacity_lock = Lock()


@contextmanager
def capacity(blueprint):
    with _capacity_lock:
        if _active[blueprint] >= 4 or _active.total() >= 16:
            raise HTTPException(429, "Authoring workers busy")
        _active[blueprint] += 1
    try:
        yield
    finally:
        with _capacity_lock:
            _active[blueprint] -= 1
            if not _active[blueprint]:
                del _active[blueprint]


class PreviewPlan(WireModel):
    publication: Publication | None = None
    detached: Launch | None = None
    title: str = Field(min_length=1, max_length=200)
    tools: list[str] = Field(max_length=128)
    resources: list[str] = Field(max_length=128)
    prompts: list[str] = Field(max_length=128)

    @model_validator(mode="after")
    def matches_publication(self):
        if self.publication is not None and self.detached is not None:
            raise ValueError("Choose one execution mode")
        if self.publication is None:
            return self
        if (
            self.resources != list(self.publication.pages)
            or self.prompts != list(self.publication.messages)
            or not self.publication.artifacts.keys() <= self.publication.pages.keys()
            or len(self.tools) > 1
            or any(
                not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,63}", name)
                for name in self.tools
            )
        ):
            raise ValueError("Preview and published collection disagree")
        return self


async def send(proc, frame, *, before_write=None):
    data = json.dumps({"jsonrpc": "2.0", **frame}, allow_nan=False).encode() + b"\n"
    if len(data) > FRAME:
        raise HTTPException(413, "Preview frame too large")
    if before_write is not None:
        before_write()
    proc.stdin.write(data)
    await proc.stdin.drain()


async def reply(proc, request_id, read_handle=None, fields=()):
    message = json.loads(await proc.stdout.readline())
    if (
        read_handle
        and isinstance(message, dict)
        and message.get("jsonrpc") == "2.0"
        and message.get("method") == "service.read"
    ):
        params = message.get("params")
        if (
            not isinstance(params, dict)
            or params.keys() != {"handle"}
            or not isinstance(message.get("id"), str)
        ):
            raise ValueError("Malformed service request")
        await send(proc, {"id": message["id"], "result": read_handle(params["handle"])})
        return await reply(proc, request_id, fields=fields)
    if (
        not isinstance(message, dict)
        or message.get("jsonrpc") != "2.0"
        or message.get("id") != request_id
    ):
        raise ValueError("Invalid worker reply")
    if set(message) == {"jsonrpc", "id", "error"}:
        error = message["error"]
        if isinstance(error, dict) and error.get("code") == -32602:
            data = error.get("data")
            field = data.get("field") if isinstance(data, dict) else None
            if isinstance(field, str) and field in fields:
                raise HTTPException(422, {"field": field, "code": "invalid_value"})
        raise ValueError("Worker error")
    if set(message) != {"jsonrpc", "id", "result"}:
        raise ValueError("Malformed worker reply")
    return message["result"]


async def dispatch(
    worker,
    blueprint,
    inputs,
    handles,
    read_handle,
    fields,
    *,
    validate=PreviewPlan.model_validate,
    method="dispatch",
    available_steps=(),
    config=None,
):
    params = (
        {"step": blueprint, "input": inputs}
        if method == "workflow.invoke"
        else {"blueprint": blueprint, "input": inputs, "handles": handles}
    )
    if config is not None:
        params["config"] = config
    if available_steps:
        params["availableSteps"] = [step["id"] for step in available_steps]
        implementations = [step for step in available_steps if "contract" in step]
        if implementations:
            params["implementations"] = implementations
    with capacity(blueprint):
        return await invoke(
            worker,
            method,
            params,
            validate,
            request_id="preview",
            require_config=bool(config),
            read_handle=read_handle,
            fields=fields,
        )


async def require_configuration(worker, step):
    """Check the pinned adapter without running the author's operation."""
    with capacity(step):
        try:
            await invoke(worker, None, {}, None, request_id="probe", require_config=True)
        except IncompatibleHandshake:
            raise HTTPException(
                409, f"{step} requires workflow configuration support. Repack its provider with a compatible SDK."
            ) from None


async def invoke(
    worker,
    method,
    params,
    validate,
    *,
    request_id,
    require_config=False,
    before_write=None,
    deadline=15,
    feature=None,
    read_handle=None,
    fields=(),
):
    """Run one request in the worker slot the caller has reserved."""
    with TemporaryDirectory() as directory:
        if worker.runtime == "python":
            command = [sys.executable, "-I", "-u", "-c"]
        else:
            node = shutil.which("node")
            if not node:
                raise HTTPException(503, "TypeScript authoring runtime unavailable")
            command = [node, "--input-type=module-typescript", "-e"]
        proc = await asyncio.create_subprocess_exec(
            *command,
            worker.source,
            cwd=directory,
            env={},
            start_new_session=True,
            limit=FRAME,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        pending = "init"
        try:
            offered = {"versions": [VERSION]}
            expected = {"version": VERSION}
            if require_config or feature:
                offered["features"] = expected["features"] = [feature or CONFIG_FEATURE]
            async with asyncio.timeout(5):
                await send(
                    proc,
                    {
                        "id": "init",
                        "method": "initialize",
                        "params": offered,
                    },
                )
                if await reply(proc, "init") != expected:
                    raise IncompatibleHandshake("Unsupported worker version")
            if method is None:
                pending = None
                return
            pending = request_id
            async with asyncio.timeout(deadline):
                await send(
                    proc,
                    {
                        "id": request_id,
                        "method": method,
                        "params": params,
                    },
                    before_write=before_write,
                )
                plan = validate(await reply(proc, request_id, read_handle, fields))
                pending = None
            return plan
        except TimeoutError:
            raise HTTPException(504, "Authoring deadline exceeded") from None
        finally:
            try:
                async with asyncio.timeout(0.2):
                    notification = (
                        {"method": "shutdown"}
                        if pending is None
                        else {"method": "cancel", "params": {"id": pending}}
                    )
                    await send(proc, notification)
                    proc.stdin.close()
                    await proc.wait()
            except (OSError, TimeoutError):
                pass
            finally:
                await reap(proc)


async def reap(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    await proc.communicate()
