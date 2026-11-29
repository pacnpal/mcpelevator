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

In Settings → Plugins, review and approve Notebook Studio and the formatter, then the procedure. For an optional lab extension, pack and approve the TypeScript lab package after the procedure.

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
