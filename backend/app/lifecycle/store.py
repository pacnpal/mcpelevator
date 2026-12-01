"""SQLite lifecycle outbox. The reconciler appends in its runtime transaction."""

from datetime import UTC, datetime

from sqlalchemy import delete, func
from sqlalchemy.dialects.sqlite import insert
from sqlmodel import Field, Session, SQLModel, select

from app.config import get_settings
from app.db import get_engine
from app.db.models import Server, utcnow
from app.util import new_id

MAX_ATTEMPTS = 3
SUBSCRIBER_ID = 1
LOCAL_HISTORY_LIMIT = 10_000
ADVERSE_STATES = ("failed", "unhealthy")


class LifecycleEvent(SQLModel, table=True):
    __tablename__ = "lifecycle_event"
    __table_args__ = {"sqlite_autoincrement": True}

    cursor: int | None = Field(default=None, primary_key=True)
    id: str = Field(default_factory=new_id)
    server_id: str = Field(index=True)
    previous_state: str
    state: str
    occurred_at: datetime = Field(index=True)
    # Pre-Activity rows are all externally replayable. Their ownership at the
    # time of recording is unknown, so only admins can read them.
    kind: str = "transition"
    deliver: bool = Field(default=True, index=True)
    owner_generation: int | None = None
    subject_id: str | None = None

    def payload(self) -> dict:
        occurred_at = self.occurred_at.replace(tzinfo=UTC)
        return {
            "id": self.id,
            "cursor": self.cursor,
            "server_id": self.server_id,
            "previous_state": self.previous_state,
            "state": self.state,
            "occurred_at": occurred_at.isoformat().replace("+00:00", "Z"),
        }


class SubscriberDelivery(SQLModel, table=True):
    __tablename__ = "lifecycle_subscriber_delivery"

    id: int = Field(default=SUBSCRIBER_ID, primary_key=True)
    cursor: int = 0
    generation: int = 0
    failed_attempts: int = 0
    next_attempt_at: float = 0
    last_failure: str | None = None


def _append(session: Session, event: LifecycleEvent) -> None:
    session.add(event)
    session.flush()
    # Bound local-only history without discarding the subscriber's replay log.
    if event.cursor > LOCAL_HISTORY_LIMIT and event.cursor % 128 == 0:
        session.execute(delete(LifecycleEvent).where(
            LifecycleEvent.deliver.is_(False),
            LifecycleEvent.cursor <= event.cursor - LOCAL_HISTORY_LIMIT,
        ))


def record_change(
    session: Session, kind: str, server: Server | None = None, *, subject_id: str | None = None,
) -> None:
    """Only record the operation and its server identity, never request values."""
    _append(session, LifecycleEvent(
        kind=kind, deliver=False, subject_id=subject_id, server_id=server.id if server else "",
        owner_generation=server.owner_generation if server else None,
        previous_state="", state="", occurred_at=utcnow(),
    ))


def _is_recovery(session: Session, server_id: str, generation: int, previous_state: str) -> bool:
    """A running observation closes a failure directly or via a single observed retry."""
    if previous_state not in (*ADVERSE_STATES, "starting"):
        return False
    history = session.exec(
        select(LifecycleEvent.state, LifecycleEvent.previous_state)
        .where(LifecycleEvent.server_id == server_id,
               LifecycleEvent.owner_generation == generation, LifecycleEvent.state != "")
        .order_by(LifecycleEvent.cursor.desc()).limit(2)
    ).all()
    if not history or history[0].state != previous_state:
        return False
    if previous_state in ADVERSE_STATES:
        return True
    # The transition into starting must follow an actual failure in this scope.
    return (len(history) == 2 and history[0].previous_state == history[1].state
            and history[1].state in ADVERSE_STATES)


def record_transition(
    session: Session, server_id: str, previous_state: str, state: str, at: datetime,
) -> None:
    if previous_state == state:
        return
    # Flush the runtime write before reading the Server. This holds SQLite's
    # write lock so a stale reconcile cannot publish a transition after deletion.
    session.flush()
    generation = session.exec(select(Server.owner_generation).where(Server.id == server_id)).first()
    if generation is not None:
        recovered = state == "running" and _is_recovery(session, server_id, generation, previous_state)
        _append(session, LifecycleEvent(
            kind="recovered" if recovered else "transition",
            owner_generation=generation, deliver=bool(get_settings().lifecycle_subscriber_url),
            server_id=server_id, previous_state=previous_state, state=state, occurred_at=at,
        ))


def _delivery(session: Session) -> SubscriberDelivery:
    return session.get(SubscriberDelivery, SUBSCRIBER_ID) or SubscriberDelivery()


def status(session: Session) -> dict:
    delivery = _delivery(session)
    pending, oldest = session.exec(
        select(func.count(LifecycleEvent.cursor), func.min(LifecycleEvent.occurred_at))
        .where(LifecycleEvent.deliver, LifecycleEvent.cursor > delivery.cursor)
    ).one()
    lag = (utcnow() - oldest.replace(tzinfo=UTC)).total_seconds() if oldest else 0
    return {
        "cursor": delivery.cursor,
        "pending": pending,
        "lag_seconds": max(0, lag),
        "paused": delivery.failed_attempts >= MAX_ATTEMPTS,
        "failed_attempts": delivery.failed_attempts,
        "last_failure": delivery.last_failure,
    }


def next_event(now: float) -> tuple[SubscriberDelivery, LifecycleEvent] | None:
    with Session(get_engine()) as session:
        delivery = _delivery(session)
        if delivery.failed_attempts >= MAX_ATTEMPTS or delivery.next_attempt_at > now:
            return None
        event = session.exec(
            select(LifecycleEvent).where(LifecycleEvent.deliver, LifecycleEvent.cursor > delivery.cursor)
            .order_by(LifecycleEvent.cursor).limit(1)
        ).first()
        return (delivery, event) if event is not None else None


def replay(session: Session, after: int | None) -> bool:
    # Acquire the write lock before reading the cursor so an acknowledgement
    # cannot commit between validating the requested cursor and rewinding it.
    session.execute(insert(SubscriberDelivery).values(id=SUBSCRIBER_ID).on_conflict_do_nothing())
    delivery = _delivery(session)
    if after is not None:
        if after > delivery.cursor:
            return False
        delivery.cursor = after
    delivery.failed_attempts = 0
    delivery.next_attempt_at = 0
    delivery.last_failure = None
    delivery.generation += 1
    session.commit()
    return True


def finish_attempt(
    delivery: SubscriberDelivery, event: LifecycleEvent, failure: str | None, now: float,
) -> None:
    if failure is None:
        fields = {"cursor": event.cursor, "failed_attempts": 0, "next_attempt_at": 0}
    else:
        count = delivery.failed_attempts + 1
        fields = {
            "cursor": delivery.cursor, "failed_attempts": count,
            "next_attempt_at": now + 2 ** (count - 1),
        }
    fields["last_failure"] = failure
    with Session(get_engine()) as session:
        # A replay or a newer delivery owns the cursor once its write commits.
        session.execute(
            insert(SubscriberDelivery).values(
                id=SUBSCRIBER_ID, generation=delivery.generation, **fields,
            )
            .on_conflict_do_update(
                index_elements=["id"], set_=fields,
                where=(
                    (SubscriberDelivery.generation == delivery.generation)
                    & (SubscriberDelivery.cursor == delivery.cursor)
                    & (SubscriberDelivery.failed_attempts == delivery.failed_attempts)
                ),
            )
        )
        session.commit()
