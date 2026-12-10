"""Company career boards on Ashby, Greenhouse and Lever (public, keyless JSON).

These are not search engines: each company publishes its own openings, so the bot follows a
verified board-to-company mappings from the runtime registry. companies.json is
only historical verification input; its slugs grant no company approval."""

from __future__ import annotations

import json
import asyncio
import logging
from pathlib import Path
from urllib.parse import urlsplit
from ..discord_safety import safe_url
from dataclasses import replace
from ..company_registry import CompanyRegistry
from typing import Any

from ..filters import parse_experience
from ..http import BlockedError, HttpClient, HttpError
from ..models import Job, JobLocation
from ..util import clean, parse_datetime, strip_html
from .base import scan_failure_kind, FeedSource, SourceError, SourceBatch, ScanUnit
import time

log = logging.getLogger(__name__)

BOARD_DELAY_SECONDS = 1.0


def load_companies(path: str | Path) -> dict[str, list[str]]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        log.warning("companies file %s not found; company boards are disabled", path)
        return {}
    except ValueError as exc:
        log.error("companies file %s is not valid JSON: %s", path, exc)
        return {}
    result: dict[str, list[str]] = {}
    for key in ("ashby", "greenhouse", "lever"):
        slugs = data.get(key) or []
        result[key] = [str(s).strip() for s in slugs if str(s).strip()]
    return result


def _pretty(slug: str) -> str:
    return slug.replace("-", " ").replace("_", " ").title()


def _mode(value: Any) -> str | None:
    """Ashby/Lever workplaceType ('Remote', 'Hybrid', 'OnSite', 'on-site'...) -> remote/hybrid/onsite."""
    low = str(value or "").lower().replace("-", "").replace("_", "").replace(" ", "")
    return {"remote": "remote", "hybrid": "hybrid", "onsite": "onsite"}.get(low)


def _exp(text: str) -> tuple[float | None, float | None]:
    found = parse_experience(text)
    return (found[0], found[1]) if found else (None, None)


# --------------------------------------------------------------------------- Ashby


def parse_ashby(slug: str, payload: dict[str, Any]) -> list[Job]:
    jobs: list[Job] = []
    for item in payload.get("jobs") or []:
        if item.get("isListed") is False:
            continue
        title = clean(item.get("title"))
        url = item.get("jobUrl") or ""
        if not title or not url:
            continue
        places = [clean(item.get("location"))]
        places += [clean(s.get("location")) for s in item.get("secondaryLocations") or []]
        postal = (item.get("address") or {}).get("postalAddress") or {}
        if postal.get("addressCountry"):
            places.append(clean(postal["addressCountry"]))
        body = item.get("descriptionPlain") or strip_html(item.get("descriptionHtml"))
        low, high = _exp(f"{title}\n{body}")
        jobs.append(
            Job(
                source="ashby",
                source_label="Ashby",
                job_id=str(item.get("id") or url),
                title=title,
                employer_requisition_id=str(item.get('requisition_id') or item.get('requisitionId')) if item.get('requisition_id') or item.get('requisitionId') else None,
                company=_pretty(slug),
                location="; ".join(p for p in dict.fromkeys(places) if p),
                url=url,
                official_application_url=item.get('applyUrl') or None,
                description=body[:30000],
                structured_locations=(JobLocation(clean(item.get('location')), clean(postal.get('addressCountry'))),) + tuple(
                    JobLocation(clean(loc.get('location')), clean(((loc.get('address') or {}).get('postalAddress') or {}).get('addressCountry')))
                    for loc in item.get('secondaryLocations') or []),
                posted_at=parse_datetime(item.get("publishedAt")),
                remote=_mode(item.get("workplaceType")) == "remote",
                work_mode=_mode(item.get("workplaceType")),
                yoe_min=low,
                yoe_max=high,
            )
        )
    return jobs


# ----------------------------------------------------------------------- Greenhouse


def parse_greenhouse(slug: str, payload: dict[str, Any]) -> list[Job]:
    jobs: list[Job] = []
    for item in payload.get("jobs") or []:
        title = clean(item.get("title"))
        url = item.get("absolute_url") or ""
        if not title or not url:
            continue
        places = [clean((item.get("location") or {}).get("name"))]
        places += [clean(o.get("location") or o.get("name")) for o in item.get("offices") or []]
        location = "; ".join(p for p in dict.fromkeys(places) if p)
        low, high = _exp(f"{title}\n{strip_html(item.get('content'))}")
        jobs.append(
            Job(
                source="greenhouse",
                source_label="Greenhouse",
                job_id=str(item.get("id") or url),
                title=title,
                employer_requisition_id=str(item.get('requisition_id') or item.get('requisitionId')) if item.get('requisition_id') or item.get('requisitionId') else None,
                company=clean(item.get("company_name")) or _pretty(slug),
                location=location,
                url=url,
                description=strip_html(item.get('content'))[:30000],
                structured_locations=(JobLocation(location, clean((item.get('location') or {}).get('country_code') or (item.get('location') or {}).get('country'))),),
                posted_at=parse_datetime(item.get("first_published")),
                updated_at=parse_datetime(item.get("updated_at")),
                remote="remote" in location.lower() or None,
                yoe_min=low,
                yoe_max=high,
            )
        )
    return jobs


