"""A resources-only MCP server with a cursor and intentionally identical titles."""

import json
import sys

mode = sys.argv[1] if len(sys.argv) > 1 else "resources"

invalid_request = False

for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    method = request["method"]
    params = request.get("params") or {}
    response = {"jsonrpc": "2.0", "id": request["id"]}
    if method == "initialize":
        response["result"] = {
            "protocolVersion": params["protocolVersion"],
            "capabilities": {("prompts" if mode == "prompts" else "resources"): {}},
            "serverInfo": {"name": "Research fixture", "version": "1"},
        }
    elif (
        method == "tools/list"
        or (method.startswith("resources/") and mode == "prompts")
        or (method.startswith("prompts/") and mode != "prompts")
    ):
        invalid_request = True
        response["error"] = {"code": -32600, "message": "Primitive is not advertised"}
    elif invalid_request:
        response["error"] = {"code": -32600, "message": "Discovery refused after invalid request"}
    elif method == "resources/list" and mode != "prompts":
        second_page = params.get("cursor") == "second"
        paper = "tides" if second_page else "winds"
        response["result"] = {
            "resources": [{
                "uri": f"research://papers/{paper}/abstract",
                "name": paper,
                "title": "Coastal observations",
                "mimeType": "text/plain",
            }]
        }
        if not second_page:
            response["result"]["nextCursor"] = "second"
    elif method == "resources/read" and params["uri"] in (
        "research://papers/winds/abstract",
        "research://papers/tides/abstract",
        "research://papers/tides/passages/dawn",
    ):
        uri = params["uri"]
        text = "Wind speeds at dusk." if "/winds/" in uri else "Tidal measurements at dawn."
        response["result"] = {"contents": [{"uri": uri, "mimeType": "text/plain", "text": text}]}
    elif method == "resources/templates/list" and mode == "templates":
        response["result"] = {"resourceTemplates": [{
            "uriTemplate": "research://papers/{paper}/passages/{section}",
            "name": "Paper passage",
            "mimeType": "text/plain",
        }]}
    elif method == "prompts/list" and mode == "prompts":
        response["result"] = {"prompts": [{
            "name": "review", "description": "Review a paper",
            "arguments": [{"name": "paper", "required": True}],
        }]}
    elif method == "prompts/get" and mode == "prompts":
        response["result"] = {"messages": [{
            "role": "user",
            "content": {"type": "text", "text": f"Review {params['arguments']['paper']}."},
        }]}
    else:
        response["error"] = {"code": -32601, "message": method}
    print(json.dumps(response), flush=True)
