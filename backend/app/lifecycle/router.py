"""Admin controls for the instance-wide lifecycle subscriber."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlmodel import Session

from app.auth.principal import require_admin
from app.config import get_settings
from app.db import get_session
from app.lifecycle import store

router = APIRouter(prefix="/lifecycle-subscriber", dependencies=[Depends(require_admin)])


class ReplayRequest(BaseModel):
    after: int | None = Field(default=None, ge=0, strict=True)


class SubscriberStatus(BaseModel):
    configured: bool
    cursor: int
    pending: int
    lag_seconds: float
    paused: bool
    failed_attempts: int
    last_failure: str | None


@router.get("")
def subscriber_status(session: Annotated[Session, Depends(get_session)]) -> SubscriberStatus:
    return SubscriberStatus(
        configured=bool(get_settings().lifecycle_subscriber_url), **store.status(session),
    )


@router.post("/replay", status_code=202)
def replay_events(
    request: ReplayRequest, session: Annotated[Session, Depends(get_session)],
) -> Response:
    if not get_settings().lifecycle_subscriber_url:
        raise HTTPException(409, "lifecycle subscriber is not configured")
    if not store.replay(session, request.after):
        raise HTTPException(409, "replay cursor exceeds the acknowledged cursor")
    return Response(status_code=202)
