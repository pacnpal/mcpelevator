"""A credential-free HTTPS liveness check from the gateway to its configured public URL."""

import asyncio
import hashlib
import hmac
import ipaddress
import secrets
import socket
from datetime import UTC, datetime

import httpx

from app.config import get_settings
from app.util import secret_file

CHALLENGE = "X-Mcpelevator-URL-Challenge"
PROOF = "X-Mcpelevator-URL-Proof"


def installation_key() -> bytes:
    return secret_file(
        get_settings().data_dir / "public-url.key",
        lambda: secrets.token_bytes(32),
        lambda k: len(k) == 32,
    )


def proof(key: bytes, challenge: str) -> str:
    return hmac.new(key, challenge.encode("ascii"), hashlib.sha256).hexdigest()


async def check(url: str, key: bytes) -> dict:
    address = httpx.URL(url + "/api/health")
    status = "unreachable"
    if address.scheme != "https":
        status, reason = "not_https", "Claude web and mobile require HTTPS."
    else:
        try:
            async with asyncio.timeout(5):
                status, reason = await _check_https(address, key)
        except (TimeoutError, httpx.TimeoutException):
            reason = "The gateway timed out reaching the public URL."
        except socket.gaierror:
            reason = "The gateway could not resolve the hostname."
        except (OSError, httpx.HTTPError):
            reason = "The gateway could not establish a verified HTTPS connection."
    return {
        "url": url,
        "status": status,
        "reason": reason,
        "checked_at": datetime.now(UTC).isoformat(),
    }


async def _check_https(url: httpx.URL, key: bytes) -> tuple[str, str]:
    host = url.raw_host.decode("ascii")
    domain = host.lower().rstrip(".")
    if domain.endswith((".localhost", ".local", ".lan", ".internal")) or (
        "." not in domain and ":" not in domain
    ):
        return (
            "unreachable",
            "The gateway hostname is local. Hosted clients need a public address.",
        )
    resolved = await asyncio.get_running_loop().getaddrinfo(host, url.port or 443, type=socket.SOCK_STREAM)
    addresses = list(dict.fromkeys(ipaddress.ip_address(row[4][0]) for row in resolved))
    if not addresses or any(not ip.is_global or ip.is_multicast for ip in addresses):
        return (
            "unreachable",
            "The gateway did not resolve this hostname to a public address.",
        )
    challenge = secrets.token_hex(16)
    # Connect to the checked IP, preserving the original hostname for HTTP and
    # certificate verification. Neither redirects, proxy env nor credentials travel.
    headers = {
        "Host": url.netloc.decode("ascii"),
        CHALLENGE: challenge,
        "Cache-Control": "no-cache",
    }
    # Give the other IP family a turn before trying additional addresses from
    # the first family. Every candidate above has already passed the same policy.
    alternate = next((ip for ip in addresses if ip.version != addresses[0].version), None)
    if alternate is not None:
        addresses.remove(alternate)
        addresses.insert(1, alternate)
    candidates = addresses[:4]
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
        for index, ip in enumerate(candidates):
            last = index + 1 == len(candidates)
            try:
                async with client.stream(
                    "GET",
                    url.copy_with(host=str(ip)),
                    headers=headers,
                    extensions={"sni_hostname": host},
                    timeout=httpx.Timeout(3, connect=3 if last else 1),
                ) as response:
                    if response.status_code != 200:
                        return (
                            "unreachable",
                            f"The public URL returned HTTP {response.status_code}.",
                        )
                    actual = response.headers.get(PROOF, "")
                    if not hmac.compare_digest(actual.encode(), proof(key, challenge).encode()):
                        return (
                            "unreachable",
                            "The response did not identify this mcpelevator installation.",
                        )
                    return (
                        "reachable",
                        "This gateway reached its own health endpoint over HTTPS.",
                    )
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if last:
                    raise
    return "unreachable", "The gateway could not establish a verified HTTPS connection."
