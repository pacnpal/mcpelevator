"""Cloudflare implementation of exposure.controller@1. Only the SDK adapter is bundled."""

import copy
import fnmatch
import hashlib
import json
import re
from datetime import UTC, datetime
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

API = "https://api.cloudflare.com/client/v4"
ID = re.compile(
    r"(?:[a-fA-F0-9]{32}|[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12})"
)
TEAM = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.cloudflareaccess\.com")


class Stop(Exception):
    def __init__(self, status, message):
        self.status = status
        self.message = message


def check(condition, message):
    if not condition:
        raise Stop("blocked", message)


def checked_id(value):
    check(
        isinstance(value, str) and ID.fullmatch(value),
        "A resource ID is missing or invalid.",
    )
    return value


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Cloudflare:
    def __init__(self, token):
        check(token, "Connect a Cloudflare account with OAuth or enter a scoped API token first.")
        self.token = token
        self.transport = build_opener(NoRedirect())

    def page(self, method, path, body=None):
        request = Request(
            API + path,
            method=method,
            headers={
                "Authorization": "Bearer " + self.token,
                "Content-Type": "application/json",
            },
            data=None if body is None else json.dumps(body).encode(),
        )
        try:
            with self.transport.open(request, timeout=8) as response:
                raw = response.read(4_194_305)
                check(
                    len(raw) <= 4_194_304,
                    "Cloudflare response exceeds the supported limit.",
                )
                envelope = json.loads(raw)
        except HTTPError as exc:
            status = (
                "retry" if exc.code in {408, 409, 429} or exc.code >= 500 else "blocked"
            )
            raise Stop(
                status,
                f"Cloudflare returned HTTP {exc.code} for {method}. Check permissions and resource configuration.",
            ) from None
        except (URLError, OSError, ValueError):
            raise Stop(
                "retry",
                "Cloudflare could not be reached or returned an unreadable response.",
            ) from None
        check(envelope.get("success") is True, "Cloudflare declined the request.")
        return envelope

    def call(self, method, path, body=None):
        return self.page(method, path, body)["result"]

    def listing(self, path, **params):
        rows = []
        for page in range(1, 101):
            query = urlencode({**params, "page": page, "per_page": 50})
            result = self.page("GET", path + "?" + query)
            batch = result["result"]
            check(isinstance(batch, list), "Unexpected Cloudflare inventory.")
            rows.extend(batch)
            info = result.get("result_info") or {}
            if page >= info.get("total_pages", 101) or len(batch) < 50:
                return rows
        raise Stop("blocked", "Inventory exceeds the supported pagination limit.")


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def lines(value):
    return sorted({line.strip() for line in value.splitlines() if line.strip()})


def recipe(url, headers=None):
    server = {"url": url}
    if headers:
        server["headers"] = headers
    return {"mcpServers": {"remote": server}}


def addresses(app):
    dests = app.get("destinations") or []
    if dests:
        return [
            d.get("uri", "") if d.get("type") == "public" else "<private>"
            for d in dests
        ]
    return app.get("self_hosted_domains") or [app.get("domain") or ""]


def overlaps(pattern, url):
    domain, _, path = pattern.partition("/")
    hostname, _, target = url.partition("/")
    return fnmatch.fnmatchcase(hostname, domain) and (
        not path
        or fnmatch.fnmatchcase(target, path)
        or target.startswith(path.rstrip("/") + "/")
    )


def extra_app_settings(app):
    controlled = {
        "id",
        "aud",
        "created_at",
        "updated_at",
        "domain",
        "destinations",
        "self_hosted_domains",
        "policies",
        "oauth_configuration",
        "read_service_tokens_from_header",
    }
    return digest({k: v for k, v in app.items() if k not in controlled})


def references(app):
    return [p if isinstance(p, str) else p["id"] for p in app.get("policies", [])]


