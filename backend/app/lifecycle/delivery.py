"""Deliver committed events in order, independently of Server reconciliation."""

import asyncio
import logging
import time

import httpx
from sqlalchemy.exc import OperationalError

from app.lifecycle import store

logger = logging.getLogger(__name__)
POLL_INTERVAL = 0.5
REQUEST_DEADLINE = 5


async def _send(client: httpx.AsyncClient, url: str, event: store.LifecycleEvent) -> str | None:
    try:
        async with asyncio.timeout(REQUEST_DEADLINE):
            async with client.stream("POST", url, json=event.payload()) as response:
                return None if response.is_success else f"http_{response.status_code}"
    except TimeoutError:
        return "timeout"
    except httpx.HTTPError:
        return "network_error"


async def run_forever(url: str, token: str) -> None:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with httpx.AsyncClient(headers=headers, timeout=None, trust_env=False) as client:
        while True:
            try:
                attempt = await asyncio.to_thread(store.next_event, time.time())
                if attempt is not None:
                    delivery, event = attempt
                    failure = await _send(client, url, event)
                    await asyncio.to_thread(store.finish_attempt, delivery, event, failure, time.time())
                    continue
            except OperationalError:
                logger.warning("lifecycle subscriber database write or read failed; retrying")
            await asyncio.sleep(POLL_INTERVAL)
