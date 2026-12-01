# Exposure controllers

An independently installed controller reconciles an external HTTP ingress with the gateway registry. The extension point is `exposure.controller@1`. Install and approve the standard worker bundle under **Settings → Runtime → Plugins** from a verified GitHub release, a registry entry, or an operator mount. The controller uses the selected revision and its approved digest. **Manage integration** opens the same configuration for all three installation methods. The gateway requires one contribution, one worker, no package dependencies, and the following explicit grants.

| Grant | Contract |
| --- | --- |
| `registry.read` | Read the current server and group names, canonical MCP paths and generations. Group snapshots include a membership fingerprint. |
| `external.reconcile` | Run a trusted worker for discovery, preview and reconciliation. Persist its opaque JSON checkpoint and synchronization status. |
| `credentials.bind` (optional) | Read the administrator's named, write-only bindings over private stdio. Return named credentials through the single-retrieval output channel. |
| `credentials.oauth` (optional, requires `credentials.bind`) | Authorize a versioned account OAuth binding. The host exchanges authorization codes, retains and refreshes the grant, and supplies its access token in the declared credential slot. |
| `endpoints.declare` | Publish exact aliases on one reserved hostname for administrator-selected targets. Each alias requires scoped native bearer or a host-verified signed assertion. |
| `principals.match` (optional) | Map one verified, explicitly allowed string claim to a single active local user on the built-in control plane. The user's current role and control-MCP entitlement apply. A group containing the control plane requires an admin. |

The plugin author controls the form title, fields, help, connection/policy steps, target choices and client recipes. The host renders these as data. Omission of a target selects Private. The host rejects attempts to open an API path, a different target's path, or an undeclared authentication scheme. A group deleted and recreated under the same name gets a new identity. A transferred server requires fresh configuration approval.

## Author a second provider

For an ingress whose upstream administrator already provisions TLS and DNS, this complete controller declares a scoped native endpoint. The external controller can extend `reconcile` with reads and approved changes to its own API. The grant review covers trusted executable code running as the gateway OS user. The empty environment and temporary directory are process hygiene, not a filesystem or network sandbox.

```json
{
  "manifestVersion": 1, "hostApi": "^1.0.0", "id": "org.example", "name": "ingress",
  "version": "1.0.0", "requires": {},
  "requests": ["registry.read", "external.reconcile", "endpoints.declare"],
  "contributes": [{
    "point": "exposure.controller@1", "id": "ingress", "title": "Managed ingress",
    "fields": [], "modes": {"publish": "Native token"}, "interval": 60
  }]
}
```

```python
def reconcile(action, hostname, config, targets, registry, state, approval, credentials):
    endpoints = [
        {"target": key, "path": registry[key]["path"], "auth": "bearer"}
        for key in targets
    ]
    return {"status": "ready", "state": state, "message": "Native endpoints verified",
            "endpoints": endpoints}
```