class Manager:
    """Each invocation checkpoints at most one external mutation, then reads back next pass."""

    def __init__(
        self, api, action, hostname, config, targets, registry, state, approval
    ):
        self.api, self.action, self.host, self.config = api, action, hostname, config
        self.targets, self.registry = targets, registry
        self.state = copy.deepcopy(state)
        self.ownership = self.state.setdefault("resources", {})
        self.approval = approval
        self.account = "/accounts/" + checked_id(config.get("account"))
        self.choices = {}

    def result(self, status, message, **fields):
        return dict(
            status=status,
            message=message,
            state=self.state,
            choices=self.choices,
            **fields,
        )

    def review(self, key, description, snapshot):
        fingerprint = digest([self.account, self.host, key, description, snapshot])
        if self.action != "sync" or self.approval != fingerprint:
            return self.result("review", description, review=fingerprint)
        return None

    def change(
        self, key, method, path, body, description, *, existing=None, manual=False
    ):
        saved = self.ownership.get(key, {})
        current_id = existing.get("id") if existing else None
        if existing and saved.get("id") != current_id:
            manual = True
        if manual:
            pending = self.review(key, description, [existing, body])
            if pending:
                return pending
        if self.action != "sync":
            return self.result("progress", description)
        response = self.api.call(method, path, body)
        identity = checked_id((response or {}).get("id") or current_id)
        self.ownership[key] = {
            **saved,
            "id": identity,
            "created": not existing or saved.get("created", False),
        }
        if key.startswith("app:") and method == "POST":
            self.ownership[key].update(url=body["domain"], links=body["policies"])
        return self.result("progress", description)

    def inventory(self):
        tunnels = self.api.listing(self.account + "/cfd_tunnel", is_deleted="false")
        self.choices["tunnel"] = {
            t["id"]: t["name"]
            for t in tunnels
            if t.get("remote_config") or t.get("config_src") == "cloudflare"
        }
        if self.action == "discover":
            # Service-token read is an optional permission.
            try:
                tokens = self.api.listing(self.account + "/access/service_tokens")
                self.choices["serviceToken"] = {t["id"]: t["name"] for t in tokens}
            except Stop as exc:
                if exc.status == "retry":
                    raise
            return self.result(
                "discovered", "Choose a tunnel and, optionally, a service token."
            )

    def token(self):
        config = self.config
        ident, name = config.get("serviceToken", ""), config.get("newToken", "").strip()
        check(
            not (ident and name), "Choose one existing service token or one new name."
        )
        if not (ident or name):
            return None, None
        path = self.account + "/access/service_tokens"
        tokens = self.api.listing(path)
        if ident:
            matches = [t for t in tokens if t["id"] == checked_id(ident)]
        else:
            check(
                re.fullmatch(r"[A-Za-z0-9 ._-]{1,60}", name),
                "Invalid service-token name.",
            )
            name = "mcpe-" + digest(self.host)[:10] + "-" + name
            matches = [t for t in tokens if t["name"] == name]
        check(len(matches) <= 1, "Service-token name is ambiguous.")
        key = "token:" + (ident or name)
        if matches:
            token = matches[0]
            check(
                token.get("enabled", True) and token.get("client_id"),
                "Service token is disabled or lacks a client ID.",
            )
            if expires := token.get("expires_at"):
                check(
                    datetime.fromisoformat(expires)
                    > datetime.now(UTC),
                    "Service token expired. Choose a replacement token or issue a new name.",
                )
            if self.ownership.get(key, {}).get("id") != token["id"]:
                review = self.review(
                    key,
                    f"Authorize existing service token {token['id']} for selected OAuth endpoints.",
                    token["id"],
                )
                if review:
                    return None, review
                self.ownership[key] = {"id": token["id"], "created": False}
                return None, self.result("progress", "Service token adopted.")
            return token, None
        check(not ident, "Selected service token is unavailable.")
        review = self.review(
            key, f"Issue one new service token named {name} for 720 hours.", name
        )
        if review:
            return None, review
        token = self.api.call("POST", path, {"name": name, "duration": "720h"})
        self.ownership[key] = {"id": checked_id(token["id"]), "created": True}
        credentials = {k: token[k] for k in ("client_id", "client_secret")}
        return None, self.result(
            "progress",
            "Service token issued. Retrieve the one-time credential.",
            outputs={"token_" + token["id"].replace("-", ""): json.dumps(credentials)},
        )

    def policy(self, key, decision, include):
        api = self.account + "/access/policies"
        name = "mcpe-" + digest([self.host, key])[:18]
        wanted = {
            "name": name,
            "decision": decision,
            "include": include,
            "require": [],
            "exclude": [],
        }
        own = self.ownership.get(key, {})
        matches = [
            p for p in self.policies if p["id"] == own.get("id") or p["name"] == name
        ]
        check(len(matches) <= 1, "Policy ownership conflicts with another resource.")
        if not matches:
            return None, self.change(
                key, "POST", api, wanted, f"Create {decision} policy {name}."
            )
        policy = matches[0]
        ident = checked_id(policy["id"])
        current = self.api.call("GET", api + "/" + ident)
        if own.get("id") != ident:
            review = self.review(
                key,
                f"Adopt policy {ident} to manage {decision} selectors. Check all its application references.",
                [current, wanted],
            )
            if review:
                return None, review
            self.ownership[key] = {"id": ident, "created": False}
            return None, self.result("progress", "Policy adopted.")
        for field in ("require", "exclude"):
            wanted[field] = current.get(field, [])
        if any(
            current.get(k, [] if k in ("include", "require", "exclude") else None) != v
            for k, v in wanted.items()
        ):
            # A reusable policy attached to another application must not be edited.
            check(
                not any(
                    ident in references(a) and a["id"] not in self.app_ids
                    for a in self.apps
                ),
                "Policy is in use by an unmanaged application. Resolve sharing before synchronizing.",
            )
            return None, self.change(
                key,
                "PUT",
                api + "/" + ident,
                {**current, **wanted},
                f"Update selectors on policy {ident}.",
                existing=current,
            )
        return ident, None

    def tunnel(self):
        tunnel = checked_id(self.config.get("tunnel"))
        check(
            tunnel in self.choices["tunnel"],
            "Select a remotely managed tunnel in this account.",
        )
        path = f"{self.account}/cfd_tunnel/{tunnel}/configurations"
        observed = self.api.call("GET", path)
        config = observed.get("config") or {}
        rules = copy.deepcopy(config.get("ingress") or [{"service": "http_status:404"}])
        check(
            not rules[-1].get("hostname") and not rules[-1].get("path"),
            "Tunnel has no final catch-all rule.",
        )
        matches = [i for i, r in enumerate(rules) if r.get("hostname") == self.host]
        check(
            len(matches) <= 1 and not any(rules[i].get("path") for i in matches),
            "Several or path-specific tunnel rules use this hostname. Resolve the overlap first.",
        )
        at = matches[0] if matches else len(rules) - 1
        check(
            not any(
                fnmatch.fnmatchcase(self.host, r.get("hostname") or "*")
                for r in rules[:at]
            ),
            "An earlier tunnel ingress rule overlaps this hostname.",
        )
        origin = self.config.get("origin", "")
        parsed = urlsplit(origin)
        check(
            parsed.scheme in ("http", "https")
            and parsed.hostname
            and not parsed.username
            and not parsed.password
            and not parsed.query
            and not parsed.fragment
            and parsed.path in ("", "/"),
            "Enter an HTTP(S) origin without credentials or path.",
        )
        before = rules[at] if matches else {}
        tunnel_origin = {
            **config.get("originRequest", {}),
            **before.get("originRequest", {}),
        }
        check(
            not tunnel_origin.get("access", {}).get("required"),
            "Connector-level Access validation overrides per-path routing. Select a compatible tunnel or change it in Cloudflare.",
        )
        desired = {
            **before,
            "hostname": self.host,
            "service": origin.rstrip("/"),
            "originRequest": {
                **before.get("originRequest", {}),
                "httpHostHeader": self.host,
            },
        }
        binding = {
            "account": self.account,
            "tunnel": tunnel,
            "zone": checked_id(self.config.get("zone")),
        }
        check(
            self.state.get("binding", binding) == binding,
            "The approved account, zone and tunnel are fixed for this installation.",
        )
        key = "tunnel:" + tunnel
        if key not in self.ownership:
            review = self.review(
                key,
                f"Adopt tunnel {tunnel}. Route only {self.host} to {origin} with the public Host header.",
                [observed, desired],
            )
            if review:
                return review
            self.state["binding"] = binding
            self.ownership[key] = {"id": tunnel, "created": False}
            return self.result("progress", "Tunnel binding approved.")
        if before != desired:
            if self.action != "sync":
                return self.result(
                    "progress", f"Update ingress for {self.host} on {tunnel}."
                )
            rules[at : at + bool(matches)] = [desired]
            current = self.api.call("GET", path)
            check(
                current == observed,
                "Tunnel changed during review. Retry with current configuration.",
            )
            self.api.call("PUT", path, {"config": {**config, "ingress": rules}})
            return self.result(
                "progress", "Updated hostname ingress. Waiting for readback."
            )
        zone = checked_id(self.config.get("zone"))
        dns = f"/zones/{zone}/dns_records"
        records = self.api.listing(dns, name=self.host)
        cname = tunnel + ".cfargotunnel.com"
        if records:
            if not (
                len(records) == 1
                and records[0]["type"] == "CNAME"
                and records[0]["content"].rstrip(".") == cname
                and records[0].get("proxied")
            ):
                key = "dns:" + zone
                check(
                    len(records) == 1
                    and records[0]["id"] == self.ownership.get(key, {}).get("id")
                    and records[0]["type"] == "CNAME",
                    "DNS conflicts with this tunnel. Existing records are preserved.",
                )
                record = records[0]
                return self.change(
                    key,
                    "PATCH",
                    dns + "/" + checked_id(record["id"]),
                    {"proxied": True, "content": cname},
                    f"Repair owned DNS record {record['id']}.",
                    existing=record,
                )
        else:
            return self.change(
                "dns:" + zone,
                "POST",
                dns,
                {
                    "type": "CNAME",
                    "name": self.host,
                    "content": cname,
                    "proxied": True,
                    "ttl": 1,
                },
                f"Create proxied CNAME for {self.host} to the selected tunnel.",
            )

    def application(self, target, url, policy_ids, redirects, header):
        path = self.account + "/access/apps"
        key = "app:" + target
        saved = self.ownership.get(key, {})
        matches = [
            a for a in self.apps if a["id"] == saved.get("id") or url in addresses(a)
        ]
        check(len(matches) <= 1, "Multiple Access applications claim this path.")
        oauth = {
            "enabled": True,
            "dynamic_client_registration": {
                "enabled": True,
                "allowed_uris": redirects,
                "allow_any_on_loopback": False,
                "allow_any_on_localhost": False,
            },
        }
        if not matches:
            body = {
                "name": "MCP " + url,
                "type": "self_hosted",
                "domain": url,
                "policies": policy_ids,
                "destinations": [{"type": "public", "uri": url}],
                "oauth_configuration": oauth,
            }
            if header:
                body["read_service_tokens_from_header"] = header
            return None, self.change(
                key, "POST", path, body, f"Create Managed OAuth application for {url}."
            )
        ident = checked_id(matches[0]["id"])
        current = self.api.call("GET", path + "/" + ident)
        check(
            current["type"] == "self_hosted" and len(addresses(current)) == 1,
            "Only a dedicated, single-destination self-hosted application may be adopted.",
        )
        domain = addresses(current)[0]
        check(
            domain == url or (saved.get("id") == ident and domain == saved.get("url")),
            "Application destination was reassigned. Restore it or review ownership.",
        )
        prior = current.get("oauth_configuration") or {}
        desired_oauth = {
            **prior,
            **oauth,
            "dynamic_client_registration": {
                **(prior.get("dynamic_client_registration") or {}),
                **oauth["dynamic_client_registration"],
            },
        }
        existing_policy_ids = references(current)
        body = {
            **current,
            "domain": url,
            "destinations": [{"type": "public", "uri": url}],
            "oauth_configuration": desired_oauth,
            "policies": policy_ids,
        }
        if "self_hosted_domains" in body:
            body["self_hosted_domains"] = [url]
        if header or current.get("read_service_tokens_from_header"):
            body["read_service_tokens_from_header"] = header or ""
        changed = (
            url != domain
            or prior != desired_oauth
            or existing_policy_ids != policy_ids
            or (current.get("read_service_tokens_from_header") or "") != header
        )
        # Removing an administrator-added policy link requires another explicit review.
        unknown = (
            set(existing_policy_ids) - set(saved.get("links", [])) - set(policy_ids)
        )
        if saved.get("id") != ident or unknown:
            detail = (
                f"Adopt application {ident} at {domain}. Manage destination, OAuth redirects, service header "
                f"and policy links. Current links {existing_policy_ids}; selected links {policy_ids}."
            )
            review = self.review(
                key, detail, [current, url, policy_ids, redirects, header]
            )
            if review:
                return None, review
            saved.update(id=ident, links=existing_policy_ids, url=domain)
            self.ownership[key] = saved
            return None, self.result("progress", "Application management approved.")
        if changed:
            if self.action != "sync":
                return None, self.result(
                    "progress",
                    f"Update OAuth configuration and policy links on {ident} for {url}.",
                )
            check(
                self.api.call("GET", path + "/" + ident) == current,
                "Application changed during reconciliation. Retry.",
            )
            self.api.call("PUT", path + "/" + ident, body)
            saved.update(links=policy_ids, url=url)
            return None, self.result(
                "progress", "Updated application. Waiting for readback."
            )
        saved.update(links=policy_ids, url=url)
        saved.setdefault("initialSettings", extra_app_settings(current))
        check(
            current.get("aud"), "Cloudflare has not returned an application audience."
        )
        return current["aud"], None

    def revoke_token(self):
        ident = self.config.get("revokeToken", "").strip()
        if not ident:
            return
        checked_id(ident)
        owned = next(
            (
                v
                for k, v in self.ownership.items()
                if k.startswith("token:") and v["id"] == ident and v.get("created")
            ),
            None,
        )
        check(owned, "Only a service token issued by this installation can be revoked.")
        path = self.account + "/access/service_tokens"
        existing = next((t for t in self.api.listing(path) if t["id"] == ident), None)
        if not existing:
            return
        check(
            ident != self.config.get("serviceToken")
            and existing["name"]
            != "mcpe-" + digest(self.host)[:10] + "-" + self.config.get("newToken", ""),
            "Deselect this token and complete synchronization before revoking it.",
        )
        # Refuse if the token is explicitly linked by an administrator policy.
        policies = self.api.listing(self.account + "/access/policies")
        for policy in policies:
            detail = self.api.call(
                "GET", self.account + "/access/policies/" + checked_id(policy["id"])
            )
            if ident in json.dumps(detail):
                check(
                    policy["id"] == self.ownership.get("machine", {}).get("id")
                    and not any(policy["id"] in references(a) for a in self.apps),
                    "This service token still has a policy in use. Complete the policy change first.",
                )
        review = self.review(
            "revoke",
            f"Permanently revoke plugin-issued service token {ident}.",
            [ident, existing["name"]],
        )
        if review:
            return review
        self.api.call("DELETE", path + "/" + ident)
        return self.result("progress", "Service token revoked.")

    def retire(self, target):
        key = "app:" + target
        saved = self.ownership[key]
        match = next((a for a in self.apps if a["id"] == saved["id"]), None)
        if not match or not saved.get("created"):
            # Adopted applications and their historical protection stay in place.
            return None
        path = self.account + "/access/apps/" + checked_id(match["id"])
        current = self.api.call("GET", path)
        check(
            addresses(current) == [saved.get("url")]
            and set(references(current)) == set(saved.get("links", [])),
            "Retired application has externally changed destinations or policies. Review it in Cloudflare.",
        )
        if saved.get("initialSettings") != extra_app_settings(current):
            review = self.review(
                key,
                f"Retire plugin-created application {match['id']} with administrator-edited settings.",
                current,
            )
            if review:
                return review
        if self.action != "sync":
            return self.result(
                "progress",
                f"Remove plugin-created application {match['id']} after its origin route closed.",
            )
        self.api.call("DELETE", path)
        del self.ownership[key]
        return self.result("progress", "Retired the plugin-created Access application.")

    def reconcile(self):
        discovery = self.inventory()
        if discovery:
            return discovery
        step = self.tunnel()
        if step:
            return step
        config = self.config
        team = config.get("team", "")
        check(
            TEAM.fullmatch(team),
            "Enter the trusted team hostname under cloudflareaccess.com.",
        )
        issuer = "https://" + team
        emails, redirects = (
            lines(config.get("emails", "")),
            lines(config.get("redirects", "")),
        )
        check(
            all(re.fullmatch(r"[^@\s*]+@[^@\s*]+\.[^@\s*]+", e) for e in emails),
            "Use exact identity emails.",
        )
        for uri in redirects:
            parsed = urlsplit(uri)
            check(
                parsed.scheme
                and parsed.scheme not in ("javascript", "file", "data")
                and not parsed.fragment
                and not parsed.username
                and not parsed.password
                and "*" not in uri
                and (
                    parsed.scheme != "http"
                    or parsed.hostname in ("localhost", "127.0.0.1", "::1")
                ),
                "Use exact HTTPS, custom-scheme or loopback callback URIs.",
            )
        header = config.get("singleHeader", "").strip().lower()
        check(
            not header
            or header == "authorization"
            or re.fullmatch(r"x-[a-z0-9-]{1,50}", header),
            "Use a dedicated X- header or Authorization for single-header Service Auth.",
        )
        selected = {k for k, v in self.targets.items() if v in ("oauth", "both")}
        check(
            not selected or (emails and redirects),
            "Managed OAuth requires identity emails and allowed redirect URIs.",
        )
        self.apps = self.api.listing(self.account + "/access/apps")
        self.app_ids = {
            v["id"] for k, v in self.ownership.items() if k.startswith("app:")
        }
        for key in list(self.ownership):
            if key.startswith("app:") and key[4:] not in selected:
                step = self.retire(key[4:])
                if step:
                    return step
        token = None
        policy_ids = []
        if selected:
            token, step = self.token()
            if step:
                return step
            self.policies = self.api.listing(self.account + "/access/policies")
            allow, step = self.policy(
                "human", "allow", [{"email": {"email": email}} for email in emails]
            )
            if step:
                return step
            if token:
                service, step = self.policy(
                    "machine",
                    "non_identity",
                    [{"service_token": {"token_id": token["id"]}}],
                )
                if step:
                    return step
                policy_ids.append(service)
            policy_ids.append(allow)

        endpoints, recipes = [], {}
        for target, mode in sorted(self.targets.items()):
            path = self.registry[target]["path"]
            url = "https://" + self.host
            if mode in ("both", "bearer"):
                check(
                    not any(
                        overlaps(domain, self.host + path)
                        for app in self.apps
                        for domain in addresses(app)
                    ),
                    "An Access application also covers a native bearer path. Narrow it before resynchronizing.",
                )
                endpoints.append({"path": path, "target": target, "auth": "bearer"})
                recipes[path + " bearer"] = recipe(
                    url + path, {"Authorization": "Bearer <MCPE_TOKEN>"}
                )
            if mode not in ("both", "oauth"):
                continue
            alias = "/access" + path
            audience, step = self.application(
                target,
                self.host + alias,
                policy_ids,
                redirects,
                header if token else "",
            )
            if step:
                return step
            identities = {"email": emails}
            if token:
                identities["common_name"] = [token["client_id"]]
            endpoints.append(
                {
                    "path": alias,
                    "target": target,
                    "auth": "assertion",
                    "assertion": {
                        "header": "cf-access-jwt-assertion",
                        "userClaim": "email",
                        "requiredClaims": {"type": "app"},
                        "audience": audience,
                        "issuer": issuer,
                        "jwks": issuer + "/cdn-cgi/access/certs",
                        "identities": identities,
                    },
                }
            )
            recipes[alias + " OAuth"] = recipe(url + alias)
            if token:
                pair = {
                    "CF-Access-Client-Id": "<CF_CLIENT_ID>",
                    "CF-Access-Client-Secret": "<CF_CLIENT_SECRET>",
                }
                recipes[alias + " Service Auth"] = recipe(url + alias, pair)
                if header:
                    recipes[alias + " single header"] = recipe(
                        url + alias,
                        {header: json.dumps({k.lower(): v for k, v in pair.items()})},
                    )
        step = self.revoke_token()
        if step:
            return step
        return self.result(
            "ready",
            f"Verified {len(endpoints)} endpoints on {self.host}.",
            endpoints=endpoints,
            recipes=recipes,
        )


def reconcile(
    action, hostname, config, targets, registry, state, approval, credentials
):
    try:
        manager = Manager(
            Cloudflare(credentials.get("apiToken")),
            action,
            hostname,
            config,
            targets,
            registry,
            state,
            approval,
        )
        result = manager.reconcile()
        if action == "preview" or result["status"] == "review":
            planned = []
            for target, mode in sorted(targets.items()):
                path = registry[target]["path"]
                if mode in ("bearer", "both"):
                    planned.append(f"Native bearer · https://{hostname}{path}")
                if mode in ("oauth", "both"):
                    planned.append(f"Managed OAuth · https://{hostname}/access{path}")
            result["preview"] = planned
        if action in ("preview", "discover"):
            result["state"] = state
        return result
    except Stop as exc:
        return {"status": exc.status, "message": exc.message, "state": state}
