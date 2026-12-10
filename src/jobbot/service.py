"""Runs a SearchQuery against every source and returns the jobs that match."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from .company_registry import CompanyRegistry
from .filters import matches
from .http import BlockedError, HttpError
from .models import Job, SearchQuery, MatchClassification
from .personal_policy import evaluate_job, ranking_key, role_suitability, classify_experience, published_experience, query_role_matches, cache_candidate
from .sources.base import JobSource, SourceError, ScanUnit, SourceBatch
from .job_history import identity_keys, deduplicate_jobs
from .util import utcnow

log = logging.getLogger(__name__)

RESULT_TTL = 10 * 60
ERROR_TTL = 5 * 60


@dataclass
class CollectResult:
    jobs: list[Job] = field(default_factory=list)
    ok_sources: set[str] = field(default_factory=set)
    errors: dict[str, SourceError] = field(default_factory=dict)
    attempted: set[str] = field(default_factory=set)
    scans: dict[str, list[ScanUnit]] = field(default_factory=dict)
    observed_jobs: list[Job] = field(default_factory=list)


@dataclass
class EnrichResult:
    accepted: list[Job] = field(default_factory=list)
    rejected: list[Job] = field(default_factory=list)  # looked at and not a match
    deferred: list[Job] = field(default_factory=list)  # not looked at (budget or error)


def sort_jobs(jobs: list[Job]) -> list[Job]:
    """Deterministic policy fit, company priority, location preference and recency ranking."""
    return sorted(jobs, key=ranking_key)


class JobService:
    def __init__(self, sources: list[JobSource], registry: CompanyRegistry) -> None:
        self.registry = registry
        self.sources = sources
        self._scan_cache = {}
        self._source_slots = asyncio.Semaphore(2)
        self._by_name = {s.name: s for s in sources}
        self._cache: dict[tuple[str, str, int], tuple[float, list[Job] | None, SourceError | None]] = {}
        self._locks: dict[tuple[str, str, int], asyncio.Lock] = defaultdict(asyncio.Lock)

    def clear_policy_cache(self):
        from .personal_policy import _role_suitability,_published_experience
        from .compensation import extract_pay
        _role_suitability.cache_clear();_published_experience.cache_clear();extract_pay.cache_clear()

    def assess(self, job: Job, query: SearchQuery | None = None, *, now=None, window=None) -> Job:
        approved = self.registry.accept_discovery(job)
        if approved is None:
            assessed = evaluate_job(job, query, now=now, window=window)
            return replace(assessed, match_classification=MatchClassification.REJECTED,
                           match_reasons=('Employer is missing, paused, removed, ambiguous or unapproved; ATS mapping may be unverified.', *assessed.match_reasons), target_regions=())
        assessed = evaluate_job(approved, query, now=now, window=window)
        if self.registry.lookup(approved.company_identity or approved.company) is None:
            assessed = replace(assessed, target_regions=tuple(r for r in assessed.target_regions if r != 'INDIA'))
            if not assessed.target_regions:
                assessed = replace(assessed, match_classification=MatchClassification.REJECTED)
        return assessed

    def final_jobs(self, jobs, query=None, *, now=None):
        assessed = [self.assess(job, query, now=now) for job in jobs]
        return sort_jobs([job for job in assessed if job.match_classification != MatchClassification.REJECTED])

    async def final_jobs_async(self, jobs, query=None, *, now=None):
        """Keep Discord responsive while classifying a large catalogue on small hosts."""
        assessed = []
        for job in jobs:
            await asyncio.sleep(0)
            assessed.append(self.assess(job, query, now=now))
        return sort_jobs([job for job in assessed if job.match_classification != MatchClassification.REJECTED])

    def _may_enrich(self, job, query, now, window):
        if not job.needs_detail or self.registry.accept_discovery(job) is None:
            return False
        category, uncertain, _ = role_suitability(job)
        if category is None and not uncertain:
            return False
        if classify_experience(published_experience(job))[0] == MatchClassification.REJECTED:
            return False
        if not query_role_matches(job, query):
            return False
        return job.posted_at is None or job.posted_at >= now-window

    def source(self, name: str) -> JobSource | None:
        return self._by_name.get(name)

    async def _fetch(self, source: JobSource, query: SearchQuery, window: timedelta, *, scheduled=False, board_due=None) -> SourceBatch:
        self._expire_fetch_cache()
        key = (source.name, query.cache_key + f"|registry:{self.registry.revision}", int(window.total_seconds() // 900))
        async with self._locks[key]:
            cached = self._cache.get(key)
            if not scheduled and cached and cached[0] > time.monotonic():
                if cached[2]:
                    raise cached[2]
                return SourceBatch([replace(unit,cached=True) for unit in self._scan_cache.get(key,[ScanUnit('all',cached[1] or [])])])
            try:
                async with self._source_slots:
                    batch = await source.fetch_result(query, window, board_due=board_due)
                # Broad-source caches must not retain thousands of unrelated full
                # descriptions on the free host. Policy still runs on every survivor.
                for unit in batch.units:
                    approved=[]
                    for job in unit.jobs:
                        await asyncio.sleep(0)
                        if self.registry.accept_discovery(job) is not None:approved.append(cache_candidate(job))
                    unit.jobs=approved
                jobs = batch.jobs
            except SourceError as exc:
                self._remember(key, None, exc, ERROR_TTL)
                raise
            except BlockedError as exc:
                err = SourceError(source.name, f"blocked ({exc.status})", blocked=True, retry_after=exc.retry_after)
                self._remember(key, None, err, ERROR_TTL)
                raise err from exc
            except (HttpError, ValueError, KeyError, TypeError, AttributeError) as exc:
                err = SourceError(source.name, type(exc).__name__, retry_after=getattr(exc,"retry_after",None))
                log.warning("source %s failed (%s)", source.name, type(exc).__name__)
                self._remember(key, None, err, ERROR_TTL)
                raise err from exc
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - one broken parser must not stop the others
                log.error("source %s crashed (%s)", source.name, type(exc).__name__)
                err = SourceError(source.name, f"unexpected error: {exc.__class__.__name__}")
                self._remember(key, None, err, ERROR_TTL)
                raise err from exc
            self._remember(key, jobs, None, max(RESULT_TTL, source.min_poll_interval_seconds))
            self._scan_cache[key] = batch.units
            return batch

    def _remember(
        self,
        key: tuple[str, str, int],
        jobs: list[Job] | None,
        error: SourceError | None,
        ttl: float,
    ) -> None:
        now = time.monotonic()
        self._expire_fetch_cache(now)
        self._cache[key] = (now + ttl, jobs, error)

    def _expire_fetch_cache(self,now=None):
        now=time.monotonic() if now is None else now
        self._cache={k:v for k,v in self._cache.items() if v[0]>now}
        self._scan_cache={k:v for k,v in self._scan_cache.items() if k in self._cache}
        self._locks=defaultdict(asyncio.Lock,{k:v for k,v in self._locks.items() if v.locked() or k in self._cache})

    async def collect(
        self,
        query: SearchQuery,
        windows: dict[str, timedelta] | timedelta,
        *,
        now: datetime | None = None,
        include_undated: bool = True,
        scheduled: bool = False,
        sources_due=None,
        board_due=None,
    ) -> CollectResult:
        now = now or utcnow()
        result = CollectResult()
        active = [
            s for s in self.sources if s.supports(query) and (include_undated or not s.undated) and (sources_due is None or sources_due(s.name))
        ]

        def window_for(source: JobSource) -> timedelta:
            return windows if isinstance(windows, timedelta) else windows.get(source.name, timedelta(hours=1, minutes=5))

        async def run(source: JobSource) -> tuple[JobSource, list[Job] | SourceError]:
            try:
                return source, await self._fetch(source, query, window_for(source), scheduled=scheduled, board_due=board_due)
            except SourceError as exc:
                return source, exc

        outcomes = await asyncio.gather(*(run(s) for s in active))
        collected: dict[tuple[str, str, str], Job] = {}
        for source, outcome in outcomes:
            result.attempted.add(source.name)
            if isinstance(outcome, SourceError):
                result.errors[source.name] = outcome
                result.scans[source.name] = [ScanUnit('all',complete=False,error='source unavailable',blocked=outcome.blocked,retry_after=outcome.retry_after)]
                continue
            result.scans[source.name] = outcome.units
            failures=[unit for unit in outcome.units if not unit.complete or unit.error]
            if failures:
                result.errors[source.name]=SourceError(source.name,'partial or incomplete scan',blocked=any(u.blocked for u in failures))
            if any(u.complete for u in outcome.units):result.ok_sources.add(source.name)
            window = window_for(source)
            for candidate in outcome.jobs:
                await asyncio.sleep(0)
                approved = self.registry.accept_discovery(candidate)
                if approved is not None:result.observed_jobs.append(approved)
                job = self.assess(candidate, query, now=now, window=window)
                if job.match_classification != MatchClassification.REJECTED or self._may_enrich(candidate, query, now, window):
                    collected.setdefault(identity_keys(job) or ('unresolved',job.source,job.job_id,job.url), job)
        result.jobs = sort_jobs(deduplicate_jobs(list(collected.values())))
        return result

    async def enrich(
        self, jobs: list[Job], query: SearchQuery, *, budget: int, now: datetime | None = None
    ) -> EnrichResult:
        """Fetch the extra detail some sources need (e.g. Instahyre's experience range),
        then re-apply the filters. At most `budget` detail requests are made."""
        now = now or utcnow()
        out = EnrichResult()
        used = 0
        stop = False
        for candidate in jobs:
            await asyncio.sleep(0)
            job = self.registry.accept_discovery(candidate)
            if job is None:
                out.rejected.append(candidate)
                continue
            if not job.needs_detail:
                assessed = self.assess(job, query, now=now)
                (out.rejected if assessed.match_classification == MatchClassification.REJECTED else out.accepted).append(assessed)
                continue
            source = self._by_name.get(job.source)
            if source is None or stop or used >= budget:
                # Still post; the card will simply have no experience line.
                if matches(job, query, now=now):
                    out.accepted.append(job)
                else:
                    out.rejected.append(job)
                continue
            used += 1
            try:
                enriched = await source.enrich(job)
            except BlockedError:
                stop = True
                if matches(job, query, now=now):
                    out.accepted.append(job)
                else:
                    out.rejected.append(job)
                continue
            except (SourceError, HttpError, ValueError, KeyError, TypeError, AttributeError) as exc:
                log.warning("could not enrich %s: %s", job.uid, exc)
                if matches(job, query, now=now):
                    out.accepted.append(job)
                else:
                    out.rejected.append(job)
                continue
            if enriched is not None:
                # Enrichment may replace company; validate its returned identity, never a stale annotation.
                enriched = self.registry.accept_discovery(replace(enriched, company_identity=None)
                                                if enriched.company != job.company else enriched)
            if enriched is None or enriched.needs_detail or not matches(enriched, query, now=now):
                out.rejected.append(enriched if enriched is not None else replace(job,delivery_evidence_uncertain=True))
            else:
                out.accepted.append(enriched)
        out.accepted = await self.final_jobs_async(out.accepted, query, now=now)
        return out

    async def search(
        self,
        query: SearchQuery,
        since: timedelta,
        *,
        enrich_budget: int = 8,
        include_undated: bool = True,
    ) -> tuple[list[Job], dict[str, SourceError]]:
        """One-off search for /jobs. Does not touch the database.

        With include_undated=False, sources that publish no posting date (Instahyre) are skipped,
        so every result was really posted inside the window."""
        now = utcnow()
        collected = await self.collect(query, since, now=now, include_undated=include_undated)
        enriched = await self.enrich(collected.jobs, query, budget=enrich_budget, now=now)
        return await self.final_jobs_async(enriched.accepted, query, now=now), collected.errors
