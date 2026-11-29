"""Admin inspection of persisted plugin state during gateway recovery."""

import json
from collections import defaultdict

from app.config import get_settings
from app.db.models import Server, Setting
from app.plugins.publication import PublishedRevision, caller_key, edit_revision, now
from app.plugins.recipes import PIN_PREFIX
from sqlmodel import select


def staged_upgrades(session, principal):
    rows = session.exec(
        select(
            PublishedRevision.id,
            PublishedRevision.blueprint,
            PublishedRevision.edit,
            PublishedRevision.authoring["version"].as_string(),
        )
        .where(
            PublishedRevision.server_id.is_(None),
            PublishedRevision.principal == caller_key(principal),
            PublishedRevision.expires > now(),
            PublishedRevision.edit["upgrade"].as_boolean().is_(True),
        )
        .order_by(PublishedRevision.expires)
    )
    staged = []
    for preview_id, blueprint, edit, version in rows:
        server = session.get(Server, edit["server_id"])
        if (
            server
            and server.source == blueprint
            and server.owner_generation == edit["generation"]
            and edit_revision(session, server) == edit["revision"]
        ):
            staged.append(
                {
                    "server_id": server.id,
                    "name": server.name,
                    "blueprint": blueprint,
                    "version": version,
                    "preview_id": preview_id,
                }
            )
    return staged


def recovery_report(session, inventory, principal):
    mounted = {f"{row['namespace']}/{row['name']}": row for row in inventory}
    approvals = {
        row.key.removeprefix(PIN_PREFIX): json.loads(row.value)
        for row in session.exec(
            select(Setting).where(Setting.key.startswith(PIN_PREFIX))
        )
        if row.value != "null"
    }
    affected = defaultdict(list)
    for sid, name, policies in session.exec(
        select(Server.id, Server.name, Server.tool_policies).order_by(
            Server.name, Server.id
        )
    ):
        for package, digest in sorted(
            {(p["package"], p["digest"]) for p in policies or []}
        ):
            affected[package].append(
                {"id": sid, "name": name, "kind": "policy", "digest": digest}
            )
    active = (
        select(Server.id, Server.name, PublishedRevision.pins)
        .join(PublishedRevision, PublishedRevision.id == Server.command)
        .where(Server.runner == "publication", PublishedRevision.server_id == Server.id)
        .order_by(Server.name, Server.id)
    )
    for sid, name, pins in session.exec(active):
        for package, pin in pins.items():
            affected[package].append(
                {
                    "id": sid,
                    "name": name,
                    "kind": "publication",
                    "digest": pin["digest"],
                }
            )
    packages = []
    for key in sorted(approvals.keys() | affected.keys()):
        candidate = mounted.get(key)
        packages.append(
            {
                "id": key,
                "approval": approvals.get(key),
                "mounted": {k: candidate[k] for k in ("version", "digest")}
                if candidate
                else None,
                "servers": affected[key],
            }
        )
    return {
        "recovery_mode": get_settings().plugin_recovery,
        "packages": packages,
        "staged_upgrades": staged_upgrades(session, principal),
    }
