# Check a contract before publication

Install the SDK wheel or npm tarball in an empty author project. Both installations expose the offline command `mcpe-recipe compat`. Each uses its native runtime. Copy the baseline descriptor and fixtures from the independent consumer version you support. Keep those files pinned when you change the candidate.

```sh
mcpe-recipe compat formatter-v1.json formatter-additive.json --fixtures prior-consumer.json
mcpe-recipe compat formatter-v1.json formatter-additive.json --reverse
```

The first command checks an older consumer against the candidate provider. Requests flow from the consumer to the provider and responses flow back. `--reverse` checks a candidate consumer against an older provider. A field added to a request can work in the first direction while requiring negotiation before the candidate sends it to a provider with a closed input schema. A declared method is a requirement in the consumer direction. For optional workflow steps, a Python preview handler can call `read.has_step("org.words/upper")` and a TypeScript handler can call `read.hasStep("org.words/upper")`. These helpers report the same qualified, granted steps available in the editor. Missing availability metadata defaults to an empty set. The builder can select a supported fallback before publication.

Each command writes a JSON report with `status`, method and field findings, corrective actions and `fixturesPassed`. Exit 0 means compatible for the checked direction, 1 identifies an incompatible change, and 2 requires review. Both distributions include the [baseline, candidate and archived consumer trace](mcpe_recipe/compatibility/). Find them under `node_modules/@mcpelevator/recipe/mcpe_recipe/compatibility/` or via `importlib.resources.files("mcpe_recipe").joinpath("compatibility")` in the installed Python environment.

## Descriptor and archive formats

A single object schema, including the shipped `mcpe_recipe/contract.json`, describes request values. To check both directions of a call, use a descriptor with a string `contract` identity and a `methods` map. Each method supplies `request` and `response` schemas and can declare the integer `errors` a consumer handles or a provider returns. The method key is the operation name in the report. Keep existing error codes understood by older consumers. Adding a method leaves an older consumer's calls available.

```json
{
  "contract": "org.words/formatter@1",
  "methods": {
    "format": {
      "request": {
        "type": "object",
        "properties": {"value": {"type": "string"}},
        "required": ["value"],
        "additionalProperties": false
      },
      "response": {"type": "string"},
      "errors": []
    }
  }
}
```

For a method descriptor, a fixture file is a nonempty JSON array of synthetic archived calls. Each entry names a method and provides a request, a response, an error code, or a request with one outcome. The checker replays the supplied values against both descriptors. Result values and undeclared input field names stay out of diagnostics. The installed SDK's worker test and the live qualification below exercise executable behavior.

The comparison covers closed and open objects, field presence, scalar wire types, and method/error availability. Omission and JSON null are distinct. A changed default needs review. Portable integers lie between −9007199254740991 and 9007199254740991 inclusive. Input documents are bounded at 1 MiB each. References remain offline and require review, including unchanged references to external definitions. Complex constraints, changes to regex patterns and schema-valued extra properties require review. Fixture replay also reports review when a constraint exceeds its validator's subset. Resolve the flagged operation and field with the other author before relying on the change.

## Qualification on 2026-11-29

The independent builder and formatter fixtures use the historical workflow-capable SDK at `c313bc4287e3a9e17947b58663f6fa0bbc8cf657` and the candidate source. Both SDK manifests identify the local artifacts as 0.1.0. The Git revision identifies the historical bytes. The older builder pins formatter package version 1.0.0 exactly. The additive provider fixture keeps that package version while changing its bytes and receiving a fresh digest approval. This matrix uses local distribution builds.

| Consumer and provider | Languages | Observed public result |
| --- | --- | --- |
| Historical builder, newer provider with an added step | Python → TypeScript and TypeScript → Python | The approved and published formatter returned `Archive report` to a stock MCP client. |
| Current consumer, historical provider | Python → TypeScript and TypeScript → Python | The packed builder saw the optional upper step was unavailable and selected the format step. The published tool returned `Fallback report`. |
| Historical builder, deliberately incompatible provider | TypeScript → Python | Initialization refused the required worker protocol and identified the package, step and SDK remedy. |
| Historical builder, deliberately incompatible result | Python → TypeScript | The tool reported the declared output type and package without returning the worker's result or caller's input. |

Run the two focused files from `backend/` with `PYTHONPATH=tests:. .venv/bin/python -m pytest -p conftest -q sdk/tests/compatibility`. The peer test builds each revision's artifacts offline, installs them in separate external projects, approves the packed bundles, previews and commits through the control API, and invokes the published Server through MCP stdio. The [previous-host qualification](tests/blueprints/compatible-hosts.sh) covers the other axis, using current SDK artifacts with older gateways.

## Reproducible worker packages

The bundled adapter is part of the package SHA-256. A YAML descriptor or blueprint manifest selects the original worker adapter by default. An `exposure.controller@1` contribution that declares `continuationVersion: 1` selects the continuation-aware adapter. Both Python and TypeScript follow this rule. Treat the exact bytes of each published adapter as immutable. Introduce a separate adapter for a new opt-in contract so upgrading the gateway can reproduce previously reviewed packages.
