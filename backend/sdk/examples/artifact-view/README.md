# Notebook and map artifact previews

Notebook Studio reads a code cell from an ordinary `.ipynb` file. Map Studio uses a disposable SQLite workspace with two selectable GeoJSON point layers. Both advertise the same separately built TypeScript view as a standard MCP App resource. In the view you can inspect the saved cell source or select map points to see their coordinates. [MCP Apps overview](https://apps.extensions.modelcontextprotocol.io/api/documents/overview.html)

| What you see | How it is delivered |
| --- | --- |
| Derived preview | The tool's `structuredContent.preview` object. The `notebook` variant contains the notebook name, cell ID and code. The `map` variant contains the layer title, ID, revision and points. The App validates the payload before rendering it. |
| Native source | A standard `resource_link` with a MIME type, byte size, and `mcpelevator.io/artifact` metadata identifying the exact revision. The notebook revision is the SHA-256 of its native bytes. The map revision belongs to the selected layer. |
| Authorized retrieval | Open the link with `resources/read` on the same authorized MCP endpoint. The App requests this read through the host when you click **Read native source**. In Playground, the ordinary resource handle authorizes the same read. |

Use the URI in the returned resource-link block. On a group endpoint that URI is scoped to the issuing member and credential. A headless client can read it without loading the App. A missing App leaves the tool's text and locator available. A source revision that has changed returns unavailable.

## Run the examples

Build the view in its independent Node project with Node 26.

```sh
cd backend/sdk/examples/artifact-view
npm install
npm run check
npm run build
```

From the repository root, seed a fresh workspace and launch the two examples as ordinary stdio Servers. Each command is a separate Server. For gateway setup use the command runner with absolute paths as the command and arguments.

```sh
sqlite3 /tmp/artifact-preview-map.sqlite < backend/sdk/examples/map-studio/workspace.sql
view="$PWD/backend/sdk/examples/artifact-view/dist/view.html"
backend/.venv/bin/python backend/sdk/examples/notebook-studio/preview_server.py \
  backend/sdk/examples/notebook-studio/water.ipynb "$view"
backend/.venv/bin/python backend/sdk/examples/map-studio/server.py \
  /tmp/artifact-preview-map.sqlite "$view"
```

Call `preview_notebook` with `{"cell_id":"estimate"}`, or call `preview_map` with `{}`. Inspector can open either tool in its Apps tab. To reproduce a focus change, run this SQL in the disposable map workspace after calling `preview_map`.

```sql
UPDATE desktop SET selected = 'upland' WHERE id = 1;
```

Call `rename_layer` with `{"layer":"harbor","expected_revision":7,"title":"Survey markers"}`. It reports a conflict. The map runtime compares the selected ID and revision in the same SQLite statement as the write. The fixture uses permanent layer IDs and advances the native revision on edits.

For an optional native-editor check, open a copy of `water.ipynb` in JupyterLab, point the notebook Server at that copy, then save a cell change and preview again. The new result has a new source URI. After reading a map locator, save its resource text as `.geojson` and open it as a vector layer in QGIS. The guarded rename uses the simulated desktop above.

## Verify the artifact contract

Build the App and use the repository's installed frontend dependencies for the DOM checks. Run the focused stdio and MCP App tests from `backend/`.

```sh
.venv/bin/python -m pytest -q tests/test_artifact_examples.py
```

From the repository root, run the disposable gateway qualification for authenticated direct and group MCP reads, a Playground artifact handle, and the stale map edit.

```sh
backend/.venv/bin/python scripts/qualify-artifact-examples.py
```

Add `--hold` to keep the synthetic loopback Servers available for Inspector after the authenticated checks. The harness prints the URLs and names of the two group tools. Open the previews in sequence. Simultaneous Inspector sessions hit a stdio connection-options conflict during qualification.
