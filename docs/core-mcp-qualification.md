# Core MCP qualification

This supplements the [two-lab qualification](two-lab-qualification.md) for [#334](https://github.com/pacnpal/mcpelevator/issues/334) and [#336](https://github.com/pacnpal/mcpelevator/issues/336). The November 29, 2026 lookup and chart measurements use gateway revision [`fa8fba4`](https://github.com/pacnpal/mcpelevator/commit/fa8fba416e00e2556f38368cea48dd4a927970c2). The core probes were repeated on [`a562a3f`](https://github.com/pacnpal/mcpelevator/commit/a562a3ffc7668e34251765243b1e1c9271219e10), which includes [#419](https://github.com/pacnpal/mcpelevator/pull/419). Both runs used FastMCP 4.2.4 and MCP SDK 2.3.0 with a fresh loopback gateway and two supervised synthetic stdio publishers. The core direct route is `/s/north/mcp` and the core group route is `/g/labs/mcp`.

## Capability matrix

**Both eras** means `2025-11-25` and `2026-07-28` over Streamable HTTP on the routes above. Earlier child-ticket observations are identified where used. Operator UI evidence is from those earlier runs.

| Capability | Upstream detection | Direct forwarding | Group forwarding | Native serving | Operator UI | Observed client behavior |
| --- | --- | --- | --- | --- | --- | --- |
| Tools and mixed results | Legacy stdio SDK control received text, PNG and structured status. | Both eras returned all three forms and exact PNG bytes. | Both eras returned all three forms and exact PNG bytes. The legacy client also called the ordinary lookup and reopened both comparisons. | Legacy `/api/mcp` listed and called `list_servers`. | [#349](https://github.com/pacnpal/mcpelevator/issues/349) exercised ordered mixed output and bounded static preview in Playground. | FastMCP checked result order, image bytes and structured data. |
| Resources and templates | Legacy stdio control listed a resource and a template and read both resources. The publisher advertised no subscriptions. | Both eras listed and read the literal resource and expanded template. Neither advertised subscriptions for this publisher. | Both eras listed and read the namespaced resource and expanded template. The legacy client also followed both SVG links. | Legacy `/api/mcp` read the built-in server inventory resource. Modern group membership notifications are covered below. | [#348](https://github.com/pacnpal/mcpelevator/issues/348) opened the exact same-title paper passage in Chromium. #349 covered stale revision and the separate current-notebook action. | FastMCP verified text and bytes. Datalayer notebook reads are recorded in the [two-lab qualification](two-lab-qualification.md). End-to-end per-resource update delivery is unexercised here. |
| Prompts, completion and instructions | Legacy stdio control listed and retrieved the prompt, received instructions, and completed prefix `A` to `A2`. | Prompt list/get and publisher instructions passed in both eras. Completion was unadvertised and returned `-32601` in both. | Namespaced prompt list/get passed in both eras. No group instructions were present. Completion was unadvertised and returned `-32601` in both. | Legacy `/api/mcp` listed and returned `diagnose_server`. Native completion unexercised. | #348 exercised prompts-only discovery. Completion and instruction presentation unexercised. | The FastMCP fixture distinguishes prompt retrieval from completion. |
| Progress, logs and list changes | Legacy stdio control received one progress update and one matching log. | One progress update arrived in each era. Logging was advertised, but the fixture log did not reach the caller with default stdio options. Modern direct list changes were unadvertised for this fixture. | Same progress and default log results. A live modern subscription received a tool list change after a membership edit. The legacy group test observed tool, resource and prompt list changes in its HTTP fixture. | The modern group generated the topology notification. Per-resource updates unexercised. | [#341](https://github.com/pacnpal/mcpelevator/issues/341) exercised the separate activation-log snapshot. | A focused modern bridge test with serialized stdio received progress and a log during a roots request. |
| Roots, sampling, cancellation and Tasks | Existing relay fixtures issued synthetic requests. Sampling used a fixed local response. | Focused bridge tests cover modern roots-related progress/logging, capable-caller sampling and in-flight cancellation. The remote Tasks test cancelled one job and left its sibling answerable. | [#352](https://github.com/pacnpal/mcpelevator/issues/352) previously observed two authenticated group owners answering remote Tasks in reverse order. Group roots/sampling unexercised in this supplement. | Native backchannel unexercised. | The [#368](https://github.com/pacnpal/mcpelevator/issues/368) operation-ID review is a separate flow. | SDK and synthetic handler evidence. The supported interactive comparison with elicitation remains pending. |
| Skills and tool policy | Two stdio publishers exposed identical nested Skill names with different supporting-file content. | Modern list/get and both reads passed. The legacy caller could neither discover nor call the North tool referenced by the Skill. | Modern list/get and both members' reads passed. The legacy caller was refused on North. The unbound South tool ran. | [#357](https://github.com/pacnpal/mcpelevator/issues/357) exercised published Skills and ordinary resource reads. | [#350](https://github.com/pacnpal/mcpelevator/issues/350) exercised manifest integrity, content-bound approval and dynamic preview. | FastMCP checked exact 19-byte guides, declared sizes and digests. Older Claude observations are recorded separately below. |
| Apps and plain fallback | See the App MIME and view binding in [#353](two-lab-qualification.md). | #353 read both direct App resources and CSVs. | #353 recorded native Inspector charts and the plain group client recovering the same cited jobs. | Gateway-hosted rendering unexercised. | #349 provides static previews and scoped downloads. | Inspector 2.17.0 rendered both canonical charts on the group route at core `2025-11-25` and Apps `2026-01-26`. The Inspector CLI opened both jobs. See the [dated client records](two-lab-qualification.md#capability-matrix). |
| Notebook and map App source reads | [#418](https://github.com/pacnpal/mcpelevator/pull/418) supplied independent stdio publishers for an `.ipynb` and a SQLite-backed map that returns GeoJSON. | #418 exercised scoped reads of both source locators with the SDK. | With the [#419 fix](https://github.com/pacnpal/mcpelevator/pull/419), Inspector followed each App's source locator on `/g/artifacts/mcp`. | Gateway-native App source serving unexercised. | #418 exercised the authorized Playground artifact handles separately. | Inspector 2.17.0 in Chromium retrieved the map GeoJSON `FeatureCollection` and the notebook source containing `water_level = 2.4`. Selecting Pier displayed 37.8°, −122.4°. |

## Lookup and comparison costs

The three paired samples used fresh legacy clients over `/g/labs/mcp` with the gateway and publishers already running. The comparison submitted an explicit-units request for each lab and reopened both jobs on a fresh connection. The findings were 250 ms with `north-a` and `north-b`, and 0.5 s with `south-a` and `south-b`.

| Operation | Sessions | Tool calls | Status polls included | Serialized result bytes | Median elapsed |
| --- | ---: | ---: | ---: | ---: | ---: |
| Availability lookup | 1 | 1 | 0 | 178 | 47.139 ms |
| Submit and reopen two cited comparisons | 2 | 4 | 2 | 1,676 | 120.447 ms |

Bytes count UTF-8 SDK result objects, excluding HTTP and JSON-RPC envelopes. The comparison includes both receipts and both findings. Optional chart reads are separate. Elapsed time includes client setup and close. Lookup samples were 47.139, 45.127 and 98.534 ms. Comparison samples were 120.447, 134.197 and 119.542 ms. The repository command reproduced both call and byte counts in another three-pair run. Its medians were 99.086 ms for lookup and 361.226 ms for comparison. These are small loopback samples. Human time and model tokens were unmeasured.

The scaled chart probe returned a **329-byte** initial result for either SVG, with the same finding and a scoped link. The publisher recorded **zero** chart reads before the links were followed. Following each link fetched one SVG body. The 32-point body was **327 bytes** and the 8,192-point body was **63,757 bytes**.

## Nested Skills and policy

Each lab published a `procedures/field-check/SKILL.md` containing the relative link `guides/units.txt` and a reference to `export_draft`. The modern direct client checked North's files. The modern group client checked both labs' distinct roots, relative guide paths, exact bytes, sizes and SHA-256 digests.

A disposable declarative policy was approved and bound only to North through the control API. The legacy direct and group callers could neither discover nor invoke North's referenced tool. Its dispatch marker stayed absent and its ordinary lookup remained usable. Calling the same unbound South tool in the group wrote only South's marker.

## Grouped stdio source reads in Inspector

An earlier grouped Inspector attempt hit an intermittent stdio error when overlapping connections used different session options. The South chart panel was blank in that attempt. Subsequent sequential runs rendered both charts. [Two-lab client record](two-lab-qualification.md#capability-matrix)

[#419](https://github.com/pacnpal/mcpelevator/pull/419) corrected the conflicting connection options by using the existing proxy client factory for Skills requests. Its regression overlaps a Skills listing and a resource read through the direct bridge against a real stdio peer.

Inspector 2.17.0 in Chromium verified the merged correction on `/g/artifacts/mcp`. Both rendered Apps used **Read native source** on the synthetic loopback gateway. The map returned a GeoJSON `FeatureCollection` and selecting Pier displayed 37.8°, −122.4°. The notebook reopened `water.ipynb` and returned the cell containing `water_level = 2.4`. The scoped-token checks were a separate SDK run. [Merged fix and verification](https://github.com/pacnpal/mcpelevator/pull/419)

## Reproduce

From the repository root, using the installed backend environment on a host that permits loopback sockets:

```sh
backend/.venv/bin/python scripts/qualify-two-labs.py --core-evidence
```

The command extends the same synthetic publishers used by [#353](two-lab-qualification.md#reproduce). It reports route and protocol per observation and uses a temporary gateway database. Timings will vary. Completion absence is reported as `-32601` when the capability was unadvertised.

The following existing focused checks supply the relay, legacy notification and overlapping stdio evidence. Run them from `backend/`.

```sh
.venv/bin/python -m pytest -q \
  tests/test_groups.py::test_membership_change_announces_list_changed_to_handshake_sessions \
  tests/test_bridge_host.py::test_stdio_progress_and_logs_reach_a_modern_caller \
  tests/test_bridge_host.py::test_serialized_stdio_forwards_sampling_only_to_a_capable_modern_caller \
  tests/test_bridge_host.py::test_serialized_stdio_request_cancelled_mid_call_reaches_no_one \
  tests/test_notebook_tasks.py::test_cancelling_an_unanswered_job_leaves_its_sibling_answerable \
  tests/test_live_skills.py::test_skill_listing_and_resource_read_can_overlap
```

For the Inspector source-read check, follow the [artifact view build instructions](../backend/sdk/examples/artifact-view/README.md#run-the-examples), then start the existing fixture from the repository root:

```sh
backend/.venv/bin/python scripts/qualify-artifact-examples.py --hold
```

Connect Inspector 2.17.0 to the printed `/g/artifacts/mcp` URL and open the notebook and map previews in its Apps tab. Use **Read native source** in each App. The expected results are the notebook cell text and GeoJSON described above.

## Separate qualification limits

- **Claude Code weekly quota.** On November 29, the interactive Claude Code 2.1.332 Sonnet session observed direct Skills listing and a resource read on invocation. The grouped session listed both Skills and fetched North's `SKILL.md`. The weekly limit stopped the model turn. Supporting-guide reads and the native cited comparison were unobserved. This supplement used no Claude session. [Dated client records](two-lab-qualification.md#capability-matrix)
- **Release coverage.** The matrix records selected routes and operations. Applicable pinned conformance, the protected and published workflow rehearsal, and gated extensions retain their existing evidence requirements. [Connection qualification](connection-diagnosis-qualification.md) · [Two-lab evidence gates](two-lab-qualification.md#evidence-gates)
