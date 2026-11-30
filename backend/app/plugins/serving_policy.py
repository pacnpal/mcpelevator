"""Compiled tool restrictions shared by MCP, REST and cached Playground discovery."""

import hashlib
import os
import stat
from asyncio import to_thread
from functools import lru_cache

from fastmcp.server.transforms import Transform
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, select
from starlette.responses import PlainTextResponse

from app.config import get_settings
from app.db import get_engine, repo
from app.db.models import Server
from app.plugins.blueprints import MAX_PACKAGE_BYTES
from app.plugins.mount import ACTIVE, selected_path
from app.plugins.recipes import pin_key


def read_bindings(session, server_id):
    return session.exec(select(Server.tool_policies).where(Server.id == server_id)).one() or []


def denied_names(bindings, overrides):
    denied = {name for policy in bindings for name in policy["deny"]}
    # An operator rename or historical alias still reaches the same upstream tool.
    blocked = set(denied)
    for original, override in (overrides or {}).items():
        names = {original, override.get("name") or original, *(override.get("aliases") or [])}
        if not denied.isdisjoint(names):
            blocked.add(original)
    return blocked


class ToolRestrictions(Transform):
    def __init__(self, denied, upstream_meta_key):
        self.denied = denied
        self.upstream_meta_key = upstream_meta_key

    def permits(self, tool):
        identity = (tool.meta or {}).get(self.upstream_meta_key) or {}
        return tool.name not in self.denied and identity.get("name") not in self.denied

    async def list_tools(self, tools):
        return [tool for tool in tools if self.permits(tool)]

    async def get_tool(self, name, call_next, *, version=None):
        if name in self.denied:
            return None
        tool = await call_next(name, version=version)
        return tool if tool is None or self.permits(tool) else None


@lru_cache(maxsize=128)
def _digest(path, file_identity):
    # Reuse the digest only for the same inode, change time, modification time and size.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if _file_identity(os.fstat(fd)) != file_identity:
            return None
        data = stream.read(MAX_PACKAGE_BYTES + 1)
    return hashlib.sha256(data).hexdigest() if len(data) <= MAX_PACKAGE_BYTES else None


def _file_identity(info):
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size


def _mounted_digest(package, selected):
    path = selected_path(get_settings().data_dir / "plugins", package, selected.get(package))
    if path is None:
        return None
    try:
        info = path.lstat()
        if path.parent.is_symlink() or not stat.S_ISREG(info.st_mode) or info.st_size > MAX_PACKAGE_BYTES:
            return None
        return _digest(path, _file_identity(info))
    except OSError:
        return None


def approved(session, bindings):
    if bindings and get_settings().plugin_recovery:
        return False
    selected = repo.setting_get(session, ACTIVE, {}) if bindings else {}
    for binding in bindings:
        key = pin_key(*binding["package"].split("/"))
        expected = {"digest": binding["digest"], "grants": []}
        if repo.setting_get(session, key) != expected:
            return False
        if _mounted_digest(binding["package"], selected) != binding["digest"]:
            return False
    return True


def visible_tools(session, server, tools):
    bindings = server.tool_policies
    if not bindings:
        return tools
    if not approved(session, bindings):
        return []
    denied = denied_names(bindings, server.tool_overrides)
    return [
        tool for tool in tools
        if tool["name"] not in denied and tool.get("upstream_name") not in denied
    ]


class PolicyBarrier:
    """Check the serving revision before admitting each HTTP request, including group hops."""

    def __init__(self, app, server_id, config_hash, bindings):
        self.app = app
        self.server_id = server_id
        self.config_hash = config_hash
        self.bindings = bindings

    def available(self):
        with Session(get_engine()) as session:
            if self.bindings:
                # SQLite legacy transaction mode does not start a transaction on SELECT.
                # Read the required revision and all its approvals in one snapshot.
                session.connection().exec_driver_sql("BEGIN")
            row = session.exec(
                select(Server.config_hash, Server.tool_policies).where(Server.id == self.server_id)
            ).first()
            if row is None or (row.tool_policies or []) != self.bindings:
                return False
            if self.bindings and self.config_hash and row.config_hash != self.config_hash:
                return False
            return approved(session, self.bindings)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            try:
                ready = await to_thread(self.available)
            except SQLAlchemyError:
                ready = False
            if not ready:
                await PlainTextResponse("Required tool policy unavailable", status_code=503)(
                    scope, receive, send
                )
                return
        await self.app(scope, receive, send)


def install(app, proxy, spec, upstream_meta_key):
    with Session(get_engine()) as session:
        bindings = read_bindings(session, spec["server_id"])
    if bindings:
        denied = denied_names(bindings, spec.get("tool_overrides"))
        proxy.add_transform(ToolRestrictions(denied, upstream_meta_key))
    app.add_middleware(
        PolicyBarrier, server_id=spec["server_id"],
        config_hash=spec.get("config_hash"), bindings=bindings,
    )
