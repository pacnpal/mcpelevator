# Connection diagnosis qualification

Run from the repository root with the installed backend environment.

```sh
backend/.venv/bin/python scripts/qualify-connection-diagnosis.py --list
backend/.venv/bin/python scripts/qualify-connection-diagnosis.py
backend/.venv/bin/python scripts/qualify-connection-diagnosis.py --runner command --runner remote-http
```

The command starts a disposable gateway and synthetic peers on loopback, uses a temporary working directory and database and verifies the returned tool value. It emits JSON on stdout. The npx and uvx fixtures install dependency-free local packages with registry access disabled. Docker requires an already-local disposable image with `python3` on PATH and an available daemon. Supply it with `--docker-image`; the fixture uses `--pull=never` and `--network=none`. A missing prerequisite produces a skip and no sample. The command uses bridge ports 23960–23979.

## Protocol and authority

| Surface | Vantage and required observation |
| --- | --- |
| Direct diagnosis | Authenticated operator calls `POST /api/servers/{id}/diagnostics`. The gateway sends anonymous `server/discover` and `tools/list` at `2026-07-28`. An explicit handshake revision on this control API requires a selected group. |
| Group diagnosis | An admin selects one group and Server. Verify the selected namespace with `2026-07-28` discovery and with a `2025-11-25` initialized session. The bridge stage is skipped because the group route is under test. |
| Serving MCP | A separate MCP SDK client over loopback Streamable HTTP connects to `/s/<slug>/mcp` and `/g/<name>/mcp`, negotiates the exact revision, lists the expected tool and verifies a completed call. The group call names the member's actual namespaced tool. |
| Upstream MCP client | The gateway launches a strict handshake stdio peer for local runners and connects to independent HTTP and SSE peers for the two remote transports. The OpenAPI and GraphQL upstream hops speak HTTP to their own synthetic fixtures. |
| Control authority | An admin can check direct and grouped routes. An owner with a Member login can check their own direct Server. Group reports require admin authority. Another Member receives 404 for the Server. An anonymous control request receives 401 with control-plane auth enforced. |
| Data-plane authority | A protected route can refuse the gateway's anonymous probe. This yields `client_authentication_untested` with status `unknown`. A scoped credential used by a client is a separate observation. |

## Official requirement set

