"""Small account-scoped API double shared by the independent and host qualification suites."""

import copy
import uuid

ACCOUNT = "a" * 32
ZONE = "b" * 32
TUNNEL = "170a7000-0000-4000-8000-000000000001"
HOST = "mcp.example.test"
BASE = "/accounts/" + ACCOUNT
TUNNEL_PATH = f"{BASE}/cfd_tunnel/{TUNNEL}/configurations"
APP = BASE + "/access/apps"
POLICY = BASE + "/access/policies"
TOKEN = BASE + "/access/service_tokens"
DNS = "/zones/" + ZONE + "/dns_records"
CONFIG = dict(
    account=ACCOUNT,
    zone=ZONE,
    tunnel=TUNNEL,
    origin="http://127.0.0.1:8080",
    team="example.cloudflareaccess.com",
    emails="admin@example.test",
    redirects="http://localhost:8090/callback",
)


class FakeCloud:
    def __init__(self):
        self.config = {
            "version": 1,
            "config": {
                "originRequest": {"connectTimeout": 10},
                "ingress": [
                    {
                        "hostname": "unrelated.example.test",
                        "service": "http://other:9000",
                    },
                    {"service": "http_status:404"},
                ],
            },
        }
        self.collections = {APP: {}, POLICY: {}, DNS: {}, TOKEN: {}}
        self.writes = []

    def listing(self, path, **params):
        if path == BASE + "/cfd_tunnel":
            return [{"id": TUNNEL, "remote_config": True, "name": "Existing tunnel"}]
        rows = self.collections[path].values()
        if "name" in params:
            rows = [r for r in rows if r["name"] == params["name"]]
        return copy.deepcopy(list(rows))

    def call(self, method, path, body=None):
        if method != "GET":
            self.writes.append((method, path))
        if path == TUNNEL_PATH:
            if method == "PUT":
                self.config = {
                    "version": self.config["version"] + 1,
                    **copy.deepcopy(body),
                }
            return copy.deepcopy(self.config)
        if method == "POST":
            ident = str(uuid.uuid4())
            row = {"id": ident, **copy.deepcopy(body)}
            if path == APP:
                row["aud"] = "aud-" + ident
            if path == TOKEN:
                row["client_id"] = ident + ".access"
            self.collections[path][ident] = row
            return {
                **row,
                **({"client_secret": "fixture-secret"} if path == TOKEN else {}),
            }
        coll, _, ident = path.rpartition("/")
        if method == "DELETE":
            del self.collections[coll][ident]
            return {"id": ident}
        if method == "PATCH":
            self.collections[coll][ident].update(body)
        if method == "PUT":
            self.collections[coll][ident] = copy.deepcopy(body)
        return copy.deepcopy(self.collections[coll][ident])
