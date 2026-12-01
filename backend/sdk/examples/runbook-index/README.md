# Runbook Index

This worker-free companion adds a **Published guides** panel to Servers created with Runbook Studio 1.0.0. An owner or admin can filter the current publication’s resource URIs, including while the Server is stopped. For example, enter `on-call` and choose **Find guides** to see `runbook://guides/on-call` when that page is published.

Install and approve [Runbook Studio](../runbook-studio/README.md), then copy this manifest into the same plugin directory.

```sh
mkdir -p "$PLUGIN_DIR/org.shift"
cp manifest.json "$PLUGIN_DIR/org.shift/runbook-index.json"
```

In **Instance → Plugins**, review the companion’s digest and approve its `publication.resources` grant. Open the published Server’s detail page. Each instance reads its own committed resource list. An empty filter lists every published URI. Matching ignores case.

## Author a panel

Declare a `ui.slot@1` contribution with the semantic slot `server.detail` and a qualified blueprint `target`. Declare the target package’s exact version in `requires` when another package supplies it. The host renders the title, labeled text filter and button. The button references the local ID of a separate `command@1` entry. Its `operation` selects the host’s read-only `publication.resources` operation and requires that grant in `requests`. Panels sort by ascending `order` (default 0), then qualified slot ID. TypeScript authors can import `DashboardSlotContribution` and `DashboardCommandContribution` from `@mcpelevator/recipe`.

## Invoke a command

Read `GET /api/blueprints/servers/{server_id}/dashboard` with the caller’s normal control-plane credentials. Select a panel and POST to `/api/blueprints/servers/{server_id}/dashboard/commands/{action.command}`, where `action.command` contains the namespace and local command name.

```json
{"binding":"<binding from the panel>","arguments":{"query":"on-call"}}
```

The response has the shape `{"resources":["runbook://guides/on-call"]}`. The host accepts a string of up to 256 characters. An unavailable command or invisible Server returns 404. A changed binding returns 409. Rediscover the panel before invoking it again. The control MCP exposes the same reads through `list_server_dashboard_slots` and `invoke_server_dashboard_command`.
