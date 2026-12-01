"""Bundled after the author module by the Python SDK."""

import json
import sys


def _serve(preview_fn, invoke_fn=None):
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
            supported = {"workflow.config@1"}
            if callable(globals().get("reconcile")):
                supported.update(("exposure.controller@1", "exposure.continuation@1"))
            selected = [f for f in request["params"].get("features", ()) if f in supported]
            if selected:
                result["features"] = selected
        elif method == "exposure.reconcile@1":
            result = globals()["reconcile"](**request["params"])
        elif method == "lookupChange":
            lookup = globals().get("lookup_change")
            result = lookup(**request["params"]) if lookup else None
        elif method == "applyChange":
            result = globals()["apply_change"](**request["params"])
        elif method == "readCells":
            result = globals()["read_cells"](**request["params"])
        elif method == "previewChange":
            result = globals()["preview_change"](**request["params"])
        elif method == "workflow.invoke":
            params = request["params"]
            if "config" in params:
                result = invoke_fn(params["step"], params["input"], params["config"])
            else:
                result = invoke_fn(params["step"], params["input"])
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

            read.has_step = frozenset(params.get("availableSteps", ())).__contains__

            def implementations(contract, method, metadata=params):
                return [
                    step["id"]
                    for step in metadata.get("implementations", ())
                    if step["contract"] == contract and step["method"] == method
                ]

            read.implementations = implementations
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
