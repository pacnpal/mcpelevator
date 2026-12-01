"""Caller-scoped activity feed over the lifecycle journal's immutable cursor."""

from datetime import UTC, datetime
from hashlib import sha256
from typing import Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel
from sqlalchemy import case, func
from sqlmodel import Session, select

from app.auth.principal import Principal, current_principal
from app.db import get_session
from app.db.models import Server
from app.lifecycle.store import ADVERSE_STATES, LifecycleEvent

router = APIRouter()
Category = Literal["lifecycle", "health", "config", "access"]


class ActivityItem(BaseModel):
    id: str
    cursor: int
    occurred_at: datetime
    server_id: str | None
    server_name: str | None
    category: Category
    label: str
    subject_id: str | None
    state: str | None
    previous_state: str | None


class ActivityPage(BaseModel):
    events: list[ActivityItem]
    next_before: int | None
    scope_key: str


ACCESS = {
    "token_created": "Token created",
    "token_revoked": "Token revoked",
    "tokens_revoked": "Tokens revoked",
    "user_created": "User created",
    "user_updated": "User updated",
    "user_deleted": "User deleted",
}


def _label(event: LifecycleEvent, category: str) -> str:
    if category == "access":
        return ACCESS[event.kind]
    if category == "config":
        return "Configuration saved"
    if category == "health" and event.state == "running":
        return "Server recovered"
    if event.previous_state == "idle" and event.state in ("starting", "running"):
        return "Server waking"
    return "Server " + event.state


def hourly_unhealthy_onsets(session: Session, principal: Principal, start: datetime, end: datetime):
    """At most one marker per UTC hour, with its earliest recorded onset."""
    event = LifecycleEvent
    # Stored timestamps are UTC. Group the ISO hour directly: SQLite's date
    # functions can round 59.9999 seconds into the next minute or hour.
    hour = func.substr(event.occurred_at, 1, 13)
    query = select(func.min(event.occurred_at), func.count()).join(
        Server, Server.id == event.server_id
    ).where(
        event.state == "unhealthy", event.previous_state != "unhealthy",
        event.occurred_at >= start, event.occurred_at < end,
    )
    if not principal.is_admin:
        query = query.where(
            Server.owner_id == principal.user_id,
            Server.owner_generation == event.owner_generation,
        )
    return [
        {"first_at": first.replace(tzinfo=UTC), "count": count}
        for first, count in session.exec(query.group_by(hour).order_by(hour))
    ]


@router.get("/activity", response_model=ActivityPage)
def activity(
    response: Response,
    category: Category | None = None,
    server_id: str | None = None,
    before: int | None = Query(default=None, ge=1),
    after: int | None = Query(default=None, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
):
    event = LifecycleEvent
    # Old subscriber rows have no generation or recovery marker. Only a
    # complete, direct recovery can be read from the two states in one row.
    legacy_direct_recovery = (
        event.owner_generation.is_(None)
        & (event.kind == "transition")
        & event.previous_state.in_(ADVERSE_STATES)
        & (event.state == "running")
    )
    event_category = case(
        (event.kind == "config_saved", "config"),
        (event.kind.in_(ACCESS), "access"),
        (event.state.in_(ADVERSE_STATES), "health"),
        ((event.kind == "recovered") | legacy_direct_recovery, "health"),
        else_="lifecycle",
    )
    query = select(event, Server.name, event_category).outerjoin(
        Server, Server.id == event.server_id
    )
    scope_key = "instance"
    if not principal.is_admin:
        query = query.where(
            Server.owner_id == principal.user_id,
            Server.owner_generation == event.owner_generation,
        )
        # Incremental reads can have no new events even though a transfer or
        # deletion invalidated rows on the open page. Hash only this caller's scope.
        owned = select(Server.id, Server.owner_generation).where(
            Server.owner_id == principal.user_id
        )
        if server_id is not None:
            owned = owned.where(Server.id == server_id)
        scope = sha256(principal.user_id.encode())
        for sid, generation in session.exec(owned.order_by(Server.id)):
            scope.update(f"/{sid}:{generation}".encode())
        scope_key = scope.hexdigest()
    if category is not None:
        query = query.where(event_category == category)
    if server_id is not None:
        query = query.where(event.server_id == server_id)
    if before is not None:
        query = query.where(event.cursor < before)
    if after is not None:
        query = query.where(event.cursor > after)
    rows = session.exec(query.order_by(event.cursor.desc()).limit(limit + 1)).all()
    events = [
        {
            "id": row.id,
            "cursor": row.cursor,
            "occurred_at": row.occurred_at.replace(tzinfo=UTC),
            "server_id": row.server_id or None,
            "server_name": name,
            "category": category,
            "label": _label(row, category),
            "subject_id": row.subject_id,
            "state": row.state or None,
            "previous_state": row.previous_state or None,
        }
        for row, name, category in rows[:limit]
    ]
    response.headers["Cache-Control"] = "no-store"
    return {
        "events": events,
        "next_before": events[-1]["cursor"] if len(rows) > limit else None,
        "scope_key": scope_key,
    }
