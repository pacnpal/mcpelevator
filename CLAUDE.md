# mcpelevator — self-hosted control plane that elevates stdio MCP servers into authenticated HTTP endpoints

One container runs stdio (or already-remote) MCP servers and exposes each as a remote
Streamable-HTTP endpoint (`/s/<slug>/mcp`) with a SvelteKit UI, process supervision, and auth.

## Commands

Run backend commands from `backend/`, frontend commands from `frontend/`. The `Makefile`
wraps the common ones.

- Backend dev (autoreload, http://127.0.0.1:8080): `cd backend && uv run uvicorn app.main:app --reload --port 8080` — `make dev-backend`
- Frontend dev (HMR, http://localhost:5173, proxies /api and /s to :8080): `cd frontend && npm install && npm run dev` — `make dev-frontend`
- Build SPA into `frontend/build`: `cd frontend && npm ci && npm run build` — `make build`
- Backend tests: `cd backend && uv run pytest -q` — `make test`
- Frontend tests: `cd frontend && npm run test` (vitest)
- Frontend typecheck: `cd frontend && npm run check` (svelte-check)
- Refresh the uv lockfile: `cd backend && uv lock` — `make lock`
- Build + run everything in Docker: `docker compose up --build` — `make docker`

## Architecture

One FastAPI process serves three surfaces in a single port (`backend/app/main.py`):
`/api/*` control plane, `/s/<slug>/mcp` reverse proxy, and the built SPA as a catch-all mount.

- **Desired-state reconciliation.** SQLite is the source of truth. A background supervisor task
  (`supervisor/`) converges running processes to the desired state (Kubernetes-style), so the
  system is idempotent and survives restarts. Operator lifecycle actions write desired
  state or queue an activation — they never spawn or kill directly. `Supervisor.restart`
  is the ONE restart primitive (stop the unit, queue a fresh activation, no config write);
  `POST /api/servers/{id}/restart` and `POST /api/groups/{name}/restart` (per enabled
  member) both go through it, and the UI's single `RestartButton` calls those.
  The supervisor also owns **idle quiescence**: an enabled server
  with no proxy traffic inside its idle window (per-server `idle_timeout_s`, else the
  `idle_timeout_s` runtime setting; 0 = off) is stopped into an `idle` state, and the proxy wakes
  it on the next `/s` request, holding the request until readiness (ADR-0002).
- **One bridge process per enabled server** (`bridge/`, `runners/`): each runs its own uvicorn on
  a loopback port hosting a FastMCP proxy of the stdio command (or an upstream HTTP/SSE URL),
  fault-isolated with a real PID and logs. When the server's `rest_openapi` exposure is on, the
  same bridge also serves each tool as plain REST (`/rest/<tool>` + a generated
  `/rest/openapi.json`), reached through the same `/s/<slug>/` proxy path and auth. A server's
  Per-tool policy — `disabled_tools` (names to hide) and `tool_overrides` (upstream name ->
  replacement name/description, plus `aliases`: extra names that call the tool but are never
  listed, applying only when no real tool answers to the name) — is applied by ONE FastMCP
  `ToolTransform` in the bridge
  (`_tool_transform`), so hiding, renaming, and re-describing all reach every surface at once
  (MCP, REST, and the group hub, which all resolve tools through this proxy): a hidden tool is
  dropped from `tools/list` and refused on call, and a renamed one answers to its new name only.
  A renamed tool carries its pre-rename name in `_meta` under `UPSTREAM_META_KEY` — a contract
  between the bridge and the discovery probe (`supervisor.unit.tool_summary`), which lifts it to
  `upstream_name` so the UI keys per-tool state off a stable identity instead of reversing the
  rename map (an exposed name isn't unique). A group can't find an unlisted alias in a
  member's tool list, so the hub adds `_MemberAliases` to that member's proxy from its
  overrides (and keys the group's topology on them). Both are part of `config_hash`, so a change
  restarts the bridge. A stdio child is ONE kept-alive connection shared by every client, so
  what it sends back (roots/sampling/elicitation requests, logs) can't be attributed by the
  connection: `_StdioRouting` replaces the session's callbacks and reads a single caller slot,
  never `get_context()`. By default nothing reaches a client (roots `[]`, sampling/elicitation
  declined, logs to the bridge log); the per-server `serialize_client_requests` flag runs one
  proxied request at a time (`_SerializeClientRequests` middleware) and fills the slot, so the
  child can only be asking that caller (issue #143). Progress is bound per call by its token.
  With serialization on, the opt-in `attach_stderr_on_error` tees the child's stderr
  (`_StderrTee`: a raw byte ring addressed by stream offset, so a window is exact, with the
  server's secret values hidden over the window's bytes before it is split into lines) and
  appends the lines a failed `tools/call` window saw to its error result, scrubbed
  (`_with_stderr`, issue #227).
  Pushing needs a back-channel, which only handshake-era client connections have. An
  interactive request (`tools/call`, `resources/read`, `prompts/get`) from a client on the
  sessionless `2026-07-28` protocol (FastMCP 4's default) runs as a `_Turn` instead: the
  proxied request runs as its own task, the upstream's request comes back to the caller as an
  `InputRequiredResult`, and the retry (matched by the `request_state` FastMCP seals) feeds
  the answer to the waiting request; logs and progress follow the live leg. On a serialized
  stdio child the turn fills the caller slot and owns the lock (`_SerializeClientRequests`);
  for a remote upstream and for groups (`_ModernTurns`), each request's own upstream session
  finds its turn through `_CURRENT_TURN` (`_TurnAwareProxyClient`). A group's parked turns
  outlive its membership changes; a change ends the turns whose members (`_Turn.members`)
  it no longer mounts, and a parked turn holds the members it reached in flight
  (`GroupHub._hold`) so the idle sweep can't stop one under it; on `/s` the control plane
  can't see a park, so an idle timeout under `_PARKED_TURN_TTL_S` can still lose one
  (documented). At most `_MAX_PARKED_TURNS` park at once. The upstream leg is pinned to the handshake era (`ProxyClient`
  defaults to `mode="legacy"`), and caller headers reach it only via
  `ProxyClient(forward_incoming_headers=...)`, which FastMCP 4 turns ON by default.
- **Secret env** (`sealed.py`): a per-key choice, for env vars and remote/openapi headers
  alike. A secret value is stored in `env` as a Fernet token (`PREFIX`), keyed by
  `<data_dir>/env.key`, so a value is secret exactly when it's sealed (no flag column). The
  API masks it as `<hidden>` and takes `<hidden>` back to keep it; `runners.build_spec` is
  the ONE place it's decrypted. `sealed.resolve` carries a hidden secret through any other edit
  and refuses only to make one visible without a new value (it's never shown again), plus
  one boundary: an editor WITHOUT the local-runner permission moving where a server sends
  its headers (`service._DESTINATION_FIELDS` + `Host`) must type kept secrets again (anyone
  with it can read `env.key` anyway). The form warns, without blocking, when a value is
  about to be made secret.
  `.mcpb` exports turn secrets into sensitive `user_config` prompts, and every manifest is
  validated against the vendored official MCPB 0.2 schema before it's served.
  The server export (`registry/portable.py`, `GET /api/servers/export`) is mcpelevator's
  own `{"format": "mcpelevator.servers", "version": 1, "servers": [...]}` document: portable launch
  fields and plain env values. Sealed values, declared bindings and recognized HTTP credential
  headers are withheld by name. The upstream OAuth client secret is withheld separately. `POST /api/servers/import` reads it as well as
  an `mcpServers` paste (by `format`); `test_portable_covers_every_launch_field` fails when
  a new launch field isn't exported or deliberately left out.
- **Source repositories** (`runners/repo.py`, `catalog/repository.py`): a local-runner server
  can launch from a git checkout mcpelevator owns (`repo_url`/`repo_ref`/`post_clone_script`,
  all in `config_hash`). The unit runs a generated checkout script as its own `checkout`
  startup phase (under `repo_build_timeout_s`, before setup): clone/fetch into
  `<data_dir>/repos/<id>`, keep the old checkout if the fetch fails, and run the post-clone
  script only when the commit or script changed (a stamp beside the checkout). The runner
  stays pure — the unit resolves `cwd` inside the checkout. `GET /api/catalog/repository`
  (and the control MCP's `get_repository_draft` / `install_from_repository`) detect the
  steps from a GitHub repo's manifests; detection is best effort and every field stays
  editable.
- **Per-server cache** (`runners/cache.py`): each local (`npx`/`uvx`/`command`) server's
  setup/checkout shells and child see `XDG_CACHE_HOME` = `<data_dir>/cache/<id>` and
  `PLAYWRIGHT_BROWSERS_PATH` under it (server `env` wins). The unit resolves the dir (like
  the checkout cwd, builders stay pure) and hands it to the bridge in its own env
  (`MCPE_BRIDGE_CACHE_DIR`), not the size-capped spec; not in `config_hash`.
  `POST /api/servers/{id}/cache/clear` deletes it inside `Supervisor.restart`'s
  `while_stopped` hook (or `stop`'s, when disabled), so nothing writes into it meanwhile;
  delete removes it too.
- **Upstream OAuth** (`auth/oauth_store.py`, `auth/oauth_flow.py`): a `remote` server can
  authenticate to its upstream via OAuth instead of static `env` headers. The interactive
  authorization-code grant (DCR + PKCE) runs in the control plane (`/api/servers/{id}/oauth/authorize`
  → public `/api/oauth/callback`, anchored on the OAuth `state`) using the MCP SDK's
  `OAuthClientProvider`. Client identity is provider-adaptive: a static client id/secret when
  set, else the instance's CIMD client-metadata document (public
  `/api/oauth/client-metadata.json`, offered only from an https base whose document a
  self-probe confirms is publicly fetchable — an auth-gating proxy such as Cloudflare
  Access in front of the instance 401s the provider's server-side fetch, so the flow
  falls back instead; the `upstream_oauth_client_mode` runtime setting pins the choice
  explicitly to `cimd` or `dcr`, probe-free, and a server's `oauth_client_mode` column
  overrides it per server, `inherit` deferring to the setting) where the provider
  advertises URL-based client ids, else DCR; tokens land in a `0600` file store
  (`<data_dir>/oauth/<id>.json`) shared
  with the bridge, which reads them and auto-refreshes. Tokens live off the DB, so authenticating
  never re-hashes the row or bounces the bridge.
- **Runners** (`runners/`): `npx`, `uvx`, `command`, `remote` (proxy an already-remote MCP URL),
  `openapi` (no MCP upstream: the bridge fetches a REST API's OpenAPI document at startup and
  serves each operation as a tool via FastMCP's `OpenAPIProvider`, `bridge/openapi.py`, under
  the same `_tool_transform`; `command` = document URL, or blank with a pasted/uploaded
  document in `openapi_document` (handed to the bridge on stdin since it can outgrow the
  spec env var); `args` = `[]` or `[base_url]`, `env` =
  API headers, which always win and are dropped from tool arguments — and the caller's request
  headers are never forwarded to the API),
  `graphql` (no MCP upstream either: the bridge loads a GraphQL schema — introspection of the
  endpoint in `command`, a schema URL in `args[0]`, or SDL/introspection JSON stored in
  `graphql_schema` — and serves each Query/Mutation field as a tool, `bridge/graphql.py`;
  arguments go as variables, a generated selection set is replaceable per call via
  `selection_set`, `graphql_query` runs any operation, every operation is validated against
  the schema first; `env` = API headers, caller headers never forwarded, no redirects),
  and `docker` (image-packaged servers — opt-in + root-equivalent behind the `docker_runner`
  setting). Each runner is a pure `Server -> ProcessSpec` builder; `docker` stores the canonical
  image+container-args+env shape and synthesizes a hardened `docker run` (the bridge scrubs the
  child env for docker units so a `-e KEY` passthrough can't reach the control plane's secrets).
- **Built-in control MCP** (`control_mcp.py`, `runners/builtin.py`): `/api/mcp` serves the control
  plane as MCP tools, each a thin in-process call to one `/api` route carrying the caller's headers,
  so auth and policy are never re-derived. Clients reach it as the `mcpelevator` server, one row
  (`runner="mcpelevator"`, outside `RUNNERS`) that `service.ensure_builtin` provisions on boot
  (`MCPE_CONTROL_MCP=false` skips that). It runs through an ordinary remote bridge that forwards the
  caller's Authorization (`ProcessSpec.forward_authorization`, on for this runner only) plus a
  per-process internal header. Only MCP exposure, tool policy, name, slug, auth (`none`/`bearer`/`oauth`) and
  idle are editable (REST stays off: its in-process proxy call can't forward the caller's token). It can't be deleted, cloned or reassigned (it stays admin-owned, since its `enabled` is a global setting).
  It joins a group only when named (`"*"` skips it); the hub forwards the caller's headers to that
  member alone, and such a group also opens to an ADMIN's control credential, or on `oauth` an admin's resolved provider JWT. The bearer provider
  accepts any control credential for the server itself (`principal.credential_principal`), and the
  `/s` proxy runs `control_mcp.authorize_edge` so an unusable credential gets a 401/403 with a reason
  instead of a failed `initialize`. Behind Cloudflare Access (`auth/cf_access.py`, opt-in via
  `MCPE_CF_ACCESS_TEAM_DOMAIN` + `MCPE_CF_ACCESS_AUD`) the signed `Cf-Access-Jwt-Assertion` maps
  its email to the user of that name (the team's signing keys come from `auth/jwks.py`, a cache keyed by JWKS URL that never fetches on the event loop); `principal.resolve` trusts it only on requests carrying the
  bridge's internal header (`runners.builtin.is_internal`), never on the rest of `/api` (CSRF). The
  global switch is the row's `enabled` (surfaced as the `control_mcp` setting) and the per-user
  switch is `User.control_mcp`. `/api/mcp` checks both on every request.
- **Standard logging** (`logconfig.py`): with debug off, one scrubbed stderr handler on the
  `app` logger at `MCPE_LOG_LEVEL` (INFO); uvicorn's access log is silenced unless
  `MCPE_ACCESS_LOG` (debug re-opens it). The supervisor logs each server's start, failed
  attempts, terminal failure (hint + the tail of its own log), crash, idle stop and stop
  there, so a failure's reason reaches the container log without debug mode; debug mode
  removes that handler and takes over. A client hanging up mid-POST, which the MCP SDK
  logs as an ERROR traceback, is demoted to one DEBUG line in the control plane and every
  bridge (`logconfig.quiet_client_disconnects`). A startup attempt's failure also lands in
  `last_error` while retrying (cleared on running). Setup/checkout shells run behind
  `unit.DPKG_REPAIR_PREAMBLE`, which runs `dpkg --configure -a` as root when dpkg reports
  an interrupted run (a setup killed mid-apt otherwise breaks every later attempt).
  Per-server `start_timeout_s` / `repo_build_timeout_s` override the instance deadlines,
  outside `config_hash`.
- **Health checks** (`supervisor.unit.HealthCheck`, issue #225): an optional per-server
  tool call (through the bridge's loopback `/mcp`, so never usage or idle traffic) or,
  for npx/uvx/command, a shell command run like setup (`DPKG_REPAIR_PREAMBLE`, child env
  and cwd). It runs at the end of `_await_ready` as its own `health` phase under the same
  deadline (a failure is an ordinary `_AttemptFailed`), and, with
  `health_check_interval_s`, the reconcile sweep hands each unit its current check
  (`tick_health_check`), which runs a due one against a live running unit off the sweep.
  A periodic failure sets `unhealthy` with `health_failing` (no restart: the sweep only
  re-derives a crashed `unhealthy`), and a passing check returns it to `running`. Outside
  `config_hash`; `health_check_command` needs the local-runner permission.
- **Debug mode** (`debug.py`, `MCPE_DEBUG=true`): deliberately maximal. TRACE logging for every
  logger in the control plane and every bridge (they inherit the env; bridges also run uvicorn at
  `trace`), every SQL statement (values hidden by `hide_parameters`), `TraceMiddleware` logging each request's arrival and headers, its body as the app reads it,
  response start, every streamed event and a summary, excepthooks + faulthandler + asyncio debug,
  and the admin-only `GET /api/debug` bundle. Every line passes through `debug.scrub` (and headers
  through `debug.fingerprint`): never log a usable credential. Off, none of it is installed and the
  route 404s. New failure paths should log through a module `logger` so debug mode picks them up.
- **Group registry** (`groups/`): the `groups` runtime setting is the single source of truth
  mapping a group name to its members — either `"*"` (every registered server, present and
  future, except the built-in control MCP server) or an ordered list of server ids. Each group is served at `/g/<name>/mcp`: a
  control-plane-hosted FastMCP mounting a proxy per running member, tools namespaced by slug,
  kept current after each reconcile via the supervisor's `on_converged` hook. The members sit in
  one `AggregateProvider` per group, and a membership change builds a new one and swaps it into
  the bundle in one assignment (`GroupHub._install`), so the group's stateful sessions (the
  handshake-era back-channel for pushed roots/sampling/elicitation) survive it and see it at
  once, a request in flight keeps the snapshot it started with (never mutate a live provider
  list: FastMCP re-indexes it after awaiting), and the replaced snapshot's extension runtime is
  closed rather than left in the bundle's scope. A parked turn resumes only while every
  member it reached is still mounted. Every membership change is announced as
  `list_changed` (`GroupHub._announce`): to the handshake-era connections `_Sessions` remembers (the
  SDK `Connection`, never the per-request `ServerSession` facade), on their standalone stream, and on a `2026-07-28` caller's `subscriptions/listen` stream (the
  bundle serves it with the SDK's `ListenHandler`, which is also what makes it advertise
  `listChanged` to those callers). An instance is rebuilt
  only after a teardown (an auth-affecting write or a failed sync), and the torn-down one
  drains its in-flight requests before closing, so a call that tears down its own group still returns;
  standalone GET streams and `subscriptions/listen` POSTs (by `Mcp-Method`, trusted only on a non-handshake `MCP-Protocol-Version`, where the SDK checks it) don't hold members awake; a turn that would park after a teardown detached its table (`_ParkedTurns.closed`) has its input request refused instead
  (the hub owns each sub-app's lifespan; Starlette doesn't run mounted lifespans). There is no
  special-case name — `all` is just a conventional entry with members `"*"`. The registry is
  validated at write time and again at startup (`registry.validate_at_startup` fails the boot
  on an unknown member id, naming the offending group + server); an unknown group name 404s at
  request time and an empty group serves a valid tool-less bundle. Auth runs through the same
  `enforce()` with a synthetic `group:<name>` pseudo-server: bearer requires a matching
  `group:<name>`-scoped (or `all`) token, and members stricter than the default provider are
  excluded when the default is `none`. There is no `/s/all` — single servers live only under
  `/s/<slug>`, groups only under `/g/<name>`, so `all` is now an ordinary server slug.
- **Auth** (`auth/`): two independent layers per request — a Host/Origin allowlist middleware
  (DNS-rebinding defense) plus pluggable per-server bearer auth on `/s` and control-plane bearer
  auth that gates the sensitive `/api` routers only when enforcement is on (default `auto`: when
  the box is exposed off-host); `/api/health*` and `/api/auth/status` stay public. See README
  "Security" for the full model.
- **Multi-user control plane** (`auth/principal.py`, `auth/policy.py`, `api/users.py`): WHO is
  resolved in exactly one place (`principal.resolve` — enforcement off ⇒ synthetic local admin,
  `MCPE_ADMIN_TOKEN` ⇒ env admin, a user-less control token ⇒ legacy admin, a user-bound one ⇒
  that user's role/flags) and WHAT they may do lives entirely in `policy` (server/token
  visibility, the local-runner permission, member token-scope limits) — routers call those
  predicates, never re-derive rules. Users hold no passwords: credentials are `control` tokens
  bound via `Token.user_id`; `Server.owner_id` (NULL = admin-owned, the upgrade default) drives
  visibility, and non-visible resources 404 like nonexistent ones. A provider access token on
  the SSO issuer resolves read-only through the Linked identity (`oidc.access_token_user`), but
  only at the control MCP's gate and inside its in-process `/api` calls (`principal.control_call`)
  and for the `oauth` provider's owner/admin pass-through, never on the rest of `/api`. Ownership is identity, not
  launch config — it stays out of `config_hash`, so reassigning never bounces a bridge. This is
  authorization, not isolation: local runners execute as the process user (README "Security",
  trust caveat).
- **SSO and Sign-in sessions** (`auth/oidc.py`, `auth/sign_in.py`, ADR-0004): `/api/auth/oidc/login`
  and `/callback` (public `api/auth` router) run code + PKCE against the one configured provider,
  with state/nonce/verifier/next in a sealed per-state cookie, and match the person to exactly one
  User by name (the Linked identity, `User.oidc_issuer`/`oidc_subject`, is stored on success).
  A `SignInSession` row (cookie hash, like `Token`) backs an HttpOnly SameSite=Strict cookie.
  `principal.credential_principal(sign_in=...)` honors it only when `sign_in.accepts` (an `/api`
  path other than `/api/mcp`, no `Authorization` header) and the `X-MCPE-CSRF` header (an HMAC
  of the row id, handed out by `/api/auth/status`, the one route that reads the cookie without
  it) matches. The bearer provider and the control MCP gate never pass it. `/s`, the group hub
  and the control MCP's inner calls drop the cookie and CSRF header (`sign_in.BROWSER_HEADERS`).
  Sessions end on logout, user deletion, and a settings write changing `oidc_enabled`,
  `oidc_discovery_url` or `oidc_client_id` (`registry.settings.write`). Tests drive a fake
  provider (`tests/fake_idp.py`) installed as `oidc.TRANSPORT`.
- **Catalog** (`catalog/`): backend proxies public MCP directories (official registry, Glama) into
  reviewable launch specs; the SPA stays same-origin. `catalog/mirror.py` keeps a local copy of
  each directory (`<data_dir>/catalog-mirror.db`, a cache, never desired state) synced in the
  background, and sources read it before going live, so browsing survives an upstream outage.
- **Frontend** (`frontend/src/`): SvelteKit (Svelte 5) SPA, `adapter-static`, no SSR — rendered
  entirely in the browser, served by the backend catch-all. Lifecycle controls are shared
  components, not per-page copies: `ServerActionButton` (start/stop/retry, with
  `primaryServerAction` deciding which) and `RestartButton` (a server or a whole group) are
  rendered by the dashboard card, the server page header, and the group member rows alike;
  both expose a bindable `busy` so a page can gate its own work on the op it started. Tool
  labels are edited in exactly one place too — `ToolLabelModal`, a dialog holding a local
  draft that Save stages into the page's batch (the tool rows clamp long descriptions and
  only open it), and the batch's Apply bar floats above the page so it is reachable from
  anywhere in a long tool list. Charts are
  [LayerChart](https://layerchart.com) (the Svelte 5 charting library shadcn-svelte's charts
  are built on); it takes its colours from CSS variables, which `app.css` maps onto this
  app's tokens (`.lc-root-container` / `.lc-tooltip-root`) so charts inherit the one-accent
  design system rather than importing a second one. Fixed-geometry visuals (the usage
  punchcard, proportional row bars) stay plain DOM — a charting library adds nothing there.

## Conventions

- Route order matters: `/api` and `/s` routers are registered before the SPA catch-all mount so
  they win over the client-side router (`backend/app/main.py`). Keep new API/proxy routes above it.
- Svelte runes mode is forced everywhere via `compilerOptions.runes` (the `sveltekit()` plugin in `frontend/vite.config.ts`; SvelteKit 3 dropped `svelte.config.js`)
  — the codebase is Svelte 5; write runes, not legacy reactive syntax.
- Backend dependencies are lockfile-driven: change `pyproject.toml`, then run `uv lock` so the
  committed `uv.lock` stays in sync for reproducible installs (the Docker build prefers `--frozen`,
  falling back to a resolve).
- Config is env vars prefixed `MCPE_` (`backend/app/config.py`; table in README "Configuration").
- Version derives from the GitHub release tag — never hardcode a version string. The CI release
  workflow (`.github/workflows/docker-image.yml`) passes the tag as `APP_VERSION`; the `Dockerfile`
  sets it as `ENV MCPE_VERSION`; `app.__version__` (`backend/app/__init__.py`) reads `MCPE_VERSION`
  first, then the adjacent `pyproject.toml` (source tree), then installed metadata. `backend/pyproject.toml` /
  `frontend/package.json` versions are source metadata that only track the dev line (the tag wins
  at deploy); bump them when cutting a release and run `uv lock`.
- Cutting a release: ONLY when the user explicitly asks for one — never on your own, never as
  the follow-up to a merge or a version bump. Dispatch the release workflow (it's an outward,
  hard-to-undo action: it creates the `v<version>` tag, publishes the GitHub release and moves
  the image's `latest`/`beta`/`X.Y`/`X` tags) with the version the user names, from the ref
  they name (default `main`): `gh workflow run docker-image.yml --ref main -f version=X.Y.Z
  -f channel=release`, or the GitHub MCP `actions_run_trigger` with the same workflow, ref and
  inputs. The workflow writes the title and notes itself (an OpenRouter free model via
  `pacnpal/free-ai-release-notes`, from every commit since the previous `v*` tag, in this
  repo's house style; needs the `OPENROUTER_API_KEY` repo secret), so don't write or edit
  notes unless asked. A pushed `vX.Y.Z` tag does the same, so don't push version tags either
  unless asked. `channel=dev`/`beta` only builds a channel-tagged image and releases nothing.
- A new runner, or a new meaning for a launch field, updates the control MCP in the same PR:
  the `create_server` / `update_server` descriptions (`backend/app/control_mcp.py`) and the
  `INSTRUCTIONS` flows (`backend/app/runners/builtin.py`) are the only docs an agent sees.
  `test_create_server_names_every_runner` fails CI when a runner in `RUNNERS` is missing.
- Add a catalog directory as a plugin: one `Source` module + one line in the source registry
  (`backend/app/catalog/README.md`).
- UI screenshots in `docs/screenshots/` (shown in the README) are generated by shot-scraper, not
  hand-edited. When you change the UI, the Screenshots workflow (`.github/workflows/screenshots.yml`)
  refreshes them on a push to `main` or manual dispatch, committing the new PNGs in place. If you add
  or remove a screen, update `shots.yml` (the shot list, source of truth) and the README gallery to
  match. Regenerate locally: `make build`, then `bash scripts/screenshots-serve.sh`, then
  `shot-scraper multi shots.yml --retina`.

## Agent skills

### Issue tracker

Issues and PRDs are tracked in GitHub Issues for `pacnpal/mcpelevator`. See `docs/agents/issue-tracker.md`.

### Triage labels

Use the canonical `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, and `wontfix` labels. See `docs/agents/triage-labels.md`.

### Domain docs

This repo uses a single-context layout with `GLOSSARY.md` at the root and ADRs under `docs/adr/`. See `docs/agents/domain.md`.
