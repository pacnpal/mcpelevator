# Exposing mcpelevator to Claude securely

This guide explains how to reach your mcpelevator instance from Claude — and why
"Claude **web**" (claude.ai in a browser) is a special, harder case than the
other Claude surfaces. It then walks three concrete, secure paths end-to-end, with
real commands and dashboard steps, and helps you pick.

> TL;DR
> - Claude web/mobile connect to your server from **Anthropic's cloud**, so the
>   endpoint must be a **public HTTPS URL** — `127.0.0.1:8080` is unreachable to it.
> - Claude web custom connectors support only **OAuth** or **no auth** — there is
>   **no field for a static bearer token or custom headers**.
> - mcpelevator ships `none`, `bearer`, and (new) `oauth` auth. `oauth` turns
>   mcpelevator into an OAuth 2.1 **resource server** (RFC 9728) for an
>   authorization server you already run — no bearer field needed on the client.
> - **Path A** (claude.ai web **and mobile**): a **Cloudflare Tunnel** to your
>   loopback origin **+ a Cloudflare Access self-hosted application with Managed
>   OAuth** in front. Access provides the OAuth layer ahead of mcpelevator.
> - **Path B** (Claude Code / Desktop via local config): a public HTTPS tunnel **+
>   mcpelevator's built-in bearer auth**. Simplest, works today.
> - **Path C** (claude.ai web/mobile with your own identity provider): mcpelevator's
>   `oauth` resource server validates JWTs from your authorization server. The JWT
>   audience is required so tokens minted for another app cannot be reused here.

## The constraint, in one picture

```text
Claude Code / Desktop (local cfg) ─┐  can send Authorization: Bearer  ──►  Path B
                                   │
web / mobile / Desktop remote ─────┘  OAuth or no-auth ONLY ──►  Path A or C
                                          │
                                          ▼
                          public HTTPS endpoint (Anthropic's IPs dial OUT to it)
                                          │
                                          ▼
                       tunnel / reverse proxy  ──►  mcpelevator  ──►  /s/<slug>/mcp
                       (TLS terminates here)        (loopback only)
```

Two facts drive everything below:

1. **Claude reaches your server, not the other way around.** When you add a custom
   connector, Anthropic's servers make an outbound connection to your URL over the
   public internet from Anthropic's IP ranges. A loopback or LAN-only address is
   invisible to them. You need a **public HTTPS URL with a valid certificate**.

2. **Claude web's auth is OAuth-or-nothing.** The claude.ai connector UI only lets
   you set an OAuth Client ID/Secret under *Advanced settings*. There is no place to
   paste a bearer token or add a custom header. mcpelevator's `bearer` provider
   returns `WWW-Authenticate: Bearer` on a 401 but advertises **no OAuth
   protected-resource metadata**, so Claude web's OAuth discovery finds no
   authorization server and the connect fails. (Claude **Code**, by contrast, can
   send a static `Authorization: Bearer` header directly.)

That is the whole reason "expose for web securely" needs more than flipping a port.
Path A puts an OAuth-aware gate in front of mcpelevator; Cloudflare Access's
**Managed OAuth** provides that layer.

## Never do this

Do **not** just change the Docker `ports:` mapping from `127.0.0.1:8080:8080` to
`8080:8080` to "make it reachable." The default `docker-compose.yml` sets
`MCPE_TRUSTED_PROXIES` to the bridge **gateway** so host-loopback requests are
treated as loopback for the Host/Origin guard. That trust is **only safe while the
port is published to `127.0.0.1`**. Bind it off-host and a direct external request
arrives via the trusted gateway and can reach the **unauthenticated** `/api`
control plane. If you must bind off-host, drop `MCPE_TRUSTED_PROXIES` and put an
authenticating proxy in front of `/api`. The recipes below keep the socket
loopback-only and let a tunnel do the public-facing part instead — the tunnel
daemon runs on the same host and dials `127.0.0.1:8080` locally, so nothing is
ever published to a public interface.

