# Shift checklist

This standalone package adds a skill to the Runbook Studio blueprint. Its exact peer version is declared in `requires`. Pack it with the Python or npm installation of the SDK.

```sh
mkdir -p "$PLUGIN_DIR/org.shift"
mcpe-recipe pack-skills manifest.json guide.md > "$PLUGIN_DIR/org.shift/checklist.json"
```

Approve Runbook Studio first, then approve this package and its `server.publish` grant in Instance → Plugins. Preview a new Runbook Studio Server or an edit. Expand **shift-checklist** to review the origin, grants, effective tool names and files. After publication, an ordinary MCP resource client can read `skill://shift-checklist/SKILL.md`. Disabling the pack removes its entries and file reads from running Servers.

A `skill.pack@1` entry names a blueprint in `target`. Set `id` to the skill name and supply `description`. The CLI inserts UTF-8 guide text as `instructions`. A mixed blueprint manifest may include that field inline. Declare optional supporting UTF-8 files as a map from relative path to text in `files`. To ground a skill in the owner's publication, set `prompt` to a published prompt name. The host appends that prompt's text from the same preview. Optional `tools` lists published tool names. The host writes their effective names into the guide and omits a skill whose prompt or tools are unavailable.

The host refuses duplicate skill names on one blueprint and resource URI collisions. Each revision may publish up to 128 skills and 1 MiB of skill file bytes. Approval of a newer package version preserves previously committed text while its required grants remain approved.
