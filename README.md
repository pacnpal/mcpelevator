# mcpelevator
[![Build and Push Docker Image](https://github.com/pacnpal/mcpelevator/actions/workflows/docker-image.yml/badge.svg)](https://github.com/pacnpal/mcpelevator/actions/workflows/docker-image.yml)

![GitHub Container Registry](https://cdn.jsdelivr.net/gh/JMcrafter26/badges@main/src/assets/available/github-container-registry/cozy.svg)

**Elevate MCP servers into authenticated HTTP endpoints. Self-hosted, in one container.**

Most [MCP](https://modelcontextprotocol.io) servers ship as **stdio** programs (`npx -y …`, `uvx …`, a command, a docker image). Stdio only works when the client can spawn the process locally, which **phones and most "any device" setups can't do**. mcpelevator runs those servers for you and exposes each one as a remote **Streamable HTTP** endpoint (the transport Claude mobile, Flutter clients, etc. connect to). Add a server, press start, copy the URL into your client. Each server can also opt into a plain **REST/OpenAPI** surface (`/s/<slug>/rest/<tool>`), so curl, automation, and GPT Actions can call its tools without speaking MCP.

Already-remote servers work too: point mcpelevator at an existing Streamable-HTTP/SSE MCP URL (the `remote` runner) and it proxies that upstream behind the same auth, supervision, and per-client copy menu as a local one — handy for putting bearer auth in front of a remote server, or giving every client one consistent endpoint.

Not an MCP server at all? Point the `openapi` runner at any REST API's **OpenAPI document**, or the `graphql` runner at any **GraphQL endpoint**, and mcpelevator translates it for you: every operation (or query and mutation field) becomes an MCP tool, served like any other server.

The protocol bridging is done by [FastMCP](https://gofastmcp.com); mcpelevator is the **control plane**: a clean UI, process supervision, security, and onboarding around it.

## How it works

```
[Claude mobile / any MCP client] ──Streamable HTTP──┐
                                                    ▼
  FastAPI ─ /            SvelteKit SPA              (one container, one port)
          ─ /api/*       control plane (SSOT in SQLite)
          ─ /s/<slug>/mcp   one server   ─┐  auth + Host/Origin enforced here
          ─ /g/<name>/mcp   a group       │  (a registry-declared bundle of servers)
                                           ▼
  per enabled server: 1 supervised bridge process (own uvicorn on a loopback port)
      FastMCP proxy(stdio command — or a remote HTTP/SSE URL) → Streamable HTTP   ← fault-isolated, real PID/logs
```

A reconciler converges running processes to the desired state in SQLite (Kubernetes-style), so the system is idempotent and survives restarts.

## Screenshots

Add a server, press start, copy the URL. The dashboard supervises each one — live state, per-server errors, and a copy menu for the endpoint.

Expand a state to see its servers. The 24-hour calls chart marks recorded unhealthy transitions, with hourly counts and the first onset time in UTC. Security posture lists running servers that currently accept unauthenticated requests. Choose **Require a token** and confirm the named servers to switch them to bearer authentication.

[First-run setup](docs/screenshots/first-client.png) guides an administrator through adding a Server, starting it, copying its URL, connecting a client and protecting the endpoint with a token.

![Servers dashboard — fleet overview with requests, exposure, and server lifecycle controls](docs/screenshots/servers.png)

<table>
  <tr>
    <td width="50%"><img src="docs/screenshots/catalog-browse.png" alt="Catalog"><br><b>Catalog</b> — search public MCP directories.</td>
    <td width="50%"><img src="docs/screenshots/catalog-search.png" alt="Search the catalog for a server"><br><b>Search &amp; install</b> — pick a version, install with one review.</td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/add-server.png" alt="Add a server form"><br><b>Add a server</b> — npx, uvx, a command, a remote URL, an OpenAPI document, or a GraphQL endpoint.</td>
    <td><img src="docs/screenshots/settings.png" alt="Network access controls"><br><b>Network</b> — review exposure, allowed hosts and console authentication.</td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/instance-server-auth.png" alt="Server authentication defaults and OAuth settings"><br><b>Server auth</b> — configure endpoint authentication and upstream OAuth.</td>
    <td><img src="docs/screenshots/instance-runtime.png" alt="Runtime switches, idle shutdown and usage retention"><br><b>Runtime</b> — configure runners, idle shutdown and usage retention.</td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/tokens.png" alt="Tokens with server and group scopes"><br><b>Tokens</b> — create a scoped credential, copy its value once and revoke it.</td>
    <td><img src="docs/screenshots/users.png" alt="Users and their access controls"><br><b>Users</b> — manage accounts, linked identities and login credentials.</td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/server-detail.png" alt="Memory server Overview with Ready status, endpoint, and client connection instructions"><br><b>Server Overview</b> — copy the endpoint or choose a client recipe.</td>
    <td><img src="docs/screenshots/sso.png" alt="OpenID Connect provider configuration"><br><b>Single sign-on</b> — configure the provider, access rules and SCIM provisioning.</td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/settings-help.png" alt="Help: client URLs, common tasks, troubleshooting and docs"><br><b>Help</b> — the URLs to connect, where common jobs live, and first steps when something breaks.</td>
    <td><img src="docs/screenshots/settings-about.png" alt="About: version, signed-in user, instance URL and project links"><br><b>About</b> — the running version, who you're signed in as, and the instance URL.</td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/settings-plugins.png" alt="Plugins section with registry and GitHub installation options"><br><b>Plugins</b> — browse reviewed plugin versions, install from GitHub, or add an independent registry.</td>
    <td><img src="docs/screenshots/usage.png" alt="Usage dashboard — totals, calls over time, an activity grid, and a per-tool breakdown"><br><b>Usage</b> — what every server and tool is actually being called, and what never is.</td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/groups.png" alt="Groups page with a group endpoint, running-member count and member states"><br><b>Groups</b> — bundle servers under one MCP URL and manage their membership.</td>
    <td><img src="docs/screenshots/activity.png" alt="Activity showing timestamped server changes"><br><b>Activity</b> — recent lifecycle, health, configuration and access changes.</td>
  </tr>
</table>

<details>
<summary>Dark theme and mobile</summary>

<img src="docs/screenshots/servers-dark.png" alt="Servers dashboard in the Dark theme">

<img src="docs/screenshots/servers-mobile.png" alt="Servers dashboard on a phone-width viewport" width="360">

</details>

## Quickstart (Docker)

```bash
docker compose up --build
# open http://127.0.0.1:8080
```

The image is batteries-included (Node/npx + Python/uv preinstalled, plus a native build toolchain — `build-essential`, `cmake`, `pkg-config`, Go, Rust — for servers that compile native extensions on install), so `npx`/`uvx` servers run with no extra setup. Need a tool beyond that (or a newer toolchain than Debian ships)? Set `MCPE_APT_PACKAGES` to install extra Debian packages at container startup (see **Configuration**), or derive your own image (`FROM ghcr.io/pacnpal/mcpelevator`). Data (SQLite + package caches) persists in the `mcpe-data` volume. By default the port is published to host loopback only. See **Security**.

## Quickstart (Unraid)

A Community Applications template lives in
[pacnpal/unraid-templates](https://github.com/pacnpal/unraid-templates)
(`mcpelevator.xml`). It ships the recommended self-hosted-box setup out of the box:
**host networking** (so the LAN gate sees real client IPs), appdata persisted to
`/mnt/user/appdata/mcpelevator`, and `MCPE_ALLOW_PRIVATE_LAN=true` so the headless box
is reachable from your LAN on first boot — the admin token is printed once to the
container log for you to log in with. Full walkthrough (install, first login, updating,
troubleshooting): [docs/unraid.md](docs/unraid.md).

### Native application companions

Run the companion in the workstation's interactive session alongside the native app.
Keep mcpelevator in Docker or on Unraid and connect it to the integration's supported
MCP server. See [companion placement and handoff checks](docs/unraid.md#native-application-companions).

## Quickstart (local dev)

```bash
# backend (control plane) on http://127.0.0.1:8080
cd backend && uv sync && uv run uvicorn app.main:app --reload

# frontend (HMR) on http://localhost:5173, proxies /api and /s to :8080
cd frontend && npm install && npm run dev
```

Or use the `Makefile`: `make dev-backend`, `make dev-frontend`, `make build`, `make test`, `make docker`.

## Adding a server

Via the API (the UI add-flow wraps this):

```bash
curl -X POST http://127.0.0.1:8080/api/servers -H 'content-type: application/json' -d '{
  "name": "Memory", "runner": "npx", "command": "npx",
  "args": ["-y", "@modelcontextprotocol/server-memory"],
  "setup_script": "command -v node >/dev/null", "enabled": true
}'
```

Then point any MCP client at `http://127.0.0.1:8080/s/memory/mcp`.

### Connect from a stdio-only MCP client

Some MCP clients can only launch a local command over stdio. On Windows, macOS,
or Linux, install [Node.js](https://nodejs.org/) (which includes `npm` and `npx`),
then add [mcp-remote](https://github.com/geelen/mcp-remote) as the local bridge in
the client's `mcpServers` config:

```json
{
  "mcpServers": {
    "memory": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "https://mcp.example.com/s/memory/mcp"]
    }
  }
}
```

For a group, replace the server URL with its `/g/<name>/mcp` URL. If the endpoint
uses plain HTTP, append `"--allow-http"` to `args` only for loopback or a trusted
private network. Clients that support Streamable HTTP natively should use the
mcpelevator URL directly and do not need this bridge.

For a bearer-protected server or group, use the environment-variable header form:

```json
{
  "mcpServers": {
    "memory": {
      "command": "npx",
      "args": [
        "-y",
        "mcp-remote",
        "https://mcp.example.com/s/memory/mcp",
        "--header",
        "Authorization:${AUTH_HEADER}"
      ],
      "env": { "AUTH_HEADER": "Bearer <YOUR_TOKEN>" }
    }
  }
}
```

Keeping the space-containing header value in `env` avoids argument-quoting bugs in
Windows clients. The token is still stored in the client config, so protect that
file. To diagnose an unauthenticated endpoint independently of the host client, run:

```bash
npx -p mcp-remote@latest mcp-remote-client https://mcp.example.com/s/memory/mcp
```

### Install from a source repository

Some MCP servers are never published to npm or PyPI: their README says "clone, build, run"
(for example [ooples/mcp-console-automation](https://github.com/ooples/mcp-console-automation)).
A local-runner server (`npx`, `uvx`, `command`) can launch from a git checkout that
mcpelevator manages:

- **`repo_url`** — the repository (`https://`, `ssh://`, `git://` or `git@host:path`; GitHub
  `owner/repo` shorthand and `…/tree/<ref>` page URLs are accepted). It's cloned into
  `<data_dir>/repos/<server id>`.
- **`repo_ref`** — a branch, tag or commit (blank = the default branch). It's fetched on
  every activation; if the fetch fails and an earlier checkout exists, that one starts.
- **`post_clone_script`** — the install/build steps (`npm ci`, `npm run build`, `uv sync`,
  …), run with `/bin/sh -e -c` inside the checkout, **only** when the checked-out commit or
  the script itself changed since its last successful run. A restart doesn't rebuild.
- The **command** then runs with the checkout as its working directory (a relative `cwd`
  is taken inside it), e.g. `node dist/mcp/server.js`.

In the UI, **Add → From GitHub** takes a repository URL (an SSH address or an https URL with
a token is kept as the clone URL) and detects what it can from the root manifests:

- `package.json`: the install command follows a declared `packageManager`, else the
  lockfile (`npm ci`, otherwise `npm install`; pnpm and Yarn run through Corepack via `npx`, since Node 25+ no longer ships
  it, and Yarn installs a `node_modules` tree rather than Plug'n'Play). A `build` script is
  added as a step unless `prepare` already runs it on install (never assumed for Yarn). The
  start command comes from `bin` (a non-JS bin is made executable after the build), else
  the `start` script (`npm run --silent start`), else `main`.
- `pyproject.toml`: `uv sync` (`--frozen` with a `uv.lock`), then `uv run --no-sync <script>`.
  A legacy Poetry project (no `[project]` table) is installed with `uv pip install .` into
  the checkout's `.venv` and flagged for review before it starts. So is a project with no
  `[build-system]` (and no `tool.uv.package = true`), whose entry point `uv sync` won't install.
  The build and the server both run without the control plane's own `VIRTUAL_ENV` /
  `UV_PROJECT_ENVIRONMENT`, so they share the checkout's `.venv`.

Anything it can't work out is left blank with the reason; every step is editable in the
review form and later on the server's edit page (**Source repository**). Over the API,
send the fields directly:

```bash
curl -X POST http://127.0.0.1:8080/api/servers -H 'content-type: application/json' -d '{
  "name": "Console automation", "runner": "command",
  "command": "node", "args": ["dist/mcp/server.js"],
  "repo_url": "https://github.com/ooples/mcp-console-automation",
  "post_clone_script": "npm ci", "enabled": true
}'
```

`GET /api/catalog/repository?url=…` returns the detected draft without creating anything.
The checkout and build run under `MCPE_REPO_BUILD_TIMEOUT_S` (15 minutes by default) rather
than the start timeout, and show as the **checkout** startup phase with their output in the
server's logs. Editing any of the three fields restarts the server (rebuilding when the
commit or script changed); deleting the server deletes its checkout. Like setup scripts,
the post-clone script runs as the mcpelevator process user with the server's environment,
so it is gated by the same local-runner permission. Private repositories work with
credentials in the URL (`https://<token>@github.com/…`, stored as plain config like `env`)
or an SSH key available to the process user. The image ships the SSH client; in Docker,
mount the key and a `known_hosts` entry for the host into the container user's `~/.ssh`
(git won't prompt to accept an unknown host key).

### Per-server setup and startup retries

`setup_script` is optional and supported only by the `npx`, `uvx`, and `command`
local runners. Before every startup attempt, mcpelevator runs it with
`/bin/sh -e -c` as the mcpelevator process user, using the local MCP child's initial
effective environment and working directory. Files and other external effects persist
according to where the script writes them. Shell-local changes such as `export`, `cd`,
and aliases end with the setup shell and do not carry into the MCP child. Scripts must
be safe to run again. Docker setup belongs in the image, and a `remote` server has no
local setup process.

The script is stored as plain server configuration, and its combined stdout/stderr goes
to the authenticated server logs. Treat both the script and its output as sensitive.
The official container currently runs as root, so setup scripts in that container do
too. Across a container replacement, only mounted or otherwise persistent paths and
package caches configured on those paths survive. `MCPE_APT_PACKAGES` is different: it
is global container bootstrap for extra Debian packages before mcpelevator starts, not
per-server setup.

#### Per-server cache

Each local (`npx`, `uvx`, `command`) server gets its own cache directory,
`<data_dir>/cache/<server id>` (`/data/cache/<id>` in Docker). Its setup script, its
post-clone script and the launched server all see `XDG_CACHE_HOME` set to it and
`PLAYWRIGHT_BROWSERS_PATH` set to its `ms-playwright` subdirectory, so Hugging Face models,
fastembed/onnx caches, anything else following `XDG_CACHE_HOME`, and Playwright browsers
land on the data volume and survive a container recreate. A setup script's
`npx playwright install chromium` installs where the server will look. Setting either
variable in the server's `env` overrides it for that server. The npm and uv caches stay
shared across servers (`npm_config_cache` / `UV_CACHE_DIR` under `/data` in the image).
Docker-runner servers keep their own filesystem and are unaffected.

When a download was cached corrupt (an embedding model failing with `TAR_BAD_ARCHIVE`, say),
**Clear cache** on the server page (or `POST /api/servers/{id}/cache/clear`, or the built-in
server's `clear_server_cache` tool) deletes that server's directory and returns the bytes
freed. A location set by the server's own `env` override is not cleared. It needs the same access as restart. An enabled server is stopped first and
restarted after the delete, so it downloads afresh; a disabled one is only cleared.
Deleting a server deletes its cache directory.

Each startup attempt runs setup, launches the bridge, and checks readiness. Setup and
readiness each get a separate `MCPE_START_TIMEOUT_S` window. A server can set its own
**startup timeout** (`start_timeout_s`, and `repo_build_timeout_s` for a repository
checkout) in its form; blank inherits the instance default. Raise it for a setup that
installs system packages or downloads a browser (`playwright install --with-deps`), which
can outlast two minutes on a cold container. A change applies from the next start and
never restarts a running server. Failed setup, bridge launch
or readiness, and exits before a stable run retry the full attempt, including setup.
`MCPE_RESTART_BUDGET` defaults to 5 attempts, with waits of 2, 4, 8, then 16 seconds;
further waits stay at 16 seconds. After `MCPE_RESTART_STABLE_S` (60 seconds by default)
of uninterrupted running, the retry budget is restored. Stop cancels startup and any
pending retry. While attempts are failing, the server's `last_error` carries the latest
one (`attempt 1/5 failed: setup exited with code 100`), and it clears once the server is
running.

Readiness only proves the bridge answers `tools/list`. An optional per-server **health
check** proves more: either a **tool call** (`health_check_tool` plus
`health_check_arguments`, called through the bridge as clients see it; fails on an error
result; any runner) or, for npx/uvx/command servers, a **shell command**
(`health_check_command`, run like the setup script with the server's environment and
working directory; fails on a non-zero exit). It runs once the server answers, inside the
startup timeout, and a failure fails that attempt (`health check failed: …` in
`last_error`, its output in the server's log under an `attempt N/M: health` marker).
With `health_check_interval_s` (10 seconds or more; blank = at startup only) it also runs
while the server is running: a failure marks the server `unhealthy` — `/api/health/{slug}`
answers 503 and `/s/<slug>` stops routing to it — without restarting it, and a later
passing check returns it to `running`. Checks are never counted as usage, never run
against an idle server, and never keep one awake. A change applies from the next start or
check and never restarts a running server.

Stopping a server mid-setup (a disable, a restart, or the setup's own timeout) kills the
script. A package install killed part-way leaves dpkg interrupted, and from then on
every `apt-get` refuses with "dpkg was interrupted, you must manually run
'dpkg --configure -a'". So before each setup and checkout, when dpkg reports an
interrupted run and the script runs as root, mcpelevator runs `dpkg --configure -a`
first (the repair apt asks for, which removes nothing) and says so in the server's log.

Server starts, failed attempts, terminal failures (with the hint and the last lines of
the server's own output), crashes of a running server, idle stops and stops reach the
container log at INFO without debug mode; `MCPE_LOG_LEVEL` adjusts that. The per-request
access log stays out of it unless `MCPE_ACCESS_LOG=true` or debug mode is on.

An enabled server in `failed` or `unhealthy` state can be retried in the UI without
changing its saved configuration, or through the API:

```bash
curl -X POST "http://127.0.0.1:8080/api/servers/<server-id>/retry"
```

### Restart

**Restart** bounces an enabled server's bridge without touching its saved
configuration: the process is stopped and re-activated, and readiness re-runs
discovery — so it's how you pick up **new or renamed tools** an upstream server has
added since it started. It works from any live state (`running`, `idle`, `starting`,
`failed`), unlike Retry, which is only offered on a terminal failure. The button sits
in the server page header and in each card's ⋯ menu; over the API:

```bash
curl -X POST "http://127.0.0.1:8080/api/servers/<server-id>/restart"
```

A group can be restarted too (**Workloads → Groups**), which restarts each of its
enabled members — a group hosts no process of its own, so its bundle is only as fresh
as the members behind it. The same section lists every member with its own
start/stop/retry and restart controls, so one misbehaving server in a bundle can be
bounced without leaving the page:

```bash
curl -X POST "http://127.0.0.1:8080/api/groups/<name>/restart"
# -> {"name": "…", "restarted": [...], "skipped": [<disabled>], "failed": [<teardown blew up>]}
```

Members are bounced one at a time, so a large group's restart takes as long as the sum
of its members' shutdowns. A member whose teardown fails is reported in `failed` and the
rest of the batch continues.

### Idle shutdown (wake-on-request)

Every enabled server normally keeps a resident bridge process. On a box with many
registered servers, turn on **idle shutdown**: after a configurable window with no
traffic, the supervisor stops the bridge (state **idle**) and the proxy transparently
restarts it on the next request — the request is held until the server is ready
(bounded by `MCPE_START_TIMEOUT_S`), so clients just see a slower first call, not an
error. Memory then scales with what's *in use*, not with what's registered.

Set the global default in **Instance → Runtime → Idle shutdown** (`idle_timeout_s`, seconds;
`0` = off, the default — existing installs keep today's always-running behavior),
and override it per server in the server form (blank = inherit, `0` = pin the server
always-on). Idle servers report a passing `/api/health/{slug}` status (`"idle"`) so
load balancers don't eject a deliberately-sleeping endpoint. Group (`/g`) traffic
counts as activity for the group's members, but doesn't wake already-idle ones.
A request waiting on a client's answer (see below) keeps the group members it reached
running until it resumes or ends. Through `/s`, the control plane can't see a server
waiting like this, so a server whose idle timeout is shorter than its client takes to
answer can stop under the request, and the client is told to send it again. An idle
timeout of 10 minutes or more never hits this, since a waiting request ends by then.

### Try a tool from the dashboard (playground)

A running server's detail page lists its discovered tools — each with a **Try it**
panel that builds an argument form from the tool's JSON input schema (with a raw-JSON
fallback for complex shapes) and invokes the tool through the control plane. No MCP
client or data-plane token needed: it's the fastest way to verify a server actually
works — not just that it started — before pointing a real client at it.

### Disable specific tools

Some servers ship internal-only or rarely-used tools that just waste the model's
context. On a running server's detail page, each discovered tool has a **toggle
switch** — flip one off and mcpelevator hides that tool from **every** exposed
surface: the MCP `tools/list`, the REST/OpenAPI routes, and any group the server
belongs to. Hiding also **disables**: a hidden tool is refused if called by name, so
a client holding a stale list can't still invoke it.

Tool names are matched exactly — an MCP name may legitimately contain surrounding
whitespace, and rewriting it would stop the hide from reaching the real tool.

The hide list lives on the server (`disabled_tools`), so it **persists across bridge
and container restarts** like the rest of the server's config. The default is to
expose every tool; toggling one restarts that server's bridge to re-apply the filter
(a few seconds), and a re-enabled tool reappears on the next discovery. Set it over
the API too: `PATCH /api/servers/<id>` with `{"disabled_tools": ["internal_tool"]}`
(send `[]` to expose everything again).

### Rename tools and rewrite their descriptions

A tool's name and description are the whole interface a model gets — and some servers
ship poor ones. When you can't fix that upstream (a closed-source or paid endpoint),
override it here instead. Each tool row on the server detail page has an **edit**
button that opens the label editor — one dialog, so a long upstream description never
stands between you and the fields — with three optional entries:

- **Name** — what clients call the tool. A renamed tool answers to its **new name
  only**, exactly as if the upstream server had been rebuilt, unless you keep the
  old name as an alias.
- **Description** — the text the model actually reads.
- **Also answers to** — aliases: extra names, one per line, that still call the tool
  but never appear in its tool list. Use them to keep an old name working after a
  rename, yours or the upstream's (an OpenAPI document that drops its `operationId`s
  renames every tool, for instance). They work on `/s` and through groups, not on
  REST. A name another tool already answers to is refused when you save, and if the
  upstream later adds a tool of that name, the real tool wins.

Leave a field empty to keep what the upstream declares; they're independent, so
you can rewrite a description without renaming, or vice versa. Overrides apply to
**every** surface at once — MCP, REST (the tool is served at `/rest/<new-name>` and
appears that way in the generated OpenAPI), and any group the server belongs to.

Overrides are staged alongside the enable/disable switches: edit as many tools as you
like, then click **Apply** once to save the batch in a single bridge restart. The
Apply bar follows the page, so a change staged at the top of a long tool list can be
saved without scrolling back to it. They're
keyed by the tool's upstream name, so an override survives being renamed again. Over
the API: `PATCH /api/servers/<id>` with
`{"tool_overrides": {"do_thing": {"name": "run_report", "description": "Runs the report.", "aliases": ["do_thing"]}}}`
(send `{}` to restore every tool's upstream labels).

### Server requests: roots, sampling and elicitation

An MCP server can send requests back to its client: `roots/list` (which directories
the client is working in), `sampling/createMessage` (ask the client's model to generate
text), and `elicitation/create` (ask the user for input). A `remote` server's bridge
opens a separate upstream session for each request, so these reach the right client.

Clients on the newer sessionless MCP protocol (`2026-07-28`, the default for FastMCP 4
and MCP SDK v2 clients) can't be sent a request in the middle of a call. For one of
those, the bridge returns the server's request to the client as an
`InputRequiredResult`, the client answers and sends its request again, and the bridge
hands the answer back to the server, which has been waiting the whole time. This works
for tool calls, resource reads and prompts, on `remote` servers, stdio servers with
**Client requests** on (below), and groups. A client that's asked something and doesn't
come back within 10 minutes is treated like one that cancelled. At most 256 requests
per server or group wait like this at once; past that, the server's request is refused
and the call carries on without it. A membership change doesn't drop a waiting
request, unless the member it reached is no longer in the group. Clients on the older
handshake protocol get the requests pushed to them, through a group too: groups keep a
session per client for this, and a member starting, stopping or idling doesn't end it.

A remote Streamable HTTP Server can also publish a background job through the MCP
Tasks extension (`io.modelcontextprotocol/tasks`, protocol `2026-07-28`). A client
that negotiates Tasks can reconnect on the same direct or group endpoint with its
original credential to poll, answer a question, or cancel. The publisher sets the
job lifetime. Restarting the bridge or rebuilding the group can invalidate the
gateway handle, in which case a lookup reports the job unavailable. Clients using
ordinary tools can supply the inputs explicitly and use the publisher's status tool
when it provides one. Keep the returned job reference for subsequent reads.

When a group's members change, its clients are told the tool, resource and prompt
lists changed: a handshake-era client on its session's stream, and a `2026-07-28`
client on its `subscriptions/listen` stream if it opened one.

A stdio server (`npx`, `uvx`, `command`, `docker`) is different: its bridge runs **one**
process for every connected client, and a request from that process doesn't say which
client it's for.

- **Default (off): refused.** On a stdio server, `roots/list` is answered with no roots.
  Sampling and elicitation aren't offered to the server at all, so a well-behaved server
  falls back to working without them; one that asks anyway is declined. The server's log
  notifications go to the server's log in mcpelevator, not to a client. Progress notifications still reach the client whose call they belong to,
  because each one carries that call's progress token.
- **On: one request at a time.** Turn on **Client requests** on the server's edit form
  (`serialize_client_requests`; the toggle only appears for stdio runners and the
  setting is ignored for `remote`). The bridge then sends only one request at a time to
  the process, so a request from the process can only be for the client whose call is
  running. It goes to that client if it supports the feature (a client without roots
  support gets no roots; sampling or elicitation is declined), and so do the server's
  log messages. A request the process sends while no call is running is refused as in
  the default. The cost: other requests to **this server** wait their turn (MCP and
  REST alike), so a slow tool call holds up everyone using it. Other servers are
  unaffected.

  Two limits to know before turning it on:
  - A request is matched to a client only by **timing**: the server's request doesn't
    say which call it's for, so it goes to whoever's call is running when it arrives. A
    server that waits until after a call has finished, then asks during the next client's
    call, gets that next client's answer. Turn this on only for servers that ask while
    handling the call that needs the answer, which is the usual pattern.
  - If a client cancels a call, the server keeps working on it, because MCP doesn't pass
    cancellations on. The next call waits up to 10 seconds for the server to finish.
    After that the queue moves on. Until the cancelled call finishes, the server's
    requests are refused for everyone. A call the server never finishes leaves them
    refused until the server is restarted.

  A client on the sessionless protocol gets the server's requests returned to it, as
  described above, and the server stays reserved for that client between rounds.

Over the API: `PATCH /api/servers/<id>` with `{"serialize_client_requests": true}`.
Changing it restarts the server's bridge.

**Upstream stderr on failed calls.** When a stdio server's tool call fails, the real
cause (a traceback, a diagnostic) usually goes to the process's stderr, which only lands
in the server's log. With **Client requests** on, one call holds the process at a time,
so what it writes to stderr meanwhile belongs to that call. Turn on **Attach stderr to
failed calls** (`attach_stderr_on_error`, which needs `serialize_client_requests`) and a
failed tool call (`isError`, or an error the bridge turns into one) gets one more text
block: `[mcpelevator] upstream stderr during this call:` followed by the last 20 lines
the process wrote during that call, at most 2 KB. The server's own secret env values
are replaced with `<hidden>` first (whole, even one spanning lines such as a PEM key),
then each line is scrubbed of credentials the way debug logs are. A successful call gets nothing, and the lines still go to the
server's log as before. It reaches MCP clients, the REST `is_error` envelope and groups
alike. Stdio runners only (`docker` too: the container's stderr); it's refused for
`remote`, `openapi` and `graphql`, and without `serialize_client_requests`. It only helps when the
failure comes back as a failed call: a process that crashes or hangs instead shows up in
the server's log and status. The block is everything the process wrote to stderr while
that call held it, so a server that keeps writing in the background (late output from
work an earlier call started, say) can land some of that in a later caller's error; turn
it on only for servers whose stderr is fine for their callers to see. Changing it
restarts the server's bridge.

### Usage stats (per server, per tool)

**Usage** in the header opens the instance-wide dashboard: totals across every server
you can see, calls over time (bars, a line, or split per server as small multiples), an
activity grid showing which weekday hours the traffic actually lands in — in your own
timezone — and a breakdown you can search, sort (most calls, **least** calls, recently
used, name), filter to used-only, and read as a table or as proportional bars. Sorting
by *least calls* is the fast way to the tools nothing is calling. Every row links to
its server.

Each server's detail page carries the same panel scoped to that one server, answering
the question a rename is usually made against: *has anything actually called this tool?*
Both show, over a **24h / 7d / 30d** window (the dashboard adds 90d):

- **Tool calls** and **other requests** — traffic that wasn't a tool call
  (`initialize`, `tools/list`, the SSE stream). The split is the useful part: a
  server with other requests but zero tool calls means clients are connecting and
  the model is choosing not to call anything, which is exactly when a better tool
  name or description is worth trying.
- **A chart** of the window — bars or an area line, with axes, a hover tooltip
  breaking down the bucket, and hourly buckets for 24h, daily beyond that.
- **A per-tool table** with call counts and when each was last called. A tool
  nothing has ever called stays in the table at `0 / never` rather than vanishing.
  A row named `(other tools)`, badged *unrecognised*, can appear on a server
  reachable without auth: tool names come from the caller, so the number of
  unrecognised ones kept per hour is capped and the rest pool into that row. The
  calls are still counted as tool calls — the tools a running server exposes are
  never capped or pooled, and the row is distinct from a *retired* one, which
  means a name the server used to expose and no longer does. (The exemption reads
  the discovered tool list, which is cleared when a server stops, so counts still
  in memory at that moment are judged as unrecognised.)

Counting happens wherever a call is actually served, so all three exposed surfaces
land in the same counters: `/s/<slug>/mcp`, the REST mirror `POST /s/<slug>/rest/<tool>`,
and a group call through `/g/<name>/mcp` (attributed to the member that owns the
tool, not to the group). Traffic that never reached a bridge — an unknown slug, a
rejected token, a server that isn't running — is never counted, and neither is the
dashboard playground: the panel reports what *clients* did, not what you did while
testing.

Each bucket stores a server id, a tool name, an hour, a count, and when that
count was last written (the "last call" the panels show, which is the flush time
rather than the exact call time). Tool arguments and results are never recorded,
and a bucket's timestamp is dropped with the bucket at the retention cutoff. Counters accumulate in memory and are
written every few seconds, so a hard crash can lose the last few seconds of counts.

Retention is **Instance → Runtime → Usage retention** (`usage_retention_days`,
default `30`, `0` keeps them forever); older buckets are pruned automatically, and a
window never reaches further back than the retention. Over the API:
`GET /api/usage?days=7` for the instance-wide view and
`GET /api/servers/<id>/usage?days=7` for one server. Both are scoped to what the
caller can see — a member's totals sum over the servers they own, never the whole box.

### Activity

Open **Observability → Activity** for timestamped server changes, configuration saves,
and user or token changes. The category and server filters can be bookmarked.
Each server detail page links to its filtered feed. The live view keeps up to
100 recent events automatically. Select **Load older events** to expand that window.
Members see events recorded
during their current ownership of a server. Admins can also see instance events,
deleted servers and lifecycle records from before ownership tracking began.

The feed reads locally recorded events through `GET /api/activity`. Use `category`,
`server_id`, `before` and `after` to filter the newest-first cursor pages.
Local-only records are pruned in batches around a 10,000-cursor window.
Lifecycle events captured for a configured subscriber retain their replay history.

### Deliver lifecycle events to a subscriber

Set `MCPE_LIFECYCLE_SUBSCRIBER_URL` to an HTTP(S) endpoint operated by a trusted
subscriber and restart mcpelevator. The destination receives instance-wide events.
Set `MCPE_LIFECYCLE_SUBSCRIBER_TOKEN` to send a dedicated bearer token over HTTPS.

Each POST carries JSON with `id`, `cursor`, `server_id`, `previous_state`, `state`,
and `occurred_at` (UTC). Events record changes to reconciled Server state,
including idle quiescence, and end with `state: "deleted"` when a Server is removed.
The receiver should deduplicate by `id` and return a 2xx after it has accepted the event.
The persisted cursor advances in order. A crash before acknowledgement is recorded
can deliver the same event again, with the same ID and cursor.

An admin can inspect `GET /api/lifecycle-subscriber` for the acknowledged `cursor`,
`pending` count, `lag_seconds` (age of the oldest pending event), and `last_failure`.
Each attempt has a five-second deadline. Delivery backs off and pauses after three
failed attempts on the next event. Once the receiver is healthy, send
`POST /api/lifecycle-subscriber/replay` with JSON `{}` to resume at the current cursor.
Use `{"after": 0}` to replay all retained events or supply an already acknowledged
cursor to replay just the events after it. The outbox and cursor are stored in
SQLite. Acked events are retained for replay, so its size grows with lifecycle activity.
Unsetting the URL pauses subscriber capture and delivery while preserving its existing outbox. The local Activity feed continues recording.

### Per-server REST/OpenAPI surface

Turn on **REST / OpenAPI** in a server's Exposure section and the same supervised
bridge additionally serves each tool as plain REST behind the identical auth/proxy
path:

```bash
curl -X POST http://127.0.0.1:8080/s/memory/rest/create_entities \
  -H 'content-type: application/json' -d '{"entities": [...]}'
```

- `POST /s/<slug>/rest/<tool>` — body is the tool's JSON arguments; the response is a
  stable envelope `{is_error, content, structured_content}` mirroring MCP semantics
  (a tool's own failure is `is_error: true` in a 200; unknown tool → 404).
- `GET /s/<slug>/rest/openapi.json` — an OpenAPI 3.1 document generated from the live
  tool list (request schemas included), ready to feed to GPT Actions or any OpenAPI
  tooling. `GET /s/<slug>/rest` lists the tools.

**Prefer to run it locally after all?** Every local (stdio) server offers a **Download `.mcpb`** button on its detail page (`GET /api/servers/<id>/mcpb`): a generated [MCPB bundle](https://github.com/anthropics/mcpb) of the server's exact launch config (command, args, env), ready to install in Claude Desktop. It's built on the fly from the same runner spec the bridge launches, so it never drifts from what the elevator runs. Secret env values aren't in it: each one becomes a sensitive prompt the client asks for at install. The bundle also lists the tools the server served last time it ran, under their upstream names. Every manifest is checked against the official MCPB 0.2 schema before it's served, and one that fails is refused instead of handed to a client that would reject it. Remote servers have nothing to run locally and don't offer one.

**Already remote?** Use the `remote` runner to proxy an existing Streamable-HTTP/SSE MCP URL — no local process. The launch spec reuses the same fields: `command` is the upstream URL, `args[0]` is the transport (`streamable-http` or `sse`), and `env` is the upstream HTTP headers.

```bash
curl -X POST http://127.0.0.1:8080/api/servers -H 'content-type: application/json' -d '{
  "name": "Remote MCP", "runner": "remote",
  "command": "https://example.com/mcp", "args": ["streamable-http"],
  "env": {"Authorization": "Bearer <upstream-token>"}, "enabled": true
}'
```

**Just a REST API?** Use the `openapi` runner: mcpelevator reads the API's OpenAPI 3.0/3.1 document (JSON or YAML) and serves **every operation as an MCP tool** — path, query, header and body parameters flattened into one argument schema, the call made as a plain HTTP request, the JSON response returned as structured content (HTTP errors come back as tool errors). No code is generated and nothing runs locally. `command` is the document's URL, `args` is empty or a single **base URL** override (default: the document's first `servers` entry, variables at their defaults, resolved against the document's URL — so a relative `/api/v3` works), and `env` is the HTTP headers sent with every API call:

```bash
curl -X POST http://127.0.0.1:8080/api/servers -H 'content-type: application/json' -d '{
  "name": "Petstore", "runner": "openapi",
  "command": "https://petstore3.swagger.io/api/v3/openapi.json",
  "env": {"api_key": "<key>"}, "enabled": true
}'
```

Everything downstream treats it like any other server: hide or relabel tools (hide the destructive operations you don't want a model calling), the REST mirror, groups, idle quiescence, usage, and `/s` auth all apply. Details:

- **No URL for the document?** Paste it, or upload the file, in the form's **Paste or upload** mode (over the API: `"command": ""` plus the JSON/YAML text in `"openapi_document"`). The stored document is checked on save and served as-is, so edit it to pick up a changed API. It has no URL of its own, so a relative or missing `servers` entry needs the **base URL**.
- **The document is read on every start** — **Restart** the server to pick up a changed API. If it can't be fetched or translated, the start fails with one `openapi: …` line in the server's log saying why. Swagger 2.0 isn't supported; convert it to OpenAPI 3 first (e.g. [converter.swagger.io](https://converter.swagger.io)).
- **Configured headers are the operator's.** They always win, and a header parameter the document declares under the same name (the usual per-operation API key) is dropped from the tool's arguments, so a model is never asked for — and can't override — the credential. The document itself is fetched **without** them. If it answers 401/403 it is retried once with them only when it lives on the API's own origin — which needs an explicit **base URL** on the document's host, since otherwise the API's location comes from the document itself — and never following a redirect, so a docs host can't collect your API key just by answering 401.
- **Nothing of the caller's reaches the API**: the API sees the configured headers and the operation's own parameters, never the headers a client sent mcpelevator (the same rule as a `remote` upstream).
- **Calls only go to the API.** A document whose paths aren't relative (`/…`) is refused, and any request bound for an origin other than the API base URL's is refused before it is sent — so a malicious or compromised document can't send your credentials elsewhere.
- Responses aren't validated against the document's declared schemas — real APIs drift from their own specs, and a strict check would fail working calls.
- Like `remote`, it isn't a local runner: it only makes outbound HTTP calls, so a member without the "local runners" permission may create one (see **Security**).

**A GraphQL API?** Use the `graphql` runner: mcpelevator loads the API's schema and serves **every query and mutation field as an MCP tool**. No code is generated and nothing runs locally. `command` is the GraphQL endpoint, `env` is the HTTP headers sent with every request, and the schema comes from one of three places:

- **Introspection** (the default, `"args": []`): the endpoint is asked for its schema on every start, with the configured headers.
- **A schema URL** (`"args": ["https://…/schema.graphql"]`): an SDL file or an introspection-result JSON published somewhere, for an API with introspection turned off. Fetched without the headers; a 401/403 is retried with them only when the file lives on the endpoint's own origin, never following a redirect.
- **The schema itself**, pasted or uploaded in the form (over the API: SDL or introspection JSON in `"graphql_schema"`). Checked on save; edit it to pick up a changed API.

```bash
curl -X POST http://127.0.0.1:8080/api/servers -H 'content-type: application/json' -d '{
  "name": "GitHub GraphQL", "runner": "graphql",
  "command": "https://api.github.com/graphql",
  "env": {"Authorization": "Bearer <token>"}, "secret_env": ["Authorization"], "enabled": true
}'
```

How a field becomes a tool:

- **Arguments → the tool's JSON Schema.** Scalars map to JSON types (`ID` takes a string or an integer, a custom scalar takes any JSON), enums to string enums, input objects to `$defs` (recursive ones included), `@oneOf` inputs to exactly-one-property objects; defaults and descriptions carry over, and required arguments are required.
- **Arguments travel as GraphQL variables**, never spliced into the query text, so no argument value can change the operation.
- **The result's fields** come from a generated selection set: every scalar and enum, plus nested objects two levels down (a Relay connection is walked through `edges { node }` / `nodes` without using up a level), leaving out deprecated fields and fields that need arguments. A tool's `selection_set` argument replaces it (`{ id name owner { login } }`); its description shows the default. A field returning a scalar has no selection.
- **Queries are marked read-only**, mutations aren't. A mutation sharing a query's name is served as `mutation_<name>`. Subscriptions need a long-lived connection MCP tools don't have, so they aren't served (the start log counts them).
- **One more tool, `graphql_query`**, runs any query or mutation you write (aliases, several fields in one request, fragments), with `variables` and `operation_name`. (If the API has a root field with that name, the raw tool takes a leading underscore, one more for each further clash.) Hide it, like any tool, if you'd rather expose only the per-field tools.
- **Every operation is validated against the schema before it's sent**, so a mistyped field or a bad `selection_set` comes back as the validation error ("Cannot query field 'nope' on type 'User'. Did you mean 'name'?") rather than an API round trip. GraphQL `errors` come back as a tool error when there's no data, alongside the data when it's partial.
- **The schema is read on every start**: **Restart** to pick up a changed API. If it can't be loaded, the start fails with one `graphql: …` line in the server's log (an API with introspection off says so; paste its schema or give a schema URL).
- As for openapi: the configured headers are the only ones the API sees (nothing of the caller's is forwarded), requests only ever go to the endpoint (no redirect is followed), and it isn't a local runner, so a member without the "local runners" permission may create one.

Pasting an `mcpServers` config with remote entries now imports them as `remote` servers instead of skipping: a `url` (or Gemini CLI's `httpUrl`) becomes the upstream, and a `type` / `transport` field selects the transport (defaulting to `streamable-http`).

**One URL for a bundle of servers (groups).** Declare a **group** on the Groups page (or `PUT /api/groups/<name>`) and `http://…/g/<name>/mcp` serves the tools of that group's running members as a single MCP bundle — each tool prefixed by the member's slug (e.g. `memory_create_entities`), so one client entry covers the whole set. A group's members are **all servers** (`"*"` — every registered server, present and future, except the built-in mcpelevator server, which joins only when named) or a **picked list** of server ids. There's no special name: create a group called `all` with members `"*"` for a bundle of everything. Groups follow the default auth provider; see **Security** for the exclusion rule that keeps bearer-protected servers out of an unauthenticated bundle, and **Route reference** below for the full grammar and the registry config format.

### Upstream authentication: token headers vs OAuth

A `remote` server authenticates **to the upstream** one of two ways:

- **Headers** (default) — a static API key or bearer token you put under `env`
  (e.g. `{"Authorization": "Bearer <token>"}`). Long-lived and the more permanent
  option; nothing expires as long as the token is valid.
- **OAuth** — mcpelevator runs the provider's OAuth 2.1 sign-in (Dynamic Client
  Registration + PKCE authorization-code grant), stores the tokens, and **refreshes
  them automatically**. Set `"oauth": true` on the server; leave `env` empty (OAuth
  supplies the `Authorization` header). Optional `oauth_scopes` and static
  `oauth_client_id`/`oauth_client_secret` (blank = auto-register). A provider that
  offers **no client registration at all** (GitHub's remote MCP server, for one)
  requires the static client: register an app with the provider — its authorization
  callback URL is `<your-base-url>/api/oauth/callback` — and set the Client ID and
  secret here.

  Instances reachable over public **https** also advertise a [**CIMD**](https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization)
  client-metadata document (`/api/oauth/client-metadata.json`), the MCP spec's
  successor to Dynamic Client Registration: a provider that supports URL-based
  client ids uses it automatically — zero registration, dynamic or otherwise. The
  sign-in picks whichever the provider supports: static client if you set one,
  else CIMD where advertised, else Dynamic Client Registration.

  CIMD only works when the provider can actually **fetch** that document —
  server-side and unauthenticated. Before offering it, the sign-in self-probes the
  URL the same way; if the document is definitively gated (an auth-gating proxy such
  as **Cloudflare Access** or an oauth2-proxy in front of the instance answers the
  anonymous fetch with a 401 or a login redirect), the sign-in silently falls back
  to Dynamic Client Registration and keeps working. You can also pin the choice in
  **Instance → Server auth → Upstream OAuth client identity**: `auto` (the probed default),
  `CIMD` (always offer the URL client id — for deployments whose document is public
  even though the probe can't confirm it from inside the container), or `DCR`
  (never offer it) — and override that per server via **Client identity** in the
  server's OAuth client-credentials section (`inherit` follows the Server auth choice).
  To use CIMD behind such a gate instead, exempt `/api/oauth/client-metadata.json`
  from it — the document is public by design and carries no secrets.

  Scopes are **discovered automatically** at sign-in (RFC 9728 / RFC 8414 / OIDC
  well-known metadata), so `oauth_scopes` is usually unnecessary — leave it blank.
  mcpelevator also requests the **`offline_access`** scope by default ([SEP-2207](https://github.com/modelcontextprotocol/modelcontextprotocol/pull/2207)),
  so the provider issues a **refresh token** and the session doesn't lapse on the
  short access-token clock — unless the provider advertises a scope list that omits
  it, in which case the request is left as-is (a strict provider would otherwise
  reject the whole authorization). When `offline_access` is requested, the sign-in
  also sends `prompt=consent`, which OIDC providers require to actually mint the
  refresh token (a non-OIDC provider ignores it). Set `oauth_scopes` only when the
  provider needs a scope it doesn't advertise — e.g. a provider-specific scope for
  offline/refresh access; operator scopes are always requested.

> **Most remote MCP servers accept both**, but some support only one — **check the
> server's docs** to be sure. Prefer a static token/API key when the server issues
> one: it's more permanent. Choose OAuth when the provider requires it or doesn't
> hand out static tokens. OAuth sessions can lapse; refresh is automatic, but if the
> provider's refresh window expires you'll need to re-authenticate — check on OAuth
> servers periodically.

```bash
curl -X POST http://127.0.0.1:8080/api/servers -H 'content-type: application/json' -d '{
  "name": "OAuth MCP", "runner": "remote",
  "command": "https://example.com/mcp", "args": ["streamable-http"],
  "oauth": true, "oauth_scopes": "read write"
}'
```

Then open the server in the UI — it shows **“This server uses OAuth to authenticate”**
with an **Authenticate with provider** button. Clicking it sends you to the provider
to sign in; on return the tokens are stored and, if the server is enabled, its bridge
restarts to pick them up. The server page then shows the connection status with
**Re-authenticate** / **Disconnect** controls. The OAuth handshake runs in the control
plane (it needs a browser); the per-server bridge only reads and refreshes the stored
tokens. The OAuth **tokens** live in `<data_dir>/oauth/<server-id>.json` (created `0600`),
never in the database, so authenticating never restarts the bridge on its own.

> **⚠️ Stored unencrypted at rest.** OAuth access/refresh tokens live in
> `<data_dir>/oauth/<server-id>.json`; a static `oauth_client_secret` you supply is stored
> in the **SQLite database** (the `server` row, like any `env` value or header not marked secret) and, after a
> successful sign-in, is also copied into the client registration in that same JSON file.
> All of it is stored **in the clear** — protected by file permissions and control of the
> data directory, **not** encryption, because the bridge subprocess has to read and refresh
> it. Anyone who can read the data directory *or a database backup* (host root, an
> unprotected volume mount, a copied backup) can read these credentials. Keep `<data_dir>`,
> the SQLite file, and any backups on encrypted, access-controlled storage, and revoke a
> leaked grant at the provider (or via **Disconnect**) rather than relying on on-disk
> secrecy. Full rationale: [docs/security.md](docs/security.md) § *Credentials at rest*.

**Secret env values and headers.** Click the lock next to any env var (or header, for
`remote`, `openapi` and `graphql` servers) to make it secret. A secret value is encrypted in the
database with a key in `<data_dir>/env.key` (`0600`) and never shown again: the form, the
API and the control MCP all read `<hidden>`, and a `.mcpb` export asks for it at install
instead of carrying it. Leave the field blank to keep the stored value, whatever else you
change, or type a new one to replace it. Making a value secret is one-way: it can be
replaced but never read back, so unlocking one needs a new value typed in (the form warns
when you lock a value). This protects against a leaked database or an over-the-shoulder
look, not against an admin or a member with the local-runner permission, who can run code
that reads `env.key`. A member without that permission is the one exception: moving where a
remote, openapi or graphql server sends its headers (its URL, base URL, document or `Host`)
needs the secret values typed in again, so an admin-provisioned key can't be redirected to
their own host. Back up `env.key` with the
database: without it the secret values can't be decrypted, and the server's start error
names the ones to re-enter.

## Manage mcpelevator from an agent (the built-in MCP server)

Every install has one built-in server named **mcpelevator**, provisioned on boot (existing installs get it on upgrade). It serves the control plane itself over MCP at `/s/mcpelevator/mcp`, so an agent can do what the UI does. If a server of yours already had that slug, the built-in one gets `mcpelevator-2` instead. Boot prints the URL it actually lands on, and the dashboard shows it. Its tools list, create, edit, enable, disable, restart and delete servers (any runner, including an `openapi` server that serves a REST API from its OpenAPI document and a `graphql` server that serves a GraphQL API from its schema), import an `mcpServers` config, export servers and import them on another instance, install a catalog entry or a GitHub repository in one call, wait for a server to settle, try a server's tools, read its logs and usage, export a `.mcpb` bundle, manage groups, tokens, users and settings, and ask `whoami`. The read-only views are also MCP resources (`mcpelevator://servers`, `mcpelevator://servers/{id}`, `mcpelevator://servers/{id}/logs`, `mcpelevator://groups`, `mcpelevator://settings`). The `install_server` and `diagnose_server` prompts walk an agent through the two most common jobs, and the server sends instructions on connect that explain the flows, among them serving a REST API through the `openapi` runner (`command` is the document URL, `args` an optional base-URL override, `env` the API's headers) and a GraphQL API through the `graphql` runner (`command` is the endpoint, `args` an optional schema URL, `env` the API's headers).

It's a server like the others. It shows on the dashboard, and you can hide or rename tools, rewrite descriptions, set its idle timeout, rename its slug, or set its auth to `none`, `bearer` or `oauth`. Its launch line is fixed (there's nothing to launch), and it can't be deleted, cloned, or handed to another owner. REST/OpenAPI stays off, because a REST call can't carry your token through to the control plane. It joins a group only when you name it in the group's member list: `"*"` skips it, so a wildcard bundle you hand to agents never picks up admin tools on upgrade.

Every tool call runs with **the caller's own permissions**. The bridge forwards your `Authorization` header to the in-process `/api/mcp`, and that endpoint runs each tool through the same `/api` route, so a member still sees only their own servers and admin-only tools still need an admin.

- **Connecting:** the built-in server starts behind `bearer`, so clients send `Authorization: Bearer <token>`. With control-plane auth on, the token has to be a **login (control) token** or `MCPE_ADMIN_TOKEN`. A data-plane token gets through the `/s` check but can't drive the control plane, so it's refused at `/s` with a 403 that says so. With control-plane auth off, any token that passes the server's auth works, since `/api` is open to the same loopback audience anyway. The copy menu on the server's page has ready-made client configs; in a generic `mcpServers` file it looks like this:

  ```json
  {"mcpServers": {"mcpelevator": {"type": "http", "url": "https://mcp.example.com/s/mcpelevator/mcp",
    "headers": {"Authorization": "Bearer mcpe_..."}}}}
  ```
- **OAuth clients like claude.ai, through SSO:** claude.ai connectors and MCPJam only speak OAuth, so they never hold an mcpelevator token. Put the built-in server on the `oauth` provider and they sign in at your identity provider instead. Set `oauth_config_url` to the same issuer as `oidc_discovery_url` and `oauth_audience` to the audience its access tokens carry, set the built-in server's auth to `oauth`, and make sure each person who will connect has signed in through SSO once, which links their identity to their User. A client with no token gets the RFC 9728 401 challenge pointing at `/.well-known/oauth-protected-resource/s/<slug>/mcp`, runs the sign-in at the provider, and comes back with an access token. That token runs calls as the User it's linked to, with both control MCP switches applied. A valid token linked to no User gets a 403 saying so: here `oauth_allowed_subjects` never stands in, since every call runs as a User. With `oauth_accept_bearer` on, login tokens and `MCPE_ADMIN_TOKEN` keep working on the same URL. With no `oauth_config_url` or `oauth_audience` it fails closed with a 403, like any `oauth` server.
- **Behind Cloudflare Access (the alternative for OAuth clients):** if Cloudflare Access fronts the instance and runs that OAuth sign-in, set `MCPE_CF_ACCESS_TEAM_DOMAIN` (e.g. `myteam.cloudflareaccess.com`) and `MCPE_CF_ACCESS_AUD` (the Access application's AUD tag). The built-in server then checks the signed `Cf-Access-Jwt-Assertion` header Cloudflare adds to each request and runs calls as the user whose **name is the signed-in email** (case doesn't matter). Create that user in Access → Users once. An email that matches no user, or more than one, gets a 403 naming it. Cloudflare Access and SSO sign-in match Users by the same rule (the name, trimmed and case-insensitive, exactly one active user), and Cloudflare Access only reads: it never creates or links a user. Members get their own scoped view and admins get everything, exactly like a login token. Cloudflare's registration step needs the client's callback on the Access application's **Allowed redirect URIs** list, or sign-in fails with `redirect_uri is not allowed`. The identity counts only on the built-in server's `/s` URL and groups that include it, never on the rest of `/api`, where it would make the UI's routes forgeable from another site.
- **In a group:** name the built-in server in a group's member list and its tools join that bundle, namespaced like any member. The group's URL then also opens to an **admin's** control token, `MCPE_ADMIN_TOKEN`, Cloudflare Access identity or linked provider access token (a member's login would reach the other members' tools, so it doesn't count there), and the bundle passes that credential to the built-in member only. A `group:<name>` token still opens the group, but the control tools refuse it once control-plane auth is on. The group's auth has to match the built-in server's, as for any member: with the default provider at `none`, set the built-in server to `none` too (the control plane still checks every call). With the default provider at `oauth`, set the built-in server to `oauth`: the group then opens only to an admin's access token (a member's is refused with a reason), and the bundle passes that token to the built-in member only, as a bearer group does.
- **Turning it off:** Instance → Runtime → *mcpelevator MCP server* (or `PATCH /api/settings {"control_mcp": false}`) is the global switch. It's the built-in server's own enabled flag, so disabling it on the dashboard does the same thing. Per user, Access → Users → *Revoke control MCP* (`control_mcp` on `PATCH /api/users/<id>`).
- **Not provisioning it:** set `MCPE_CONTROL_MCP=false` and boot won't create it. A server that already exists is left alone.
- **Direct endpoint:** `/api/mcp` serves the same tools without the bridge, gated like `/api`.

## Install from a registry (catalog)

Don't know the package name? Open **Catalog** to search public MCP directories. The catalog
resolves a chosen server into a launch spec you review and install — no hand-typing `npx -y …`.

- **MCP Registry** (`registry.modelcontextprotocol.io`) — the official directory. Its
  servers carry structured packages, so npm → `npx` and pypi → `uvx` are derived
  automatically and pinned to the latest version (a per-card dropdown picks an older
  one): **one-click install**.
- **Glama** (`glama.ai`) — a larger, curated directory for **discovery**. It publishes no
  launch command, so installs open the review form pre-filled with the name + required
  env-var keys + a repo link for you to complete. Glama's API needs a key, so this
  directory only shows up once you set one: create it at
  [glama.ai/settings/api-keys](https://glama.ai/settings/api-keys), set
  `MCPE_GLAMA_API_KEY`, and restart. Its data license requires a Glama credit on the page
  and a link from each listing to its Glama page, which the browse view shows.

**Filter by type** — narrow the browse list to one or more package/registry types (`npm`,
`pypi`, `oci`, `nuget`, `mcpb`, `remote`) with the type chips. A server that publishes a
remote (HTTP/SSE) endpoint is installable as a proxied **`remote`** server: install carries
the endpoint's declared headers into the review form (required ones flagged) so you can fill
in upstream auth before starting.

Open **Catalog** in the header (or `/catalog`). The backend proxies the directories
(`GET /api/catalog/servers`, `GET /api/catalog/server`, and `GET /api/catalog/repository`
for a GitHub repository URL — see [Install from a source repository](#install-from-a-source-repository))
so the SPA stays same-origin;
installing posts the reviewed draft to `POST /api/servers` tagged `source=catalog:<id>`.

The MCP Registry promises no uptime and asks consumers to sync about hourly and keep their
own copy, so mcpelevator does: a background task mirrors each directory into
`<data_dir>/catalog-mirror.db` (the registry hourly and incrementally, Glama daily). Once a directory has synced, browsing and search read the local copy and keep
working when the upstream is down. Until then, and for anything the mirror doesn't hold
(an older version, say), requests go live, and a failed one falls back to the last good
answer it cached. The file is a cache: delete it and the next sync rebuilds it.

Adding another directory is a small plugin: one `Source` module + one line in the source
registry — see [`backend/app/catalog/README.md`](backend/app/catalog/README.md).

### Install and publish gateway plugins

Open **Instance → Plugins** as an administrator.

| Entry point | How to use it |
|---|---|
| Browse registries | Choose the community registry, search for a package, compare its publisher and registry reviewer, and stage an exact version. A source-pinned listing installs from its recorded publisher commit. Registries can delegate publication to a trusted repository. For these registries the app reads the same generated directory as the public website. |
| Install from GitHub | Paste a public publisher repository, choose **Find plugins**, then select a plugin and version. The gateway labels this acquisition **Direct from publisher**. |
| Add registry | Enter a public GitHub repository that publishes a v2 index. The gateway verifies the repository identity on refresh. |
| Offline mount | Place the SDK-packed file at `<data_dir>/plugins/<namespace>/<name>.json` and review it in Plugins. |

Staging reads the publisher’s YAML and referenced files, validates the SDK package and computes its SHA-256. A registry install also checks the reviewed digest and publisher identity. Review its dependencies, grants, runtime and affected Servers before choosing **Approve and enable**. Executable workers run with the gateway OS identity. Staging an update keeps the selected revision running. Changing the selection commits its digest and grants together. Existing publications and bound tool policies retain their original pins. Use the Server upgrade preview for a publication or explicitly review a replacement tool-policy binding.

Choose **Check for updates → Review update** to compare the new version, permissions and affected Servers. Approve the change to activate it. An unreachable publisher or a changed package at the same version leaves the active installation in place. Local copies support rollback and offline recovery.

Publish from any public GitHub repository. Put each plugin’s YAML in an immediate child directory, such as `cloudflare/plugin.yml` or `desktop/recipe.yml`. The YAML declares name, namespace, version, summary, license, support URL and the SDK install manifest. It can refer to a Python or TypeScript worker with `worker` or a skill guide with `guide`. File paths are relative to the YAML. A static client recipe can live entirely in YAML.

Merge the YAML and its referenced files to the default branch. The plugin becomes available from the repository URL. To update it, change its files and increment its version. Submit the same repository URL for a reviewed listing. [Publisher template](https://github.com/mcpelevator/plugin-template) · [Official examples](https://github.com/mcpelevator/official-plugins) · [Community directory](https://mcpelevator.github.io/plugin-registry/) · [Submission guide](https://github.com/mcpelevator/plugin-registry/blob/main/CONTRIBUTING.md)

### Recover an interrupted plugin upgrade

Restart the gateway with `MCPE_PLUGIN_RECOVERY=true` and its existing data directory. The built-in control MCP and detached Servers can serve during recovery. The gateway suspends publication runtimes and refuses requests to Servers with a required tool policy. Server definitions and their revision history stay available.

In **Instance → Plugins**, compare the saved approval, mounted version and affected Servers. Restore the previously reviewed bundle on the plugin mount, approve the replacement for the next normal boot, or disable the saved approval. This also works when the package file is missing. The admin API exposes the same report at `GET /api/settings/plugins/recovery`.

Restart with `MCPE_PLUGIN_RECOVERY=false`. The admin who previewed an upgrade can apply its unexpired receipt in Plugins. The ordinary commit checks the current revision, owner, credentials and grants again. An expired preview needs a fresh review.

## Configuration (env vars, prefix `MCPE_`)

| Var | Default | Meaning |
|---|---|---|
| `MCPE_HOST` | `127.0.0.1` | Control-plane bind (Docker sets `0.0.0.0`) |
| `MCPE_PORT` | `8080` | Control-plane port |
| `MCPE_PUBLIC_BASE_URL` | _(request host)_ | Seeds the public base URL on first startup. Change or clear it later in **Instance → Network** or with the **update_settings** tool. Changes apply immediately to endpoint links, client snippets, callbacks and trusted public host. Clearing restores request-host links and survives restarts. |
| `MCPE_TRUSTED_PROXIES` | _(none)_ | CIDRs whose peer IPs count as loopback for the Host guard (reverse proxy / Docker bridge gateway) |
| `MCPE_TRUST_DOCKER_HOST` | `false` | Auto-detect the container's default gateway (the Docker host) and trust it for the Host guard, without hardcoding the gateway CIDR. Opt-in: safe only with a **loopback**-published port (`-p 127.0.0.1:8080:8080`) — under userland-proxy a `0.0.0.0` publish presents the gateway as the peer too, so enabling it there trusts LAN traffic. Loopback allowance only; the bearer-token gate still applies |
| `MCPE_ALLOWED_HOSTS` | _(none)_ | Comma-separated extra hostnames the Host/Origin guard always trusts (like the saved public URL’s host, for additional origins). Setting it turns control-plane auth on under `auto` (the box is reachable off-host via that hostname) |
| `MCPE_ADMIN_TOKEN` | _(none)_ | Break-glass control-plane token, always accepted on `/api` |
| `MCPE_MINT_ADMIN_TOKEN` | `false` | Force-mint a fresh admin token on boot and print it (recovery for a lost token); unset after grabbing it |
| `MCPE_ALLOW_PRIVATE_LAN` | `false` | First-boot seed for the LAN-access setting (headless bootstrap); see **Security** |
| `MCPE_DOCKER_RUNNER` | `false` | First-boot seed for the (root-equivalent) docker-runner setting; needs the Docker socket mounted or a dind sidecar |
| `MCPE_CATALOG_MIRROR` | `true` | Keep a local copy of each catalog directory, synced in the background, so browsing survives an upstream outage; `false` always asks the upstream live |
| `MCPE_GLAMA_API_KEY` | _(none)_ | API key for the Glama directory ([create one](https://glama.ai/settings/api-keys)); the catalog only offers Glama when it's set |
| `MCPE_CONTROL_MCP` | `true` | Provision the built-in mcpelevator MCP server on boot when it's missing; `false` skips that (an existing one stays, turn it off in Runtime) |
| `MCPE_EXPERIMENTAL_WORKBOOK_UPLOADS` | `false` | Enable the [pinned experimental workbook upload profile](https://github.com/modelcontextprotocol/experimental-ext-file-uploads/blob/8a859b8f268926fe4beb84d78565e7cc6f9fa617/specification/draft/file-uploads.md) on direct loopback `/api/mcp` for named Login tokens and compatible MCP clients. Requires debug tracing off. Released-client compatibility is pending. |
| `MCPE_PLUGIN_DISCOVERY` | `true` | Allow admin-initiated public GitHub requests in Plugins. Disable to use cached and mounted packages offline. |
| `MCPE_PLUGIN_RECOVERY` | `false` | Suspend mounted and managed plugins during boot and serving so an admin can repair approvals and Server bindings. |
| `MCPE_LIFECYCLE_SUBSCRIBER_URL` | _(none)_ | Opt-in HTTP(S) destination for the instance-wide lifecycle subscriber |
| `MCPE_LIFECYCLE_SUBSCRIBER_TOKEN` | _(none)_ | Dedicated bearer token for the lifecycle subscriber's endpoint |
| `MCPE_CF_ACCESS_TEAM_DOMAIN` | _(none)_ | Cloudflare Access team domain (`myteam.cloudflareaccess.com`). With `MCPE_CF_ACCESS_AUD`, the built-in server accepts Cloudflare Access sign-ins; see **Manage mcpelevator from an agent** |
| `MCPE_CF_ACCESS_AUD` | _(none)_ | The Access application's AUD tag (comma-separated for several applications) |
| `MCPE_OIDC_ENABLED` | `false` | First-boot seed for single sign-on (Access → Single sign-on). Like every `MCPE_OIDC_*` seed below, it's written only when that setting was never written, and later changes come from Single sign-on. Seeding skips the discovery check that runs when an administrator saves the form |
| `MCPE_OIDC_DISCOVERY_URL` | _(none)_ | Seed for the provider's OIDC discovery URL; a bare issuer (`https://idp.example.com`) works |
| `MCPE_OIDC_CLIENT_ID` | _(none)_ | Seed for the OIDC client id |
| `MCPE_OIDC_CLIENT_SECRET` | _(none)_ | The OIDC client secret. Not a seed: when set it always wins over the one saved in Single sign-on, and bridges and the servers they run never inherit it |
| `MCPE_OIDC_LABEL` | _(none)_ | Seed for the sign-in button's label |
| `MCPE_OIDC_SCOPES` | _(none)_ | Seed for extra scopes requested beyond `openid email profile` (always requested), comma-separated |
| `MCPE_OIDC_IDENTITY_CLAIM` | `email` | Seed for the ID token claim that names the user: `email`, `preferred_username` or `sub` |
| `MCPE_OIDC_ALLOWED_TENANTS` | _(none)_ | Seed for the Entra ID tenant GUIDs allowed to sign in, comma-separated. Required when the discovery issuer is multi-tenant (`common` or `organizations`); ignored for a single-tenant issuer |
| `MCPE_OIDC_REQUIRE_VERIFIED_EMAIL` | `true` | Seed: with the `email` identity claim, refuse an ID token whose `email_verified` is false (a string `"false"` or any non-boolean counts too; an absent claim counts as verified). `false` turns it off |
| `MCPE_OIDC_GROUPS_CLAIM` | `groups` | Seed for the claim holding the person's groups: a literal claim name, else a dotted path (`realm_access.roles`); see **Group mapping** |
| `MCPE_OIDC_ALLOWED_GROUPS` | _(none)_ | Seed: only people in one of these groups may sign in, comma-separated (a name with commas, such as an LDAP DN, goes through the UI or API) |
| `MCPE_OIDC_ADMIN_GROUPS` | _(none)_ | Seed: people in one of these groups sign in as Admin and everyone else as Member, comma-separated. Set, it locks the role against manual edits |
| `MCPE_OIDC_LOCAL_RUNNER_GROUPS` | _(none)_ | Seed: people in one of these groups get the local-runner permission at sign-in, everyone else loses it, comma-separated. Set, it locks the permission |
| `MCPE_OIDC_ALLOWED_DOMAINS` | _(none)_ | Seed: only people whose verified email domain (`email_verified` true) or Google `hd` claim is listed may sign in, comma-separated |
| `MCPE_OIDC_PROVISIONING` | `false` | Seed: a sign-in that matches no user creates one, a Member with local runners off; see **Just-in-time provisioning** |
| `MCPE_OAUTH_MEMBER_ACCESS` | `additive` | Seed for `oauth_member_access`: what a provider access token that resolves to a Member reaches on `oauth` servers. `additive` is their own servers plus any `oauth_allowed_subjects` names them for; `owner_only` is their own servers only, and no `oauth` group |
| `MCPE_OIDC_SESSION_MAX_AGE_S` | `43200` | Seed for `oidc_session_max_age_s`, the longest a Sign-in session lasts, refreshed or not, in seconds (300 to 2592000, which is 30 days); see **Session refresh** |
| `MCPE_ACCESS_LOG` | `false` | uvicorn's one-line-per-request access log (`"GET /api/servers/… 200 OK"`) in the container log when debug mode is off. Off by default because the UI polls; debug mode always logs requests |
| `MCPE_LOG_LEVEL` | `INFO` | Level of mcpelevator's own log lines when debug mode is off: server starts, failures with the reason and the server's last output lines, crashes, idle stops. `WARNING` keeps only failures |
| `MCPE_DEBUG` | `false` | Debug mode: TRACE-level logs everywhere (bridges too), a full trace of every request with secrets scrubbed, crash reporting, and `GET /api/debug`; see **Debug mode** |
| `MCPE_APT_PACKAGES` | _(none)_ | Global, space-separated extra Debian packages installed before mcpelevator starts (Docker image only), not per-server `setup_script`. A failed install warns and boot continues; packages must be reinstalled after container replacement |
| `MCPE_DATA_DIR` | `./data` | SQLite + caches, including each local server's own `cache/<server id>` (`XDG_CACHE_HOME` / `PLAYWRIGHT_BROWSERS_PATH` for its setup script and child; see **Per-server cache**) |
| `MCPE_FRONTEND_DIR` | `../frontend/build` | Built SPA to serve |
| `MCPE_PORT_RANGE_START` / `_END` | `20000` / `20200` | Loopback ports for bridge processes (end exclusive). The supervisor binds each port and hands the open socket to its bridge, so a port in use is skipped and a chosen one can't be taken before the bridge starts. Keep the range below the OS ephemeral range (Linux 32768-60999, macOS 49152-65535). |
| `MCPE_MAX_RUNNING` | `50` | Cap on concurrent running servers |
| `MCPE_START_TIMEOUT_S` | `120` | Separate timeout for setup and for readiness on each startup attempt (covers npx/uvx cold start); a server's own `start_timeout_s` overrides it |
| `MCPE_REPO_BUILD_TIMEOUT_S` | `900` | Timeout for a repository server's checkout + post-clone build on each startup attempt (a first build can take minutes); a server's own `repo_build_timeout_s` overrides it |
| `MCPE_RESTART_BUDGET` | `5` | Startup attempts before `failed`; retry waits are 2/4/8/16 seconds and cap at 16 |
| `MCPE_RESTART_STABLE_S` | `60` | Uninterrupted running time before the retry budget is restored |
| `MCPE_VERSION` | _(image: release tag)_ | Version the instance reports (`/api/health`, UI badge). Set by the published image from the release tag; you don't normally set it. Unset → derived from the adjacent `pyproject.toml` (source tree), else installed package metadata |

The Docker image also points every cache at the `/data` volume, so a container recreate
doesn't throw downloads away: `npm_config_cache=/data/.npm-cache`,
`UV_CACHE_DIR=/data/.uv-cache`, `XDG_CACHE_HOME=/data/.cache` and
`PLAYWRIGHT_BROWSERS_PATH=/data/.cache/ms-playwright`. Local servers get their own
`XDG_CACHE_HOME` / `PLAYWRIGHT_BROWSERS_PATH` under `/data/cache/<id>` on top of that (see
**Per-server cache**). The volume grows with the models and browsers servers download; all
of it is regenerable.

## Debug mode

Set `MCPE_DEBUG=true` on the container and restart when something fails and the normal logs don't say why. It's deliberately as verbose as it can be, so one run captures whatever the failure turns out to need:

- **Everything logs at TRACE.** Every logger in the process is opened up, mcpelevator's own and every library's. That covers FastMCP, the MCP SDK (every JSON-RPC message in and out), httpx and httpcore (every outbound connection), uvicorn (every connection), SSE framing, and SQLAlchemy (every SQL statement; bound values are hidden, since a secret like a client secret travels there with no name a scrubber could recognize). Each line carries a timestamp, the logger name and the thread. Each server's bridge inherits the setting and also logs every ASGI message, so the log on a server's page shows its whole conversation with the upstream and the full traceback of any failure.
- **Every request is traced.** For `/api`, `/s`, `/g` and the OAuth discovery routes you get:
  - a line when the request arrives: method, path, query, peer, every header
  - a line with the body once the app reads it (a request refused at the Host check or auth, before its body is read, has none)
  - a line when the response starts: status, headers, time to first byte
  - a line per server-sent event, so an MCP error inside an SSE stream shows up as text
  - a summary line with the JSON-RPC method and tool name, the status, the total time and the response body

  Lines from one request share a short id, so you can follow it through a busy log.
- **Failures can't go quiet.** Uncaught exceptions in any thread are logged with tracebacks. So are unhandled errors while serving a request. `faulthandler` dumps a traceback on a hard crash. Asyncio debug mode reports coroutines that were never awaited and callbacks that block the event loop for over 100ms.
- **A diagnostics bundle.** `GET /api/debug` (admin only) returns one JSON document:
  - the version and library versions
  - the effective config, with secrets shown as `<set>`
  - the runtime settings, and whether control-plane auth is enforced
  - the users
  - every server's state, last error, env var names (never values) and last 60 log lines
  - every group's members, and what it's actually serving
  - the last 500 request traces and the last 5000 log records

  Save it and attach it to an issue: `curl -H "Authorization: Bearer $TOKEN" https://mcp.example.com/api/debug > debug.json`.

Credentials and secrets are scrubbed from all of it, library output included:

- An `mcpe_` token shows only its first 12 characters, the same prefix the token list shows.
- A JWT in a header shows its claims (issuer, audience, subject, email, expiry, and whether it's expired) and never its signature. Anywhere else, a JWT becomes `<jwt>`.
- Cookies show only a count. The bridge's internal header shows only whether it was valid.
- Any JSON or Python field whose name looks secret (`*_TOKEN`, `API_KEY`, `password`, a freshly minted token) has its value replaced, a number or bytes value included. So does a secret-named field written as a header or config line (`X-API-Key: ...`).
- A credential after `Bearer` or `Basic`, and the `user:password@` part of a URL, are replaced.
- Every string in the `/api/debug` bundle goes through the same scrubber before it's returned.

Ordinary values aren't scrubbed. Tool arguments and results, prompts and file contents all show up, so treat a debug log like the data your servers handle. Turn it off once you're done. When it's off, none of this runs and `/api/debug` returns 404.

## Security

> **Want to expose this over the internet — e.g. to reach it from Claude?** See
> [docs/claude-web-exposure.md](docs/claude-web-exposure.md)
> for three concrete, secure recipes: **Path A** (claude.ai **web/mobile**) —
> a Cloudflare Tunnel plus a Cloudflare Access self-hosted app with **Managed OAuth**,
> since web/mobile and Desktop's account-UI **remote connectors** are OAuth-only and
> can't send a bearer; and **Path B** (Claude **Code** / **locally-configured**
> Desktop) — a public HTTPS tunnel plus mcpelevator's built-in **bearer** auth; and
> **Path C** (claude.ai **web/mobile**) — mcpelevator's `oauth` provider backed by
> your own authorization server.
> To use one Cloudflare Tunnel and hostname for interactive OAuth and token-based
> clients, see [Managed OAuth and service tokens on the same URL](docs/claude-web-exposure.md#managed-oauth-and-service-tokens-on-the-same-url).
> The guide has the exact `cloudflared`/Access steps, `curl` checks, and the
> connector caveats to test before relying on web/mobile.

> **Full threat model.** For the trust boundaries, attacker stories, and how
> findings are triaged by severity, see [docs/security.md](docs/security.md).

Two independent layers guard the system, and a request must pass both.

A path prefix in the public URL applies to endpoint and OAuth callback URLs. The management dashboard uses root routes such as `/login` and `/users`. Serve the dashboard at the origin root when providing browser sign-in.

**Public URL reachability.** Saving a public URL, or selecting **Check again** in Network, checks the installation’s health endpoint from the gateway. HTTPS requires a public DNS address, a valid TLS certificate and a response identifying this installation. A failed check leaves the URL saved and reports the outcome. Claude web and mobile also need access from their own network to the MCP endpoint and any required credentials.

**Host/Origin allowlist** (DNS-rebinding defense), enforced on every request in every mode. A loopback `Host` is trusted only when the request's **peer** actually connects from loopback, so an off-host bind can't spoof `Host: localhost`. `expose` mode adds the hosts you allowlist, and the host in the saved public URL is always trusted. Behind a local reverse proxy or Docker's bridge gateway (where the peer is the forwarder, not the real client), set `MCPE_TRUSTED_PROXIES` (CIDRs) to trust it. The default `docker-compose.yml` does this for the bridge range, which is safe only with a loopback-published port.

**Local network (LAN) access** — for a self-hosted box (Unraid, a NAS, a home server) you want to reach from your phone or laptop on the same network, turn on **Allow access from devices on your local network** (the `allow_private_lan` setting — Network page or `PATCH /api/settings`). It lets a request whose `Host` is a **private-IP literal** (e.g. `http://192.168.1.50:8080`) through the guard **when the connecting peer is itself on a private network** — no per-host allowlisting, and no DNS-rebinding hole, because a rebinding attack delivers the attacker's *domain* in the `Host` header, never a bare private-IP literal. Only IP literals qualify; a hostname that resolves to a LAN address is still rejected. Bind the socket off-host for this: the Docker image already binds `0.0.0.0`, but a **source install** must launch uvicorn with `--host 0.0.0.0` (`uvicorn app.main:app --host 0.0.0.0`) — `MCPE_HOST` only feeds derived URLs there, it doesn't move the dev-server bind. Because the instance is now reachable off-host, enabling LAN access turns on control-plane auth under `auto` (so `/api` requires an admin token). It is **off by default**.

*Getting in the first time* (the token-vs-access chicken-and-egg): on a fresh install `/api` is open from **loopback** with no token, so the simplest path is to mint the admin token on the box itself — or over an SSH tunnel (`ssh -L 8080:127.0.0.1:8080 you@box`, then open `http://localhost:8080`) — which logs that browser in, and *then* turn LAN access on. For a **headless** box with no loopback browser, set `MCPE_ALLOW_PRIVATE_LAN=true` (and optionally `MCPE_ADMIN_TOKEN`): it seeds the setting on first boot, and because that turns control-plane auth on, the startup bootstrap mints an admin token and **prints it once to the container logs** (`docker compose logs`, or Unraid's log viewer) for you to log in with from the LAN. The env var only seeds the initial value — the Network toggle is authoritative afterwards.

**Per-request auth**, on both planes:

- The **proxy data plane** (`/s`) uses a pluggable per-server auth provider: `none`, `bearer` (SHA-256-hashed local tokens), or `oauth` (JWT access tokens from an external authorization server). A local token authorizes every bearer-protected server by default, or you can scope it to a single server when you create it. OAuth requires an issuer/discovery URL and audience in Server auth and publishes RFC 9728 metadata for clients. See [Exposing mcpelevator to Claude securely](docs/claude-web-exposure.md#path-c--bring-your-own-authorization-server-the-oauth-provider).
- The **control plane** (`/api`) requires an admin token with the `control` scope. Enforcement follows the `control_plane_auth` setting: `auto` (the default) requires it when `bind_mode=expose` or a public base URL is configured (either way the instance is reachable off-host), so a plain local install stays zero-config; `always` requires it even on loopback. `/api/health` (control-plane liveness), `/api/health/{slug}` and `/api/health/summary` (per-server readiness, for load balancers), and `/api/auth/status` stay public.

**Upstream OAuth callback.** `/api/oauth/callback` is public — it's a top-level browser redirect from the upstream authorization server and carries no admin token. It's safe because it only completes a flow the operator themselves started: the unguessable OAuth `state` (bound to that pending authorization) is the anchor, and an unknown/expired state is rejected. Obtained upstream tokens are written to `<data_dir>/oauth/<server-id>.json` (`0600`), shared with the server's bridge for automatic refresh, and never stored in the database.

When control-plane auth is enforced, the SPA shows a login screen. The admin token is printed once to the container logs on first boot (look for "control-plane auth is ON"), and the Tokens page can generate one (which logs you in immediately). To switch to `expose` or `always` from the UI you have to generate an admin token first, so you can't lock yourself out.

`MCPE_ADMIN_TOKEN` is a break-glass credential: when set, it's always accepted on `/api`. Use it to recover a lost token, or for CI and automation. A minted token is shown only once (only its hash is stored), so if you lose it and haven't set `MCPE_ADMIN_TOKEN`, set that var and restart to get back in, then generate a fresh token. Alternatively, set `MCPE_MINT_ADMIN_TOKEN=true` and restart: the bootstrap mints a fresh control token and prints it to the logs (existing tokens keep working) — unset the var afterwards so it doesn't mint a new one on every restart.

**Multi-user control plane** — the control plane supports multiple identities with two roles. An **admin** sees and manages everything (this is what every credential above resolves to, including pre-multi-user tokens and `MCPE_ADMIN_TOKEN`, so upgrades change nothing). A **member** sees and manages only the servers they create (or are assigned by an admin reassigning a server's owner) and mints data-plane tokens only for those servers — never `all`-, `control`-, or group-scoped ones; settings, groups, and user management are admin-only, and servers a member can't see 404 exactly like nonexistent ones (slugs and ids don't leak, including on `/api/health/*`). Users hold no passwords: an admin creates a user in **Access → Users** and mints them a **login token** (a `control`-scoped token bound to the user, shown once) that they paste at the same login screen. Deleting a user revokes all their tokens and is refused while they still own servers, and the last admin login can't be demoted or deleted (`MCPE_ADMIN_TOKEN` lifts that guard). The guard counts admin logins inside the same database transaction as the change, so two instances sharing one database can't each remove one of the last two admins.

**Sign-in sessions (SSO)** — with an identity provider configured in **Access → Single sign-on**, the login screen shows a "Sign in with …" button above the token form. It runs the authorization code flow with PKCE and checks the `state`, the RFC 9207 `iss` parameter when the provider sends one, and the ID token's signature (asymmetric algorithms only), issuer, audience, `azp`, nonce and expiry. A person whose provider account (issuer and subject) is already linked to a user signs in as that user. Otherwise they must match exactly one existing user by name, compared case-insensitively with the configured claim (`oidc_identity_claim`), and that user must not be linked yet: a name match on a user linked to another account is refused (`reason=identity_conflict`), so a provider that reassigns an email or username to someone new can't hand them the user. A first match links the user to the provider account and a **Sign-in session** starts: an `HttpOnly`, `SameSite=Strict` cookie named `__Host-mcpe_session` (`Secure`, path `/`), lasting at most `oidc_session_max_age_s` (12 hours by default; see **Session refresh**). When the instance's public base is plain `http` (a LAN install), the cookie can't be `Secure` or carry the `__Host-` prefix, so it's named `mcpe_session` and travels unencrypted on the network: use https for anything beyond a trusted LAN. A failed sign-in lands on `/login?sso=error&reason=<code>` with a code mcpelevator authors; the provider's own text goes only to the log.

A cookie is sent by the browser on its own, so two rules keep it from being used cross-site (ADR-0004). Every request a Sign-in session authenticates must carry an `X-MCPE-CSRF` header, an HMAC of the session id under a key in `<data_dir>/session.key`, which the SPA reads from `/api/auth/status` and a page on another site can neither read nor set. And a session counts only on `/api` (never `/api/mcp`, `/s` or `/g`), and only on a request with no `Authorization` header: a bearer token is judged alone, so token and agent callers behave as before. The `/s` proxy, the group hub and the control MCP's inner calls drop the cookie and the CSRF header. The playground's "try a tool" on the built-in server refuses a caller signed in only by a session, since there is no credential to forward: sign in with a login token for that. A session ends on logout, on its user's deletion or deactivation, and when an admin changes the SSO enable flag, discovery URL or client id; a login that began before such a change is refused (`reason=expired`) even if the provider already answered. Logout is the one route that needs no CSRF header, since a forced logout harms nobody. On an https instance only `__Host-mcpe_session` is read, so a plain `mcpe_session` a sibling host planted is ignored, and a login started over http on the public host moves to its https origin first. A role change applies on the person's next request. An admin's session satisfies the lock-out guard for turning enforcement on, unless the same write also ends sessions, and never counts as the last admin credential, so keep a login token or `MCPE_ADMIN_TOKEN` for break-glass.

Sign-in requests the `openid email profile` scopes plus any extras you set. ID tokens signed with RS*, PS*, ES* or `EdDSA` are accepted; a shared-secret (HS*) or unsigned token is refused. With no client secret set, the client is public: the token request sends only `client_id` and PKCE secures it. With a secret, mcpelevator uses `client_secret_basic` when the provider lists it and `client_secret_post` otherwise. Claims from the userinfo endpoint are merged under the ID token's, except `email` and `email_verified`, which always come as a pair from one response: the ID token's when it carries an email, userinfo's when it carries none. Userinfo's `email_verified` never verifies a different email the ID token carries, and counts for the same email only when the ID token states no verification of its own. When the identity claim is missing from both, the login screen says so (`reason=missing_claim`). With the `email` identity claim, an ID token whose `email_verified` is false is refused before any matching (`reason=unverified_email`), unless `oidc_require_verified_email` is off.

**Session refresh.** A Sign-in session soft-expires when the provider's access token does (its `expires_in`, else the ID token's `exp`), and a hard cap, `oidc_session_max_age_s` (Access → Single sign-on → Longest session, default 43200 seconds, 300 to 2592000 (30 days), for sessions started after a change), ends it whatever happens. Past the soft expiry every `/api` route answers 401 except `/api/auth/status`, which refreshes the session with the provider's `refresh_token` grant, one refresh at a time per session. The SPA does this on its own: on a 401 it asks status once and retries the request once before sending the person to `/login`. A refresh re-reads the person's claims (groups, email, `email_verified`, `hd`) from fresh sources only: the new ID token, checked as at sign-in, and userinfo when its `sub` matches; when the provider returns no new ID token, userinfo alone. The stored ID token only confirms the issuer and subject, never access. The groups are then mapped again and the gates run again, so removal from an admin group, an allowed group or an allowed domain takes effect within one access-token lifetime. When a refresh brings neither a new ID token nor userinfo and any group list, `oidc_allowed_domains` or `oidc_allowed_tenants` is set, access can't be checked again, so the session ends and the person signs in again. With none of those set it stays. A userinfo endpoint that doesn't answer or answers with a 5xx during a refresh counts as a provider outage (below): groups some providers send only in userinfo aren't read as removed, and nothing changes. A refresh response with neither `expires_in` nor a new ID token keeps the session for 5 minutes before the next refresh, never past its hard cap. A refreshed ID token may leave out the nonce; one that carries a nonce must carry the sign-in's, which the session keeps on its own. The provider's refresh token is stored sealed and replaced by each new one it returns, as soon as it returns it. The session ends when the provider refuses the refresh (`invalid_grant`, which is how most providers report a disabled account, or `invalid_client` or `unauthorized_client`, which mean the client settings are wrong), when the new ID token fails a check (a bad signature, another subject), when its user is deactivated, when a gate refuses them, when the demotion would leave no admin login, or when any setting a login is bound to changed since the sign-in. A provider outage (no answer, a 5xx, or `temporarily_unavailable` or `server_error` from the token endpoint, including a JWKS fetch after the token endpoint answered) keeps the session for a minute at a time, up to its hard cap, and tries again on the next status call with the newest refresh token. Sign-in asks for a refresh token with the `offline_access` scope when the provider's discovery lists it, and with `access_type=offline` at Google. A provider that issues no refresh token still works: the session lasts until its hard cap, and removal at the provider takes effect at the next sign-in. `MCPE_OIDC_SESSION_MAX_AGE_S` seeds the cap.

**Logout.** Log out always ends the session here first and clears the cookie. When the provider's discovery document lists an `end_session_endpoint`, the browser then goes there with `id_token_hint`, `client_id` and `post_logout_redirect_uri` (`<base>/login`), so the provider session ends too and the next person at the keyboard can't sign straight back in. Register `<base>/login` as a post-logout redirect URI at the provider (Access → Single sign-on shows it next to the redirect URI). Logout never contacts the provider itself: it uses the discovery document the last sign-in fetched, so right after a restart, or with the provider down and nothing fetched yet, it ends the session here only. Providers without the endpoint end here only, and the person stays signed in at the provider.

**Linked identities and moving providers** — **Access → Users** shows a linked badge with the issuer's host on each user who signs in through SSO, and an **Unlink** button that clears the link and ends that user's Sign-in sessions (`DELETE /api/users/{id}/identity`, or the control MCP's `unlink_user_identity`). Their next sign-in matches by name again. To move users to a new identity provider, point the SSO settings at it (which ends every session), then unlink each user whose badge names the old issuer, leaving the block box unchecked: until you do, a sign-in through the new provider is refused with `reason=identity_conflict`, and after it the next sign-in links them by name. To fix a wrong match (the wrong person's provider account linked to a user, for example two people with the same display name), unlink with **Don't let this identity match this user again** checked (`?block=true`, or `block: true` on `unlink_user_identity`). That issuer and subject joins the user's blocked identities, and its next sign-in by name onto that user is refused with `reason=identity_blocked`. The block covers only that account against that user: another account can still match the user, and the blocked person can still match a different user. **Clear blocked identities** on the user's row (`DELETE /api/users/{id}/identity/blocks`, admin only) empties the list. Two first sign-ins for the same person at once link one user once. An Entra multi-tenant link names the person's own tenant, so two tenants that hand out the same `sub` still reach different users.

**Just-in-time provisioning** — off by default. With **Create users on first sign-in** on (`oidc_provisioning`), a sign-in that matches no user creates one instead of failing with `reason=no_match`. The new user is named by the identity claim's value, is a Member with local runners off (the control MCP stays on), and is linked to the provider account at once. They can add `remote`, `openapi` and `graphql` servers right away and own what they create; an admin grants local runners or Admin later, or the group lists below set them at the first sign-in (someone in `oidc_admin_groups` is provisioned as Admin). Every check still runs before provisioning: the tenant list, the verified-email rule, `oidc_allowed_groups` and `oidc_allowed_domains`. Those two lists are how to limit who gets an account: without either, anyone the provider signs in gets one. Provisioning never adds a second user for a linked provider account, and a name that matches an existing user still links or refuses as above (`reason=identity_conflict` when that user is linked elsewhere). Two first sign-ins at once make one user. The setting is bound to the login like the others, so turning it off mid-sign-in refuses that login (`reason=expired`).

**Deactivated users** — **Access → Users** has a **Deactivate** button (behind a confirm) on each user, also `PATCH /api/users/{id}` with `{"active": false}` or the control MCP's `update_user`. In one transaction it ends the user's Sign-in sessions and revokes every token they hold, login and data-plane alike, so nothing they carry works on `/api`, `/s`, `/g` or the control MCP. From then on no credential resolves to them, including a Cloudflare Access assertion, and an SSO sign-in is refused (`reason=deactivated`) even when the provider lets them in. Provisioning never creates a replacement user for them. Their record stays, and their servers keep running, owned by them and managed by admins. Deactivating the last admin login is refused with 409, like demoting or deleting it, and a deactivated admin doesn't count as an admin login. **Reactivate** (or `{"active": true}`) lets them sign in again; revoked tokens stay revoked, so mint a new login token if they use one.

**SCIM provisioning.** An identity provider can create, update and deactivate users through SCIM 2.0 at `<public base>/scim/v2` (`Users` plus the discovery endpoints `ServiceProviderConfig`, `Schemas` and `ResourceTypes`; there are no `Groups`, since roles come only from group mapping at sign-in). The **SCIM provisioning** card in **Access → Single sign-on** shows the base URL and a **Create SCIM token** button (or `POST /api/tokens` with `{"name": "SCIM", "scope": "scim"}`); only an admin mints one, and the plaintext is shown once. A `scim` token opens `/scim/v2` and nothing else: it is refused on `/api`, `/s`, `/g` and the control MCP. No other credential opens `/scim/v2`, not a login token, a Sign-in session or `MCPE_ADMIN_TOKEN` (401 with no token, 403 with the wrong one). SCIM maps `userName` to the user's name (unique, case-insensitively: a duplicate is 409 `uniqueness`), keeps `displayName` and `externalId`, and maps `active`. SCIM fully manages only the users it created: on any other user it changes `active` alone, and it never renames an admin (400 `mutability`), so a `scim` token can't rename someone into an identity it controls. A rename leaves the Linked identity as it is. A SCIM-created user is a Member with local runners off, never an admin, and links at their first SSO sign-in by the usual name match, so set the provider's `userName` to the same value as the identity claim. `active: false`, or a SCIM `DELETE` of a user who owns servers, makes a Deactivated user (above): sessions end, every token is revoked, servers keep running. A `DELETE` of a user who owns nothing deletes them. Both are refused with 409 for the last admin login. `active: true` reactivates.
- **Entra ID**: in the enterprise application's **Provisioning**, set mode **Automatic**, **Tenant URL** to `<public base>/scim/v2` and **Secret Token** to the SCIM token, then **Test Connection**. Map `userPrincipalName` (the default) to `userName` when the identity claim is `preferred_username`. Entra's string booleans (`"False"`) and capitalized ops are accepted.
- **Okta**: in the app's **Provisioning** tab, enable SCIM with **SCIM connector base URL** `<public base>/scim/v2`, **Unique identifier field for users** `userName`, the actions **Push New Users**, **Push Profile Updates** and **Push User Deactivation**, and **Authentication Mode** **HTTP Header** with the SCIM token as the Bearer value.

**One identity across planes** — when the `oauth` data-plane provider trusts the same issuer as SSO, an access token from that provider names the same person on `/s` and on the control MCP. Both must be configured on one issuer: SSO on, and `oauth_config_url` and `oauth_audience` set, with the token's `iss` fitting both discovery issuers. An Entra multi-tenant `{tenantid}` must be the token's `tid` and on `oidc_allowed_tenants`, and Google's scheme-less `accounts.google.com` counts as its https form. The token is verified with the `oauth` settings (its discovery's signing keys, `oauth_audience`, asymmetric algorithms only, `exp` with 60 seconds of leeway) and resolves only through a Linked identity: the user already linked to exactly that issuer and `sub`. A token whose person never signed in through SSO, or whose user is deactivated, resolves to no one. What it opens:
- **`oauth` servers on `/s`**: a token that resolves to the server's owner, or to an admin, passes even when `oauth_allowed_subjects` doesn't list them, so a member reaches their own servers with their own provider account. A resolved member is still refused on someone else's server unless the allowlist names them, and a token that resolves to no one follows the allowlist exactly as before. With **Member access** set to **Owner only** (`oauth_member_access` `owner_only`), a resolved member is refused on every server they don't own even when the allowlist names them, and on every `oauth` group (a group has no owner, so it's open to a member's token only under `additive`). Admins pass in both modes.
- **The control MCP** (`/api/mcp`, and the built-in server's `/s/mcpelevator/mcp`): a resolved token acts as its user, like their login token, with the global switch and the user's own `control_mcp` switch both applied. A group that includes the built-in server opens only to an admin's token, as with login tokens. Other bearer servers and groups never accept it.
- **Nothing else on `/api`**: it is not a control credential there, so the dashboard's routes still need a login token, a Sign-in session or `MCPE_ADMIN_TOKEN`.

An access token never writes: it doesn't provision a user, link or relink an identity, or map groups to a role or permission. Those happen only at an SSO sign-in, so data-plane traffic leaves the Users table unchanged.

**Group mapping** — **Access → Single sign-on** can let the identity provider's groups decide access. The groups come from the claim named by `oidc_groups_claim` (default `groups`) in the ID token and userinfo claims merged. The name is tried as a literal key first, so URL-shaped names with dots work, then as a dotted path such as `realm_access.roles`. A list counts its strings, a single string is one group, an object counts its keys, and anything else or no claim means no groups. Four lists, each empty by default:
- `oidc_allowed_groups`: a person in none of them is refused (`reason=not_allowed`).
- `oidc_allowed_domains`: the domain of a verified email, or Google's `hd` claim when sent, must be listed (`reason=domain_not_allowed`). It needs that positive evidence: an email counts only when the provider sends `email_verified` as true, so a provider that omits it (Entra ID) passes only by `hd`. For providers that send no groups, such as Google.
- `oidc_admin_groups`: every sign-in sets the role, Admin when the person is in one of them and Member otherwise.
- `oidc_local_runner_groups`: every sign-in sets the local-runner permission the same way.

Enter one group or domain per line in **Access → Single sign-on**, so a name with commas (an LDAP DN such as `CN=admins,OU=Groups,DC=example,DC=com`) stays one entry. The `MCPE_OIDC_*` seeds are comma-separated, so set such a name through the UI or the settings API. A login is bound to these settings, the groups claim, the identity claim, the verified-email switch, the provisioning switch and the tenant list as it began: a change to any of them before it finishes refuses it (`reason=expired`), so one sign-in never mixes two configurations.

An empty list leaves its field manual. While a list manages a field, **Access → Users** disables that control and `PATCH /api/users/{id}` (and the control MCP's `update_user`) refuses it with 409 naming the setting, so a hand edit can't be silently reverted at the next sign-in. The sync goes through the same user change a manual edit does: a demotion revokes the data-plane tokens only an admin could mint, and a demotion that would leave no admin login is refused: the role stays admin, so that user's existing login tokens still work for recovery, but the SSO sign-in fails (`reason=last_admin_demoted`, one warning in the log) until another admin login or `MCPE_ADMIN_TOKEN` exists. When a group list is set and the provider's discovery lists a `groups` scope, sign-in requests it. Entra ID's groups overage (too many groups to fit the token, marked by `_claim_names`) refuses the sign-in while any group list is set (`reason=groups_overage`), since the groups can't be checked.

**Provider notes.** The discovery URL is the provider's issuer unless noted.
- **Authentik**: select a signing key on the provider. Without one it signs ID tokens with the client secret, which is refused (the log says so). The issuer (`https://<host>/application/o/<slug>/`) keeps its trailing slash and is matched exactly. Authentik 2025.10 and later send `email_verified: false` by default, which the `email` identity claim refuses: mark emails verified, match by `preferred_username`, or turn off `oidc_require_verified_email`. Groups: `groups`, from the default profile scope mapping. Refresh: add the `offline_access` scope mapping to the provider's selected scopes, or it issues no refresh token and sessions run to their hard cap. When its discovery lists an `end_session_endpoint`, logout ends the Authentik session too; register `<base>/login` there as a post-logout redirect URI.
- **Authelia**: a public client (no secret) works. Sign ID tokens with an RSA or ECDSA key, or with Ed25519 under its `EdDSA` name: a token whose header names `Ed25519` isn't accepted yet. Email and profile claims come from userinfo, which is merged. Groups: `groups`, sent in userinfo when the `groups` scope is requested, which happens on its own. Refresh: add `refresh_token` to the client's `grant_types` and `offline_access` to its `scopes`. Authelia's refresh tokens are single-use; each refresh keeps the new one. Authelia lists no `end_session_endpoint`, so logout ends the session here only.
- **Keycloak**: discovery URL `https://<host>/realms/<realm>`. EdDSA realm keys work. Logout ends the Keycloak session; add `<base>/login` to the client's Valid post logout redirect URIs. Groups: add a Group Membership mapper to the client's dedicated scope with token claim name `groups` (turn off "Full group path" to list plain names), or map roles instead with `oidc_groups_claim` set to `realm_access.roles` (realm roles) or `resource_access.<client>.roles` (client roles).
- **Entra ID**: set the identity claim to `preferred_username`, not `email`: Entra's `email` is often absent, and it is unverified and editable, so matching on it lets someone take over a user by setting their email. A single-tenant discovery URL (`https://login.microsoftonline.com/<tenant-id>/v2.0`) admits only that tenant. A multi-tenant one (`/common/v2.0` or `/organizations/v2.0`) admits every Entra tenant, so it needs `oidc_allowed_tenants` (Access → Single sign-on → Allowed tenants): saving without one is refused, and a person from an unlisted tenant gets `reason=tenant_not_allowed`. The Linked identity records the person's own tenant issuer. Groups: turn on the groups claim under Token configuration. The `groups` claim lists group object IDs (GUIDs), so list those GUIDs; app roles arrive in `roles` instead (set `oidc_groups_claim` to `roles`). Someone in more groups than fit the token gets an overage marker in place of the groups and is refused with `reason=groups_overage`: choose "Groups assigned to the application" to keep the list short. Refresh needs nothing: discovery lists `offline_access`, which sign-in requests. When its discovery lists an `end_session_endpoint`, logout ends the Microsoft session too; register `<base>/login` there as a post-logout redirect URI.
- **Google**: discovery URL `https://accounts.google.com`. Both issuer forms Google sends are accepted. Google has no `end_session_endpoint`, so logout ends the session here only. Google sends no groups. Use `oidc_allowed_domains` with your Workspace domains, which Google sends as the `hd` claim. Refresh: sign-in sends `access_type=offline`. Google issues a refresh token only when the person consents, usually their first sign-in; a session without one runs to its hard cap.
- **Okta**: the org authorization server (`https://<org>.okta.com`) and a custom one (`https://<org>.okta.com/oauth2/default`) are different issuers. Use the one your app's tokens come from. Groups: add a `groups` claim with a group filter, on the app's Sign On tab for the org server or under Claims on a custom one. Refresh: turn on the Refresh Token grant type in the app's settings (and allow it in the access policy rule of a custom authorization server); sign-in requests `offline_access` when discovery lists it. When its discovery lists an `end_session_endpoint`, logout ends the Okta session too; register `<base>/login` there as a post-logout redirect URI.
- **Auth0**: the issuer is `https://<tenant>.auth0.com/` (or your custom domain) with its trailing slash. Logout ends the Auth0 session only on tenants with RP-initiated logout turned on (it lists `end_session_endpoint`); other tenants end the session here only. Add `<base>/login` to the application's Allowed Logout URLs. Groups: Auth0 sends none by default. Add them with a post-login Action under a namespaced claim such as `https://example.com/groups`, and set `oidc_groups_claim` to that exact name. Refresh: sign-in requests `offline_access` when discovery lists it.
- **Zitadel**: EdDSA keys work. Email and profile claims come from userinfo by default, which is merged. Groups: project roles arrive as an object under `urn:zitadel:iam:org:project:roles`, whose keys are the role names. Set `oidc_groups_claim` to that name and add the `urn:zitadel:iam:org:project:roles` scope to the extra scopes (or turn on "Assert Roles on Authentication" in the project). Refresh: tick the Refresh Token grant type on the application; sign-in requests `offline_access`. When its discovery lists an `end_session_endpoint`, logout ends the Zitadel session too; register `<base>/login` there as a post-logout redirect URI.
- **Kanidm**: the discovery URL is per client: `https://<host>/oauth2/openid/<client_id>`. Its default ES256 ID tokens work. Public clients work; a confidential one uses `client_secret_basic`. Groups: the `groups` scope sends `groups` with each group as its SPN (`name@<domain>`) and UUID, so list the SPNs in the group settings. For plain names, scope-map `groups_name` instead of `groups` and add `groups_name` to the extra scopes; the claim is still `groups`. Kanidm 1.6 lists no `end_session_endpoint` (kanidm#3752); without one, logout ends the session here only.
- **Pocket ID**: EdDSA ID tokens work, and so do public clients. Groups: `groups`, sent when the `groups` scope is requested, which happens on its own. Refresh needs nothing: Pocket ID issues refresh tokens without `offline_access`. When its discovery lists an `end_session_endpoint`, logout ends the Pocket ID session too; register `<base>/login` there as a post-logout redirect URI.
- **GitLab**: discovery URL `https://gitlab.com` or your instance's URL. Groups: `groups` (full group paths) comes from userinfo, which is merged; the ID token's `groups_direct` lists direct memberships only. GitLab lists no `end_session_endpoint`, so logout ends the session here only.
- **Gitea / Forgejo**: discovery URL is the instance's URL. Their discovery lists no `token_endpoint_auth_methods_supported`, so a confidential client uses `client_secret_basic`, which Gitea's token endpoint accepts. Groups: `groups`, sent when the `groups` scope is requested, which happens on its own. They list no `end_session_endpoint`, so logout ends the session here only.
- **AWS Cognito**: discovery URL `https://cognito-idp.<region>.amazonaws.com/<user-pool-id>`. Allow the `openid`, `email` and `profile` scopes on the app client. Groups: `cognito:groups`; set `oidc_groups_claim` to that name. Refresh needs nothing: the code grant returns a refresh token. Cognito's discovery lists no `end_session_endpoint` (its `/logout` endpoint is non-standard), so logout ends the session here only.
- **GitHub** isn't an OpenID Connect provider. Reach it through a bridge such as Dex or Authentik.

> **Trust caveat — authorization, not isolation.** The **local runners** (`npx`, `uvx`, `command`, and `docker`) execute operator-supplied code as the mcpelevator process user, with filesystem access to the data directory (the SQLite database, other servers' env values, OAuth token files). The per-user **"local runners"** permission (off by default for new users) controls who may configure such servers — a member without it can only create `remote`, `openapi` and `graphql` servers and can start/stop but not reshape a local server an admin provisioned for them. Grant it only to people you trust with the machine itself: multi-user separates *management* views, it does not sandbox server processes from each other.

**Server-initiated requests on stdio servers** — one stdio process serves every client of that server, and a `roots/list`, sampling or elicitation request it sends doesn't say which client it's for. By default those requests are therefore refused: no roots, and sampling and elicitation declined. That way one client's roots, prompts or form answers can never reach another client. **Client requests** (`serialize_client_requests`) routes them to the calling client instead, by running one request at a time on that server. See [Server requests](#server-requests-roots-sampling-and-elicitation).

**Groups** — a group served at `/g/<name>/mcp` bundles the tools of its running members (see **Route reference** for how a group is declared). No groups exist by default (one URL reaching many servers' tools widens exposure, so you declare each one deliberately). A group sits behind the same Host/Origin guard as every `/s` route and authenticates with the **default auth provider**. Under `bearer`, only a `group:<name>`-scoped token (or an *all*-scoped one) is accepted. A protected member is included only when it uses the same provider as the group; `bearer` and `oauth` credentials are not interchangeable. Explicitly open members may sit behind either protected group provider.

**Docker runner** — launch MCP servers packaged as Docker/OCI images (e.g. `ghcr.io/github/github-mcp-server`). It is **opt-in and root-equivalent**: OFF by default behind a Runtime toggle (`docker_runner`, or `MCPE_DOCKER_RUNNER=true` to seed it headless), because it runs arbitrary images on a Docker daemon. Enable it, then paste an `mcpServers` docker config or install an **OCI catalog** entry. mcpelevator stores the canonical shape (image + container args + env + optional **Docker run options**) and synthesizes a hardened `docker run` (`--rm --init --cap-drop ALL --security-opt no-new-privileges --pids-limit` + a memory cap, secrets passed by name so a value never enters mcpelevator's own argv/`ps` (Docker still resolves it into the container env, readable via `docker inspect` by anyone with daemon access), and a label the supervisor uses to reap orphaned containers). Two isolation models, selected by `docker-compose.yml` config only (identical runner code): **sibling containers** via the mounted host socket (simplest, hands the host daemon to containers) or an isolated **`docker:dind` sidecar** via `DOCKER_HOST` (blast-radius isolation, privileged sidecar). Networking and the root filesystem stay at Docker's defaults so egress-needing servers work. Per-server **Docker run options** add your own `docker run` flags before the image (`--name my-mcp`, `--shm-size=1g`, `--network none`, …); they're emitted after the defaults, so repeating a flag (e.g. `--memory 2g`) overrides it — tightening or loosening per server is a deliberate operator choice behind the same gate. Env flags (`-e`/`--env-file`), `-d`, label files, and bare positionals are rejected there: variables belong in the env map so values never enter the command line, and a stray positional would displace the image. A fixed `--name` is allowed but can collide when overlapping sessions launch more than one container for the same server.

## Project layout

```
backend/app/   FastAPI control plane, supervisor, bridge host, runners, auth, proxy, catalog, usage
frontend/      SvelteKit (Svelte 5) SPA, adapter-static
Dockerfile     multi-stage: build SPA → python+node+uv runtime
```

## Status / roadmap

**Working today:** add a server (guided form, paste an `mcpServers` config — stdio or remote, or **browse a registry** and install with one review), **export** every server (or the filtered list) from the Servers page as one `mcpelevator.servers` JSON file and **import** it elsewhere (Add server → Import JSON): portable launch settings and plain env values travel. The file lists sealed values, declared bindings present in the environment and recognized HTTP credential headers under `withheld_env`; import shows what to set before enabling. Personal-account servers, published servers and servers with reviewed tool policies are omitted. Credentials embedded in commands, scripts, URLs or unmarked custom fields travel with those fields. Supervise a server and use it over Streamable HTTP from any MCP client. Per-server detail with **live log streaming**, config, and discovered tools; edit / clone / delete / start / stop / retry / **restart** (bounce a running server to pick up its upstream's new tools), with optional setup scripts for local runners and **source-repository** servers (clone + editable post-clone build, auto-detected from a GitHub URL). **Clone** a server to spin up a like-configured copy in one click, and **rename a server's slug** to re-point its `/s/<slug>/` URLs (clients pointed at the old slug need re-pointing). **Per-client copy** menu grouped by ecosystem — Claude Code, Claude Desktop (via `mcp-remote`), Claude web / mobile connectors, Codex, ChatGPT connectors, Gemini CLI, VS Code, generic `mcpServers`, and raw URLs. Runners: `npx`, `uvx`, `command`, `docker` (image-packaged servers — opt-in, root-equivalent), `remote` (proxy an already-remote Streamable-HTTP/SSE MCP URL, authenticating to the upstream with static token **headers** or **OAuth** — a control-plane-run sign-in with automatic token refresh), `openapi` (serve a plain REST API's operations as MCP tools, translated from its OpenAPI document), and `graphql` (serve a GraphQL API's query and mutation fields as MCP tools, from its schema). **Catalog** browse with a **by-type filter** (npm/pypi/oci/nuget/mcpb/remote) and one-review install, including OCI/Docker images (when the docker runner is enabled) and remote endpoints. **Auth**: local bearer tokens or external-AS OAuth JWTs for `/s` and `/g`, control-plane bearer auth for `/api` with an admin login, a Host/Origin allowlist (Network) for safe exposure, and an opt-in LAN-access toggle for self-hosted boxes. **Groups**: declare named bundles, each served at `/g/<name>/mcp`, whose members are every registered server or a picked list — the tools surface slug-prefixed under one URL.

Also working: a **tool playground** on the server page (invoke any discovered tool from a schema-built form, no client needed), **per-tool disable** (toggle individual tools off to hide them from every surface — MCP, REST, and groups — and refuse them if called), **per-tool overrides** (rename a tool, rewrite its description, or give it unlisted aliases that keep old names working — applied to every surface, no upstream rebuild needed), **idle shutdown with wake-on-request** (quiesce inactive servers, restart transparently on the next request), an opt-in **REST/OpenAPI surface** per server (`/s/<slug>/rest/<tool>` + a generated `openapi.json`), and a **multi-user control plane** (admin/member roles, per-user server ownership and token scoping, a per-user local-runner permission, and login-token credentials minted from Access → Users — see README Security for the trust model).

**Planned:** more catalog directories · polish.

## Route reference

Two request grammars, both behind the same Host/Origin guard and per-request auth (see **Security**):

| Route | Serves |
| --- | --- |
| `/s/<slug>/mcp` | **One server.** `<slug>` is the server's routing key (operator-renameable). |
| `/s/<slug>/rest/…` | **The same server as plain REST** (opt-in per server): `POST /rest/<tool>`, `GET /rest/openapi.json`, `GET /rest`. Same Host/Origin guard and per-server auth as `/mcp`. |
| `/api/mcp` | **The control plane as MCP**, the upstream of the built-in `mcpelevator` server. Gated like `/api`. |
| `/scim/v2/…` | **SCIM 2.0 provisioning** for an identity provider. Opens only to a `scim`-scoped token. See **Security**. |
| `/api/debug` | **Diagnostics bundle** (admin only) when `MCPE_DEBUG=true`; 404 otherwise. See **Debug mode**. |
| `/g/<name>/mcp` | **A group.** `<name>` is a registry entry; the URL serves the union of the group's running members' tools, each namespaced by the member's slug (`<slug>_<tool>`). |

There is no `/s/all` or any other reserved slug beyond `summary` (which would shadow `/api/health/summary`) — single servers live only under `/s`, groups only under `/g`, so `all` is now an ordinary server slug if you want one.

**The group registry** is the `groups` setting (SQLite, edited on the Groups page or via `PUT /api/groups/<name>` / `DELETE /api/groups/<name>`), a map from group name to its members. A member value is either `"*"` (every registered server, present and future, except the built-in mcpelevator server, which joins only when named) or an ordered list of server ids. Group names are URL-safe (lowercase letters, digits, single hyphens). Example registry:

```jsonc
{
  "all":    "*",                       // every server — the bundle-of-everything
  "search": ["srv_a1b2c3", "srv_d4e5"] // just these two, in this order
}
```

Determinism:

- **Unknown group name** at request time → `404` (same shape as an unknown `/s` slug), never a 500.
- **Empty group** (declared but no running members) → a valid, tool-less bundle: `initialize` succeeds and `tools/list` is `[]`; members appear as they start.
- **Unknown member id** → rejected when you write the group (`400`), and the registry is re-validated at **startup** — an id that references no registered server (only reachable by hand-editing the database, since writes validate and deletes prune) **fails the boot loudly**, naming the offending group and server id.

Scope a bearer token to a group with `group:<name>` (in the token's scope field). Such a token authorizes `/g/<name>` and nothing else; an `all`-scoped token authorizes every server and every group.

> **Changelog:** the previous single unified endpoint at `/s/all/mcp` (the `unified_endpoint` / `unified_servers` settings) has been **removed** in favor of the group registry above. Recreate its behavior by declaring a group named `all` with members `"*"`.

## License

[MIT](LICENSE) © pacnpal
