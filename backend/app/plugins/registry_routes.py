"""Administrator-initiated network access. Boot and local recovery never fetch a registry."""

from collections import defaultdict
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Annotated

import httpx
from app.auth.principal import Principal, require_admin
from app.config import get_settings
from app.db import get_session, repo
from app.plugins import managed
from app.plugins.blueprints import Version, WireModel
from app.plugins.distribution import Digest, Identity, Release, RepositoryPackage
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
    tag: str | None = Field(default=None, max_length=122)
    version: Version | None = None
    registry: Input | None = None
    id: Identity | None = None
    digest: Digest | None = None
    update_from: Digest | None = None


def sources(session):
    return {COMMUNITY: None, **repo.setting_get(session, SOURCES, {})}


def version_key(tag):
    return tuple(map(int, tag.rsplit("-v", 1)[-1].removeprefix("v").split(".")))


def same_origin(first, second):
    return (first["owner_id"], first["repository_id"]) == (
        second["owner_id"],
        second["repository_id"],
    )


def release_notices(session, items):
    """Join cached listings to installed provenance. A notice never changes a selection."""
    by_id = {item["id"]: item for item in items}
    withdrawn = repo.setting_get(session, managed.WITHDRAWN, {})
    for source, snapshot in sources(session).items():
        for entry in (snapshot or {}).get("entries", []):
            item = by_id.get(entry["id"])
            if not item or entry["status"] != "listed" or entry["digest"] in withdrawn:
                continue
            release = item["releases"].get(entry["digest"])
            if (
                release
                and source not in release["sources"]
                and all(release.get(k) == entry[k] for k in (RepositoryPackage if "path" in entry else Release).model_fields)
            ):
                release.setdefault("also_listed", {})[source] = entry["reviewed_by"]
            active = item["releases"].get(item["selected"])
            if not active or not same_origin(active, entry):
                continue
            origin = active["sources"].get(source)
            if not origin or not same_origin(origin, snapshot):
                continue
            if version_key(entry["version"]) > version_key(active["version"]):
                item.setdefault("updates", []).append(
                    {
                        "source": source,
                        "repository": entry["repository"],
                        **({"tag": entry["tag"]} if "tag" in entry else {"version": entry["version"]}),
                        "digest": entry["digest"],
                        "reviewed_by": entry["reviewed_by"],
                    }
                )
    for item in items:
        if "updates" in item:
            item["updates"].sort(key=lambda opt: version_key(opt.get("tag") or opt["version"]), reverse=True)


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


@router.post("/github/discover")
def discover_publisher(body: Location, principal: Admin):
    with upstream() as github:
        return github.discover(body.url)


@router.post("/github/resolve")
def versions(body: Location, principal: Admin):
    with upstream() as github:
        return [(option.get("tag") or option["version"]) for option in github.discover(body.url) if option["digest"]]


