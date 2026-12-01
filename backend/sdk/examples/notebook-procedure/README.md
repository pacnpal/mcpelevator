# Publish a notebook procedure

Notebook Playground turns an ordered selection of successful trials into one MCP tool. The Python author packs the selected step identifiers. The gateway binds the first step to a fresh text argument, each later step to the preceding output, and the final string to a proposed cell replacement.

## Install

Use the installed Python and npm recipe CLIs. From `backend/sdk/examples`, set `MCPE_DATA_DIR` to the gateway data directory and `NPM_RECIPE` to the npm project's `node_modules/.bin/mcpe-recipe`.

```sh
plugins="$MCPE_DATA_DIR/plugins"
mkdir -p "$plugins/org.mcpelevator" "$plugins/org.words" "$plugins/org.lab"
mcpe-recipe pack-blueprint notebook-studio/manifest.json notebook-studio/plugin.py > "$plugins/org.mcpelevator/notebook-studio.json"
"$NPM_RECIPE" pack-blueprint text-formatter/manifest.json text-formatter/plugin.mts > "$plugins/org.words/formatters.json"
mcpe-recipe pack-blueprint notebook-procedure/manifest.json notebook-procedure/plugin.py > "$plugins/org.mcpelevator/notebook-procedure.json"
```

In Instance → Plugins, review and approve Notebook Studio and the formatter, then the procedure. For an optional lab extension, pack and approve the TypeScript lab package after the procedure.

```sh
"$NPM_RECIPE" pack-blueprint lab-units/manifest.json lab-units/plugin.mts > "$plugins/org.lab/lab-units.json"
```

Prepare each workspace using its Server ID and ownership generation. The Notebook Studio example includes the native SQLite schema and setup commands. [Notebook Studio workspace setup](../notebook-studio/README.md)

## Try and publish

1. Open the workspace Server's **Notebook Playground**. Enter a procedure title and choose the public name for its text input.
2. Try the formatter on a sample. Each successful output becomes the next trial's input. With the optional lab pack installed, try the milliseconds step on a measurement already in milliseconds. **Rehearse notebook edit** opens a revision-checked preview for the document, execution target and cell you enter.
3. Check the trials to publish in order. **Preview** shows the typed bindings, workspace, grants, exposed tool, review view and skill files. The units guide accompanies a selection that uses the units step.
4. Copy the **Shareable procedure template** to reuse the selection. It contains the authored title, promoted input name when specified, and ordered step identifiers. Private trial values and workspace credentials stay outside the template.
5. Choose **Create Server**, then start the published Server. A colleague can paste the template in **Add Server → Notebook Procedure**, select their own workspace by ID and publish their own instance.

## Run and review

Call `prepare_replacement` with fresh text and the native binding. The default argument names are `text`, `document`, `execution_target` and `cell`. A renamed text input appears under its published name in MCP discovery.

The tool returns `edit` and a revision-specific `review_path`. In Playground, choose **Prepare cell review**. An API client posts the returned edit to that gateway path using the owner's control credential. Notebook Studio returns a pending review URL for an atomically guarded target, or a draft when the adapter cannot guard the edit. Approval rechecks the native revision before applying the replacement.

## Publish a run comparison

Pack and approve the separately installed TypeScript example after Notebook Procedure.

```sh
"$NPM_RECIPE" pack-blueprint lab-runs/manifest.json lab-runs/plugin.mts > "$plugins/org.lab/lab-runs.json"
```

Place `research.ipynb` in the selected Notebook Studio workspace for the current Server owner and ownership generation. Give it a `metadata.lab` label and two cells with stable nbformat IDs. The example step understands cell text such as `Run A: 450 ms` and `Run B: 0.2 s`.

Include one optional `comparison` selection in the Procedure preview API's `input`, alongside the ordinary `title` and `steps`.

```json
{
  "comparison": [{
    "notebook": "research.ipynb",
    "first_cell": "north-a",
    "second_cell": "north-b",
    "step": "org.lab/compare-ms"
  }]
}
```

Publish and enable the reviewed Procedure. Discover `compare_runs` on its MCP endpoint, or its namespaced tool on a Group. Omit `units` to receive the lab's question. Clients with an elicitation callback can answer in the same call. An ordinary client can send `units` and the returned `answer_for` in a second call, or send `units` on its first call. The reply identifies the publication revision, the source notebook SHA-256, the two cells, the requested units and the units actually reported by the approved step.

Follow the returned source and CSV links to reopen the issued revision. The source link exposes the selected cell texts. The notebook hash identifies the full live file, and a new native revision makes the old links unavailable. An Apps client can open the tool's chart and change its display units locally.

The comparison step receives JSON text containing the selected `cells` and `requested_units`. It returns JSON text with `units`, two numeric `runs` in cell order, and a numeric `delta`. On preview the gateway sends `{"operation":"describe"}` and expects `{"units":"ms"}` or `{"units":"s"}`. It uses this reviewed unit to generate the published Skill's `units.txt`.

### Compare and edit native Notebook Studio cells

To compare a document in the example provider’s `notebook.sqlite`, include its kernel ID as `execution_target` in the comparison selection. The `notebook` value identifies the native document row, for example `research.ipynb`. Choose two cell IDs within that document. The provider reads both cells and their editor revisions together. The comparison revision is a SHA-256 digest of that selected pair and its document and kernel binding.

Read the JSON source link, then pass one cited cell’s `target` fields and your proposed `text` to the same published Server’s `prepare_replacement` tool. Post the returned edit to its owner review path and inspect the preview’s current text and revision. If the native editor changes the cell after preview, approval returns a conflict. Preview again to review the newer text. A successful approval returns the native revision, and retrying the same operation returns its saved receipt. Repeat the comparison to obtain a source link for the changed pair.

Omitting `execution_target` keeps the existing read-only nbformat file comparison and its full-file SHA-256. Guarded edits in this example qualify the transactional Notebook Studio SQLite adapter.
