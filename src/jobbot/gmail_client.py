"""Bounded GET-only official Gmail API. Never downloads attachments or logs URLs."""
import asyncio
import json
import re
import math
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote

import aiohttp


class GmailError(Exception):
    def __init__(self, status, retry_after=3600):
        super().__init__('Gmail request failed; status '+str(status))
        self.status, self.retry_after = status, retry_after


class GmailClient:
    def __init__(self, tokens):
        self.tokens, self.session = tokens, None

    async def get(self, path, params=None):
        if not re.fullmatch(r'(?:profile|history|labels/[A-Za-z0-9_-]+|messages/[A-Za-z0-9_-]+)', path):
            raise GmailError('invalid_path')
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12))
        for attempt in range(2):
            token = await self.tokens.token(force_refresh=bool(attempt))
            try:
                async with self.session.get('https://gmail.googleapis.com/gmail/v1/users/me/'+path,
                    params=params, headers={'Authorization':'Bearer '+token}, allow_redirects=False) as response:
                    if response.status == 401 and attempt == 0:
                        continue
                    if response.status != 200:
                        value=response.headers.get('Retry-After','3600')
                        try:
                            retry=float(value)
                            if not math.isfinite(retry):raise ValueError()
                        except ValueError:
                            try:retry=(parsedate_to_datetime(value)-datetime.now(timezone.utc)).total_seconds()
                            except (ValueError,TypeError,OverflowError):retry=3600
                        retry=max(60,min(retry,365*86400))
                        raise GmailError(response.status, retry)
                    chunks, size = [], 0
                    async for chunk in response.content.iter_chunked(65536):
                        size += len(chunk)
                        if size > 512*1024:
                            raise GmailError('response_budget')
                        chunks.append(chunk)
                    data = json.loads(b''.join(chunks))
                    if not isinstance(data, dict):
                        raise GmailError('invalid_response')
                    return data
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                raise GmailError('transport_or_schema') from None
        raise GmailError(401)

    async def close(self):
        if self.session:
            await self.session.close()
