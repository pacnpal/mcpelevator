import sqlite3
from pathlib import Path


def preview(inputs, services):
    return {"title": "Notebook Studio", "tools": [], "resources": [], "prompts": []}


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
    if updated is None:
        return {"status": "conflict"}
    return {"status": "applied", "revision": updated[0]}
