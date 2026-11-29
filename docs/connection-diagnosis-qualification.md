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

The pinned CI job runs the ordinary selection below. To reproduce, point `MCP_REFEREE` at a checkout of the pinned commit with `dist/index.js` built from its lockfile. Run from the repository root.

```sh
backend/.venv/bin/python scripts/qualify-mcp-referee.py --plan
backend/.venv/bin/python scripts/qualify-mcp-referee.py --run
```

The plan lists **every required ID** for each role and revision, including unselected IDs. It emits the exact routes for each selection and reports unscored IDs with their reasons. Use `--case REVISION ROLE SCENARIO TARGET` to run one route at a time.

```sh
backend/.venv/bin/python scripts/qualify-mcp-referee.py --case 2026-07-28 server tools-call-error direct
backend/.venv/bin/python scripts/qualify-mcp-referee.py --case 2026-07-28 client request-metadata remote-bridge
```

A client case starts a real remote Server pointed at the pinned loopback referee. A passing verdict requires the referee to exit successfully and the scenario's named success checks to pass. The tool-call cases verify sum 5 upstream and exact text or `isError: true` with the expected synthetic error on the serving side.

| Revision | Gateway role | Required IDs | Selected IDs and routes | Required IDs outside selection |
| --- | --- | ---: | --- | ---: |
| 2025-11-25 | Server | 30 | `server-initialize`, `tools-list`, `ping` direct and grouped. `tools-call-simple-text`, `tools-call-error` direct. | 25 |
| 2025-11-25 | Client | 18 | `initialize`, `tools_call` through the remote bridge. | 16 |
| 2026-07-28 | Server | 37 | `tools-list` direct and grouped. `tools-call-simple-text`, `tools-call-error` direct. | 34 |
| 2026-07-28 | Client | 32 | `tools_call`, `request-metadata` through the remote bridge. | 30 |

The original #414 selection passed **9/9 route runs in one invocation** on the integrated fixture and in its hosted qualification job. The earlier baseline had passed 8/9 before #411 fixed modern upstream readiness. Seven subsequent individual runs passed on gateway base `5dfb084b`. They cover both handshake `ping` routes, both revisions of each direct tool-result scenario, and modern upstream `request-metadata`. The remote metadata case passed all eight referee subchecks, including retry after version rejection. The combined record covers **16 route runs and 12 required revision/role/scenario combinations** across the two selections. The referee tool-result cases hard-code unqualified tool names, so their official coverage is direct. The separate SDK baseline exercises namespaced group tool execution.

#### Applicability of the remaining requirements

“Both” means each pinned revision lists the ID in that role. Prefixes denote matching entries in the emitted plan. Conditional requirements need a peer and caller advertising the relevant capability.

| Role and required IDs | Revision | Applicability and disposition |
| --- | --- | --- |
| Server · `logging-set-level` | 2025 | Requires the legacy logging capability under test. Omitted. |
| Server · `server-stateless`, `caching` | 2026 | Ordinary product probes covered modern discover, identity, optional clientInfo, tools and prompts capability/list agreement, invalid or absent metadata fields, version refusal and header mismatch, on both routes. The composite `server-stateless` scenario also needs dedicated callback, stream and notification fixtures. It remains unselected, with no official pass credit. Caching is untested in this selection. |
| Server · `completion-complete`, `server-sse-multiple-streams`, `dns-rebinding-protection` | Both | Completion-capable peer, transport and gateway Host boundary respectively. Untested by the referee selection. |
| Server · remaining `tools-call-*` | Both, as listed per revision | Requires the named tool result content or negotiated logging, progress, sampling or elicitation. Omitted. |
| Server · `resources-*`, `prompts-*` | Both, as listed per revision | Applicable to a Server exposing resources, templates, subscriptions or prompts. Omitted in the ordinary tool selection. |
| Server · `elicitation-sep1034-defaults`, `elicitation-sep1330-enums` | 2025 | Requires a downstream client and an upstream tool using elicitation. Untested. |
| Server · `sep-2164-resource-not-found`, `input-required-result-*` | 2026 | Resource-capable peer or modern multi-round exchange. Untested. |
| Client · `elicitation-sep1034-client-defaults`, `sse-retry` | 2025 | Upstream elicitation and reconnection. Untested. |
| Client · all required `auth/*` | Both, as listed per revision | Applies to OAuth-enabled remote Servers for the corresponding registration, credential and provider configuration. Outside the anonymous peer profile. Gateway OAuth qualification remains open. |
| Client · `sep-2322-client-request-state`, `http-*-headers`, `json-schema-ref-no-deref` | 2026 | Applicable to negotiated request state, HTTP header behavior and schema processing. Outside the observed metadata case. |

The referee lists 10 unscored entries in 2025 and 20 in 2026. Extensions are optional. Pending and added-after-release entries remain unscored. Authorization-server scenarios are outside the gateway's two roles. The selection gives no full-revision conformance verdict.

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

### Remote outage and retention during serving

`backend/.venv/bin/python scripts/qualify-connection-diagnosis.py --offline-remote` starts an independent Streamable HTTP listener, verifies a direct SDK call, and closes the listener while the bridge stays running. On 2026-11-29, the gateway reported `protocol_failed` on `/s/offline-remote/mcp` and advised inspecting the activation log and upstream endpoint. Restoring the peer at its configured URL yielded `tools_listed` and the SDK received `pong` on the same route. The diagnosis identifies the failed stage. The fixture independently establishes the cause.

