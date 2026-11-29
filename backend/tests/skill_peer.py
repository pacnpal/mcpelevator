"""Independent stdio Skills peer used by the direct endpoint tests."""

import base64
import hashlib
import json
import sys
from pathlib import Path

SKILLS = "io.modelcontextprotocol/skills"


def skill(name):
    root = f"skill://lab/{name}/SKILL.md"
    text = (
        f"---\nname: {name}\ndescription: Lab procedure\n---\nRead the units guide.\n"
    )
    files = {
        root: text.encode(),
        root.removesuffix("SKILL.md") + "units.bin": b"\x00\xff\r\n",
    }
    return {
        "uri": root,
        "frontmatter": {"name": name, "description": "Lab procedure"},
        "resources": [
            {
                "uri": uri,
                "size": len(data),
                "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
            }
            for uri, data in files.items()
        ],
    }, files


for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message:
        continue
    response = {"jsonrpc": "2.0", "id": message["id"]}
    if message["method"] == "initialize":
        response["result"] = {
            "protocolVersion": "2025-11-25",
            "capabilities": {"resources": {}},
            "serverInfo": {"name": "Legacy lab", "version": "1"},
        }
    elif message["method"] == "server/discover" and "legacy" not in sys.argv:
        response["result"] = {
            "supportedVersions": ["2026-07-28"],
            "resultType": "complete",
            "capabilities": {
                "resources": {},
                "extensions": {
                    SKILLS: {"directoryRead": True} if "directory" in sys.argv else {}
                },
            },
            "ttlMs": 0,
            "cacheScope": "private",
        }
    elif message["method"] == "skills/get":
        uri = message["params"]["uri"]
        name = uri.split("/")[-2]
        if name in ("review", "units", "appendix") and uri == skill(name)[0]["uri"]:
            response["result"] = {"skill": skill(name)[0]}
        else:
            response["error"] = {"code": -32602, "message": "Unknown skill"}
    elif message["method"] == "skills/list":
        second = message["params"].get("cursor") == "page-two"
        response["result"] = {
            "skills": [skill("units" if second else "review")[0]],
            "ttlMs": 0,
            "cacheScope": "private",
            "resultType": "complete",
        }
        if not second:
            response["result"]["nextCursor"] = "page-two"
    elif message["method"] == "resources/directory/read" and "directory" in sys.argv:
        response["result"] = {
            "resources": [
                {"uri": message["params"]["uri"] + "/units.bin", "name": "units.bin"}
            ]
        }
    elif message["method"] == "resources/list":
        response["result"] = {
            "resources": [
                {"uri": uri, "name": uri}
                for name in ("review", "units")
                for uri in skill(name)[1]
            ]
        }
    elif message["method"] == "resources/read":
        if len(sys.argv) > 1:
            Path(sys.argv[1]).touch()
        uri = message["params"]["uri"]
        data = skill(uri.split("/")[-2])[1].get(uri)
        if data is None:
            response["error"] = {"code": -32002, "message": "Unknown resource"}
        else:
            response["result"] = {
                "contents": [
                    {
                        "uri": uri,
                        "mimeType": "application/octet-stream",
                        "blob": base64.b64encode(data).decode(),
                    }
                ]
            }
    else:
        response["error"] = {"code": -32601, "message": "Unknown method"}
    if "result" in response:
        response["result"].update(
            resultType="complete",
            ttlMs=1500 if message["method"] == "skills/list" else 0,
            cacheScope="private",
        )
    if message["method"] == "skills/list" and "public" in sys.argv:
        response["result"]["cacheScope"] = "public"
    print(json.dumps(response), flush=True)
