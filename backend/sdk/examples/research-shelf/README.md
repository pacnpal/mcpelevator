# Research Shelf

Research Shelf is a Python blueprint with two bundled synthetic collections. Each published Server serves one collection. The coastal collection contains two papers titled “Coastal observations” with different authors and stable item IDs.

Pack and mount the example from this directory using the installed Python SDK. Set `PLUGIN_DIR` to the gateway's mounted plugins directory.

```sh
mkdir -p "$PLUGIN_DIR/org.mcpelevator"
mcpe-recipe pack-blueprint manifest.json plugin.py > "$PLUGIN_DIR/org.mcpelevator/research-shelf.json"
```

In **Settings → Plugins**, approve the digest and its `server.publish` grant. In **Add a server → Research Shelf**, enter `coast` or `inland` in **Collection**. In **Preview**, review the collection ID and gateway execution location. The provider reports the source revision and native execution target as `unknown`. Choose **Create Server**, then enable the Server.

In the Server's **Library** tab, select a passage and use **Copy citation** to save its dashboard link. The link stays tied to the Server and its passage URI and requires normal Server access. A stock MCP client can connect to the Server's displayed URL with a Server-scoped bearer token, call `find_papers` with `{"query":"Coastal observations"}`, and read the selected `resource_link` URI. Bea Silva's dawn passage is `research://coast/tides/passages/dawn`. The same citation and URI appear as text for clients that only display text results. A group client can call a member's namespaced `find_papers` and follow the returned passage URI on the same group endpoint.

The Playground uses a gateway-issued preview handle for artifact links. Each handle is short lived and scoped to the caller and the serving Server configuration. Share the citation with colleagues who already have access to the collection.

## Authoring API

Post `{"input":{"collection":"coast"}}` to `/api/blueprints/org.mcpelevator/research-shelf/preview`. Commit the returned `preview_id` through the sibling `commit` route as `{"preview_id":"…"}`.

A publication may include `artifacts` keyed by published page URI. Each descriptor adds a title, citation and kind to that page. If the plan declares a tool, it searches those descriptors and returns text citations and standard MCP resource links. The host accepts descriptors only for reviewed pages in the revision. A publication may also include a `workspace` with its selected object's ID, label and optional source revision. During review the gateway identifies its own runtime location and labels unavailable evidence `unknown`.
