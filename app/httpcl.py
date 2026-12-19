"""Shared HTTP client + rate limiter (kept separate to avoid import cycles)."""
import asyncio
import time

import httpx

from .config import HTTP_TIMEOUT, UA

HTTP = httpx.AsyncClient(
    timeout=httpx.Timeout(HTTP_TIMEOUT),
    headers={"User-Agent": UA, "Accept": "*/*"},
    follow_redirects=True,
    limits=httpx.Limits(max_connections=14, max_keepalive_connections=8),
)

_RATE: dict[str, float] = {}
_RATE_LOCK = asyncio.Lock()


async def rate_wait(bucket: str, min_interval: float):
    async with _RATE_LOCK:
        now = time.monotonic()
        last = _RATE.get(bucket, 0.0)
        wait = min_interval - (now - last)
        if wait > 0:
            await asyncio.sleep(wait)
        _RATE[bucket] = time.monotonic()
