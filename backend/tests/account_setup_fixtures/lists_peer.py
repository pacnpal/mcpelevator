"""Independent stdio process reading only the synthetic serving profile."""

import json
import os
from pathlib import Path

from fastmcp import FastMCP

peer = FastMCP("Desktop lists")


@peer.tool
def lists() -> list[str]:
    store = Path(__file__).with_name(os.environ["LISTS_PROFILE"] + ".json")
    if not store.is_file():
        raise ValueError("Sign in required")
    return json.loads(store.read_text())


if __name__ == "__main__":
    peer.run()