> **Just want it on your own LAN, not the public internet / Claude's cloud?** That's
> a different goal from this guide. Use the `allow_private_lan` setting instead — see
> [README → Security → Local network (LAN) access](../README.md#security). It lets
> private-IP devices on your network reach the box directly (with an admin token on
> `/api`), without a public tunnel.

## Shared baseline (do this for every path)

Whichever path you choose, harden mcpelevator first. Use the **Network**, **Tokens** and **Server auth** pages. Network settings are also available through `/api/settings`. Assume
your public hostname will be `mcp.example.com` — substitute your own throughout.

1. **Keep the socket loopback-only.** Leave the published port at
   `127.0.0.1:8080` (the Docker default). The tunnel connects to it from the same
   host; nothing else can.
2. **Sign in as an admin.** On a fresh local installation, generate a login token
   in **Access → Tokens** before enabling off-host access. Optionally set
   `MCPE_ADMIN_TOKEN` as a break-glass credential.
3. **Set the public URL.** In **Instance → Network**, save the full HTTPS URL
   (for example, `https://mcp.example.com`) as **Public base URL**. The change
   applies immediately. Check again once the tunnel is running to see whether
   the gateway can reach its own health endpoint through it. For a new install,
   `MCPE_PUBLIC_BASE_URL=https://mcp.example.com` seeds this field on first startup.
4. **Switch bind mode to Expose** in **Instance → Network** to accept additional
   allowed hosts. With control-plane auth set to Auto, either a public URL or
   Expose mode requires an admin credential for control-plane changes.
5. **Allow additional hostnames as needed.** The Host/Origin guard already trusts
   the saved public URL's hostname. Enter any additional hostnames, such as
   `console.example.com`, under **Allowed hosts**.
6. **Set per-server auth.** For **Path B**, set each server to `bearer` and mint a
   token (scope `all` or one server). For **Path C**, configure the OAuth resource
   server in **Instance → Server auth** and set each server to `oauth`. For **Path A**, the Access edge
   handles user auth; choose `none` or `bearer` per the trade-off in Path A step 4.

If the public URL includes a prefix such as `/office`, route the prefixed
endpoints and OAuth callbacks to mcpelevator with that prefix stripped. The
management dashboard uses the origin root for its routes, assets and API.
To use browser sign-in there, serve the dashboard at that root on the same
origin. A successful sign-in returns to its dashboard route (for example,
`/users`), and errors return to `/login`.

At this point the instance is hardened but still loopback-only. The tunnel makes it
reachable.

## Path A — claude.ai web & mobile (Cloudflare Tunnel + Access Managed OAuth)

This is the path when you specifically want the connector to work in the
**browser** and on **mobile** at claude.ai. The recipe has two Cloudflare pieces:

- **Cloudflare Tunnel (`cloudflared`)** publishes `https://mcp.example.com` with a
  valid certificate and **opens no inbound ports** — the daemon dials *out* to
  Cloudflare and forwards to your local `127.0.0.1:8080`.
- **A Cloudflare Access self-hosted application with Managed OAuth** sits on that
  hostname. [Managed OAuth turns Access into an OAuth 2.0 authorization server](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/managed-oauth/):
  when a non-browser client (here, Anthropic's connector) hits the protected URL,
  Access replies **`401` with a `WWW-Authenticate` header pointing at
  its protected-resource metadata** (RFC 9728), which then names Access's
  authorization server metadata (RFC 8414). Access runs the OAuth 2.1 + PKCE login
  and only then forwards the request to mcpelevator. That
  discovery metadata is precisely what Claude web's OAuth flow needs and what
  mcpelevator's bearer provider can't supply.

Because the tunnel's only ingress for that hostname is your loopback origin, and
Access guards the hostname, there is **no separate "direct origin URL" to bypass** —
the cardinal rule below is satisfied by construction.

> The forwarded request carries the **edge's** identity (an opaque Access token
> resolved server-side; the origin sees `Cf-Access-Jwt-Assertion`), **not** the
> `Authorization: Bearer <mcpe token>` that mcpelevator's `bearer` provider checks
> (`backend/app/auth/bearer.py`). So either run mcpelevator with `none` (Access is
> the sole gate) or keep `bearer` and inject the header (step 4). **Cardinal rule:**
> the mcpe origin — and any token-injection hop — must be reachable *only* through
> the authenticated Access gate, never as a bare public URL.

### Step 1 — Shared baseline

Do the **Shared baseline** above. **Keep each server on `bearer` (or stopped) for
now** — Step 2 publishes the hostname to the public internet *before* Step 3 puts
Access in front, and a server left on `none` during that window is reachable with
no auth at all. You only switch to `none` in Step 4, after the Access `401` gate is
verified.

### Step 2 — Stand up the Cloudflare Tunnel

You need a domain on Cloudflare (the zone must be active in your account). Two
equivalent ways to create the tunnel:

**Option A — dashboard-managed (simplest; recommended for a home/self-hosted box).**
In the [Cloudflare dashboard](https://dash.cloudflare.com/) go to
**Zero Trust** → **Networks** → **Tunnels** → **Create a tunnel** →
**Cloudflared**. Name it (e.g. `mcpelevator`), then **copy the install command** the
dashboard shows for your OS and run it on the box. On Linux it looks like:

```bash
cloudflared service install eyJ...<connector-token>...
```

For Docker, run the connector alongside mcpelevator (host networking so it can reach
`127.0.0.1:8080`):

```bash
docker run -d --name cloudflared --network host \
  cloudflare/cloudflared:latest tunnel run --token eyJ...<connector-token>...
```

Wait for the tunnel to show **Healthy**, then **Routes** tab → **Add route** →
**Published application**: set **Subdomain** `mcp`, **Domain** `example.com`,
**Service** type **HTTP**, **URL** `localhost:8080`. Save. Cloudflare creates the
`mcp.example.com` DNS record automatically.

**Option B — locally-managed (`config.yml`).** If you prefer a config file under
version control:

```bash
cloudflared tunnel login                       # opens a browser; writes cert.pem
cloudflared tunnel create mcpelevator          # prints a Tunnel UUID + credentials JSON
cloudflared tunnel route dns mcpelevator mcp.example.com
```

Create `~/.cloudflared/config.yml`:

```yaml
tunnel: <Tunnel-UUID>
credentials-file: /home/<user>/.cloudflared/<Tunnel-UUID>.json  # absolute path; cloudflared does not expand ~
ingress:
  - hostname: mcp.example.com
    service: http://127.0.0.1:8080
  - service: http_status:404            # required catch-all
```

Run it (install as a service for persistence with `cloudflared service install`):

```bash
cloudflared tunnel run mcpelevator
```

Either way you should now be able to reach mcpelevator at
`https://mcp.example.com` over HTTPS. ⚠️ **The hostname is now public with no
Access gate yet.** Until Step 3 is done, your only protection is the per-server
auth from Step 1 — so keep servers on `bearer` (or stopped) and **don't add the
connector to Claude yet**. Don't switch any server to `none` while this window is
open.

### Step 3 — Put Access (Managed OAuth) in front

Create a self-hosted Access application on the tunnel hostname, then turn on
Managed OAuth ([secure MCP servers with Access](https://developers.cloudflare.com/cloudflare-one/access-controls/ai-controls/secure-mcp-servers/)):

1. **Zero Trust** → **Access controls** → **Applications** → **Add an application**
   → **Self-hosted**.
2. Add **`mcp.example.com`** as the application's public hostname (the exact tunnel
   hostname from step 2).
3. **Add an Access policy** that defines who may log in — e.g. an **Allow** policy
   with an **Emails** rule listing your address, or **Emails ending in** your
   domain. To add a login method, open **Zero Trust → Integrations → Identity providers**
   in the Cloudflare dashboard. New Zero Trust organizations use Cloudflare sign-in by
   default. [Cloudflare identity provider setup](https://developers.cloudflare.com/cloudflare-one/integrations/identity-providers/).
4. Open the application's **Advanced settings** and toggle **Managed OAuth** **on**.
   This is the piece that makes Access emit OAuth discovery metadata and complete the
   PKCE flow for Claude.
5. Still in **Advanced settings**, add Claude's callback to **Allowed redirect
   URIs** — Managed OAuth uses this allowlist to vet *dynamically registered*
   clients (Claude registers via DCR), and a client whose redirect URI isn't
   allowed is rejected before the flow ever reaches mcpelevator. The value must be
   `https` and may end in `/*` to match sub-paths, so add `https://claude.ai/*` and
   `https://claude.com/*` (and `https://chatgpt.com/*` if you'll also connect the
   same Access app from ChatGPT's developer-mode connector).
   **If you also want a *local* client (Claude Code,
   `mcp-remote`, locally-configured Desktop) to connect through this Access app's
   OAuth**, turn on **Allow loopback clients** (and **Allow localhost clients**) too
   — those clients use an `http://localhost:<port>/callback` redirect that DCR
   otherwise rejects. If your local clients use Path B (bearer) instead, leave these
   off. Then **Save**.

> **Keep the connector from lapsing (refresh tokens).** With Path A, **Cloudflare
> Access is the authorization server** — it, not mcpelevator, decides how long a
> Claude session lasts and whether it can renew silently. Access's Managed OAuth
> issues a **refresh token** when the client requests the `offline_access` scope
> (Claude's connector does), so the connector renews in the background instead of
> forcing a re-login when the access token expires. Two knobs govern how long that
> lasts: the application's **Session Duration** (Access **Advanced settings**) and
> the identity provider's own session/refresh lifetime. Set a Session Duration that
> matches how long you want connectors to stay live without re-auth (a very short one
> makes Claude re-run the login frequently even with a refresh token). This is a
> Cloudflare-side setting; mcpelevator is on `none` behind the gate and issues no
> tokens itself.

Verify the gate is live — and verify it's **Access**, not mcpelevator, answering.
This matters because mcpelevator's own `bearer` provider *also* returns
`401 WWW-Authenticate: Bearer` (with **no** `resource_metadata`), so a bare 401 is
**not** proof Access is in front. Require the Cloudflare discovery pointer
specifically:

```bash
curl -i https://mcp.example.com/s/<slug>/mcp
# Access is live  → 401 with: www-authenticate: Bearer resource_metadata="https://<your-team>.cloudflareaccess.com/cdn-cgi/access/.well-known/oauth-protected-resource"
# bare Bearer 401 → you're hitting mcpelevator directly; Access is NOT protecting the hostname — fix the app before Step 4
```

Do not proceed to Step 4 (and never switch a server to `none`) until you see the
`resource_metadata=`/`.well-known` marker, not just any `WWW-Authenticate: Bearer`.

### Step 4 — Choose how Access reaches mcpelevator

The forwarded request won't carry an mcpe bearer token, so pick one:

- **`none` (simplest, recommended here).** **Only after the Step 3 `401` gate is
  verified**, switch each server's auth to `none`. Access is then the sole gate and
  the origin is only reachable through the gated tunnel, so this is safe **as long
  as** you used a self-hosted Access *application* on the hostname (above). The mcpe
  Host/Origin guard still applies as defense in depth.
- **`bearer` + header injection (defense in depth).** Keep servers on `bearer` and
  have Cloudflare add the header *after* the Access gate. The simplest grounded way
  is a [Request Header Transform Rule](https://developers.cloudflare.com/rules/transform/request-header-modification/)
  that **sets** `Authorization` to `Bearer <YOUR_MCPE_TOKEN>` (a Worker bound to the
  route with the token as a secret is the more secret-safe alternative). ⚠️ **Scope
  the rule to the proxy routes only** — match
  `http.host eq "mcp.example.com" and starts_with(http.request.uri.path, "/s/")`, not
  the bare host. A host-only rule also overwrites `Authorization` on `/api/*`, and
  the control plane only accepts `control`-scoped tokens — so injecting a per-server
  proxy token there returns `wrong_scope`/403 and **locks you out of the control plane via the
  public URL**. ⚠️ **Mind token scope across servers:** one host-wide `/s/` rule
  injects the *same* token on every slug, so it must be an **all-servers** token —
  a token scoped to a single server returns `insufficient_scope`/403 on the others.
  For per-server tokens, create one rule per slug
  (`... and starts_with(http.request.uri.path, "/s/<slug>/")`) with that server's
  token. ⚠️ Also note this only helps because Access already gated the hostname;
  never put the injection on an ungated public hostname, or a direct hit gets the
  token injected and bypasses OAuth.

**The built-in `mcpelevator` server is the exception.** Its tools run as a
mcpelevator user, so passing the Access gate isn't enough: the control plane has to
know who you are. Neither option above tells it. Set `MCPE_CF_ACCESS_TEAM_DOMAIN` to
your team domain (`myteam.cloudflareaccess.com`) and `MCPE_CF_ACCESS_AUD` to this
Access application's AUD tag (shown on the application's overview), then create a
user in **Access → Users** whose name is the email you sign in to Access with.
The server checks the `Cf-Access-Jwt-Assertion` header Cloudflare adds to every
request it lets through and runs each call as that user. You can leave the server on
`bearer`, since the check accepts that identity in place of a token. A 403 from
`/s/mcpelevator/mcp` names what didn't line up: no single user with that email, an
assertion that didn't verify (wrong team domain or AUD), or the env vars not being
set. Clients other than claude.ai (MCPJam, for one) also need their callback URL on
the application's **Allowed redirect URIs**, or Cloudflare refuses to register them
with `redirect_uri is not allowed by the account configuration`.

### Step 5 — Add the connector in Claude

In claude.ai → **Settings** → **Connectors** → **Add custom connector**, paste:

```text
https://mcp.example.com/s/<slug>/mcp
```

Click connect; Claude's OAuth discovery hits the `WWW-Authenticate` metadata,
Access shows your IdP login, and after you approve, the connector goes live. The
same connector then works in the **mobile** app. You don't paste a bearer token or
fill in any OAuth **Client ID/Secret** on the claude.ai side — with the server on
`none`, the Access gate is the only credential and it drives the whole login. Just
add the connector URL.

> **Historical note — this now works (was broken mid-2026).** For a stretch in
> mid-2026, claude.ai's OAuth flow against a Cloudflare Access app with Managed OAuth
> completed but **registered 0 tools**, because Cloudflare's `/authorize` requires the
> RFC 8707 `resource` parameter and claude.ai wasn't sending it (the request returned
> `error=invalid_target` / "No resource parameter found" — see
> [anthropics/claude-ai-mcp #478](https://github.com/anthropics/claude-ai-mcp/issues/478),
> closed as not-planned, plus the related reports #436, #449, #454). In practice this
> **no longer reproduces**: a self-hosted Access application with Managed OAuth now
> connects and registers tools in **claude.ai web and mobile** (verified end-to-end).
> The precise reason isn't confirmed from the wire — the claude.ai connector may now
> send the RFC 8707 `resource` parameter, or the requirement may be satisfied some
> other way — but the practical result is a clean connect. (Cloudflare's Managed OAuth
> panel still states *"Clients must be RFC 8707 compliant."*) It's still good practice
> to **verify the full connect with a throwaway server first**. This resolution is
> specific to the
> **self-hosted-app** recipe here; the separate MCP *portal* report (#410) is discussed
> below.

> ### Alternative: an MCP server portal (and why it's the second choice)
> Cloudflare also offers [MCP server portals](https://developers.cloudflare.com/cloudflare-one/access-controls/ai-controls/mcp-portals/),
> which front one or more MCP servers behind a single `https://<sub>.<domain>/mcp`
> endpoint. Two reasons it's not the primary recipe here:
> 1. **Bypass risk.** Per Cloudflare's own docs, "blocked users can still connect
>    to the server (and bypass your Access policies) by using its direct URL" unless
>    you also [configure Access as the server's OAuth provider](https://developers.cloudflare.com/cloudflare-one/access-controls/ai-controls/secure-mcp-servers/).
>    The self-hosted-app recipe above avoids this because the origin is private.
> 2. **Reported web/mobile bug.** As of mid-2026 there is an open report that
>    claude.ai **web and mobile** fail to connect to Access "Managed OAuth" MCP
>    *portals* — the *Connect* button does nothing — while **Claude Code connects to
>    the identical URL** fine
>    ([anthropics/claude-ai-mcp #410](https://github.com/anthropics/claude-ai-mcp/issues/410)).
>    The suspected cause is a missing `WWW-Authenticate` header on the portal's 401.
>
> If you use a portal anyway, register mcpelevator's
> `https://mcp.example.com/s/<slug>/mcp` as the backend MCP server, enable Managed
> OAuth on the portal, and give clients the **portal URL** (`https://<sub>.<domain>/mcp`),
> not the origin path. **Test with a throwaway server before relying on it.**

### Managed OAuth and service tokens on the same URL

You can keep one Cloudflare Tunnel, one Access application, and the exact same
MCP URL (`https://mcp.example.com/s/<slug>/mcp`) for human and machine clients.
Use Managed OAuth for interactive clients, and a Cloudflare **Service Token** for
clients that can send custom HTTP headers. Both authenticate at Access, before
the request is forwarded to mcpelevator. No mcpelevator code change is required
for ordinary MCP servers configured as in Path A, Step 4 (`none` behind the
verified Access gate).

1. Complete Path A, including Managed OAuth and an identity-based Allow policy.
2. In Cloudflare Zero Trust → Access controls → Service credentials → Service
   Tokens, create a token for the automation client. Give it an expiry and save
   the generated Client ID and Client Secret securely.
3. Edit the **same** self-hosted Access application. Keep its OAuth settings and
   existing Allow policy, and add a **Service Auth** policy granting access to
   that specific service token. Do not create an unauthenticated bypass policy.
4. In the MCP client's HTTP configuration, use the **same URL** as the OAuth
   connector and configure both of these headers on every request:

   | Header | Value |
   |---|---|
   | `CF-Access-Client-Id` | The Cloudflare service token's Client ID |
   | `CF-Access-Client-Secret` | The Cloudflare service token's Client Secret |

   For example, to check the machine credential reaches the origin:

   ```bash
   curl -i https://mcp.example.com/s/notes/mcp \
     -H "CF-Access-Client-Id: $CF_ACCESS_CLIENT_ID" \
     -H "CF-Access-Client-Secret: $CF_ACCESS_CLIENT_SECRET"
   ```

   Verify that requests with missing or invalid credentials are rejected by Access,
   that an OAuth client can sign in and list tools, and that the configured
   machine client can initialize and list tools with the service-token headers.
   A plain GET may return an MCP transport error after reaching the origin;
   a successful MCP session is the real end-to-end check.

The service token authenticates the **client → Cloudflare → mcpelevator** hop.
Mcpelevator's connection to a remote upstream is separate: it uses the server's
configured upstream headers or OAuth grant as described in the README. If the
upstream itself requires Cloudflare Service Auth, configure its own service-token
headers in the remote server's upstream header settings. Clients must send their
incoming service credentials to Access on every request, not just during MCP
initialization.

**Credential limits:** a Cloudflare service token is a machine credential, not
an mcpelevator `mcpe_...` token, and it does not identify a signed-in user. When
Access alone authenticates an ordinary server (`none`), its Access application
policy determines which machines can reach it; mcpelevator's local token scopes
do not apply. If the origin requires a `bearer` token or control-plane credential,
passing Access does not remove that requirement. In particular, the built-in
`mcpelevator` server still needs a valid control credential or an approved
Cloudflare user identity as described in Step 4.

A client that only supports a native `Authorization: Bearer mcpe_...` token
cannot authenticate to this Access application with that token alone. The two
Cloudflare service headers leave the Authorization header available for its
normal purpose. Cloudflare also documents a single-header service-token format,
but that format is a Cloudflare credential rather than an mcpelevator bearer;
prefer the two standard headers in a mixed Managed OAuth application. See
[Cloudflare Service Tokens](https://developers.cloudflare.com/cloudflare-one/access-controls/service-credentials/service-tokens/)
and [Managed OAuth](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/managed-oauth/).

### Native mcpelevator bearer tokens on the same hostname

If a client must use only a local `mcpe_...` bearer token, you can still share the
Tunnel and public hostname by separating endpoint paths. Cloudflare Access can
protect specific [application paths](https://developers.cloudflare.com/cloudflare-one/access-controls/policies/app-paths/).
For example:

| Public URL | Authentication |
|---|---|
| `https://mcp.example.com/s/notes-oauth/mcp` | Cloudflare Managed OAuth |
| `https://mcp.example.com/s/notes-token/mcp` | mcpelevator `bearer` |

Scope the self-hosted Access application's public hostname and Path to the
OAuth server's routes (`/s/notes-oauth` and `/s/notes-oauth/*`), with Managed OAuth
and an Allow policy. Keep the token server explicitly set to `bearer` and mint a
scoped token for it. Set the default provider to `bearer`, and do not leave any
other public route or group unauthenticated. Verify all routes to the OAuth
server are gated by Access before changing that server to `none` (including REST
routes if enabled). Do not include an OAuth-only server in a group that is not
subject to the same Access policy. The tunnel continues to forward to the same loopback origin,
and the sensitive control plane continues to require control credentials. An
existing hostname-wide Access app also covers the token endpoint, so its policy
boundary must be adjusted with care before using this layout.

If both URLs are for the same remote upstream, they can be separate mcpelevator
server registrations pointing at that upstream. OAuth and native bearer tokens on
the **same exact MCP URL** without Cloudflare Service Auth require Path C, where
mcpelevator itself validates both credential types.

## Path C — bring your own authorization server (the `oauth` provider)

If you already run an OIDC-capable identity provider (Authentik, Keycloak, Auth0,
Okta, ...), the `oauth` auth provider makes mcpelevator itself the OAuth-protected
resource — no Cloudflare Access layer needed. mcpelevator validates the JWTs your
AS mints (issuer + JWKS via its discovery document) and serves RFC 9728 Protected
Resource Metadata, which is exactly the discovery chain Claude web follows:

```text
Claude web ──► https://mcp.example.com/s/<slug>/mcp        (401 + resource_metadata)
           ──► /.well-known/oauth-protected-resource/s/<slug>/mcp
           ──► your AS (metadata → register/PKCE → sign-in → token)
           ──► Bearer <jwt>  ──►  verified against your AS's JWKS
```

Setup:

1. Shared baseline (above), plus a public HTTPS route to mcpelevator (tunnel or
   reverse proxy). Add the public hostname to the Host/Origin allowlist.
2. Create an OAuth2/OIDC provider + application at your AS for Claude. Redirect
   URI: Claude publishes its connector callback (`https://claude.ai/api/mcp/auth_callback`).
3. Point mcpelevator at the AS (Server auth, or the API):

   ```bash
   curl -X PATCH http://127.0.0.1:8080/api/settings \
     -H "Authorization: Bearer <admin token>" -H 'Content-Type: application/json' \
     -d '{
       "oauth_config_url": "https://auth.example.com/application/o/mcp/.well-known/openid-configuration",
       "oauth_audience": "mcp-production-api",
       "oauth_scopes": ["openid", "profile", "email"],
       "oauth_allowed_subjects": ["alice", "bob"]
     }'
   ```

   `oauth_config_url` also accepts a bare issuer URL. HTTPS is required except for
   explicit loopback development URLs. `oauth_audience` is required and pins the
   `aud` claim; `oauth_allowed_subjects` optionally allowlists identities by
   case-insensitive `preferred_username`/`login`, an `email` whose `email_verified`
   is true, or exact `sub`.
   `oauth_scopes` is optional metadata that tells clients what to request from the
   authorization server.
4. Set a server's auth to `oauth` (or `default_auth_provider` to `oauth`), then add
   the connector in Claude with the `/s/<slug>/mcp` URL. Claude discovers your AS
   and drives the sign-in.

Caveats:

- **DCR:** Claude web prefers Dynamic Client Registration. If your AS doesn't
  support it (e.g. Authentik), use the connector's advanced settings to supply the
  client id/secret of the static client you created in step 2.
- The AS must mint **JWT access tokens** verifiable via its JWKS (Authentik,
  Keycloak, Auth0 do by default; opaque-token setups won't work). RS*, PS*, and ES*
  signing algorithms are accepted; symmetric HS* and unsigned tokens are rejected.
  Tokens must carry a future `exp`; an optional `nbf` is enforced with clock skew.
  Discovery, issuer, and JWKS URLs must use HTTPS, except for loopback development.
- Groups using the OAuth default publish metadata at
  `/.well-known/oauth-protected-resource/g/<name>/mcp`. A protected member is bundled
  only when it uses the same provider as the group, so bearer and OAuth credentials
  cannot bypass one another.
- **Refresh tokens are your AS's job, not mcpelevator's.** In this path mcpelevator is
  a *resource server* — it validates the JWTs your AS mints and never issues tokens.
  Whether a Claude connector renews silently (instead of forcing a re-login when the
  access token expires) depends on your AS issuing a **refresh token**, which it does
  when the client requests `offline_access`. Per [SEP-2207](https://github.com/modelcontextprotocol/modelcontextprotocol/pull/2207),
  `offline_access` belongs in your **authorization server's** advertised
  `scopes_supported`, **not** in mcpelevator's `oauth_scopes` (Protected Resource
  Metadata) — a refresh token isn't a resource requirement, and SEP-2207 clients read
  it from the AS metadata. Keep `oauth_scopes` to the identity/resource scopes your
  tokens actually need (e.g. `openid profile email`), and enable offline/refresh access
  at the AS.
- Need OAuth humans AND token-carrying automation on the same endpoints? Set
  `oauth_accept_bearer: true` — local `mcpe_...` tokens then get the bearer
  provider's verdict (including its per-server scoping) on oauth-protected
  servers, while everything else goes down the JWT path. Off by default.

## Path B — Claude Code / Desktop (public HTTPS + bearer)

This is the **simplest secure path that works today**, and it's the right one if
"web" was loose and you'd accept Claude Code or **locally-configured** Claude
Desktop. These **can send a static `Authorization: Bearer` header** (Code natively;
Desktop via the local `claude_desktop_config.json` + `mcp-remote` bridge), which is
precisely what mcpelevator's built-in `bearer` provider checks — so no OAuth layer
is needed. Two surfaces are deliberately *not* here: the **mobile** app, and
Desktop's **remote connectors added through the Claude account UI** — both are
dialed from Anthropic's cloud with nowhere to set a header, just like the browser,
so they need **Path A or Path C**. (Only Desktop's *local* config path qualifies for bearer.)

### Step 1 — Shared baseline

Do the **Shared baseline** above, with each server's auth set to `bearer` and a
token minted (scope `all` or a single server).

### Step 2 — Stand up a public HTTPS tunnel

Either tunnel gives you a public HTTPS URL mapped to `http://127.0.0.1:8080`:

- **Cloudflare Tunnel** — exactly as in **Path A step 2** (dashboard-managed or
  `config.yml`), but **skip the Access application** — the mcpe bearer token is your
  auth boundary here. After it's up, save its HTTPS URL in
  **Instance → Network → Public base URL** (Shared baseline step 3).
- **Tailscale Funnel** — also a **public** HTTPS tunnel. Tailscale documents Funnel
  as sharing a service "for anyone to access — even if they don't use Tailscale"
  (that's Funnel; `tailscale serve` is the tailnet-only variant). Funnel does **not**
  identity-gate the endpoint — anyone with the URL can reach it, so the mcpe
  **bearer token remains your auth boundary**. To expose port 8080:

  ```bash
  tailscale funnel --bg 8080
  # serves https://<device>.<tailnet>.ts.net  → http://127.0.0.1:8080
  ```

  Use `--bg` so the Funnel keeps running in the background — the plain
  `tailscale funnel 8080` form runs in the **foreground** and the public URL
  disappears the moment you close the terminal, which would drop a long-lived
  connector.

  Save the full URL `https://<device>.<tailnet>.ts.net` in **Instance → Network → Public base URL**.

### Step 3 — Add the connector in your client

- **Claude Code** / **Codex** / **VS Code**: use mcpelevator's per-server **copy
  menu**, which emits the right snippet (it includes the `Authorization: Bearer`
  header). The URL is `https://mcp.example.com/s/<slug>/mcp`. For Claude Code the CLI
  equivalent is:

  ```bash
  claude mcp add --transport http <slug> https://mcp.example.com/s/<slug>/mcp \
    --header "Authorization: Bearer <YOUR_TOKEN>"
  ```

- **Claude Desktop (local config)**: the copy menu's `mcpServers` JSON is the
  remote-HTTP form (`{"type":"http", …}`) that Code/VS Code accept — Desktop's
  `claude_desktop_config.json` runs **stdio** servers, so wrap the URL in the
  `mcp-remote` bridge. Pass the token via an **`env` variable**, not inline:
  `mcp-remote`'s `--header "Authorization: Bearer …"` form has a space inside the
  arg, which **Claude Desktop on Windows mangles**, corrupting the header. The
  `${AUTH_HEADER}` form (what the copy menu emits) keeps the arg space-free and works
  on every platform:

  ```json
  {
    "mcpServers": {
      "<slug>": {
        "command": "npx",
        "args": [
          "-y", "mcp-remote",
          "https://mcp.example.com/s/<slug>/mcp",
          "--header", "Authorization:${AUTH_HEADER}"
        ],
        "env": { "AUTH_HEADER": "Bearer <YOUR_TOKEN>" }
      }
    }
  }
  ```

### Step 4 — Verify the token is required

```bash
# no token → 401
curl -i https://mcp.example.com/s/<slug>/mcp

# wrong token → 401
curl -i -H "Authorization: Bearer wrong" https://mcp.example.com/s/<slug>/mcp

# token scoped to a different server → 403
curl -i -H "Authorization: Bearer <OTHER_SERVER_TOKEN>" https://mcp.example.com/s/<slug>/mcp
```

## Choosing

| Capability | **Path A: Access Managed OAuth** | **Path B: bearer** | **Path C: external authorization server** |
|---|---|---|---|
| Works in claude.ai **web browser** | ✅¹ (self-hosted-app recipe; #478 did not reproduce in local testing) | ❌ (web can't send a bearer) | ✅ (when the AS supports Claude's OAuth client flow) |
| Works in Claude **mobile app** | ✅ (same self-hosted-app recipe as web) | ❌ (mobile can't send a bearer) | ✅ (same OAuth connector as web) |
| Works in Claude **Code / Desktop (local config)** | ✅ (turn on **Allow loopback clients** on the Access app; see Step 3) | ✅ | ✅ (with an OAuth-capable client) |
| Works in Claude **Desktop remote connector** (account UI) | ✅ (cloud-dialed like web; same self-hosted-app recipe) | ❌ (cloud-dialed, no header) | ✅ (same OAuth connector as web) |
| Auth mechanism | OAuth 2.1 + PKCE at the Access edge | mcpelevator `bearer` token | JWT validation at mcpelevator against the AS's JWKS |
| Setup effort | Higher (tunnel + Access app + Managed OAuth) | Lower (tunnel only) | Medium if you already operate an AS |
| Maturity today | Self-hosted-app recipe works today; the #478 failure did not reproduce in local testing (exact cause unconfirmed); the separate MCP *portal* path still has an open report (#410) | Stable, fully supported by mcpelevator v1 | Built in; interoperability depends on the AS's DCR or static-client support |

¹ ✅ here means **verified once in local testing**: against a self-hosted Access
app with Managed OAuth, the claude.ai connector completed the OAuth login **and
registered the server's tools** (not merely issued a code — #478's failure mode
is a completed login that lists **0 tools**, so tool registration is the test
that matters). It is **not** a generally-confirmed upstream fix — #478 reports no
resolution and the exact cause wasn't confirmed from the wire — so treat this as
"works in this configuration" and test with a throwaway server before relying on it.

**Rule of thumb:** if you need the **browser or mobile** connector, take **Path A**
for Cloudflare Access or **Path C** when you already operate a compatible authorization
server. Test either OAuth path with a throwaway server first. If Claude Code or local
Desktop is acceptable, take **Path B** because it is secure and simpler.

## Security checklist before you go live

- [ ] Published port is still `127.0.0.1:8080` (tunnel does the public part).
- [ ] **Instance → Network → Public base URL** contains the full HTTPS URL (e.g. `https://mcp.example.com`).
- [ ] `bind_mode = expose`; control-plane auth enforced (admin token minted).
- [ ] `MCPE_ADMIN_TOKEN` set as break-glass (so you can't lock yourself out).
- [ ] **Path A:** an Access self-hosted application guards the hostname **and** Managed OAuth is **on**; a `curl` to `/s/<slug>/mcp` returns `401` whose `WWW-Authenticate` carries the Cloudflare `resource_metadata=`/`.well-known` marker (a *bare* `Bearer` challenge means mcpelevator is answering directly — Access is **not** in front).
- [ ] **Path A:** Managed OAuth **Allowed redirect URIs** include Claude's callbacks (`https://claude.ai/*`, `https://claude.com/*`).
- [ ] **Path A with `bearer`:** the header-injection rule is scoped to `/s/` routes and fires **only** behind the Access gate, never on an ungated hostname or on `/api/*`.
- [ ] **Path B:** per-server auth is `bearer` with a minted token; no server is reachable unauthenticated from the public URL.
- [ ] **Path C:** the discovery URL and audience are configured before servers switch to `oauth`; the AS issues JWT access tokens for that audience.
- [ ] `MCPE_TRUSTED_PROXIES` is **not** trusting a publicly-reachable interface.
- [ ] Tested: no/invalid token → 401, wrong scope → 403, valid → connects.

## References

- [Get started with custom connectors using remote MCP — Claude Help Center](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp)
- [Custom connectors only support OAuth client id/secret — no bearer/custom headers (anthropics/claude-ai-mcp #112)](https://github.com/anthropics/claude-ai-mcp/issues/112)
- [claude.ai web/mobile OAuth fails against Cloudflare Access Managed OAuth MCP portal (anthropics/claude-ai-mcp #410)](https://github.com/anthropics/claude-ai-mcp/issues/410)
- [claude.ai connector registers 0 tools against a self-hosted Access app — missing RFC 8707 `resource` parameter (anthropics/claude-ai-mcp #478)](https://github.com/anthropics/claude-ai-mcp/issues/478) — mid-2026 report; **no longer reproduces** — the self-hosted-app recipe now connects and registers tools (exact cause not confirmed from the wire).
- [Create a remotely-managed Cloudflare Tunnel — Cloudflare One docs](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/get-started/create-remote-tunnel/)
- [Create a locally-managed Cloudflare Tunnel (`config.yml`) — Cloudflare One docs](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/do-more-with-tunnels/local-management/create-local-tunnel/)
- [Managed OAuth — Cloudflare One docs](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/managed-oauth/)
- [Secure MCP servers with Cloudflare Access — Cloudflare One docs](https://developers.cloudflare.com/cloudflare-one/access-controls/ai-controls/secure-mcp-servers/)
- [MCP server portals — Cloudflare One docs](https://developers.cloudflare.com/cloudflare-one/access-controls/ai-controls/mcp-portals/)
- [Request Header Transform Rules — Cloudflare docs](https://developers.cloudflare.com/rules/transform/request-header-modification/)
- [Tailscale Funnel — Tailscale docs](https://tailscale.com/kb/1223/funnel)
- [Connect to remote MCP servers — Model Context Protocol](https://modelcontextprotocol.io/docs/develop/connect-remote-servers)
- mcpelevator [README → Security](../README.md#security)
