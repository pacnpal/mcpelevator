# Plugin authoring CLI

A recipe adds a JSON format to **Add to client** for Servers and groups. The author chooses the output field names. The host supplies the selected endpoint URL and, for bearer auth, the literal placeholder `<YOUR_TOKEN>`. The control plane renders these values directly.

## Build and install the authoring tools

From this directory, build the Python wheel with `uv build --wheel -o dist` or the npm tarball with `npm pack`. In an external project, install the wheel into a virtual environment with `uv pip install --offline /path/to/dist/*.whl`, or install the tarball with `npm install --offline /path/to/package.tgz`. Run `mcpe-recipe` from the activated environment or `./node_modules/.bin/mcpe-recipe` for npm.

### Create a client recipe

Run the following commands from your external project with the installed CLI on your path. For an npm installation, prefix `mcpe-recipe` with `./node_modules/.bin/`.

```sh
mcpe-recipe init client
mcpe-recipe validate client/recipe.json
mkdir -p plugins/org.example
mcpe-recipe pack client/recipe.json > plugins/org.example/studio.json
```

Edit `client/recipe.json` to choose your namespace, contribution name, version and output field names. Standalone validation checks the same shipped descriptor as packing. For example, removing the version makes both commands exit unsuccessfully and identify the missing field. `init` also works in the current directory. It preserves existing files and reports a collision if a starter file already exists.

Both tools validate the author input and emit the same UTF-8 manifest bytes. To generate a namespace-specific Python TypedDict or TypeScript interface, run the corresponding installed CLI.

```sh
mcpe-recipe bindings org.example > recipe_types.py
./node_modules/.bin/mcpe-recipe bindings org.example > recipe_types.ts
```

Both read the bundled offline contract. For a third-party contract, pass `--descriptor path/to/descriptor.json`. This generator supports a JSON Schema object with a type name in `title`, all properties required, and string, integer, boolean or string-literal fields. A field named `namespace` specializes to the supplied namespace. The installed tools can generate a contract owned by another project without loading project code.

For a declared workflow operation, both CLIs accept `--descriptor FILE --operation namespace/point@major#method` and emit both its named request type and its scalar result alias. The [independent headline projects](examples/headline-contract/README.md) include typed Python and TypeScript providers, configuration and grant-filtered discovery.

Compare a candidate descriptor with an archived baseline from either installed CLI using `mcpe-recipe compat BASELINE CANDIDATE --fixtures FILE`. The [compatibility guide](COMPATIBILITY.md) covers request and response directions, exit codes, prior fixtures and independent SDK qualification.

## Install on a gateway

Mount the prepared `plugins/` directory read-only at `<MCPE_DATA_DIR>/plugins/`. Each file must be named `<namespace>/<name>.json` and contain one matching static contribution. The gateway reads regular files up to 16 KiB. Unsupported or malformed bundles contribute no recipes.

Open **Settings → Plugins**, review the version, SHA-256 digest and grants, then choose **Approve and enable**. The approval persists in SQLite across restarts. Replacing a file changes its digest and suspends the recipe until an admin approves the replacement. **Disable** revokes the approval. Open **Add to client** on a Server or group to copy its rendered recipe.

For a separate skill contribution, use `mcpe-recipe pack-skills manifest.json guide.md` to embed the guide into the declared `skill.pack@1` manifest. Both SDKs accept the same inputs. See the [Shift checklist package](examples/shift-checklist/README.md).

## Verify the packages

Run `bash backend/sdk/tests/author-cli.sh` to check scaffolding, validation and the native offline fixtures from freshly installed packages.

Run `bash backend/sdk/tests/external.sh` from the checkout with the backend dev environment and frontend dependencies installed. The [uv version pinned in CI](../../.github/workflows/ci.yml) includes a compatible build backend and can build the wheel offline with an empty cache. If your uv resolves the backend through PEP 517, run `uv build --force-pep517 --wheel backend/sdk -o dist` once while online. Use the same writable uv cache and package index for the offline check. Set `UV_CACHE_DIR` for both commands if the default cache is read-only.

The check builds with the caller’s cache, then installs the wheel and npm tarball into a temporary external project with fresh install caches. It generates bindings and exercises both bundles in an isolated gateway.

## Preview an executable Server blueprint

A trusted operator can mount a self-contained Python or TypeScript authoring package at `plugins/<namespace>/<package>.json`. Approval uses the same Settings workflow as a static recipe. The digest covers the manifest, author code and worker adapter. Executable workers run with the gateway OS identity. Mount only code trusted at that level. The host gives each preview a temporary working directory, an empty environment and a private stdio channel.

Create a blueprint project with the installed wheel or npm tarball. Each produces an editable manifest, a preview handler in the SDK's language, and a shared request/response fixture.

