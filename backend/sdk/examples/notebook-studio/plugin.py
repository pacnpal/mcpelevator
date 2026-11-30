import sqlite3
from pathlib import Path
from urllib.parse import quote


def preview(inputs, services):
    return {"title": "Notebook Studio", "tools": [], "resources": [], "prompts": []}


def read_cells(workspace, document, execution_target, cells):
    # Both cells and their editor revisions come from one native read transaction.
    path = Path(workspace) / "notebook.sqlite"
    if path.resolve() != path:
        raise ValueError("Invalid native workspace")
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        rows = db.execute(
            """SELECT c.id, c.source, c.revision FROM cells c
               JOIN documents d ON d.id=c.document JOIN kernels k ON k.id=d.kernel
               WHERE d.id=? AND d.kernel=? AND c.id IN (?, ?)
                 AND d.opened=1 AND k.connected=1
                 AND length(CAST(c.source AS BLOB)) <= 65536
                 AND length(c.revision) BETWEEN 1 AND 256""",
            (document, execution_target, *cells),
        )
        found = {
            cell: {"id": cell, "source": source, "revision": revision}
            for cell, source, revision in rows
        }
    return [found[cell] for cell in cells if cell in found]


def application_status(db):
    row = db.execute("SELECT * FROM desktop LIMIT 1")
    columns = [column[0] for column in row.description]
    desktop = row.fetchone()
    if desktop is None or "connected" not in columns:
        return "unknown"
    return "connected" if desktop[columns.index("connected")] else "disconnected"


def preview_change(workspace, target):
    directory = Path(workspace)
    uri = (directory / "notebook.sqlite").as_uri()
    with sqlite3.connect(uri + "?mode=ro", uri=True) as db:
        db.execute("BEGIN")
        application = application_status(db)
        row = db.execute(
            """SELECT d.opened, d.kernel, k.connected, c.source, c.revision, d.atomic_edits
               FROM documents d
               LEFT JOIN kernels k ON k.id=d.kernel
               LEFT JOIN cells c ON c.document=d.id AND c.id=:cell
               WHERE d.id=:document""",
            target,
        ).fetchone()
    opened, kernel, connected, source, revision, atomic = row or (None,) * 6
    execution = (
        "unknown" if row is None else
        "available" if kernel == target["execution_target"] and connected else "unavailable"
    )
    document = "open" if opened == 1 else "closed" if opened == 0 else "unknown"
    parts = (directory.parent.name, directory.name, target["document"], target["cell"])
    observation = {
        "native_locator": "notebook-studio://workspace/" + "/".join(quote(part, safe="") for part in parts),
        "native_target": {
            "application": application, "document": document, "execution_target": execution,
        },
    }
    if application == "disconnected" or document != "open" or execution != "available" or source is None:
        return {"status": "unavailable", **observation}
    return {
        **observation,
        "before": source,
        "expected_revision": revision,
        "precondition": "atomic" if atomic == 1 else "unsupported",
    }


def apply_change(
    workspace,
    operation_id,
    target,
    before,
    replacement,
    expected_revision,
    precondition,
):
    uri = (Path(workspace) / "notebook.sqlite").as_uri()
    with sqlite3.connect(uri + "?mode=rw", uri=True) as db:
        # Create the journal lazily so existing workspaces can record their next edit.
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS edit_receipts (
            operation_id TEXT PRIMARY KEY NOT NULL, revision TEXT
        )""")
        updated = db.execute(
            """UPDATE cells SET source=:replacement, revision=lower(hex(randomblob(16)))
               WHERE document=:document AND id=:cell AND revision=:expected AND source=:before
                 AND EXISTS (SELECT 1 FROM documents d JOIN kernels k ON k.id=d.kernel
                             WHERE d.id=:document AND d.opened=1 AND d.atomic_edits=1
                               AND d.kernel=:execution_target AND k.connected=1)
               AND :application != 'disconnected'
               RETURNING revision""",
            {
                **target,
                "replacement": replacement,
                "expected": expected_revision,
                "application": application_status(db),
                "before": before,
            },
        ).fetchone()
        revision = updated[0] if updated else None
        db.execute("INSERT INTO edit_receipts VALUES (?, ?)", (operation_id, revision))
    return receipt(revision)


def receipt(revision):
    return (
        {"status": "applied", "revision": revision}
        if revision
        else {"status": "conflict"}
    )


def lookup_change(workspace, operation_id):
    uri = (Path(workspace) / "notebook.sqlite").as_uri()
    with sqlite3.connect(uri + "?mode=ro", uri=True) as db:
        row = db.execute(
            "SELECT revision FROM edit_receipts WHERE operation_id=?", (operation_id,)
        ).fetchone()
    return receipt(row[0]) if row else None
