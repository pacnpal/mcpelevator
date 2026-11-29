"""Independent wire peer. Tests append a dispatch handler and call serve()."""

import json
import sys


def plan(title):
    return {
        "result": {
            "title": title.upper(),
            "tools": ["search"],
            "resources": [],
            "prompts": [],
        }
    }


def serve(dispatch):
    for line in sys.stdin:
        request = json.loads(line)
        if request["method"] == "initialize":
            assert "blueprint/1" in request["params"]["versions"]
            reply = {"result": {"version": "blueprint/1"}}
        elif request["method"] == "dispatch":
            reply = dispatch(request)
        else:
            break
        print(json.dumps({"jsonrpc": "2.0", "id": request["id"], **reply}), flush=True)
