"""Polite HTTP client: one request at a time per host, a minimum delay between requests,
bounded retries, a size cap, and a circuit breaker when a site answers 403/429."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import defaultdict
from typing import Any
from urllib.parse import urlsplit

import aiohttp

log = logging.getLogger(__name__)

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
BLOCK_COOLDOWN_SECONDS = 15 * 60
MAX_BODY_BYTES = 40 * 1024 * 1024


class HttpError(Exception):
    def __init__(self, url: str, status: int | None, message: str) -> None:
        super().__init__(f"{message} ({url})")
        self.url = url
        self.status = status


class BlockedError(HttpError):
    """The site refused us (403/429) or we are cooling down after that."""


class HttpClient:
    def __init__(self, *, min_delay: float = 2.0, timeout: float = 30.0) -> None:
        self.min_delay = min_delay
        self.timeout = timeout
        self._session: aiohttp.ClientSession | None = None
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._next_ok: dict[str, float] = defaultdict(float)
        self._blocked_until: dict[str, float] = defaultdict(float)

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self.timeout),
                headers={
                    "User-Agent": DEFAULT_USER_AGENT,
                    "Accept-Language": "en-US,en;q=0.9",
                },
            )
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def get_bytes(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        delay: float | None = None,
        retries: int = 2,
    ) -> bytes:
        host = urlsplit(url).netloc
        wait_after = self.min_delay if delay is None else delay
        async with self._locks[host]:
            now = time.monotonic()
            if now < self._blocked_until[host]:
                raise BlockedError(url, 429, f"{host} is cooling down after being blocked")
            last_error: Exception | None = None
            for attempt in range(retries + 1):
                pause = self._next_ok[host] - time.monotonic()
                if pause > 0:
                    await asyncio.sleep(pause)
                try:
                    return await self._request(url, params, headers)
                except BlockedError:
                    self._blocked_until[host] = time.monotonic() + BLOCK_COOLDOWN_SECONDS
                    raise
                except (aiohttp.ClientError, asyncio.TimeoutError, HttpError) as exc:
                    last_error = exc
                    if isinstance(exc, HttpError) and exc.status and exc.status < 500:
                        raise
                    log.warning("GET %s failed (attempt %d): %s", url, attempt + 1, exc)
                    await asyncio.sleep(1.5 * (attempt + 1))
                finally:
                    self._next_ok[host] = time.monotonic() + wait_after
            raise HttpError(url, None, f"giving up: {last_error}")

    async def _request(
        self, url: str, params: dict[str, Any] | None, headers: dict[str, str] | None
    ) -> bytes:
        session = await self._get_session()
        async with session.get(url, params=params, headers=headers) as resp:
            if resp.status in (403, 429):
                raise BlockedError(url, resp.status, f"HTTP {resp.status}")
            if resp.status >= 400:
                raise HttpError(url, resp.status, f"HTTP {resp.status}")
            chunks: list[bytes] = []
            size = 0
            async for chunk in resp.content.iter_chunked(64 * 1024):
                size += len(chunk)
                if size > MAX_BODY_BYTES:
                    raise HttpError(url, None, "response too large")
                chunks.append(chunk)
            return b"".join(chunks)

    async def get_text(self, url: str, **kwargs: Any) -> str:
        return (await self.get_bytes(url, **kwargs)).decode("utf-8", errors="replace")

    async def get_json(self, url: str, **kwargs: Any) -> Any:
        body = await self.get_bytes(url, **kwargs)
        try:
            return json.loads(body)
        except ValueError as exc:
            raise HttpError(url, None, f"invalid JSON: {exc}") from exc