From `backend/`, run `PYTHONPATH=.:tests .venv/bin/python ../scripts/bench-direct-outcomes.py --retention`. The Usage API initially showed one confirmed call. After the first SSE body reached the ASGI send boundary, an operator read triggered a sweep eight fixture days later. With the clock returned to its original time the API showed zero hours, proving deletion beyond simple read-window filtering. The peer released the final chunk and Usage then showed one newly confirmed call.

### Paired observer measurements

From `backend/`, use the existing backend environment. Each invocation starts a fresh process and prints a JSON record. Keep the records by pair and mode. The three steady pairs run off/on, on/off and off/on. The held-export and cold-readiness pairs each run off/on.

```sh
for mode in off on on off off on; do
  PYTHONPATH=.:tests .venv/bin/python ../scripts/bench-direct-outcomes.py --observer "$mode"
done
for mode in off on; do
  PYTHONPATH=.:tests .venv/bin/python ../scripts/bench-direct-outcomes.py --observer "$mode" --pressure
done
for mode in off on; do
  .venv/bin/python ../scripts/qualify-connection-diagnosis.py --activation-observer "$mode"
done
```

Each observer process warms ten list/call pairs and flushes before measuring. Every process measures 100 empty `tools/list` replies. Each steady process then measures 100 two-chunk tool calls, and each held-export process measures 300. The off fixture bypasses creation of a direct observation. Both modes retain ordinary proxy and Usage accounting. Discovery and end-to-end clocks enclose the ASGI request. First body is the first nonempty ASGI send. Only the call loop runs with Python allocation tracing. The peak includes the test client and gateway in one process. Process RSS, socket transit and independent upstream execution time are unmeasured.

| Pair, off → on | Discovery p95 ms | First body p95 ms | End-to-end p95 ms | Peak traced KiB | On-mode dropped / served |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 | 2.560 → 1.734 | 3.573 → 3.190 | 4.711 → 4.128 | 415.3 → 440.1 | 0/100 |
| 2 (on ran first) | 2.480 → 2.143 | 4.573 → 3.625 | 6.125 → 4.561 | 415.4 → 438.6 | 0/100 |
| 3 | 2.591 → 4.033 | 4.856 → 6.147 | 6.853 → 8.390 | 416.6 → 438.8 | 0/100 |
| Held-export burst | 1.983 → 3.891 | 4.604 → 4.924 | 5.874 → 6.925 | 483.2 → 559.5 | 44/300 |

Measured on macOS arm64 with Python 3.15.2 on the #335 fixture over base `eac963c9`. Every response delivered the expected bytes in both modes. The observer confirmed 300/300 steady calls. With periodic export held, it confirmed 256/300 and reported the other 44 as dropped. Off-mode has no outcome denominator. The earlier single-run benchmark remains in ADR 0005.

The managed command fixture measures elapsed time from the enable request to the first public Server read reporting `running`, polled every 100 ms. Each of the three Servers starts disabled with a fresh bridge. The subsequent SDK discovery and verified `pong` are outside that interval. Off-mode measured 1,528.8, 1,497.6 and 1,711.1 ms (median 1,528.8). On-mode measured 908.8, 1,371.2 and 1,121.3 ms (median 1,121.3). All six calls returned `pong`. This measures operator-observed cold readiness, including reconciliation and polling. A request held during wake can see a different wait.

### Fixed-fixture regression budget

This budget takes effect when the maintainer merges **Adopt the #335 fixed-fixture regression budget**. It adopts the thresholds proposed in #414 for the fixture and measurement boundaries above. [#414 qualification](https://github.com/pacnpal/mcpelevator/pull/414)

| Check | Limit | Recorded comparison |
| --- | --- | --- |
| Steady latency | At most +2 ms for each discovery, first-body and end-to-end p95 in every steady pair | Largest increases were +1.442 ms discovery, +1.291 ms first body and +1.537 ms end to end |
| Steady traced peak | At most +32 KiB in every steady pair | Largest increase was +24.8 KiB |
| Held-export traced peak | At most +96 KiB | Increase was +76.3 KiB |
| Cold readiness | At most +500 ms in the median of three activations per mode | Median was 1,528.8 ms off and 1,121.3 ms on, a change of −407.5 ms. The largest within-mode spread was 462.4 ms |
| Response delivery | Every run returns all expected fixture replies in both modes | All expected replies arrived, including all six cold-activation `pong` replies |
| Observation accounting | Zero drops across all steady on-mode calls. Under held export, account for all 300 on-mode calls as confirmed or dropped, with at most 44 drops | 300/300 confirmed across the three steady on-mode runs. Under held export, 256 confirmed plus 44 dropped accounted for all 300 responses |

Subtract off from on within the same pair for each reported p95 and `traced_peak_KiB`. For cold readiness, subtract the off median from the on median using the three values in each `activation_ms` array. Confirm the on-mode `reported_attempts` matches `coverage.served` and equals `coverage.confirmed` plus `coverage.dropped`. Use fixture reply assertions for delivery in both modes.

Run the pairs on the same host and Python version under comparable load. For a materially different CPU, OS, Python runtime or runner environment, repeat these fixed samples there and revisit the latency, traced peak and readiness limits against the new paired baseline and observed spread. Preserve the fixture’s response and accounting checks. Production performance objectives and rollout are separate from this budget.

Personal account behavior has separate evidence gates. The anonymous loopback peer exercises transport recovery. Desktop and standard-image headless sign-in belong to #373. Two-owner direct/group reads, logout and transfer belong to #374.
