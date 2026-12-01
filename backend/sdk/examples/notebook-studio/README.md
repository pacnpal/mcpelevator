# Notebook Studio

Notebook Studio previews a replacement for one cell in a selected Server's workspace. The example adapter uses a disposable SQLite notebook with two documents sharing a cell ID and an independently identified kernel. The native editor and the plugin both edit that database. A Jupyter adapter needs its own attested write precondition to enable apply.

## Install the example

Run these commands in this directory with the Python authoring SDK installed. Set `MCPE_DATA_DIR` to the gateway data directory, and `SERVER_ID` to the ID of the Server whose owner should access the workspace.

```sh
package=org.mcpelevator/notebook-studio
mkdir -p "$MCPE_DATA_DIR/plugins/org.mcpelevator"
mcpe-recipe pack-blueprint manifest.json plugin.py > "$MCPE_DATA_DIR/plugins/$package.json"

workspace="$MCPE_DATA_DIR/workspaces/$package/$SERVER_ID/0"
mkdir -p "$workspace"
sqlite3 "$workspace/notebook.sqlite" < workspace.sql
```

Generation 0 applies to a Server whose ownership has never changed. Each transfer selects a new workspace directory. Use a fresh database for the seed. In **Instance → Plugins**, review the digest and approve the `workspace.change` grant.

## Preview and apply

Use the Server owner's control-plane credential. The API prefix is `/api/blueprints/org.mcpelevator/notebook-studio/servers/{server_id}/changes`. POST this JSON to `/preview` under that prefix.

```json
{"document":"north","execution_target":"kernel-1","cell":"summary","replacement":"mean(samples)"}
```

Review the target, before and replacement text, precondition and expected revision. A preview of an atomic edit returns an operation ID. POST to `/{operation_id}/apply` under the same prefix to apply exactly that preview. The sample updates the cell and mints its new revision in one conditional SQLite statement. Changing focus to `south` preserves the selected target. Closing the document, disconnecting or replacing its kernel, or editing the reviewed cell before apply yields a conflict.

A provider that can inspect a cell but lacks an atomic revision guard should return `precondition: "unsupported"`. The owner receives a draft. If the selected binding is unavailable, the provider can return `{"status":"unavailable"}`. The example can exercise draft mode by setting the document's `atomic_edits` to 0 in the native database.

A retry of an acknowledged operation returns the saved result. After `reconciliation_required`, retry the same operation ID to request its recorded native outcome. Notebook Studio journals the outcome in the cell edit transaction, so a later human edit cannot change the recovered revision. If the adapter lacks a recorded outcome, inspect the bound cell in the native workspace. A fresh preview allows the owner to review any further edit. The example returns its native revision. Providers with native undo support may include a change-specific `undo_receipt` in their applied result.

## Native handoff

Choose **Check native handoff** for a selected cell in Notebook Playground, on a
published procedure result, or on a saved edit review. The read-only check reuses
direct connection diagnostics and calls the approved provider's preview for the exact
target. To call it before a review exists, POST the three target IDs to `/inspect`
under the workspace changes prefix above. A published procedure exposes the same
check at `/api/blueprints/procedures/{server_id}/{revision_id}/inspect`, scoped to its
current revision and bound workspace. Inspection returns observations and leaves the
edit untouched.

Return a stable `native_locator` in the successful preview to enable later inspection
from the saved review. Preview and inspection can include the same locator and
`native_target` when the cell is unavailable. Report each field independently:

- `application`: `connected`, `disconnected`, or `unknown`.
- `document`: `open`, `closed`, or `unknown`.
- `execution_target`: `available`, `unavailable`, or `unknown`.

Omitted fields are unknown, as are observations when inspection fails or returns a
different locator. Use a durable, non-secret locator for the exact object. The review
offers a selectable and copyable locator, and an open link for HTTPS locators. The
sample's `notebook-studio:` locator is a synthetic copy fallback. The fixture uses the
editor's `desktop.connected` state. Older sample databases without that field report
application status as unknown. The application observation is independent of the
document and kernel observations.

## Worker methods

A packed Python author exports `preview_change(workspace, target)` and `apply_change(workspace, operation_id, target, before, replacement, expected_revision, precondition)`. TypeScript exports the equivalent top-level functions `previewChange(params)` and `applyChange(params)` with the SDK's `InspectCell`, `CellInspection`, `ApplyCell` and `CellEditResult` types. An optional Python `lookup_change(workspace, operation_id)` or TypeScript `lookupChange(params: LookupCellChange)` returns the recorded `CellEditResult` or null when unknown. Lookup is read-only. The worker receives host-selected workspace scope and explicit instance IDs. The provider must check the cell, revision, document availability, execution target and atomic capability together at the native write.
