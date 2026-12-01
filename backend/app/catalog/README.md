# Catalog — browsing upstream MCP directories

The catalog lets operators **discover** MCP servers from public and private directories and
**install** them through the normal review-and-create flow. It is a small plugin
architecture: each upstream directory is a self-contained `Source`, and the rest of the
app (API + SPA) is source-agnostic.

A catalog request resolves an upstream document into a deterministic, reviewable
**draft** (`runner`/`command`/`args`/`env`); the operator reviews it and posts it to
`POST /api/servers` like any other server, tagged with `source="catalog:<id>"`.

Built-in directory data is cached. `mirror.py` keeps a local copy
of each built-in directory in `<data_dir>/catalog-mirror.db`, synced in the background on its
source's `mirror_interval()`, because the MCP Registry promises no uptime and asks
consumers to sync about hourly. Once a source has finished one full sync, its list and
detail views read the copy; otherwise they go live, and `base.cached` serves the last good
answer when a live fetch fails.

## Layout

| File | Responsibility |
| --- | --- |
| `base.py` | The `Source` protocol + shared infra: fail-fast `get_json`, `TTLCache`, `clamp_limit`, `CatalogUpstreamError`. |
| `mapping.py` | **Pure** launch-spec core for *package-based* registries: `package_draft()` turns a `server.json` package (npm/pypi/…) into a draft. No I/O, no clocks — same input → same output. |
| `official.py` | `OfficialSource` — the MCP Registry (`registry.modelcontextprotocol.io`). Auto-install. |
| `glama.py` | `GlamaSource` — the Glama directory. Discovery-only (no launch spec ⇒ manual scaffold). Disabled until `MCPE_GLAMA_API_KEY` is set. |
| `contributed.py` | Discovers approved `catalog.source@1` manifests and fetches normalized pages and drafts from the pinned directory. |
| `mirror.py` | The local copy of every directory: background sync (`run_forever`), and the reads (`list_page`, `get`) sources try before going live. |
| `repository.py` | Not a directory: resolves a pasted GitHub repository URL into a source-repository draft (`repo_url`, detected `post_clone_script` and start command) for `GET /api/catalog/repository`. Pure mapping + raw-file fetches built from validated parts. |
| `registry.py` | **SSOT**: the list of available sources. The only place that enumerates them. |

The API (`app/api/catalog.py`) and the SPA (`/catalog`) read from `registry.py`; they
never name a source. The normalized response shapes live once in `app/api/schemas.py`
(`CatalogServer`, `CatalogList`, `CatalogVersions`, `CatalogDraft`, `CatalogDetail`,
`CatalogRemote`, `CatalogSource`). The endpoints are `GET /api/catalog/sources`,
`/api/catalog/servers`, `/api/catalog/server`, and `/api/catalog/server/versions`.

The catalog sorts the loaded cards by the source's available signals. Glama's
`qualityScore` supplies the optional `quality_score` (0–5). Active, installable entries
come first when there is no score, as in the MCP Registry. Display names break ties.
The directory still controls which results each cursor loads.

## The `Source` contract

A source is any object with these attributes/methods (see `base.Source`):

```python
class Source(Protocol):
    id: str               # stable key, e.g. "official"
    label: str            # display name, e.g. "MCP Registry"
    install_support: str  # "auto" (a runnable command is derivable) | "manual" (discovery only)
    attribution_url: str | None  # set when the data license requires a visible credit
    mirror_incremental: bool      # True when mirror_pages() honors `since`

    async def list_servers(self, http, *, search, cursor, limit) -> dict: ...
    #   → {"servers": [CatalogServer-dict, ...], "next_cursor": str | None}

    async def get_detail(self, http, *, id, version) -> dict: ...
    #   → a CatalogDetail-dict (server meta + drafts + remotes + notes)

    async def list_versions(self, http, *, id) -> list[str]: ...
    #   → version strings, latest first; [] for a source with no version concept

    def enabled(self) -> bool: ...
    #   → False hides the source everywhere: source list, API (400 like an unknown
    #     source) and mirror. Use it for a directory that needs a key to work.

    def mirror_interval(self) -> float | None: ...
    #   → seconds between background syncs, or None to not mirror this source

    def mirror_pages(self, http, *, since) -> AsyncIterator[list[MirrorRow]]: ...
    #   → the whole directory a page at a time (only what changed after `since`, an
    #     RFC 3339 timestamp, when mirror_incremental is True)
```

