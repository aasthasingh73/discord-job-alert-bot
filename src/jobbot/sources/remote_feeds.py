"""Remote-only boards with keyless public feeds: Remote OK, Himalayas, Jobicy, We Work Remotely."""

from __future__ import annotations

import logging
import time
import xml.etree.ElementTree as ET
from datetime import timedelta
from typing import Any

from ..filters import is_india, parse_experience
from ..http import HttpClient, HttpError, BlockedError
from ..models import REMOTE, Job, SearchQuery
from ..util import clean, parse_datetime, strip_html
from .base import FeedSource, JobSource, ScanUnit, SourceBatch
from .discovery import request_batch, scan_json_requests

log = logging.getLogger(__name__)


def _wants_remote(query: SearchQuery) -> bool:
    return REMOTE in query.workplaces


# ------------------------------------------------------------------------- Remote OK


def parse_remoteok(payload: list[dict[str, Any]]) -> list[Job]:
    jobs: list[Job] = []
    for item in payload:
        if not isinstance(item, dict) or "position" not in item:
            continue  # first element is a legal notice
        job_id = str(item.get("id") or item.get("slug") or "")
        title = clean(item.get("position"))
        if not job_id or not title:
            continue
        exp = parse_experience(f"{title}\n{strip_html(item.get('description'))}")
        jobs.append(
            Job(
                source="remoteok",
                source_label="Remote OK",
                job_id=job_id,
                title=title,
                company=clean(item.get("company")),
                location=clean(item.get("location")),
                url=item.get("url") or item.get("apply_url") or "https://remoteok.com",
                posted_at=parse_datetime(item.get("epoch") or item.get("date")),
                remote=True,
                description=strip_html(item.get('description'))[:30000],
                yoe_min=exp[0] if exp else None,
                yoe_max=exp[1] if exp else None,
            )
        )
    return jobs


class RemoteOKSource(FeedSource):
    name = "remoteok"
    label = "Remote OK"

    def __init__(self, http: HttpClient) -> None:
        super().__init__()
        self.http = http

    def supports(self, query: SearchQuery) -> bool:
        return _wants_remote(query)

    async def load(self) -> list[Job]:
        payload = await self.http.get_json("https://remoteok.com/api")
        if not isinstance(payload,list):raise ValueError("invalid remote feed response")
        return parse_remoteok(payload)


# -------------------------------------------------------------------------- Jobicy

def parse_jobicy(payload: dict[str, Any]) -> list[Job]:
    jobs: list[Job] = []
    for item in payload.get("jobs") or []:
        job_id = str(item.get("id") or "")
        title = clean(item.get("jobTitle"))
        if not job_id or not title:
            continue
        exp = parse_experience(f"{title}\n{strip_html(item.get('jobDescription'))}")
        geo = item.get("jobGeo")
        location = ", ".join(geo) if isinstance(geo, list) else clean(geo)
        jobs.append(
            Job(
                source="jobicy",
                source_label="Jobicy",
                job_id=job_id,
                title=title,
                company=clean(item.get("companyName")),
                location=location,
                url=item.get("url") or "https://jobicy.com",
                posted_at=parse_datetime(item.get("pubDate")),
                remote=True,
                description=strip_html(item.get('jobDescription'))[:30000],
                salary_text=_published_salary(item,'salaryMin','salaryMax','salaryCurrency','salaryPeriod'),
                employment_classification='Contractor' if 'contract' in (item.get('jobTypeSlugs') or []) else 'Employee' if 'full-time' in (item.get('jobTypeSlugs') or []) else 'Not disclosed',
                worldwide_eligible=location.casefold() in {'anywhere','worldwide','anywhere in the world'},
                seniority_label=clean(item.get('jobLevel')) or None,
                yoe_min=exp[0] if exp else None,
                yoe_max=exp[1] if exp else None,
            )
        )
    return jobs


class JobicySource(FeedSource):
    name = "jobicy"
    label = "Jobicy"

    def __init__(self, http: HttpClient) -> None:
        super().__init__()
        self.http = http

    def supports(self, query: SearchQuery) -> bool:
        return _wants_remote(query)

    async def load(self) -> list[Job]:
        payload = await self.http.get_json("https://jobicy.com/api/jobs", params={"count": 100, "industry": "engineering"})
        if not isinstance(payload,dict) or not isinstance(payload.get("jobs"),list):raise ValueError("invalid job feed response")
        return parse_jobicy(payload)


