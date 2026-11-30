# Publish a headline-style workflow

Three projects ship independently. The contract package is a ready-to-mount JSON file and runs no worker. `org.editors/headlines` declares the versioned `org.editors/headline@1` contract. Its `caption` operation takes a string named `headline` and returns a string. The newsroom's TypeScript style package requires that exact contract package version. The press desk's Python blueprint requires the style package, consumes the contract, and requests permission to invoke its sentence-case implementation. The uppercase implementation stays out of the editor and the author's discovery results.

Install the SDK wheel and npm tarball in clean author projects as described in the [SDK guide](../../README.md). From the examples directory, set `PY_CLI` and `TS_CLI` to the absolute paths of the installed executables and `PLUGIN_DIR` to the gateway's plugin mount. The descriptor uses the same request/response format as the [compatibility checker](../../COMPATIBILITY.md). Generate the request and result types from the installed author’s manifest. Both providers import these types during type checking.

```sh
"$TS_CLI" bindings org.news --descriptor headline-contract/manifest.json --operation 'org.editors/headline@1#caption' > headline-style/headline.d.ts
"$PY_CLI" bindings org.news --descriptor headline-contract/manifest.json --operation 'org.editors/headline@1#caption' > headline-style/headline.py
mkdir -p "$PLUGIN_DIR"/{org.editors,org.news,org.press}
cp headline-contract/manifest.json "$PLUGIN_DIR/org.editors/headlines.json"
"$TS_CLI" pack-blueprint headline-style/manifest.json headline-style/plugin.mts > "$PLUGIN_DIR/org.news/style.json"
"$PY_CLI" pack-blueprint headline-desk/manifest.json headline-desk/plugin.py > "$PLUGIN_DIR/org.press/headline-desk.json"
```

Approve the packages in that order under **Settings → Plugins**. In **Add Server → headline-desk**, enter a title and select `org.news/sentence`, or preview with an empty graph to use the first granted caption provider. Create the Server, enable it, and call `run_workflow` on its endpoint with a Server-scoped credential. Input `{"text":"  morning edition "}` returns `Morning edition`. Enter `Late` in the selected implementation’s **Edition** field to publish `Late: Morning edition`. To reverse the author languages, pack the style project with its Python file and the desk with its TypeScript file.

## Declare another point

Choose a contract ID under the declaring package's namespace ending in a positive major, such as `org.editors/word-count@2`. Each method describes one workflow input using a closed object with one named, required scalar field and one scalar response. The composer accepts strings, booleans and portable integers. The existing graph starts with text and can pass typed results to later operations. The host enforces the descriptor on dispatch and on return. A provider contributes its own local ID, the qualified point and method, and requires the declaring package at an exact version. A workflow blueprint lists the points it consumes under `uses`, requires its providers, and requests `workflow.invoke:<provider-namespace>/<implementation-id>` for each permitted implementation.

In either packed SDK, `read.implementations(contract, method)` during preview returns sorted granted implementation IDs. An empty list lets the author choose a fallback. Each provider receives its own qualified step ID and the object declared by the method. The selected packages and descriptor travel through ordinary publication review, pinning and reauthorization. Changing approved package bytes requires the Server owner to review an upgrade.


An implementation may declare a flat `configuration` object schema with named string, boolean and integer fields and a required-field list. The editor renders that schema for the selected implementation. The host checks the values in preview and dispatches them as the provider’s third argument, separately from the exact operation request. A committed node retains the qualified implementation ID and reviewed configuration. Removing a provider makes that step unavailable in Edit.

Operation descriptors use a closed request object with one required named workflow value, an uppercase type title, a scalar response, and no declared worker error codes. Strings are limited to 32,768 characters and integers to the inclusive JavaScript safe range. Arrays, nested object values, optional request fields, and general JSON Schema constraints are outside this workflow interface. Configuration accepts at most 64 named scalar values. Each call uses the established worker deadlines, frame limits and package approvals.

For a nonempty reviewed configuration the host probes the pinned provider's initialize handshake during preview, without invoking the step. Both installed adapters acknowledge `workflow.config@1` when offered. Dispatch requires the same acknowledgment. An older `blueprint/1` provider can still run an unconfigured operation. Repack it before publishing a configured one.

Worker discovery also works when the consuming blueprint omits `editor: "workflow"`. The workflow editor can store implementation settings when its node schema declares `config` as an object with `additionalProperties: true`; the selected implementation supplies the closed set of fields. A legacy node schema without that slot can use optional-config implementations unconfigured. The editor leaves out the config field and shows only implementations whose required settings it can submit.