@router.post("/updates")
def check_updates(session: Database, principal: Admin):
    """Check each selected origin once. Download package bytes only after version selection."""
    if get_settings().plugin_recovery or not get_settings().plugin_discovery:
        raise HTTPException(409, "Network plugin discovery is disabled")
    selected = repo.setting_get(session, managed.ACTIVE, {})
    packages = managed.state(session)
    items = [
        {"id": key, "selected": digest, "releases": packages[key]["releases"]}
        for key, digest in selected.items()
    ]
    active = [item["releases"][item["selected"]] for item in items]
    configured = sources(session)
    errors = {}
    refreshed = {}
    publishers = defaultdict(list)
    for row in active:
        if "direct" in row["sources"]:
            publishers[row["repository"]].append(row)
    for name in sorted(
        {name for row in active for name in row["sources"] if name != "direct"}
    ):
        if name not in configured:
            errors[name] = (
                "This registry was removed. Add it to check its listings again."
            )
            continue
        try:
            refreshed[name] = refresh(session, principal, name)
        except HTTPException as exc:
            if exc.status_code in (401, 403):
                raise
            errors[name] = exc.detail

    release_notices(session, items)
    results = {}
    for item, row in zip(items, active, strict=True):
        for name, origin in row["sources"].items():
            if name in refreshed and not same_origin(refreshed[name], origin):
                errors[f"{row['id']} · {name}"] = (
                    "Registry identity differs from the installed origin"
                )
        results[row["id"]] = {
            "selected": row["digest"],
            "options": [
                option
                for option in item.get("updates", [])
                if option["source"] in refreshed
            ],
        }

    withdrawn = repo.setting_get(session, managed.WITHDRAWN, {})
    for name, rows in publishers.items():
        try:
            with upstream() as github:
                repo_info = github.repository(name)
                candidates = github.discover(name)
                legacy_ids = {row["id"] for row in rows if row.get("tag") == "v" + row["version"]}
                if legacy_ids:
                    # release_options already validates tag syntax. A scoped tag contains "-v".
                    candidates.extend(option for option in github.release_options(name) if "-v" not in option["tag"])
        except HTTPException as exc:
            errors[name] = exc.detail
            continue
        for row in rows:
            if (repo_info["owner"]["id"], repo_info["id"]) != (
                row["owner_id"],
                row["repository_id"],
            ):
                errors[row["id"]] = "Publisher or repository identity changed"
                continue
            results[row["id"]]["options"].extend(
                {**candidate, "repository": name, "source": None, "reviewed_by": None}
                for candidate in candidates
                if (candidate.get("id") == row["id"] or row["id"] in legacy_ids and "id" not in candidate)
                and version_key(candidate.get("tag") or candidate["version"]) > version_key(row["version"])
                and candidate["digest"] not in withdrawn
            )
    for result in results.values():
        result["options"].sort(
            key=lambda option: version_key(option.get("tag") or option["version"]), reverse=True
        )
    return {"packages": results, "errors": errors}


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
                and r.get("tag") == body.tag
                and (body.version is None or r["version"] == body.version)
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
        if body.tag:
            release, data = github.release(repository, body.tag)
        else:
            if not body.id or not body.version:
                raise HTTPException(422, "Select a plugin and version from the repository")
            commit = None
            if entry:
                commit = entry.get("commit") or github.reviewed_commit(snapshot, entry["digest"])
            selected = github.folder_packages(repository, identity=body.id, commit=commit).get(body.id)
            if selected is None or selected[0].version != body.version:
                if commit:
                    raise HTTPException(409, "The reviewed source commit does not contain the listed plugin version")
                raise HTTPException(409, "The publisher changed this version. Refresh the plugin list.")
            release, data, _ = selected
    if (body.id is not None and body.id != release.id) or (
        body.digest is not None and body.digest != release.digest
    ):
        raise HTTPException(
            409, "This release does not match the selected plugin ID and digest"
        )
    source = {"repository": "direct", "reviewed_by": None}
    if entry:
        if release.model_dump() != {k: entry[k] for k in type(release).model_fields}:
            raise HTTPException(
                409, "Downloaded release differs from reviewed metadata"
            )
        source = {
            k: snapshot[k]
            for k in ("repository", "owner_id", "repository_id", "revision")
        }
        source["reviewed_by"] = entry["reviewed_by"]
    with config_write_lock():
        session.expire_all()
        if snapshot:
            current = sources(session).get(name) or {}
            if any(
                current.get(key) != snapshot[key]
                for key in ("revision", "owner_id", "repository_id")
            ):
                raise HTTPException(409, "Registry changed during download")
        if body.update_from:
            current_digest = repo.setting_get(session, managed.ACTIVE, {}).get(
                release.id
            )
            if current_digest != body.update_from:
                raise HTTPException(
                    409, "Installed version changed. Check for updates again."
                )
            active = managed.state(session)[release.id]["releases"][current_digest]
            origin = active["sources"].get(source["repository"])
            if origin is None or (snapshot and not same_origin(origin, snapshot)):
                raise HTTPException(
                    409, "Update source differs from the installed origin"
                )
            if version_key(release.version) <= version_key(active["version"]):
                raise HTTPException(409, "Select a newer release for this update")
        managed.stage(session, principal, release, data, source)
