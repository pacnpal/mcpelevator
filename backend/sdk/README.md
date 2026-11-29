# Static client recipes

A recipe adds a JSON format to **Add to client** for Servers and groups. The author chooses the output field names. The host supplies the selected endpoint URL and, for bearer auth, the literal placeholder `<YOUR_TOKEN>`. The control plane renders these values directly.

## Build and install the authoring tools

From this directory, build the Python wheel with `uv build --wheel -o dist` or the npm tarball with `npm pack`. In an external project, install the wheel into a virtual environment with `uv pip install --offline /path/to/dist/*.whl`, or install the tarball with `npm install --offline /path/to/package.tgz`. Run `mcpe-recipe` from the activated environment or `./node_modules/.bin/mcpe-recipe` for npm.

Save a file named `recipe.json` in the author project.

```json
{
  "kind": "client.recipe@1",
  "namespace": "org.example",
  "name": "studio",
  "version": "1.0.0",
  "urlField": "httpUrl",
  "credentialField": "token"
}
```

```sh
mkdir -p plugins/org.example
mcpe-recipe pack recipe.json > plugins/org.example/studio.json
```

Both tools validate the author input and emit the same UTF-8 manifest bytes. To generate a namespace-specific Python TypedDict or TypeScript interface, run the corresponding installed CLI.

```sh
mcpe-recipe bindings org.example > recipe_types.py
./node_modules/.bin/mcpe-recipe bindings org.example > recipe_types.ts
```

Both read the bundled offline contract. For a third-party contract, pass `--descriptor path/to/descriptor.json`. This generator supports a JSON Schema object with a type name in `title`, all properties required, and string or string-literal fields. A field named `namespace` specializes to the supplied namespace. The installed tools can generate a contract owned by another project without loading project code.

## Install on a gateway

Mount the prepared `plugins/` directory read-only at `<MCPE_DATA_DIR>/plugins/`. Each file must be named `<namespace>/<name>.json` and contain one matching static contribution. The gateway reads regular files up to 16 KiB. Unsupported or malformed bundles contribute no recipes.

Open **Settings → Plugins**, review the version, SHA-256 digest and grants, then choose **Approve and enable**. The approval persists in SQLite across restarts. Replacing a file changes its digest and suspends the recipe until an admin approves the replacement. **Disable** revokes the approval. Open **Add to client** on a Server or group to copy its rendered recipe.

## Verify the packages

Run `bash backend/sdk/tests/external.sh` from the checkout with the backend dev environment and frontend dependencies installed. It builds and installs both artifacts offline in a temporary external project, generates bindings and exercises both bundles in an isolated gateway.
