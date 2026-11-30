"""Administrator-initiated network access. Boot and local recovery never fetch a registry."""

from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Annotated

import httpx
from app.auth.principal import Principal, require_admin
from app.config import get_settings
from app.db import get_session, repo
from app.plugins import managed
from app.plugins.blueprints import WireModel
from app.plugins.distribution import Digest, Identity, Release
from app.plugins.github import COMMUNITY, GitHub, coordinates
from app.plugins.inventory import save
from app.registry.service import config_write_lock
from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field, ValidationError
from sqlmodel import Session

router = APIRouter()
Database = Annotated[Session, Depends(get_session)]
Admin = Annotated[Principal, Depends(require_admin)]
SOURCES = "plugins.registries"
Input = Annotated[str, Field(min_length=1, max_length=300)]


class Location(WireModel):
    url: Input


class Selection(Location):
    tag: str = Field(max_length=50)
    registry: Input | None = None
    id: Identity | None = None
    digest: Digest | None = None


def sources(session):
    return repo.setting_get(session, SOURCES, {COMMUNITY: None})


def release_notices(session, items):
    """Join cached listings to installed provenance. A notice never changes a selection."""
    by_id = {item["id"]: item for item in items}
    for source, snapshot in sources(session).items():
        for entry in (snapshot or {}).get("entries", []):
            item = by_id.get(entry["id"])
            if not item or entry["status"] != "listed":
                continue
            release = item["releases"].get(entry["digest"])
            if release and all(release[k] == entry[k] for k in Release.model_fields):
                if source not in release["sources"]:
                    release.setdefault("also_listed", {})[source] = entry["reviewed_by"]
                continue
            active = item["releases"].get(item["selected"])
            if not active or (active["owner_id"], active["repository_id"]) != (
                entry["owner_id"],
                entry["repository_id"],
            ):
                continue
            if tuple(map(int, entry["version"].split("."))) > tuple(
                map(int, active["version"].split("."))
            ):
                item.setdefault("updates", []).append(
                    {"source": source, "release": entry}
                )


@contextmanager
def upstream():
    if get_settings().plugin_recovery or not get_settings().plugin_discovery:
        raise HTTPException(409, "Network plugin discovery is disabled")
    try:
        with httpx.Client(timeout=8, trust_env=False) as client:
            yield GitHub(client)
    except ValidationError:
        raise HTTPException(
            422, "Unsupported or inconsistent release or registry metadata"
        ) from None
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise HTTPException(422, str(exc)[:400]) from None
    except httpx.HTTPError:
        raise HTTPException(
            502,
            "Could not download from GitHub. The last successful snapshot is available.",
        ) from None


def source_name(value):
    try:
        name, tag = coordinates(value)
        if tag:
            raise ValueError("Enter a registry repository")
        return name
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


def refresh(session, principal, name, *, add=False):
    before = sources(session)
    if name not in before and not add:
        raise HTTPException(404, "Registry is not configured")
    with upstream() as github:
        snapshot = github.snapshot(name, before.get(name))
    snapshot["synced_at"] = datetime.now(UTC).isoformat()
    with config_write_lock():
        session.expire_all()
        current = sources(session)
        if (name in before) != (name in current) or before.get(name) != current.get(
            name
        ):
            raise HTTPException(409, "Registry changed during refresh. Try again.")
        if name not in current and len(current) >= 16:
            raise HTTPException(409, "Registry limit reached")
        current[name] = snapshot
        withdrawals = repo.setting_get(session, managed.WITHDRAWN, {})
        for entry in snapshot["entries"]:
            if entry["status"] == "withdrawn":
                withdrawals[entry["digest"]] = {
                    "source": name,
                    "reason": entry["reason"],
                    "advisory": entry["advisory"],
                }
        save(session, principal, {SOURCES: current, managed.WITHDRAWN: withdrawals})
    return snapshot


@router.get("/registries")
def registries(session: Database, principal: Admin):
    return [
        {"repository": name, "synced_at": (snapshot or {}).get("synced_at")}
        for name, snapshot in sources(session).items()
    ]


@router.get("/registry")
def browse(registry: str, session: Database, principal: Admin):
    name = source_name(registry)
    if name not in sources(session):
        raise HTTPException(404, "Registry is not configured")
    return sources(session)[name] or {
        "repository": name,
        "entries": [],
        "synced_at": None,
    }


@router.post("/registries")
def add_registry(body: Location, session: Database, principal: Admin):
    return refresh(session, principal, source_name(body.url), add=True)


@router.post("/registry/refresh")
def refresh_registry(body: Location, session: Database, principal: Admin):
    return refresh(session, principal, source_name(body.url))


@router.delete("/registry", status_code=204)
def remove_registry(registry: str, session: Database, principal: Admin):
    name = source_name(registry)
    if name == COMMUNITY:
        raise HTTPException(409, "The community source is built in")
    with config_write_lock():
        session.expire_all()
        current = sources(session)
        current.pop(name, None)
        save(session, principal, {SOURCES: current})


@router.post("/github/resolve")
def versions(body: Location, principal: Admin):
    with upstream() as github:
        return github.versions(body.url)


@router.post("/stage", status_code=204)
def stage(body: Selection, session: Database, principal: Admin):
    snapshot = None
    entry = None
    if body.registry:
        name = source_name(body.registry)
        snapshot = refresh(session, principal, name)
        entry = next(
            (
                r
                for r in snapshot["entries"]
                if r["id"] == body.id
                and r["tag"] == body.tag
                and r["digest"] == body.digest
            ),
            None,
        )
        if not entry or entry["status"] != "listed":
            raise HTTPException(
                409, "Selected listing was withdrawn, removed or changed"
            )
    with upstream() as github:
        repository, exact = coordinates(body.url)
        if exact and exact != body.tag:
            raise ValueError("Release URL does not match the selected tag")
        if entry and repository != entry["repository"].lower():
            raise ValueError("Listing publisher mismatch")
        release, data = github.release(repository, body.tag)
    source = {"repository": "direct", "reviewed_by": None}
    if entry:
        if release.model_dump() != {k: entry[k] for k in Release.model_fields}:
            raise HTTPException(
                409, "Downloaded release differs from reviewed metadata"
            )
        source = {
            k: snapshot[k]
            for k in ("repository", "owner_id", "repository_id", "commit")
        }
        source["reviewed_by"] = entry["reviewed_by"]
    with config_write_lock():
        session.expire_all()
        if snapshot:
            current = sources(session).get(name) or {}
            if any(
                current.get(key) != snapshot[key]
                for key in ("commit", "owner_id", "repository_id")
            ):
                raise HTTPException(409, "Registry changed during download")
        managed.stage(session, principal, release, data, source)
