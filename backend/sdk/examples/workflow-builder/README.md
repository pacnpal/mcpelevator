# Workflow Builder and Text Formatter

These two projects have distinct authors, manifests, worker processes and approval digests. Install the wheel and npm tarball using the [SDK installation instructions](../../README.md). Either language can supply the builder or the formatter.

From the examples directory, set `PLUGIN_DIR` to the gateway plugin mount and `TS_CLI` and `PY_CLI` to the installed npm and Python CLI paths. Pack one worker from each project.

```sh
mkdir -p "$PLUGIN_DIR/org.words" "$PLUGIN_DIR/org.flows"
"$TS_CLI" pack-blueprint text-formatter/manifest.json text-formatter/plugin.mts > "$PLUGIN_DIR/org.words/formatters.json"
"$PY_CLI" pack-blueprint workflow-builder/manifest.json workflow-builder/plugin.py > "$PLUGIN_DIR/org.flows/workflow-builder.json"
```

To reverse their roles, use the Python formatter and TypeScript builder files with their corresponding CLIs.

In **Instance → Plugins**, approve the formatter first. Then approve the builder's exact provider dependency, publication grant and qualified step invocation grant. In **Add a server → Workflow Builder**, enter a title and add a step. Choose its input, formatter and prefix. Preview the graph and create the Server. Enable it and connect a stock MCP client with a token scoped to the Server. Calling `run_workflow` with `{"text":"  minutes "}` and a single formatter with prefix `Reviewed ` returns `Reviewed minutes`.

## Step contract

A `workflow.step@1` contribution declares a local ID and scalar `input` and `output` types. The host accepts strings, portable integers and booleans. Export an author function named `invoke` taking the qualified step ID and an object containing `value` and the configured `prefix`. Return the declared scalar. The Python adapter calls the function directly and the TypeScript adapter awaits it. Workers run with the OS identity of the gateway, in the same trust model as executable blueprints.

A builder declares the provider package in `requires` and requests `workflow.invoke:<namespace>/<step-id>`. Its published graph contains up to 32 nodes. Each node has an ID, qualified step, prefix and a source node ID. An empty source takes the MCP tool's string input. Preview checks edge types, rejects repeated node IDs and cycles, and bounds depth at eight nodes and fan-out at four children per input. The tool runs dependencies before consumers and joins leaf outputs in node ID order with newlines. Integers must be within the JavaScript safe integer range. Each string value is limited to 32,768 characters.

The host rechecks the Server revision and package approvals before each step. Providers receive the selected step's input and prefix through a private worker channel. Disabling or replacing an approved package stops subsequent invocations. Reopen the Server's Edit page to inspect its saved graph and unavailable steps.