All three are required (the version picker calls `list_versions`); a source without a
version concept returns `[]`.

`http` is the shared `httpx.AsyncClient` (`app.state.http`). Use `base.get_json`, which
applies a fast 15s timeout (the shared client itself has `timeout=None` for SSE
proxying) and raises `CatalogUpstreamError` on a bad upstream — let a 404 propagate as
`httpx.HTTPStatusError` so the API can answer 404.

The dicts must match the Pydantic models in `app/api/schemas.py`; normalize the
upstream's wire shape inside the source so the rest of the app sees one contract.

## Add a new registry in three steps

### 1. Write the source module — `app/catalog/acme.py`

```python
from __future__ import annotations
from typing import Any
from urllib.parse import quote
import httpx
from app.catalog import base, mapping

BASE_URL = "https://registry.acme.example"


def _list_item(entry: dict[str, Any]) -> dict[str, Any]:
    # Map ONE upstream list entry → a CatalogServer dict.
    return {
        "source": "acme",
        "id": entry["name"],            # the key get_detail() will receive
        "name": entry["name"],
        "title": entry.get("title") or entry["name"],
        "description": entry.get("description") or "",
        "version": entry.get("version"),
        "status": entry.get("status") or "active",
        "registry_types": [p["registryType"] for p in entry.get("packages", [])],
        "installable": any(p.get("registryType") in mapping.RUNNER_BY_TYPE
                           for p in entry.get("packages", [])),
        "repository_url": entry.get("repoUrl"),
        "web_url": None,
    }


def to_detail(doc: dict[str, Any]) -> dict[str, Any]:
    # Reuse the shared package→draft core when the upstream uses the server.json
    # package shape; otherwise build drafts/blank_draft() yourself.
    drafts = [mapping.package_draft(i, p) for i, p in enumerate(doc.get("packages", []))]
    return {
        "source": "acme",
        "manual_install": False,
        "notes": [],
        "server": {
            "name": doc["name"], "title": doc.get("title") or doc["name"],
            "description": doc.get("description") or "", "version": doc.get("version"),
            "status": doc.get("status") or "active",
            "repository_url": doc.get("repoUrl"), "web_url": None,
        },
        "drafts": drafts,
        "remotes": [],
    }


class AcmeSource:
    id = "acme"
    label = "Acme Registry"
    install_support = "auto"   # or "manual" for discovery-only directories
    attribution_url = None
    mirror_incremental = False

    def __init__(self) -> None:
        self._cache = base.TTLCache()

    async def list_servers(self, http, *, search, cursor, limit):
        page = base.clamp_limit(limit)
        key = f"list:{search}:{cursor}:{page}"
        if (hit := self._cache.get(key)) is not None:
            return hit
        data = await base.get_json(http, f"{BASE_URL}/servers",
                                   {"q": search, "cursor": cursor, "limit": page})
        result = {
            "servers": [_list_item(e) for e in data.get("servers", []) if isinstance(e, dict)],
            "next_cursor": data.get("nextCursor"),
        }
        self._cache.put(key, result)
        return result

    async def get_detail(self, http, *, id, version):
        url = f"{BASE_URL}/servers/{quote(id, safe='')}"
        return to_detail(await base.get_json(http, url, {}))

    async def list_versions(self, http, *, id):
        # Acme has no version concept — the picker just shows the latest. A versioned
        # registry would fetch and return the version strings here, latest first.
        return []

    def enabled(self):
        return True

    def mirror_interval(self):
        # Not mirrored: every request goes live. To mirror, return an interval and
        # implement mirror_pages(), then read mirror.list_page()/mirror.get() first in
        # list_servers()/get_detail() the way official.py does.
        return None

    async def mirror_pages(self, http, *, since):
        return
        yield
```

Guidelines:

- **Keep `to_detail` / `_list_item` pure** (no I/O, no clocks, no randomness) so they are
  unit-testable and deterministic. Do the fetching only in the async methods.
- **Reuse `mapping`** for npm/pypi/etc. packages instead of re-deriving `npx -y <pkg>` /
  `uvx <pkg>` — that keeps the runner mapping in one place (SSOT) and matches what the
  bridge launches.
- **Pin versions** via `mapping.pin_identifier` (already done inside `package_draft`) so
  installs are reproducible.
- For a **discovery-only** directory (no launch spec), set `install_support = "manual"`,
  return `manual_install: True`, and use `mapping.blank_draft(...)` to scaffold the name +
  env keys. See `glama.py`.

