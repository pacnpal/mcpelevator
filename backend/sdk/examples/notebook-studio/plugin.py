import sqlite3
from pathlib import Path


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


def preview_change(workspace, target):
    uri = (Path(workspace) / "notebook.sqlite").as_uri()
    with sqlite3.connect(uri + "?mode=ro", uri=True) as db:
        row = db.execute(
            """SELECT c.source, c.revision, d.atomic_edits FROM cells c
               JOIN documents d ON d.id=c.document JOIN kernels k ON k.id=d.kernel
               WHERE d.id=:document AND d.kernel=:execution_target AND c.id=:cell
                 AND d.opened=1 AND k.connected=1""",
            target,
        ).fetchone()
    if row is None:
        return {"status": "unavailable"}
    source, revision, atomic = row
    return {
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
               RETURNING revision""",
            {
                **target,
                "replacement": replacement,
                "expected": expected_revision,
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
