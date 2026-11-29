# Plugin overhead and packed SDK qualification

A plain command Server and an approved Workflow Builder Server each expose one bearer-protected formatter. Both trim the same text and add the same prefix. The published workflow calls the independently packed TypeScript formatter, checks its approval and starts a worker for each invocation. The fixture checks the result and an anonymous HTTP 401 on both routes.

## Run

From the repository root, use the locked backend dev environment, uv, npm and a Node binary that supports `--input-type=module-typescript`. The existing qualification gateway uses loopback bridge ports 23960–23979 and disposable storage. Building the author packages uses the SDK's offline installation fixture.

```sh
uv sync --project backend --extra dev --frozen
backend/.venv/bin/python scripts/qualify-plugin-overhead.py --rounds 5 --calls 8
backend/.venv/bin/python scripts/qualify-plugin-overhead.py --counts --calls 12
SDK_PYTHON=3.10 backend/.venv/bin/python scripts/qualify-plugin-overhead.py --packs-only
```

Use `--rounds 2 --calls 2` for a smoke run. Each round alternates target order, starts each Server from stopped, and polls until the supervisor reports it running. The activation clock includes that scheduling and polling interval. After discovery and two warm-up calls, the client times serial calls through its established loopback Streamable HTTP session (MCP 2026-07-28). Output gives sample counts, individual milliseconds, median and nearest-rank p95. Package installation, preview and commit precede measurement.

## Measurements and proposed budget

Recorded 2026-11-29 on macOS arm64, Apple M4, with Python 3.15.2, FastMCP 4.2.4, MCP SDK 2.3.0 and Node 26.13.1. Each cell gives plain / approved. Sample sizes are per Server.

| Gateway revision | Starts / calls | Median activation (s) | Median call (ms) | P95 call (ms) | Additional p95 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: |
| dcd7497 | 5 / 40 | 2.010 / 2.550 | 6.43 / 133.56 | 7.24 / 154.24 | 147.00 |
| fa8fba4 | 3 / 24 | 1.870 / 2.497 | 4.99 / 135.98 | 5.42 / 151.65 | 146.23 |
| Candidate smoke on fa8fba4 | 2 / 4 | 2.475 / 2.744 | 7.50 / 179.40 | 8.74 / 230.79 | 222.04 |

The first two runs polled readiness every 50 ms. The candidate reuses the repository's 100 ms poll. Run-to-run variance is high. With four calls p95 is the maximum, and the smoke exceeded the proposed additional-call allowance. None of these runs estimates performance under concurrent load.

**Proposed for maintainer review** on a comparable runner: plain-call p95 at most 12 ms, additional approved-call p95 at most 180 ms, and additional median activation at most 1.0 s. These are suggestions for a paired rerun. Maintainer acceptance is pending. The fixture prints timings without enforcing thresholds.

## Per-call accounting

`--counts` uses a separate disposable CPython 3.12+ interpreter with the gateway's dependencies. Its startup hook observes SQLite statement verbs and outgoing private worker frames in gateway, bridge and Python runtime processes, including isolated workers. Each measured call has its own window. A real token creation must produce an INSERT. Each approved call must send initialize, workflow.invoke and shutdown. A plain call must observe SQL reads, zero private RPCs and zero writes. An overlapping background flush can make a window inconclusive; the check conservatively fails and prints the observed counts. Buffered persistence outside a call remains expected.

The two recorded probes completed 12 and 6 plain calls with 72 and 36 SELECTs respectively, zero writes and zero private frames. Both positive controls passed. The candidate smoke repeated this with three calls per target and 18 plain SELECTs.

## Packed worker compatibility

`--packs-only` reads metadata from the installed wheel and npm tarball. It packs and runs the example formatter in each language, checks its negotiated `blueprint/1` version and exact result, and sends shutdown. Set `SDK_PYTHON` to the installed authoring interpreter and put the Node binary to check first on PATH. The gateway interpreter remains independent.

The 0.1.0 wheel declares Python ≥3.10. Python 3.10.22 passed. Selecting 3.9.6 refused installation with the declared lower bound. The npm package declares no Node engine range. Its packed worker passed on 22.20.0, 24.22.1 and 26.13.1. These results cover locally built distribution artifacts. Older host release compatibility remains under #365. [SDK packaging and binding checks](../backend/sdk/README.md)

The standard-image setup evidence remains with #373. On the ARM64 candidate, automated owner-role runs verified the OS vault, read the synthetic list through two serving processes separated by restart, and logged out on both the attached desktop and private dashboard viewer. The viewer also reconnected. Human-operated and native Unraid runs remain unverified. [Existing image smoke fixture](../backend/tests/account_setup_fixtures/viewer_smoke.py)
