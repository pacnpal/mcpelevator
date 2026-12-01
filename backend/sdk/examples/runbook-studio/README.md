# Runbook Studio

Pack the example with the installed Python SDK from this directory. Set `PLUGIN_DIR` to the gateway's mounted plugins directory.

```sh
mkdir -p "$PLUGIN_DIR/org.mcpelevator"
mcpe-recipe pack-blueprint manifest.json plugin.py > "$PLUGIN_DIR/org.mcpelevator/runbook-studio.json"
```

In **Instance → Plugins**, review and approve the package digest and the `server.publish` grant. Each owner can open **Add a server → Runbook Studio**, enter a title and add pages. A slug such as `on-call` gives the page its stable resource URI. Select **Published** for the pages clients may read, choose **Preview**, review the component list, then choose **Create Server**.

Enable the created Server and mint a bearer token scoped to its ID. Connect an MCP client to its displayed URL, call `search_runbooks` with a `query`, read `runbook://guides/on-call`, and request `handoff`. The Server's **Edit** page reopens the owner's authored pages, including drafts. Publishing an edit preserves the Server URL.

## Authoring API

`GET /api/blueprints` lists approved contributions and their input schemas. For this example, post the following body to `/api/blueprints/org.mcpelevator/runbook-studio/preview`.

```json
{"input":{"title":"Operations","pages":[{"slug":"on-call","body":"Page the duty engineer.","published":true}]}}
```

Post the returned `preview_id` as `{"preview_id":"…"}` to the sibling `commit` route within ten minutes. Retrying this receipt returns the same Server ID. For an edit, include `edit` with the `server_id` and current `revision` in the preview request. Retrieve the owner's saved input and revision at the sibling `servers/{server_id}` route. The control MCP exposes `list_blueprints`, `preview_blueprint` and `commit_blueprint`.

A package that requests `server.publish` can return a document collection alongside its preview catalog. The `publication.pages` map contains text keyed by resource URI. The `publication.messages` map contains static prompt text keyed by prompt name. The resource and prompt lists must match these maps in order. A single optional tool name exposes substring search over the published URIs and page text. The host serves the committed collection from its immutable revision.

The bundled handoff skill uses the published handoff prompt for this Server. Review its files and tool references in the preview, then read `skill://handoff/SKILL.md` with any MCP resource client. Skills-capable clients can also discover its manifest. A second package can attach its own guide to the same blueprint. See the [shift checklist example](../shift-checklist/README.md).