Pin the referee source at [modelcontextprotocol/conformance@96a6f947](https://github.com/modelcontextprotocol/conformance/tree/96a6f9478b7f2e125cf0360a213383cf57533893). Its frozen YAML files are the source of truth for the required scenario IDs by role. The `2025-11-25` file reconstructs the set using the later alpha.10 referee. The installed MCP SDK also recognizes earlier handshake revisions. This qualification independently asserts `2025-11-25`; the pinned referee has no frozen sets for `2024-11-05`, `2025-03-26`, or `2025-06-18`, whose exact wire behavior is unmeasured here. [2026-07-28 requirements](https://github.com/modelcontextprotocol/conformance/blob/96a6f9478b7f2e125cf0360a213383cf57533893/requirements/2026-07-28.yaml), [2025-11-25 requirements](https://github.com/modelcontextprotocol/conformance/blob/96a6f9478b7f2e125cf0360a213383cf57533893/requirements/2025-11-25.yaml)

| Referee role | Surface to qualify | Focused diagnostic scenario IDs |
| --- | --- | --- |
| Server, including OAuth resource-server behavior | Direct and grouped Streamable HTTP endpoints | Modern `server-stateless`; handshake `server-initialize`; both `tools-list`, `tools-call-simple-text`, `dns-rebinding-protection`. |
| Client, including OAuth client behavior | Gateway bridge talking to the referee's upstream through the remote runner | Modern `request-metadata`; handshake `initialize`; both `tools_call`, `auth/metadata-default`, `auth/scope-from-www-authenticate`, and `auth/resource-mismatch`. The client leg needs an adapter that points a disposable remote Server at the referee and drives it via the gateway. |

The baseline below exercises the core discovery and tool-call paths with an installed SDK. The official referee and its client adapter were unavailable for this run. The baseline included zero official scenarios. Scenarios marked `not_scored` in the pinned files remain optional or unscored. Extension and authorization-server evidence remain outside this qualification.

### Modern remote tool call (#405)

The pinned referee's `2026-07-28` **client** scenario `tools_call` exercises the gateway as the upstream MCP client for a remote Server. On gateway base `81686bf7`, the referee accepted discovery and rejected the subsequent unversioned `initialize` with HTTP 400 and MCP error `-32020`. The stock client control returned “The sum of 2 and 3 is 5”.

On November 29, 2026, the same referee ran against the #405 gateway over loopback. The remote Server reached readiness on its first Startup attempt. A stock MCP client negotiated `2026-07-28` at `/s/referee-2026-07-28-tools-call/mcp`, listed `add_numbers`, and received “The sum of 2 and 3 is 5”. The referee exited 0 with `tool-add-numbers` and `wire-schema-valid` both successful.

This rerun covered **1 of 32 required modern client scenarios**. It skipped the other 31, all 37 modern server scenarios, the handshake revision, and the optional and unscored scenarios. Legacy backchannel and Tasks regression checks use separate fixtures and are outside those counts. [Pinned requirement set](https://github.com/modelcontextprotocol/conformance/blob/96a6f9478b7f2e125cf0360a213383cf57533893/requirements/2026-07-28.yaml)

## Measurements

- Time to first successful call starts before creating an enabled Server and ends after the first modern direct client returns and the harness verifies the payload. It includes activation, control polling, connect, discovery and execution. Warm connection samples for the other route/revision pairs have their own clock starting at connect.
- Time to diagnose is the elapsed time around a control request for a seeded fault. It measures report retrieval from the harness. Human time to identify or act on a fault and any first-byte or upstream timing split are unmeasured.
- A remedy is actionable when it identifies the seeded cause and the stated correction restores discovery and a verified tool call. An unchanged failure is checked twice to measure repeatability, then checked again after the correction to detect recurrence.
- Unknown observations and skipped prerequisites are outside the pass count. Sample sizes describe this synthetic run, with no production performance target or savings estimate.

### Baseline

Recorded 2026-11-29 on `c624327571b102b7fdf18ff7a126a13b460e1455`, macOS arm64, Python 3.15.2, MCP SDK 2.3.0 and FastMCP 4.2.4. The npx fixture used npx 12.2.2 and Node 26.13.1. The uvx fixture used uv 0.13.9.

| Runner or upstream transport | First call, cold direct (ms) | Warm direct handshake (ms) | Warm group sessionless (ms) | Warm group handshake (ms) | Seeded configuration diagnosis, twice (ms) |
| --- | ---: | ---: | ---: | ---: | ---: |
| command | 1888.1 | 63.9 | 70.5 | 93.6 | 9.8, 11.9 |
| npx | 3805.6 | 91.9 | 112.6 | 122.3 | 8.6, 10.2 |
| uvx | 3688.3 | 57.7 | 78.4 | 154.7 | 7.6, 5.3 |
| remote-http | 2810.3 | 149.6 | 174.5 | 373.1 | 13.0, 9.0 |
| remote-sse | 1309.5 | 59.7 | 70.4 | 78.4 | 2.5, 2.4 |
| openapi | 1491.1 | 26.7 | 34.2 | 47.6 | 3.4, 3.7 |
| graphql | 1134.0 | 29.0 | 34.9 | 42.9 | 2.6, 2.4 |

The run verified **7/7 cold direct calls** (median **1,888.1 ms**) and **21/21 warm calls**. Both diagnostic revisions listed the expected tools in all seven group runs. The seeded configuration failure repeated on **7/7** unchanged rechecks. A separate failed Setup script yielded `server_failed` in **6.9 ms**. The owning Member found the marker in the control MCP tool and resource, the other Member was refused, and the diagnostic report excluded the marker.

**15/15** timed diagnoses had an actionable remedy (median **6.9 ms**). All **8/8** immediate post-remedy checks passed with verified discovery and a tool result. There were **0** missing timings among attempted samples and **1** expected unknown observation, the gateway's anonymous probe of a bearer-protected group. An independent SDK call with the scoped group token returned the expected tool result.

Docker skipped in this combined run because no local image was supplied. The baseline skipped the official referee. Off-device ingress, interactive vendor clients, real OAuth accounts, and human diagnosis times remain pending. Focused repository tests cover stale/idle dispatch, group timeout, malformed/unsupported protocol, wrong scope/audience, wake authority, control MCP log ownership, and rendered export and credential labels. Those tests use controlled fixtures and are excluded from the timing counts.