Publish from a top-level plugin folder. Its YAML declares the controller form and grants under `manifest` and names its worker with `worker: plugin.py` or `worker: plugin.mts`. Give administrators the repository URL. The gateway reads both files and inspects the resulting package before local approval. The SDK can also build this package for a read-only offline mount. [Official Cloudflare example](https://github.com/mcpelevator/official-plugins/tree/main/cloudflare)


## Wire and lifecycle

The existing JSON-RPC initializer offers `blueprint/1` and feature `exposure.controller@1`. The worker must echo both before receiving credentials. Dispatch method `exposure.reconcile@1` takes named JSON parameters. Prior workers retain their existing handshake. Older hosts ignore the unknown contribution. Breaking changes require a new point or feature version.

| Input | Meaning |
| --- | --- |
| `action` | `discover` lists candidates. `preview` inspects without mutation. `sync` advances approved desired state. |
| `hostname`, `config` | Validated, reserved public FQDN and plugin-defined form strings. Fields declare `key`, `label`, `kind` (text, lines or secret), optional `stage` and `hint`. |
| `registry`, `targets` | Full level-triggered registry snapshot keyed by opaque target ID, and operator-selected modes. Compare snapshots to detect missed changes. |
| `state`, `credentials` | Previous private checkpoint and this package's opened secret bindings. Treat input credentials and private state as sensitive. |
| `approval` | Empty for automatic work. The explicit approval operation echoes the 64-character SHA-256 fingerprint of a reviewed external action. Recompute it from fresh actual state and exact intent before applying. |

The single gateway process serializes each installation's worker, configuration edits and approval changes. Its scheduler checks registry changes every two seconds and runs drift inspection at the declared interval (15–3600 seconds). Stdio frames are bounded at 1 MiB and a call has a 90-second deadline. Model external work as restartable operations. Persist stable remote IDs and discover before creating. An external write and a local checkpoint cannot form one transaction.

Return `status`, a short public `message`, and JSON object `state`. Optional fields are `preview` (public lines describing proposed changes), `review` (fingerprint), `choices` (field → ID → label), `recipes` (label → client JSON), `endpoints` and `outputs` (write-only strings). Return unchanged state and no outputs during discovery and preview. Keep credentials out of messages, names, recipes and choices. The host encrypts private checkpoints, bindings and pending outputs using its data-directory key. Public status excludes all three. Retrieval consumes an output and sends a no-store response.

| Status | Scheduling and serving |
| --- | --- |
| `ready` | Atomically activate the validated route set after verified sync. Read-only drift checks retain the previous lease until expiry. |
| `progress` | Checkpoint one operation and schedule another pass. Close routes before an external mutation. |
| `review` | Close routes during synchronization. Show the fingerprint and specific proposed change for administrator approval. |
| `blocked` | Close routes and show an actionable conflict. Recheck on a registry change, timer or manual sync. |
| `retry` | Close routes and increase delay from 2 seconds up to a bounded maximum. |
| `discovered` | Display candidate IDs and labels returned by read-only discovery. |

A ready endpoint has `target`, `path`, and `auth` equal to `bearer` or `assertion`. An assertion profile supplies a header name, HTTPS issuer, same-origin HTTPS JWKS, one literal audience, optional `requiredClaims`, and `identities` mapping claim names to accepted exact string values. At least one identity must match. The host checks RS256, issuer, audience, issued-at, expiry, any not-before and the required claims. An optional `userClaim` requires the separate principal-matching grant. A short-lived host-signed identity proof can cross the built-in bridge. Only the trusted hop can redeem it and the host rechecks the route, user, role and generation. Ordinary servers receive a session binding in place of the external assertion.

The normal admin API under `/api/settings/plugins/<namespace>/<name>/controller` supports GET inspection and PUT configuration with a revision for optimistic concurrency. POST `discover`, `preview`, `sync` or `approve` with JSON (`{"approval":"<fingerprint>"}` for approval). POST `outputs/<key>` to consume an issued credential. Control-plane and admin authorization apply throughout. Save through a separate management hostname or loopback, since the public hostname admits only declared MCP routes.

Disabling, replacement bytes, recovery mode, removal and expired verification close managed routes. Startup invalidates previous leases before serving. A reserved hostname persists after uninstall so stale ingress cannot reach the management UI. Normal local routes continue to use the existing host settings. Reinstall the approved artifact and reverify to resume. External cleanup belongs to the controller's documented ownership rules.

After disabling a controller, an administrator may DELETE its `controller` resource to erase saved credentials, pending outputs, configuration and ownership checkpoints. The host retains a deny-only hostname reservation. Erasing ownership discards the ability to automatically recognize previously created objects. Future reconciliation requires adoption review.

## Single-use continuations for external writes

A controller that needs a durable checkpoint before a non-idempotent create declares `"continuationVersion": 1` on its contribution. Older hosts decline this declaration. Opted-in workers negotiate `exposure.continuation@1` during initialization and receive a separate `continuation` string on each call. Other controllers retain their existing handshake and parameter list.

1. Discover the external object. When a create is necessary, return `progress`, a private checkpoint identifying the operation and expected configuration, and a fresh 64-character lowercase hexadecimal `continuation`. Return from this pass before issuing the create. Only a sync progress response may prepare a continuation.
2. The gateway atomically saves the sealed continuation and checkpoint. Read-only actions receive an empty string and leave the continuation available. The next sync for the same installation, package digest, configuration revision and registry snapshot receives the continuation. The gateway commits its consumption immediately before sending the worker request.
3. Rediscover the resource and compare the checkpoint against the actual intended change. Dispatch a create only on a matching continuation. A continuation represents a prior worker decision. Any required administrator approval must precede preparing that decision.
4. After an interruption, an unconsumed continuation can still be delivered. If a dispatch may have taken place, the next worker receives the checkpoint with an empty continuation. Look up the external resource. If discovery is inconclusive, request a fresh decision before preparing another create. Protect one-time credentials using the existing sealed outputs.

## OAuth credential bindings, version 1

An independent package can add `oauth` to its controller declaration, add a matching secret form field, and request both credential grants. This example connects an inventory API. Its existing worker reads `credentials["inventoryToken"]` for either connection method.

```json
{
  "version": 1,
  "binding": "inventoryToken",
  "label": "Connect inventory account",
  "issuer": "https://id.example.org",
  "authorize": "https://id.example.org/authorize",
  "token": "https://id.example.org/token",
  "scopes": ["inventory.read", "offline_access"],
  "optionalScopes": ["inventory.write"]
}
```

Version 1 supports a registered public client with authorization code, S256 PKCE, fragment response mode and a renewable bearer token. Issuer and HTTPS endpoints come from the approved manifest. An administrator provides the client ID and chooses optional scopes from the declaration. Browser-initiated `POST oauth/start` takes `clientId`, `optionalScopes` and the saved configuration `revision`. Register the management origin plus `/settings/plugin-oauth` as the exact redirect URI. The callback submits `state`, `code` and optional `issuer` to the authenticated `POST oauth/finish`. A state is single-use, bound to the initiating administrator, installation, digest and revision, and expires after ten minutes. Starting again replaces an outstanding attempt.

The host keeps the verifier server-side and the refresh grant encrypted at rest. Refresh runs under the installation lock before every worker action when the access token is near expiry. The host commits rotation before dispatch. The worker and administration API receive no refresh token. A rejected refresh blocks reconciliation until a fresh grant or explicit static credential is saved. A gateway restart preserves completed grants and drops pending consent. Disabling suspends refresh. On upgrade, review the new digest, save, and authorize a fresh grant. Forgetting a disabled installation erases the local grant. Provider-side revocation follows the provider's authorization management process.

Controllers omitting this capability keep their previous worker payload and static bindings. Hosts that do not implement this declaration reject the package during installation. New authorization flows or changes to credential delivery require another binding version.

## Credential-first setup and draft discovery

A controller can declare an optional `dependsOn` on a text field. Its value is the key of another text field in the same form. Dependencies must be acyclic. For example, an inventory plugin can declare the following fields.

```json
[{"key":"workspace","label":"Workspace","kind":"text"},
 {"key":"project","label":"Project","kind":"text","dependsOn":"workspace"}]
```

The dashboard offers credential-first setup for dependent forms with a secret or OAuth binding. Without a credential binding, administrators can enter the hostname and fields immediately or select **Discover resources** to create a hostname-free draft and load choices. A revision-checked PUT with `hostname: null` and empty targets creates a draft for an approved controller. Protected bindings and OAuth use their existing grants. The draft reserves no hostname and does not schedule reconciliation. Saving a hostname activates normal scheduling. An existing hostname reservation cannot be cleared this way.

An administrator can POST `discovery/options` with `{"revision":"<saved revision>","config":{"workspace":"w1"}}`. The host dispatches the existing `discover` action with the draft field values, saved credentials and an empty hostname during initial setup. The worker can return `{"workspace":{"w1":"Research"},"project":{"p3":"Reports"}}` in its existing `choices` mapping. The response contains status, message and choices for this request. Discovery leaves exposure, form edits, approvals and ownership checkpoints unchanged. The host persists a rotated OAuth grant. Changing a parent clears descendant selections before loading new options. Operators can enter IDs manually with restricted credentials.

A controller may also set `hostnameOptionsFrom` to a text field key. Changing that field refreshes discovery and clears an unsaved hostname. Return suggested public hostnames in the reserved `choices.publicHostname` map. Administrators can also enter a new hostname. An existing reservation remains fixed.

Existing controllers without dependencies retain their setup flow and worker signature. Packages declaring dependent fields require a host with this additive capability. Earlier strict manifest parsers reject the new field at review.
