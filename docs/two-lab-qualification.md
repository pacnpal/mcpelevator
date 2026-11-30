# Two-lab notebook comparison qualification

The fixture gives North and South separate `research.ipynb` files, each with two run durations in mixed units. The independent publishers expose an identically named `review` Skill, their own units guide, and the same local MCP App URI. The gateway serves the publishers directly and through the `labs` group. Each comparison cites the publisher, notebook filename, SHA-256 revision of the source file, and both notebook cell IDs.

See [core MCP qualification](core-mcp-qualification.md) for the supplemental coverage matrix, lookup and scaled-chart measurements, and nested Skill policy checks.

## Reproduce

From the repository root, use the installed backend environment and a host that permits loopback connections.

```sh
backend/.venv/bin/python scripts/qualify-two-labs.py --port 8353
backend/.venv/bin/python scripts/qualify-two-labs.py --port 8353 \
  --jupyter-bin /path/to/datalayer-jupyter-env/bin --hold
```

The fixture creates a temporary gateway and two separately supervised stdio publishers, using bridge ports 26530–26539. The optional notebook peer needs `jupyter-mcp-server` 2.2.6, JupyterLab 4.6.6 and Jupyter Server 2.21.1 installed. Each Jupyter run uses disposable local documents and a new loopback instance. It selects each notebook by path before reading its cells on each route. [Datalayer source revision](https://github.com/datalayer/jupyter-mcp-server/tree/526e80eda814fd8d98ae45ddbfccc765fa7490c6)

With `--hold`, use the group URL and jobs in the final JSON event while the gateway is running. In MCP Inspector 2.17.0, connect via Streamable HTTP, open the Apps tab, select `north_status` or `south_status`, and pass that lab's job ID. Use **Show in s** in North and **Show in ms** in South. Inspector also supports an Apps deep link for browser automation. Stop the fixture with Ctrl-C. Treat the generated job IDs as run-local handles. [Pinned Inspector Apps runbook](https://github.com/modelcontextprotocol/inspector/blob/2069a1a4d8c777360621f4c90c04017012bd5fae/docs/mcp-app-review.md)

For the same job in the pinned Inspector CLI, use:

```sh
inspector --cli --transport http --server-url http://127.0.0.1:8353/g/labs/mcp \
  --method tools/call --tool-name north_status --tool-args-json '{"job":"<north job>"}'
```

## Plain-tools comparison

| Publisher | Notebook cells and original units | Finding | Chart-data body |
| --- | --- | --- | --- |
| North | `north-a` = 450 ms, `north-b` = 0.2 s | 250 ms | 47 bytes |
| South | `south-a` = 0.8 s, `south-b` = 300 ms | 0.5 s | 45 bytes |

Supply `units` and `request_id` to each lab's `compare` tool. Omitting units returns the two choices, and a retry with the same ID returns the original job. A fresh client makes one `status` call to recover that finding, with an optional `resources/read` for its CSV. The CSV represents the two cited inputs in the finding's units. Its byte count excludes the MCP envelope. The interactive path opens the same job with one `status` call and the App resource. Changing units in the chart is local to the view and uses the returned numbers. On November 29, 2026, the protocol run observed one status call per reopened job, 47/45 CSV body bytes, and 2,935 App HTML body bytes per lab. These counts measure CSV and App resource bodies. Token delivery to a model was unmeasured.

The canonical notebook revisions were:

- North `ba3f27685dcdd5cebe7709f57914a8184e10f288ed3018cfcb8f74d9acfd28f8`
- South `75882c7aac3684c18bfa26f8c463346cf12830a03615c898e3ddae7cf4a47068`

## Capability matrix

The observations below are from November 29, 2026 on gateway base `eac963c96c76ad7cba5773a27ce2e3a96750fad3`.

| Capability | Upstream detection | Single-Server forwarding | Group forwarding | Native serving | Operator UI | Observed client behavior |
| --- | --- | --- | --- | --- | --- | --- |
| Skills · SEP-2640 | Verified on the standalone stdio publisher with the installed FastMCP client, `skills/list` and units-file read | Verified `2026-07-28` Streamable HTTP, `/s/north/mcp` and `/s/south/mcp`, list/get and guide bytes | Verified `2026-07-28` Streamable HTTP, `/g/labs/mcp`, both `review` entries and their guides | Outside scope | Outside scope | Direct native Claude Code 2.1.332 pilot on November 29, 2026 used a separate stdio publisher through a direct Streamable HTTP route. An interactive signed-in Sonnet session also listed both entries in the grouped pilot on the pinned gateway and read the North Skill after invocation. A weekly usage limit prevented the model comparison. The native-client wire revision was unrecorded. |
| Plain tools and resources | Verified on stdio with FastMCP 4.2.4 / MCP SDK 2.3.0 for explicit units, reconnect, cell citations and CSV bytes | Verified `2025-11-25` Streamable HTTP, `/s/north/mcp` and `/s/south/mcp`, same receipts and CSVs | Verified `2025-11-25` Streamable HTTP, `/g/labs/mcp`, choices, retry and reopening after member reorder | Outside scope | Outside scope | FastMCP 4.2.4 / MCP SDK 2.3.0 reopened both jobs after retry in a fresh Streamable HTTP client. Inspector CLI 2.17.0 independently reopened both of those jobs on `/g/labs/mcp` and returned text, the structured cell citations and a CSV resource link. |
| MCP Apps · `2026-01-26` | Verified stdio `tools/list` metadata and `resources/read` MIME type for the App | Verified on both direct routes via `2025-11-25` Streamable HTTP | Verified both member-bound App resources on `/g/labs/mcp` via `2025-11-25` Streamable HTTP | Outside scope | Outside scope | Inspector 2.17.0 in Chromium rendered both jobs at `/g/labs/mcp`, with `2025-11-25` observed on its Streamable HTTP tool and resource requests. North switched from 250 ms to 0.25 s, and South switched from 0.5 s to 500 ms. Both charts retained the source cell IDs and notebook revision. An earlier South attempt left the Apps panel blank. Reopening on the corrected host run rendered the chart. |
| Datalayer notebook integration | Verified Datalayer 2.2.6 over stdio attached to JupyterLab 4.6.6 | Verified `2025-11-25` Streamable HTTP, `/s/notebook-peer/mcp`, both notebooks | Verified `2025-11-25` Streamable HTTP, `/g/notebooks/mcp`, both notebooks | Outside scope | Outside scope | `use_notebook` selected `north/research.ipynb` and `south/research.ipynb` separately. The detailed `read_notebook` returned both expected markdown sources in order on both routes. The notebook IDs and revision in the findings came from the underlying fixture files. Datalayer supplied cell indexes and text. |

## Evidence gates

The following evidence gates come from the gateway interoperability spec. [#334](https://github.com/pacnpal/mcpelevator/issues/334)

| Surface | Evidence required |
| --- | --- |
| Enterprise Managed Auth | Issuer, workspace and audience binding, plus per-user access through artifact reads |
| File Uploads | A released client transferring a selected workbook with caller, destination and expiry binding and a separate scoped-artifact fallback |
| Standard Events | A recorded client reconnect and deduplication run, plus an observed polling fallback and explicit unavailable history |
| Vendor-specific profiles | Separate dated runs by surface, including eligible hosted Claude, Claude Code Channels or Code Mode, and the Messages API connector. Native `claude -p` and Agent SDK Skills remain outside the documented interactive support. |
| Tasks, elicitation and guarded edits | Separate extension and authorization evidence for task continuations, decline or cancellation, and conditional notebook writes. This fixture observes read-only status polls. |

The fixture uses synthetic data and a loopback gateway. Shared deployments, real enterprise identities, notebook execution, edits, off-device ingress and compatibility outside the routes and operations in the matrix remain outside these observations.

## Published Procedure rehearsal

North author and South author are separate synthetic members with their own Notebook Studio workspaces containing the same two `research.ipynb` files used above. Each owner reviews a workspace binding when publishing their Procedure and mints a credential scoped to their own published Server. A reader uses a separate, admin-issued Group-only bearer. The published Server reads its selected cells live and invokes the pinned TypeScript lab step. The two independent publishers and the Datalayer peer remain separate ways to inspect the canonical inputs.

```sh
backend/.venv/bin/python scripts/qualify-two-labs.py --published
backend/.venv/bin/python scripts/qualify-two-labs.py --published --port 18778 --hold
```

The second command keeps the protected Group available after rehearsal. Connect Inspector to the URL in the `inspector-ready` event and use the disposable bearer from its private credential file. In the Apps tab, select `north-procedure_compare_runs` or `south-procedure_compare_runs` and enter that tool's argument object from the same event. Those arguments answer the lab's units question and identify the publication and notebook revisions that issued it. Stop the fixture with Ctrl-C to discard the gateway and credential.

### Recorded November 29, 2026

For “Which run took longer, and by how much?”, the reader selected the lab's tool on `/g/published-labs/mcp` using MCP SDK 2.3.0. It called with `{}` to receive the units question, then supplied `units` and `answer_for`. With each owner's Server-scoped token, the SDK also verified both direct routes and reopened the exact source texts and CSV. The Group reader's token received HTTP 403 on both direct routes. The plain SDK and Inspector used Streamable HTTP `2025-11-25`.

| Lab | Answer | Cited durations | Source / CSV / App body bytes |
| --- | --- | --- | --- |
| North | Run A took 250 ms longer | `north-a` at 450 ms, `north-b` at 200 ms | 212 / 47 / 2,935 |
| South | Run A took 0.5 s longer | `south-a` at 0.8 s, `south-b` at 0.3 s | 212 / 45 / 2,935 |

Inspector 2.17.0 rendered the published charts over that Group, including restored South. The North display changed to 0.25 s and the South display changed to 500 ms. The browser observed the exact tool arguments, the two cell labels and a revision-bound source link for each chart. Both charts retained the same notebook SHA-256 as the corresponding SDK result. The SDK fetched and verified the source bodies.

The tools-plus-Skill run used FastMCP 4.2.4 with Skills on MCP `2026-07-28`. It made one list call and one get call, selected the same-named `run-comparison` Skill by its originating member, and read its 400-byte `SKILL.md` and its `units.txt` (26 bytes North, 25 bytes South). One explicit comparison call then produced the same numeric answer and citations. The tools-only run used two comparison calls and fetched the source, CSV and App body once each. Both comparison paths used zero status polls. Byte counts exclude MCP envelopes. This measures the client interaction, with no model-generated answer or token measurement.

South's wrong-units candidate replaced the seconds step with the milliseconds step. With the same `{"units":"s"}` case input and the same notebook revision and cells, the candidate returned 500 ms. The required case failed at `/structuredContent/units` on direct and Group routes. Commit returned HTTP 409 and active South continued serving 0.5 s. A separately reviewed revision passed and was activated. An explicit restore of the original definition then passed and returned 0.5 s on both routes. Revision history retained the original (`gCStkXAm…`), the reviewed revision (`gvFMqKXS…`), and the restored revision (`_3USSvp7…`). The rejected fixture (`a9a60d73…`) stayed outside active history. These prefixes are specific to the disposable run.

The focused stdio regression also observed a negotiated elicitation callback and checked that an ordinary answer and source link become unavailable after the native file changes. The published HTTP measurements above follow the ordinary-call fallback. The independent Datalayer evidence remains the run in the capability matrix. The published example reads selected cells without executing a notebook and retains the separate guarded edit handoff.

## Notebook revision observation

An ordinary MCP client can call `check_notebook_revision` on a published notebook comparison. Supply `since_revision` with the SHA-256 returned by a previous call or citation. `unchanged` means the current digest matches. `history_unavailable` returns the current digest when the previous revision cannot be reopened.

Set `MCPE_EXPERIMENTAL_NOTEBOOK_EVENTS_SERVER` to one published comparison Server's slug to enable the SEP-3415 experiment. Authorized bearer clients can discover `notebook.revised` on modern Streamable HTTP through that Server or a Group that currently mounts it. Poll and push return the observed revision digest. The gateway coalesces source reads and samples at most once per second. Each receipt delivery rechecks the reader's access and the mounted activation. Replay holds at most 32 occurrences per credential, route, and activation, with up to 16 such histories in gateway memory. A gap sets `truncated: true`. The experiment samples the live notebook and may miss intermediate edits between reads. A subsequent write still follows its normal authorization and revision checks.
