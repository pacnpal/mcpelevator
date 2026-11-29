"""A required case passes only for its owner's exact preview and fixture route."""

from fastapi import HTTPException
from sqlalchemy import DDL, event
from sqlmodel import Field, SQLModel, select

from app.db.playground_case import SavedPlaygroundCase


class RehearsalEvidence(SQLModel, table=True):
    server_id: str = Field(primary_key=True)
    case_id: str = Field(primary_key=True)
    preview_id: str = Field(
        primary_key=True, foreign_key="publishedrevision.id", ondelete="CASCADE"
    )
    attempt: str
    route: str | None = None
    fixture_id: str
    config_hash: str


# Install these on the new table so databases with pre-existing cases also
# invalidate evidence atomically on edits, deletion and ownership cleanup.
RehearsalEvidence.__table__.add_is_dependent_on(SavedPlaygroundCase.__table__)
for operation, trigger in (
    ("UPDATE OF definition, route, upstream_name", "edited"),
    ("DELETE", "deleted"),
):
    event.listen(
        RehearsalEvidence.__table__,
        "after_create",
        DDL(f"""
        CREATE TRIGGER IF NOT EXISTS rehearsal_case_{trigger}
        AFTER {operation} ON savedplaygroundcase
        BEGIN
            DELETE FROM rehearsalevidence WHERE server_id = OLD.server_id AND case_id = OLD.id;
        END
    """).execute_if(dialect="sqlite"),
    )


event.listen(
    RehearsalEvidence.__table__,
    "after_create",
    DDL("""
    CREATE TRIGGER IF NOT EXISTS rehearsal_preview_deleted AFTER DELETE ON publishedrevision
    BEGIN
        DELETE FROM rehearsalevidence WHERE preview_id = OLD.id;
    END
""").execute_if(dialect="sqlite"),
)


def require_passes(session, server, preview):
    cases = session.exec(
        select(SavedPlaygroundCase).where(
            SavedPlaygroundCase.server_id == server.id,
            SavedPlaygroundCase.owner_id == server.owner_id,
        )
    )
    for case in cases:
        if not case.definition.get("required_for_publication"):
            continue
        receipt = session.get(RehearsalEvidence, (server.id, case.id, preview.id))
        if not (
            receipt
            and receipt.route
            and case.route == f"/s/{server.slug}/mcp"
            and receipt.config_hash == server.config_hash
            and receipt.fixture_id == preview.edit.get("fixture", {}).get("id")
        ):
            raise HTTPException(
                409,
                f"Required case needs a passing rehearsal: {case.definition['label']}",
            )
