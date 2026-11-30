"""Stage immutable bytes and switch the selection and approval in one SQLite commit."""

import os
import tempfile

from app.auth.principal import admin_now
from app.config import get_settings
from app.db import repo
from app.plugins.distribution import inspect_package
from app.plugins.inventory import check_approval, installed, save
from app.plugins.mount import (
    ACTIVE,
    MAX_PACKAGE_BYTES,
    PIN_PREFIX,
    blob_path,
    read_bytes,
)
from fastapi import HTTPException

MANAGED = "plugins.managed"
WITHDRAWN = "plugins.withdrawals"


def state(session):
    return repo.setting_get(session, MANAGED, {})


def mount():
    return get_settings().data_dir / "plugins"


def mount_conflict(identity):
    path = mount() / (identity + ".json")
    return path.exists() or path.is_symlink()


def collision(identity):
    if mount_conflict(identity):
        raise HTTPException(409, f"Operator mount already supplies {identity}")


def check_withdrawal(session, digest):
    warning = repo.setting_get(session, WITHDRAWN, {}).get(digest)
    if warning:
        raise HTTPException(
            409, f"Withdrawn by {warning['source']}: {warning['reason']}"
        )


def verify_local(release):
    path = blob_path(mount(), release["id"], release["digest"])
    data = read_bytes(path, MAX_PACKAGE_BYTES)
    bundle, info = inspect_package(data)
    if bundle.digest != release["digest"] or info.model_dump() != {
        k: release[k] for k in type(info).model_fields
    }:
        raise ValueError("Local package no longer matches the verified release")
    return bundle


def store_blob(release, data):
    path = blob_path(mount(), release.id, release.digest)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = stream.name
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temp, path)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)
    # Persist the rename and newly created directories before SQLite can reference them.
    for directory in path.parents:
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        if directory == mount().parent.resolve():
            break
    verify_local(release.model_dump())


def stage(session, principal, release, data, source):
    collision(release.id)
    check_withdrawal(session, release.digest)
    managed = state(session)
    item = managed.get(release.id)
    if item is None:
        if repo.setting_get(session, PIN_PREFIX + release.id):
            raise HTTPException(
                409, "Disable the saved mount approval before changing provenance"
            )
        item = {"revision": 0, "staged": None, "releases": {}}
    for old in item["releases"].values():
        if (old["owner_id"], old["repository_id"]) != (
            release.owner_id,
            release.repository_id,
        ):
            raise HTTPException(
                409, "Publisher or repository differs from the installed origin"
            )
        if old["version"] == release.version and (
            old["digest"],
            old["asset_id"],
            old["commit"],
        ) != (release.digest, release.asset_id, release.commit):
            raise HTTPException(
                409, "Different release already recorded for this version"
            )
    if not admin_now(session, principal):
        raise HTTPException(403, "Admin role required")
    store_blob(release, data)
    row = item["releases"].setdefault(
        release.digest,
        {**release.model_dump(), "sources": {}, "approved_before": False},
    )
    if (
        item["staged"] == release.digest
        and row["sources"].get(source["repository"]) == source
    ):
        return
    row["sources"][source["repository"]] = source
    item["staged"] = release.digest
    item["revision"] += 1
    managed[release.id] = item
    save(session, principal, {MANAGED: managed})


def approve(session, principal, identity, pin, item, peers):
    if pin.revision != item["revision"]:
        raise HTTPException(409, "Selection changed. Review the current inventory.")
    row = item["releases"].get(pin.digest)
    if not row or (item["staged"] != pin.digest and not row["approved_before"]):
        raise HTTPException(409, "Select a staged or previously approved release")
    collision(identity)
    check_withdrawal(session, pin.digest)
    try:
        bundle = verify_local(row)
    except (OSError, TypeError, ValueError, RecursionError):
        raise HTTPException(
            409, "Verified local bytes are missing or changed. Stage the release again."
        ) from None
    others = [p for p in peers if p.pin_key != bundle.pin_key]
    check_approval(bundle, [*others, bundle], pin, session)
    active = repo.setting_get(session, ACTIVE, {})
    active[identity] = pin.digest
    row["approved_before"] = True
    item["staged"] = None
    item["revision"] += 1
    save(
        session,
        principal,
        {
            ACTIVE: active,
            MANAGED: {**state(session), identity: item},
            bundle.pin_key: bundle.pin,
        },
    )


def disable(session, principal, identity):
    key = PIN_PREFIX + identity
    if repo.setting_get(session, key) is None:
        return
    changes = {key: None}
    managed = state(session)
    if identity in managed:
        managed[identity]["revision"] += 1
        changes[MANAGED] = managed
    save(session, principal, changes)


def dependents(session, identity, peers=None):
    return sorted(
        p.pin_key.removeprefix(PIN_PREFIX)
        for p in (installed(session) if peers is None else peers)
        if identity in getattr(getattr(p, "package", None), "requires", {})
        and p.review(session)["enabled"]
    )


def remove(session, principal, identity, revision, servers):
    managed = state(session)
    item = managed.get(identity)
    if not item:
        return
    if revision != item["revision"]:
        raise HTTPException(409, "Selection changed. Review the current inventory.")
    if servers or dependents(session, identity):
        raise HTTPException(
            409,
            "Resolve the Server bindings and disable dependent packages before removal",
        )
    active = repo.setting_get(session, ACTIVE, {})
    active.pop(identity, None)
    del managed[identity]
    save(
        session,
        principal,
        {MANAGED: managed, ACTIVE: active, PIN_PREFIX + identity: None},
    )
    for release in item["releases"].values():
        blob_path(mount(), release["id"], release["digest"]).unlink(missing_ok=True)
