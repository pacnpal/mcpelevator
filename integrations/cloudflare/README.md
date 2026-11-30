# Cloudflare Tunnel and Access for mcpelevator

This standalone plugin publishes selected MCP endpoints through one existing remotely managed tunnel and one public hostname. The same supervised server or group serves both URLs. Install it on a gateway that supports the versioned `exposure.controller@1` SDK contract. Its manifest, implementation, version, tests and build are in this directory. The stock container image copies only the host backend and frontend.

## Install

1. Obtain the JSON bundle from the **Cloudflare plugin** workflow artifact, or build it with the Python author SDK as shown below. Verify the artifact digest against your build or distribution channel.
2. Place the file at `<MCPE_DATA_DIR>/plugins/org.mcpelevator/cloudflare.json` on the operator-managed plugin mount. Use a read-only mount in the gateway container. To replace a mounted artifact, use an atomic rename within its directory.
3. On the local dashboard, open **Settings → Runtime → Plugins**, inspect `org.mcpelevator/cloudflare`, its version, SHA-256 and grants. Choose **Approve and enable**, then **Manage integration**. Use loopback or a separate management origin throughout setup.
4. In **Connection**, enter the dedicated public hostname, account ID, DNS zone ID and trusted team hostname, for example `acme.cloudflareaccess.com`. Choose **Connect with Cloudflare** as described below, or enter a scoped API token and select **Save and reconcile**. Then choose **Discover resources**. Return to Connection, choose the tunnel ID and enter the origin URL reachable from its running connector. If mcpelevator and cloudflared run in different containers, use the gateway's container DNS name instead of loopback.
5. In **Identity policy**, enter permitted emails and each client's exact callback URI, one per line. The plugin disables unrestricted localhost and loopback redirects. For clients using ephemeral callback ports, verify that the client can use a fixed registered callback. Configure an existing identity provider and run the tunnel connector before publishing.
6. In **Endpoints**, choose a mode for each server or group. Save and review **Synchronization**. Before adoption the plugin displays the resource ID and intended changes. Approve only after checking them. The worker applies one external operation per pass and reads back its result. Once status is **ready**, copy a recipe.

Saving reserves the hostname immediately and closes all undeclared routes on it, including the dashboard, REST mirrors, and control API. Use a public hostname dedicated to these MCP routes. Existing wildcard Access apps that cover a native bearer path must be narrowed by their administrator. The plugin keeps the origin closed during that conflict.

### Build the distribution

From the gateway source checkout, the first three commands install the matching SDK into an independent author environment. A publisher with that SDK already installed only needs this plugin directory.

```sh
uv build --wheel backend/sdk --out-dir /tmp/mcpe-sdk
uv venv /tmp/mcpe-author
uv pip install --python /tmp/mcpe-author/bin/python /tmp/mcpe-sdk/*.whl
make -C integrations/cloudflare build test SDK=/tmp/mcpe-author/bin/mcpe-recipe
sha256sum integrations/cloudflare/dist/org.mcpelevator/cloudflare.json
```

The resulting JSON includes the Python worker and SDK adapter. Installing the JSON requires neither an SDK installation on the gateway nor a Cloudflare dependency in its environment.

## Connect a Cloudflare account with OAuth

1. Open **Manage integration → Connection** on the management dashboard. Copy the displayed callback URL, for example `https://admin.example.com/settings/plugin-oauth`. The callback uses the management origin. The public MCP hostname serves only published MCP endpoints.
2. In the Cloudflare dashboard, open **Manage Account → OAuth clients → Create client**. Register the exact callback URL, response type **Code**, grant types **Authorization Code** and **Refresh Token**, and token endpoint authentication **None** (PKCE). A private client works for members of its owning account. A publisher offering a client to other accounts must meet Cloudflare's public-client verification requirements and register each supported callback. This distribution ships without a publisher-owned client ID.
3. Register the scopes shown below. In the plugin, enter the **OAuth client ID**, select the optional permissions needed, then choose **Connect with Cloudflare**. Cloudflare prompts you to select the intended account and consent. Return in the same browser tab. The gateway exchanges the code and refreshes the management credential automatically.
4. Open **Synchronization** and **Discover resources** to confirm the grant can see the selected tunnel. An existing tunnel or Access application still requires separate adoption approval.

| OAuth scope | Use |
| --- | --- |
| `argotunnel.write` | Discover the tunnel and reconcile its configuration |
| `access-app.write`, `access-policy.write` | Manage Access applications and their policies |
| `dns.read` | Check the selected public hostname's DNS record |
| `offline_access` | Keep reconciling after the administrator closes the browser |
| `dns.write` (optional) | Create a missing record or repair a plugin-owned record |
| `access-service-token.read` or `access-service-token.write` (optional) | Select existing service tokens or manage plugin-created service tokens |

