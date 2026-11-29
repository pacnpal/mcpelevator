"""Bundled after the author module by the Python SDK."""

import json
import sys


def _serve(preview_fn):
    lines = iter(sys.stdin)

    def write(frame):
        print(json.dumps({"jsonrpc": "2.0", **frame}), flush=True)

    for line in lines:
        request = json.loads(line)
        method = request["method"]
        if method in ("cancel", "shutdown"):
            return
        if method == "initialize" and "blueprint/1" in request["params"]["versions"]:
            result = {"version": "blueprint/1"}
        elif method == "applyChange":
            result = globals()["apply_change"](**request["params"])
        elif method == "previewChange":
            result = globals()["preview_change"](**request["params"])
        elif method == "dispatch":
            params = request["params"]

            def read(service, handles=params["handles"]):
                write(
                    {
                        "id": "service",
                        "method": "service.read",
                        "params": {"handle": handles[service]},
                    }
                )
                return json.loads(next(lines))["result"]

            result = preview_fn(params["input"], read)
            if isinstance(result, dict) and result.keys() == {"invalidField"}:
                write(
                    {
                        "id": request["id"],
                        "error": {
                            "code": -32602,
                            "message": "Invalid input",
                            "data": {"field": result["invalidField"]},
                        },
                    }
                )
                continue
        else:
            return
        write({"id": request["id"], "result": result})