# ----------------------------------------------------------------- We Work Remotely

_WWR_PROGRAMMING = "https://weworkremotely.com/categories/remote-programming-jobs.rss"
_WWR_DEVOPS = "https://weworkremotely.com/categories/remote-devops-sysadmin-jobs.rss"
_WWR_ALL = "https://weworkremotely.com/remote-jobs.rss"
_ENGINEERING_WORDS = {
    "engineer", "developer", "software", "programmer", "sde", "swe", "devops", "sre", "backend",
    "frontend", "fullstack", "full", "stack", "data", "ml", "machine", "mobile", "ios", "android",
}


def parse_wwr(xml_text: str) -> list[Job]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f"invalid RSS: {exc}") from exc
    jobs: list[Job] = []
    for item in root.iter("item"):
        raw_title = clean(item.findtext("title"))
        link = (item.findtext("link") or item.findtext("guid") or "").strip()
        if not raw_title or not link:
            continue
        company, _, title = raw_title.partition(": ")
        if not title:
            company, title = "", raw_title
        exp = parse_experience(f"{title}\n{strip_html(item.findtext('description'))}")
        jobs.append(
            Job(
                source="weworkremotely",
                source_label="We Work Remotely",
                job_id=link.rstrip("/").rsplit("/", 1)[-1],
                title=title,
                company=company,
                location=clean(item.findtext("region")),
                url=link,
                posted_at=parse_datetime(item.findtext("pubDate")),
                remote=True,
                description=strip_html(item.findtext('description'))[:30000],
                yoe_min=exp[0] if exp else None,
                yoe_max=exp[1] if exp else None,
            )
        )
    return jobs


def _is_engineering_role(role: str) -> bool:
    return any(word in _ENGINEERING_WORDS for word in role.lower().replace("-", " ").split())


class WeWorkRemotelySource(JobSource):
    name = "weworkremotely"
    label = "We Work Remotely"
    ttl_seconds = 30 * 60

    def __init__(self, http: HttpClient) -> None:
        self.http = http
        self._cache: dict[str, tuple[float, list[Job]]] = {}

    def supports(self, query: SearchQuery) -> bool:
        return _wants_remote(query)

    async def _feed(self, url: str) -> list[Job]:
        cached = self._cache.get(url)
        if cached and time.monotonic() - cached[0] < self.ttl_seconds:
            return cached[1]
        jobs = parse_wwr(await self.http.get_text(url))
        self._cache[url] = (time.monotonic(), jobs)
        return jobs

    async def fetch(self, query, window):
        return (await self.fetch_result(query,window)).jobs

    async def fetch_result(self, query, window, *, board_due=None):
        urls = [_WWR_PROGRAMMING]
        if any(_is_engineering_role(r) and "devops" in r.lower() for r in query.roles):
            urls.append(_WWR_DEVOPS)
        if any(not _is_engineering_role(r) for r in query.roles):
            urls = [_WWR_ALL]
        units=[]
        for url in urls:
            cached=self._cache.get(url)
            unit=ScanUnit(url,cached=bool(cached and time.monotonic()-cached[0]<self.ttl_seconds))
            units.append(unit)
            try:unit.jobs=await self._feed(url)
            except (HttpError,ValueError) as exc:
                unit.complete=False;unit.error=type(exc).__name__;unit.blocked=isinstance(exc,BlockedError)
                unit.retry_after=getattr(exc,'retry_after',None)
        return SourceBatch(units)


# ------------------------------------------------------------------------ Himalayas

HIMALAYAS_SEARCH = "https://himalayas.app/jobs/api/search"


def seniority_for_range(low: float, high: float) -> list[str]:
    """Himalayas seniority buckets that overlap the wanted years of experience."""
    wanted: list[str] = []
    if low <= 2:
        wanted.append("Entry-level")
    if low <= 5 and high >= 2:
        wanted.append("Mid-level")
    if high >= 5:
        wanted.append("Senior")
    return wanted