The scope catalog available to your Cloudflare OAuth client is authoritative. Select optional permissions during client registration as well as in the plugin when using those features. If Cloudflare declines a scope or a resource operation, check the registration and the authorizing user's access to the selected account and zone. OAuth requires no Cloudflare API token or client secret during plugin setup.

The management grant lives encrypted in the gateway. Only the current access token is supplied to the approved worker. A successful OAuth connection replaces a stored static API token. To switch back, enter a scoped API token and save. To revoke the provider grant, use **Manage OAuth authorizations** in the Cloudflare dashboard. Reconnect after revocation, a rejected refresh, or a plugin package change. On a temporary token endpoint failure the gateway closes unverified routes and retries. If consent was denied or an in-progress browser flow was interrupted by a restart, start **Connect with Cloudflare** again.

Cloudflare account OAuth authorizes the plugin to call management APIs. Managed OAuth on `/access/…/mcp` authorizes an MCP client to call a published server. They have separate clients, permissions, credentials and redirect URIs.

[Register a Cloudflare OAuth client](https://developers.cloudflare.com/fundamentals/oauth/create-an-oauth-client/) · [OAuth endpoints](https://developers.cloudflare.com/fundamentals/oauth/integrate-with-cloudflare/) · [Review or revoke authorizations](https://developers.cloudflare.com/fundamentals/oauth/authorizing-an-application/)

## Account permissions

For the static credential option, use a scoped API token restricted to the selected account and zone. It goes to the plugin's credential field. Tunnel connector tokens, client service tokens, native MCP tokens and the Cloudflare API token have different purposes.

| Operation | Minimum applicable permission |
| --- | --- |
| Discover remotely managed tunnels and read ingress | Account Cloudflare Tunnel Read or the corresponding cloudflared connector read permission |
| Manage selected tunnel ingress | Account Cloudflare Tunnel Write or Cloudflare One Connector cloudflared Write |
| Discover and manage Access apps and reusable policies | Account Access Apps and Policies Write, or equivalent separate Apps and Policies permissions |
| Verify an existing proxied CNAME | Selected zone DNS Read |
| Create a missing CNAME or repair a plugin-created record | Selected zone DNS Write |
| Select a pre-existing service token | Account Access Service Tokens Read |
| Issue or revoke a plugin-created service token | Account Access Service Tokens Write |

A token with read-only DNS access works when the correct proxied CNAME already exists. The integration uses the supplied zone ID. It does not need permission to list all zones or modify identity providers. Optional token discovery gracefully omits its selector when the API lacks service-token read access. [Tunnel configuration](https://developers.cloudflare.com/api/resources/zero_trust/subresources/tunnels/subresources/cloudflared/subresources/configurations/methods/update/) · [Managed OAuth](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/managed-oauth/) · [Service credentials](https://developers.cloudflare.com/cloudflare-one/access-controls/service-credentials/service-tokens/)

## Connect clients on one hostname

| Mode | Native path | Managed path |
| --- | --- | --- |
| Private | Closed | Closed |
| Native bearer | `/s/example/mcp` | Closed |
| Managed OAuth | Closed | `/access/s/example/mcp` |
| Both | `/s/example/mcp` | `/access/s/example/mcp` |

Replace `/s/example` with `/g/team` for a group. Private controls the direct public endpoint. An explicitly published group can serve its eligible members through its own authenticated endpoint. Manage group membership as part of its access policy.

| Client supports | Settings |
| --- | --- |
| Managed OAuth with resource indicators and a registered redirect URI | Enter `https://mcp.example.com/access/s/example/mcp`. The client follows Access discovery, browser sign-in and token refresh. |
| Native bearer token | Enter `https://mcp.example.com/s/example/mcp` and send `Authorization: Bearer <MCPE_TOKEN>`. Scope a server token to its server ID, or a group token to `group:<name>`. |
| Two custom headers | Use the Access URL. Send `CF-Access-Client-Id` and `CF-Access-Client-Secret` on every request. |
| One raw custom header | Configure the same dedicated header on the app and client. Send the JSON value `{"cf-access-client-id":"<ID>","cf-access-client-secret":"<SECRET>"}`. An explicit `Authorization` single-header setting also requires sending raw JSON. |
| A fixed `Bearer <value>` field only | Use the native endpoint and a scoped mcpelevator bearer token. A fixed Bearer prefix cannot carry the raw service-credential JSON. |

The client sends service credentials to Cloudflare on the inbound connection. Its Service Auth policy names the selected token. The origin verifies Cloudflare's signed app assertion and the allowed `common_name`. A human identity must carry an allowed email. Machine credentials never go to the MCP upstream. Client recipes use placeholders. Paste credentials into the client's protected secret store using syntax that client supports. [Application token claims](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/authorization-cookie/application-token/) · [Service-token headers](https://developers.cloudflare.com/cloudflare-one/access-controls/service-credentials/service-tokens/)

To issue a token, enter a fresh name and approve issuance. Retrieve its client ID and secret once from Synchronization and save both. A new token lasts 720 hours. To rotate, choose a fresh name, approve the replacement, update clients, and optionally enter the old token ID for separately approved revocation. A token selected from another administrator is retained. If issuance succeeds remotely just before a gateway crash, discovery finds the object and requests adoption. A lost one-time secret requires a replacement.

## Ownership, recovery and security

- The controller stores selected IDs, generations, private ownership records, backoff and sealed bindings in the gateway data directory. Back up the database and `env.key` together with restricted access. New targets are private. Server IDs survive slug changes. Deleting and recreating a group requires a fresh selection.
- Tunnel adoption pins the account, zone and tunnel. Read–merge–write changes only the selected hostname rule and preserves the catch-all, other hostnames, and origin settings. A conflicting DNS record, earlier wildcard tunnel rule, or multi-destination Access application stops reconciliation. The plugin can adopt a dedicated path-scoped app. Adoption explicitly reviews replacement of the app's policy links. Other applications and unmanaged policy objects remain untouched.
- Cloudflare's tunnel and app update APIs replace whole documents. The worker rereads immediately before those writes. Independently timed writers can still race the provider's PUT. Coordinate edits to the same tunnel or app during updates. Use plugin status and the Cloudflare audit log to resolve conflicts.
- The host checks the package digest, public hostname, exact path, target generation and authentication on each request. It verifies RS256 using the trusted team's keys, application audience, expiry, issued-at, optional not-before, token type and an allowed identity. Edge headers alone grant no access. A group containing the built-in control plane requires a mapped local administrator. Built-in access requires control-plane enforcement and an entitled, active local user for OAuth, or a control credential on the bearer path. Service tokens lack a human control-plane identity. Existing personal-account ownership requirements still apply.
- A removed or renamed public route closes at the origin. Unpublishing removes a plugin-created app when ownership remains verifiable. Administrator-edited settings can require review. Adopted apps, shared infrastructure and reusable policies are retained. Leaving another external hostname pointing to this gateway follows that hostname's existing mcpelevator settings.
- **Retry and diagnostics.** A transient failure produces a bounded retry and closes unverified routes. Correct a permanent conflict and choose **Resynchronize**. For HTTP 403 check token scope, origin Host and allowed identity. For HTTP 401 verify the client URL, app audience, team issuer, local clock and connectivity to the team's JWKS. If OAuth registration fails, compare the client's actual redirect URI. A server's normal 503 can indicate its bridge is still starting. An unexpectedly protected bearer URL usually indicates a broader Access app.
- **Upgrade.** Atomically replace the JSON, review the new digest and grants, and save the retained configuration to authorize the new package version. A readback precedes reopening. To roll back, restore the previous artifact, approve its digest, and verify its checkpoint format is compatible. Keep a data-directory backup for a major-version change. Before downgrading the gateway to a release that predates managed hostnames, disconnect the public ingress.
- **Disable or uninstall.** Disable under Settings → Plugins and remove the JSON from the operator mount. Recovery boot (`MCPE_PLUGIN_RECOVERY=true`) suspends dispatch. An old tunnel route continues to reach a deny-only hostname. Already dispatched operations follow the existing MCP lifecycle. To decommission external resources, first set all targets Private and synchronize, then review retained DNS, tunnel rules, reusable policies and adopted apps in Cloudflare. To erase local secrets and ownership records after disabling, send an authenticated DELETE to `/api/settings/plugins/org.mcpelevator/cloudflare/controller`. The deny-only public hostname reservation survives removal.

## Qualification

`make test` exercises the provider planner against a simulated account. The clean-install test exercises both account connection methods, including a PKCE code exchange, rotating refresh token, encrypted persistence and replay rejection with an offline token endpoint. It builds the actual JSON with an installed SDK, mounts it on an empty database, approves it through the public admin API, and calls a real supervised stdio MCP server via bearer, user assertion and machine assertion. It exercises group paths, identity rejection, gateway restart state, disable and file removal. The workflow also opens the production dashboard in Chromium and completes the management consent callback against a simulated provider. Provider API traffic and the signing key are fixtures. Browser authorization, real edge propagation and account-specific API behavior require a live Cloudflare test account.

```sh
cd backend
uv sync --frozen --extra dev
MCPE_AUTHOR_CLI=/tmp/mcpe-author/bin/mcpe-recipe PYTHONPATH=tests:. \
  uv run pytest -p conftest -q ../integrations/cloudflare/tests/qualify_install.py
```

mcpelevator currently identifies groups by name and has no atomic group-rename operation. A delete followed by creation under a different name appears as a new private group. Select the new group explicitly to publish it.