# ---------------------------------------------------------------------------- Lever


def parse_lever(slug: str, payload: list[dict[str, Any]]) -> list[Job]:
    jobs: list[Job] = []
    for item in payload if isinstance(payload, list) else []:
        title = clean(item.get("text"))
        url = item.get("hostedUrl") or ""
        if not title or not url:
            continue
        cats = item.get("categories") or {}
        places = [clean(cats.get("location"))]
        places += [clean(p) for p in cats.get("allLocations") or []]
        if item.get("country"):
            places.append(clean(item["country"]))
        lists_text = "\n".join(str(entry.get("text") or "") + ": " + strip_html(entry.get("content")) for entry in item.get("lists") or [])
        low, high = _exp(f"{title}\n{item.get('descriptionPlain') or ''}\n{lists_text}")
        workplace = _mode(item.get("workplaceType"))
        jobs.append(
            Job(
                source="lever",
                source_label="Lever",
                job_id=str(item.get("id") or url),
                title=title,
                employer_requisition_id=str(item.get('requisition_id') or item.get('requisitionId')) if item.get('requisition_id') or item.get('requisitionId') else None,
                company=_pretty(slug),
                location="; ".join(p for p in dict.fromkeys(places) if p),
                url=url,
                description=((item.get('descriptionPlain') or '') + '\n' + lists_text)[:30000],
                structured_locations=tuple(JobLocation(clean(place), clean(item.get('country'))) for place in (cats.get('allLocations') or [cats.get('location')]) if place),
                posted_at=parse_datetime(item.get("createdAt")),
                remote=workplace == "remote",
                work_mode=workplace,
                yoe_min=low,
                yoe_max=high,
            )
        )
    return jobs


# ------------------------------------------------------------------------- sources


