"""SQLite persistence and ownership lifetime of authored Playground cases."""

from sqlalchemy import JSON, Column, DDL, event
from sqlmodel import Field, SQLModel

from app.db.models import Server


class SavedPlaygroundCase(SQLModel, table=True):
    server_id: str = Field(primary_key=True, foreign_key="server.id")
    id: str = Field(primary_key=True)
    owner_id: str | None = None
    route: str
    upstream_name: str
    contract_revision: str
    contract_snapshot: dict | None = Field(default=None, sa_column=Column(JSON, nullable=True))
    definition: dict = Field(sa_column=Column(JSON, nullable=False))
    # Durable dispatch gate. A crash leaves a marker, with no upstream result or error.
    pending_run_id: str | None = None
    reconcile_after: float | None = None


# The new table owns its cleanup. Changes to the Server row and removal of the
# corresponding cases commit together, even with SQLite foreign keys disabled.
# IS NOT makes a transition to or from the admin-owned NULL scope count too.
for trigger, action, condition in (
    ("saved_case_server_deleted", "DELETE", ""),
    ("saved_case_owner_changed", "UPDATE OF owner_id", "WHEN OLD.owner_id IS NOT NEW.owner_id"),
):
    event.listen(
        SavedPlaygroundCase.__table__,
        "after_create",
        DDL(f"""
            CREATE TRIGGER IF NOT EXISTS {trigger}
            AFTER {action} ON {Server.__tablename__}
            {condition}
            BEGIN
                DELETE FROM %(table)s WHERE server_id = OLD.id;
            END
        """).execute_if(dialect="sqlite"),
    )
