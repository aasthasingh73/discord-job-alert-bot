from __future__ import annotations

import asyncio
import time
from abc import ABC, abstractmethod
from datetime import timedelta
from dataclasses import dataclass, field

from ..models import Job, SearchQuery


class SourceError(Exception):
    """A source could not be read. `blocked` means the site refused us."""

    def __init__(self, source: str, message: str, *, blocked: bool = False, retry_after: float | None = None) -> None:
        super().__init__(f"{source}: {message}")
        self.source = source
        self.blocked = blocked
        self.retry_after = retry_after


@dataclass
class ScanUnit:
    scope: str
    jobs: list[Job] = field(default_factory=list)
    board: str | None = None
    company_id: str | None = None
    complete: bool = True
    error: str | None = None
    blocked: bool = False
    retry_after: float | None = None
    cached: bool = False
    health_kind: str | None = None
    new_items_only: bool = False
    min_poll_interval_seconds: float = 0


@dataclass
class SourceBatch:
    units: list[ScanUnit] = field(default_factory=list)

    @property
    def jobs(self):
        return [job for unit in self.units for job in unit.jobs]


class JobSource(ABC):
    name: str = ""
    label: str = ""
    # Jobs from this source carry no timestamp, so "new" can only mean "not seen before".
    min_poll_interval_seconds: float = 0  # providers may independently extend result-cache lifetime
    undated: bool = False
    # Experience can only be read with a second request per job (see enrich()).
    needs_enrich: bool = False

    def supports(self, query: SearchQuery) -> bool:
        return True

    @abstractmethod
    async def fetch(self, query: SearchQuery, window: timedelta) -> list[Job]:
        """Candidate jobs for the query. Final filtering happens in filters.matches()."""

    async def fetch_result(self, query, window, *, board_due=None):
        jobs = await self.fetch(query, window)
        return SourceBatch([ScanUnit('all',jobs,complete=getattr(self,'scan_complete',True))])

    async def enrich(self, job: Job) -> Job | None:
        """Fill in details that need an extra request. None drops the job."""
        return job


class FeedSource(JobSource):
    """A source that publishes one big list. Downloaded once and shared by every query."""

    ttl_seconds: float = 30 * 60

    def __init__(self) -> None:
        self._cache: tuple[float, list[Job]] | None = None
        self._lock = asyncio.Lock()

    @abstractmethod
    async def load(self) -> list[Job]:
        """Download and parse the whole feed."""

    async def _jobs(self) -> list[Job]:
        async with self._lock:
            registry=getattr(self,'registry',None)
            if registry is not None and getattr(self,'_feed_registry_revision',None)!=registry.revision:
                self._cache=None
                self._feed_registry_revision=registry.revision
            if self._cache and time.monotonic() - self._cache[0] < self.ttl_seconds:
                return self._cache[1]
            self._cache=None
            jobs = await self.load()
            if registry is not None:
                from ..personal_policy import cache_candidate
                approved=[]
                for job in jobs:
                    await asyncio.sleep(0)
                    if registry.accept_discovery(job) is not None:approved.append(cache_candidate(job))
                jobs=approved
            self._cache = (time.monotonic(), jobs)
            return jobs

    async def fetch(self, query: SearchQuery, window: timedelta) -> list[Job]:
        return await self._jobs()

    async def fetch_result(self, query, window, *, board_due=None):
        cached = bool(self._cache and time.monotonic()-self._cache[0] < self.ttl_seconds)
        return SourceBatch([ScanUnit('all',await self.fetch(query,window),cached=cached)])


def scan_failure_kind(exc):
    status=getattr(exc,'status',None)
    if status==401:return 'authentication_required'
    if status==429:return 'rate_limited'
    if status==403:return 'blocked'
    if status==404 or (status and status>=500):return 'endpoint_unavailable'
    if isinstance(exc,(ValueError,KeyError,TypeError,AttributeError)):return 'invalid_response'
    return 'endpoint_unavailable'