def _himalayas_geography(item):
    """Published API contract, including India's UTC+05:30 requirement.

    Missing fields remain unknown; an explicit empty restriction array has documented meaning.
    """
    restrictions=item.get('locationRestrictions') or []
    zones=item.get('timezoneRestrictions')
    if not isinstance(zones,list):return tuple(str(c) for c in restrictions),(),None
    def offset(value):
        try:
            text=str(value).upper().replace('UTC','').strip()
            if ':' in text:
                hour,minute=text.split(':',1)
                return float(hour)+(float(minute)/60 if not text.startswith('-') else -float(minute)/60)
            return float(text)
        except (ValueError,TypeError):return None
    compatible=not zones or 5.5 in {offset(z) for z in zones}
    if not compatible:return tuple(str(c) for c in restrictions),('IN',),False
    if 'locationRestrictions' in item and not restrictions:
        return ('IN',),(),not zones
    return tuple(str(c) for c in restrictions),(),None


def _published_salary(item,minimum,maximum,currency,period):
    low=item.get(minimum);high=item.get(maximum)
    if not isinstance(low,(float,int)) or low<=0:return None
    code=str(item.get(currency) or '').upper()
    interval=str(item.get(period) or 'annual')
    if not code:return None
    return f'{code} {low:g}'+(f'–{high:g}' if isinstance(high,(float,int)) and high>=low else '')+f' {interval}'


def parse_himalayas(payload: dict[str, Any]) -> list[Job]:
    jobs: list[Job] = []
    for item in payload.get("jobs") or []:
        guid = str(item.get("guid") or item.get("applicationLink") or "")
        title = clean(item.get("title"))
        if not guid or not title:
            continue
        exp = parse_experience(f"{title}\n{strip_html(item.get('description'))}")
        restrictions = item.get("locationRestrictions") or []
        countries,excluded,worldwide=_himalayas_geography(item)
        jobs.append(
            Job(
                source="himalayas",
                source_label="Himalayas",
                job_id=guid,
                title=title,
                company=clean(item.get("companyName")),
                location=", ".join(restrictions),
                url=item.get("applicationLink") or guid,
                posted_at=parse_datetime(item.get("pubDate")),
                remote=True,
                description=strip_html(item.get('description'))[:30000],
                eligible_countries=countries, excluded_countries=excluded, worldwide_eligible=worldwide,
                salary_text=_published_salary(item,'minSalary','maxSalary','currency','salaryPeriod'),
                employment_classification='Contractor' if item.get('employmentType')=='Contractor' else 'Employee' if item.get('employmentType')=='Full Time' else 'Not disclosed',
                geographical_evidence=('Himalayas published country/timezone eligibility contract; India UTC+05:30 checked.',) if 'timezoneRestrictions' in item else (),
                seniority_label=', '.join(item.get('seniority') or []) or None,
                yoe_min=exp[0] if exp else None,
                yoe_max=exp[1] if exp else None,
            )
        )
    return jobs


class HimalayasSource(JobSource):
    name = "himalayas"
    label = "Himalayas"

    def __init__(self, http: HttpClient) -> None:
        self.http = http

    def supports(self, query: SearchQuery) -> bool:
        return _wants_remote(query)

    async def fetch(self, query, window):
        return (await self.fetch_result(query, window)).jobs

    async def fetch_result(self, query, window, *, board_due=None):
        countries = ["IN", None] if is_india(query.locations) and query.workplaces == (REMOTE,) else ["IN"] if is_india(query.locations) else list(query.locations)
        seniority = seniority_for_range(query.yoe_min, query.yoe_max)
        found: dict[str, Job] = {}
        plan = []
        for role in query.roles:
            for country in countries:
                params: dict[str, Any] = {"q": role, "sort": "recent", "page": 1}
                if country: params["country"] = country
                else: params["worldwide"] = "true"
                if seniority and not (query.yoe_min <= 0 and query.yoe_max >= 50):
                    params["seniority"] = ",".join(seniority)
                plan.append(params)
        return await scan_json_requests(self, query.cache_key, plan, 6, HIMALAYAS_SEARCH, parse_himalayas)
