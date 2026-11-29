import json
import os
import sys
from urllib.request import Request, urlopen


def call(path, method, body=None):
    headers = {
        "Authorization": "Bearer " + os.environ["MCPE_ADMIN_TOKEN"],
        "Content-Type": "application/json",
    }
    request = Request(
        sys.argv[1] + "/api/settings" + path,
        method=method,
        headers=headers,
        data=None if body is None else json.dumps(body).encode(),
    )
    with urlopen(request, timeout=10) as response:
        return response.read()


call("", "PATCH", {"control_plane_auth": "always"})
(row,) = json.loads(call("/plugins", "GET"))
call(
    "/plugins/org.example/handbook/approval",
    "PUT",
    {k: row[k] for k in ("digest", "grants")},
)
