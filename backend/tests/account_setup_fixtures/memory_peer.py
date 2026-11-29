"""Synthetic provider with process-local account state and an upstream device code."""

from fastmcp import FastMCP

peer = FastMCP("Memory-only lists")
signed_in = False


@peer.tool
def device_code() -> str:
    return "TEST-3456"


@peer.tool
def finish_device_login(code: str) -> bool:
    global signed_in
    signed_in = code == "TEST-3456"
    return signed_in


@peer.tool
def lists() -> list[str]:
    if not signed_in:
        raise ValueError("Sign in in this process")
    return ["Device owner list"]


if __name__ == "__main__":
    peer.run()