```sh
mcpe-recipe init handbook --template blueprint
mkdir -p plugins/org.example
mcpe-recipe pack-blueprint handbook/manifest.json handbook/plugin.py > plugins/org.example/handbook.json
mcpe-recipe test plugins/org.example/handbook.json handbook/fixture.json
```

With the npm installation, use the generated TypeScript handler.

```sh
./node_modules/.bin/mcpe-recipe init handbook --template blueprint
mkdir -p plugins/org.example
./node_modules/.bin/mcpe-recipe pack-blueprint handbook/manifest.json handbook/plugin.mts > plugins/org.example/handbook.json
./node_modules/.bin/mcpe-recipe test plugins/org.example/handbook.json handbook/fixture.json
```

**Offline fixture.** `test` runs the packed worker with the corresponding Python or Node interpreter. Run it only on trusted author code. Each entry in `fixture.json` contains a JSON-RPC request and the exact expected response. The starter negotiates `blueprint/1`, previews the title “On call” without service handles, and checks the resulting catalog. Edit the fixture alongside your handler, repack and rerun. A mismatched reply identifies the failing method and exits unsuccessfully. This check works without a gateway or credentials.

**Local gateway preview.** Mount the packed file, approve it in **Settings → Plugins**, then send a preview request to the running host. Either installed CLI can preview either language. Set `MCPE_PREVIEW_TOKEN` to the caller's control token when authentication is enabled. `GET /api/blueprints` lists the approved contributions and their input schemas.

```sh
echo '{"input":{"title":"On call"}}' > input.json
mcpe-recipe preview http://127.0.0.1:8080/api/blueprints/org.example/handbook/preview input.json
```

Each blueprint declares an object with named input fields and a required-field list. Implement `preview(input, read)` and return a title and ordered lists of tools, resources and prompts. Return `{"invalidField":"title"}` to flag a declared field. The TypeScript implementation may be asynchronous.

The optional `target` in the preview request selects a visible Server by ID. A package approved for `server.name` can call `read("server.name")` once during dispatch (use `await` in TypeScript). The host checks the current credential, package approval and Server visibility at redemption. The worker receives an opaque handle specific to this preview.

Each `requires` entry maps a qualified package name to an exact three-part version. Approve required packages first. A missing or incompatible dependency, cycle or duplicate qualified blueprint ID rejects the whole approval. Changing or disabling a required package removes dependent blueprints from discovery and preview.

### Worker contract

The SDK uses newline-delimited JSON-RPC 2.0. The host sends `initialize` with `versions: ["blueprint/1"]` and accepts `{"version":"blueprint/1"}`. It sends `dispatch` with the qualified blueprint, validated input and granted handles. Responses must match the request ID. A worker can issue one `service.read` request with its handle before sending the plan. Invalid author input uses error code `-32602` and `data.field`. The host returns the declared field and a stable code in a 422 response.

One short-lived worker serves each preview. The host allows four concurrent previews per contribution and sixteen per gateway process. A full slot returns 429. Handshake and dispatch have five- and fifteen-second deadlines. Frames are limited to 1 MiB and packages to 128 KiB. The host sends a shutdown notification on success or a cancel notification with the pending request ID on failure. It allows 200 ms for exit and reaps the process group when the preview ends. Worker faults return sanitized 502 responses and deadlines return 504.

Run `bash backend/sdk/tests/blueprints/external.sh` with a writable uv cache to build both SDKs offline and reverse the provider and consumer languages over a real authenticated gateway socket.

### Create a detached Server

Request `server.plan` and return a `detached` launch plan alongside the title and preview catalog. For example, a remote runner plan can use:

```json
{
  "title": "Research library",
  "tools": [],
  "resources": [],
  "prompts": [],
  "detached": {
    "runner": "remote",
    "command": "https://library.example/mcp",
    "required_env": ["Authorization"]
  }
}
```

Declare credential names in `required_env`. The owner fills those bindings under Headers or Environment in the Server editor. The host seals the values and requires them before Start. Keep credentials in bindings and keep launch fields such as command lines and repository URLs credential-free.

Detached previews report the effective runner and are committed through the same `/{namespace}/{name}/commit` endpoint as plugin-backed publications. Approval of the wizard and its required packages is checked again at commit. Detached Servers start disabled and run independently of the wizard after commit. Plugin-backed publications retain their saved definition and report missing pinned dependencies in Edit.

**Export definition** downloads the versioned launch configuration and binding names. Import that JSON in **Add a server → Import definition** or use `POST /api/servers/import-definition`. Use **Clone** to create another disabled Server with fresh bindings from the same definition. The control MCP offers `export_server_definition` and `import_server_definition`.

A Server with a bound tool policy can be cloned on the same gateway. The clone retains the pinned policy. Portable export returns a conflict for policy-bound Servers.

## Managed ingress controllers

An approved worker can reconcile an external ingress service and declare authenticated endpoint aliases for existing servers and groups. See the [controller contract and independent author example](CONTROLLERS.md).