### Remote endpoints & the type facet

A server can be installable without a package: if it exposes a remote (HTTP/SSE) endpoint,
mcpelevator proxies it via the `remote` runner. To surface that from a source:

- In `_list_item`, mark the server `installable` and add `"remote"` to `registry_types` when
  it has a remote endpoint whose transport the runner supports. Filter with
  `app.runners.remote.canonical_transport(r.get("type"))` (the SSOT for transport
  names/aliases) so an unsupported transport (e.g. `websocket`) isn't offered.
  `registry_types` is what the `/catalog` **by-type filter** chips are built from, so include
  every type the entry actually carries.
- In `to_detail`, return each remote as a `CatalogRemote` dict — keys `type`, `url`,
  `headers`, `warnings`. Reuse `mapping.environment(headers, warnings, label="Header")` to
  scaffold declared auth headers (required ones flagged as warnings), and canonicalize the
  `type` field the same way as the list item so list and detail agree. A moderation-removed
  entry (e.g. `status == "deleted"`) must drop its `remotes` just like its drafts, so a
  removed server can't surface a launchable spec.

### 2. Register it — `app/catalog/registry.py`

```python
from app.catalog.acme import AcmeSource

_SOURCES: list[Source] = [
    OfficialSource(),
    GlamaSource(),
    AcmeSource(),   # ← one line; appears in the API + UI automatically
]
```

That's the only wiring. `GET /api/catalog/sources` now lists Acme, the `/catalog` page
renders a tab for it, and install routes through the same review form.

### 3. Add tests — `backend/tests/`

- Pure mapping: feed a representative upstream document to `acme.to_detail` /
  `acme._list_item` and assert the resulting draft (see `test_catalog_mapping.py`).
- API: stub `base.get_json` (the single outbound call) and drive
  `/api/catalog/servers?source=acme` + `/api/catalog/server?source=acme&id=…`
  (see `test_catalog_api.py`).

Run: `cd backend && uv run --extra dev pytest tests/test_catalog_mapping.py tests/test_catalog_api.py -q`

## Contribute a private directory

Mount a manifest at `<MCPE_DATA_DIR>/plugins/org.example/handbook.json`.

```json
{
  "manifestVersion": 1,
  "hostApi": "^1.0.0",
  "id": "org.example",
  "name": "handbook",
  "version": "1.0.0",
  "requests": ["catalog.read"],
  "contributes": [{
    "id": "internal",
    "point": "catalog.source@1",
    "label": "Private Directory",
    "endpoint": "https://directory.example.com/catalog"
  }]
}
```

In **Settings → Runtime → Plugins**, review and approve the manifest digest and
`catalog.read` grant. The qualified source ID is `org.example/internal`. The catalog
shows approved contributions after the built-in sources. Disabling a package or
changing its manifest removes the source until an admin approves it again.

Mount the upstream bearer token as a regular file at
`<MCPE_DATA_DIR>/plugin-bindings/org.example/handbook/internal/<manifest-sha256>.token`
with permission `0600` or `0400`. Use the digest from Plugins. Rotate the token by
replacing the file for that digest. A manifest change requires a new binding. Keep
the token out of the manifest, directory results, and install drafts.

The gateway issues a GET to the approved endpoint with the bound bearer token.
Use HTTPS or literal HTTP loopback. The gateway follows no redirects and makes
no background requests for contributed sources. The fetch has a 15-second wall
deadline and a 1 MiB response limit. A failed request affects the selected source.

The endpoint returns the existing catalog API response shapes, documented in the
gateway's OpenAPI schema. For `CatalogList` and `CatalogDetail`, set `source` to the
qualified source ID. Set it on each browse row as well.

| `action` | Query parameters | JSON response |
| --- | --- | --- |
| `list` | Optional `search` and opaque `cursor`, required `limit` (1–100) | `CatalogList`. Return at most `limit` rows with unique IDs and an optional `next_cursor`. |
| `versions` | `id` from the list | `CatalogVersions`. Return unique version strings latest first, or an empty list. |
| `detail` | `id` from the list and `version` (explicit or `latest`) | `CatalogDetail`. For a concrete version, return that exact version with its reviewable launch draft. |

Return HTTP 404 when an entry or requested version is absent. Use **Catalog → Install**
to review the returned runner, command and arguments. Creating the Server uses the
ordinary Server controls and checks the caller's effective runner permissions.