class _BoardSource(FeedSource):
    url_template = ""
    params: dict[str, Any] | None = None

    def __init__(self, http: HttpClient, registry: CompanyRegistry) -> None:
        super().__init__()
        self.http = http
        self.registry = registry
        self._registry_revision = None

    async def fetch_result(self, query, window, *, board_due=None):
        if self._registry_revision != self.registry.revision:
            self._cache = None
            self._registry_revision = self.registry.revision
        async with self._lock:
            if self._cache and time.monotonic()-self._cache[0] < getattr(self,'_batch_ttl',self.ttl_seconds):
                return SourceBatch([replace(u,cached=True) for u in self._scan_units])
            self._cache=None
            self._scan_units=[]
            units=[]
            for company,board in self.registry.verified_boards(self.name):
                slug=board.board_id
                if board_due is not None and not board_due(self.name,slug):continue
                unit=ScanUnit(slug,board=slug,company_id=company.company_id,
                    min_poll_interval_seconds=company.official_poll_interval_minutes*60 if company.official_poll_interval_minutes>60 else 0)
                units.append(unit)
                try:
                    payload=await self.board_payload(slug,unit)
                    items=payload if self.name in {'lever','lever_eu'} else payload.get('jobs') if isinstance(payload,dict) else None
                    if not isinstance(items,list) or any(not isinstance(item,dict) for item in items):
                        raise ValueError('invalid public board schema')
                    if unit.min_poll_interval_seconds>=10800 and len(items)>450:
                        raise ValueError('additional-board catalogue budget exceeded')
                    explicit=[payload['company_name']] if isinstance(payload,dict) and payload.get('company_name') else []
                    explicit.extend(item['company_name'] for item in items if item.get('company_name'))
                    if any(self.registry.lookup(name)!=company for name in explicit):raise ValueError('board company identity conflict')
                    parsed=self.parse(slug,payload)
                    expected=sum(not (self.name=='ashby' and item.get('isListed') is False) for item in items)
                    if len(parsed)!=expected:
                        unit.complete=False;unit.error='invalid posting fields'
                    declared=(payload.get('meta') or {}).get('total') if isinstance(payload,dict) else None
                    if declared is not None and declared!=len(items):
                        unit.complete=False;unit.error='truncated catalogue'
                    for job in parsed:
                        await asyncio.sleep(0)
                        mapped=replace(job,source=self.name,source_label=self.label,company=company.display_name,company_id=company.company_id,
                            company_identity=company.display_name,board_identifier=slug,
                            employer_requisition_verified=bool(job.employer_requisition_id))
                        def owned(value):
                            parsed=urlsplit(safe_url(value) or '')
                            host=parsed.hostname or ''
                            ats_hosts={'jobs.ashbyhq.com','jobs.lever.co','boards.greenhouse.io','job-boards.greenhouse.io',
                                       'job-boards.eu.greenhouse.io','boards.eu.greenhouse.io','jobs.eu.lever.co'}
                            if host in ats_hosts:return parsed.path.strip('/').split('/')[0].casefold()==slug.casefold()
                            official_host=urlsplit(board.careers_url).hostname
                            return bool(official_host and host.removeprefix('www.')==official_host.removeprefix('www.'))
                        application=job.official_application_url or job.url
                        if owned(job.url) and owned(application):
                            mapped=replace(mapped,canonical_posting_url=job.url,official_application_url=application,official_application_verified=True)
                        from ..personal_policy import cache_candidate
                        if self.registry.accept(mapped) is not None:unit.jobs.append(cache_candidate(mapped))
                except Exception as exc:
                    # Cancellation remains BaseException and propagates. Each board is isolated.
                    unit.complete=False;unit.error='board '+type(exc).__name__;unit.health_kind=scan_failure_kind(exc)
                    unit.blocked=isinstance(exc,BlockedError);unit.retry_after=getattr(exc,'retry_after',None)
                    log.warning('%s board %r unavailable (%s)',self.name,slug,type(exc).__name__)
            self._scan_units=units
            # Never cache a partial failure as a fully healthy feed.
            self._batch_ttl=self.ttl_seconds if all(u.complete for u in units) else 60
            self._cache=(time.monotonic(),[j for u in units for j in u.jobs])
            return SourceBatch(units)

    async def board_payload(self,slug,unit):
        url=self.url_template.format(slug=slug)
        budget={'max_bytes':4*1024*1024} if unit.min_poll_interval_seconds>=10800 else {}
        if self.name not in {'lever','lever_eu'}:
            return await self.http.get_json(url,params=self.params,delay=BOARD_DELAY_SECONDS,retries=1,**budget)
        jobs=[];seen=set()
        for page in range(20):
            try:
                payload=await self.http.get_json(url,params=dict(self.params or {},limit=100,skip=100*page),delay=BOARD_DELAY_SECONDS,retries=1,**budget)
                if not isinstance(payload,list) or any(not isinstance(item,dict) for item in payload):raise ValueError('invalid paginated response')
                identifiers=[str(item.get('id') or item.get('hostedUrl') or '') for item in payload]
                if len(set(identifiers))!=len(identifiers) or seen.intersection(identifiers):raise ValueError('repeating pagination')
                seen.update(identifiers);jobs.extend(payload)
                if budget and len(jobs)>450:raise ValueError('additional-board catalogue budget exceeded')
                if len(payload)<100:return jobs
            except Exception as exc:
                unit.complete=False;unit.error='pagination '+type(exc).__name__;unit.health_kind=scan_failure_kind(exc)
                unit.blocked=isinstance(exc,BlockedError);unit.retry_after=getattr(exc,'retry_after',None)
                return jobs
        unit.complete=False;unit.error='pagination budget exhausted'
        return jobs

    async def fetch(self,query,window):
        batch=await self.fetch_result(query,window)
        if batch.units and not any(u.complete for u in batch.units):raise SourceError(self.name,'every configured board failed')
        return batch.jobs

    def parse(self,slug,payload):
        raise NotImplementedError

    async def load(self):
        return (await self.fetch_result(None,None)).jobs


class AshbySource(_BoardSource):
    name = "ashby"
    label = "Ashby"
    url_template = "https://api.ashbyhq.com/posting-api/job-board/{slug}"

    def parse(self, slug: str, payload: Any) -> list[Job]:
        return parse_ashby(slug, payload)


class GreenhouseSource(_BoardSource):
    name = "greenhouse"
    label = "Greenhouse"
    url_template = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"
    params = {"content": "true"}

    def parse(self, slug: str, payload: Any) -> list[Job]:
        return parse_greenhouse(slug, payload)


class LeverSource(_BoardSource):
    name = "lever"
    label = "Lever"
    url_template = "https://api.lever.co/v0/postings/{slug}"
    params = {"mode": "json"}

    def parse(self, slug: str, payload: Any) -> list[Job]:
        return parse_lever(slug, payload)
