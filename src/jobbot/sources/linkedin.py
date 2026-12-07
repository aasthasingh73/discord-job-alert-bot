from __future__ import annotations

import logging
import math
import re
from dataclasses import replace
from datetime import datetime, timedelta

from bs4 import BeautifulSoup

from ..filters import parse_experience
from ..http import BlockedError, HttpClient, HttpError
from ..models import HYBRID, ONSITE, REMOTE, Job, SearchQuery
from ..util import clean, parse_relative_time, utcnow
from .base import JobSource, SourceBatch, ScanUnit
import hashlib
import json
from .discovery import request_batch

log = logging.getLogger(__name__)

SEARCH_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
DETAIL_URL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}"
INDIA_GEO_ID = "102713980"
MAX_REQUESTS_PER_FETCH = 4


def parse_search_html(html: str, now: datetime) -> list[Job]:
    """Parse the HTML fragment returned by LinkedIn's logged-out search.

    The cards do not say whether a job is on-site, hybrid or remote (and the logged-out search
    ignores LinkedIn's work-type filter, checked against the live site), so only the title and
    location text is used to tell. Years of experience, when present, are usually only on the
    detail page — those cards are marked needs_detail so enrich() can fetch them."""
    soup = BeautifulSoup(html, "html.parser")
    jobs: list[Job] = []
    seen: set[str] = set()
    for card in soup.select("div.base-search-card, div.job-search-card"):
        urn = card.get("data-entity-urn", "")
        match = re.search(r"(\d+)$", urn)
        if not match:
            continue
        job_id = match.group(1)
        if job_id in seen:
            continue
        seen.add(job_id)
        title_el = card.select_one(".base-search-card__title")
        company_el = card.select_one(".base-search-card__subtitle")
        location_el = card.select_one(".job-search-card__location")
        time_el = card.select_one("time")
        title = clean(title_el.get_text()) if title_el else ""
        if not title:
            continue
        location = clean(location_el.get_text()) if location_el else ""
        posted = parse_relative_time(clean(time_el.get_text()) if time_el else "", now)
        low = f"{title} {location}".lower()
        exp = parse_experience(title)
        jobs.append(
            Job(
                source="linkedin",
                source_label="LinkedIn",
                job_id=job_id,
                title=title,
                company=clean(company_el.get_text()) if company_el else "",
                location=location,
                url=f"https://www.linkedin.com/jobs/view/{job_id}",
                posted_at=posted,
                posting_date_evidence="relative",
                remote=True if "remote" in low else None,
                yoe_min=exp[0] if exp else None,
                yoe_max=exp[1] if exp else None,
                needs_detail=exp is None,
            )
        )
    return jobs


def parse_detail_html(html: str) -> tuple[float, float | None] | None:
    """Years of experience from a guest jobPosting fragment, or None if the listing does not say."""
    soup = BeautifulSoup(html, "html.parser")
    parts: list[str] = []
    desc = soup.select_one("div.show-more-less-html__markup")
    if desc:
        parts.append(desc.get_text(" ", strip=True))
    for row in soup.select("li.description__job-criteria-item, span.description__job-criteria-text"):
        parts.append(row.get_text(" ", strip=True))
    return parse_experience("\n".join(parts))


def build_param_sets(query: SearchQuery, window: timedelta) -> list[dict[str, str]]:
    """One request per (role, place). The hour window goes to LinkedIn as f_TPR=r<seconds>.

    LinkedIn's logged-out search cannot filter by work type, so on-site and hybrid searches use the
    plain place search (jobs of unknown type fit both). A search that wants remote jobs adds one
    request with "remote" as a keyword; the result cards that do not say remote are filtered out later."""
    seconds = max(3600, int(math.ceil(window.total_seconds() / 300.0) * 300))
    base = {"f_TPR": f"r{seconds}", "start": "0"}
    sets: list[dict[str, str]] = []
    modes = set(query.workplaces)
    in_place = [m for m in (ONSITE, HYBRID) if m in modes]
    for role in query.roles:
        if in_place:
            for place in query.locations:
                params = {**base, "keywords": role}
                if place.lower() in {"india", "bharat"}:
                    params.update(location="India", geoId=INDIA_GEO_ID)
                else:
                    params["location"] = place
                sets.append(params)
        if REMOTE in modes:
            place = query.locations[0]
            params = {**base, "keywords": f"{role} remote", "location": place}
            if place.lower() in {"india", "bharat"}:
                params["geoId"] = INDIA_GEO_ID
            sets.append(params)
    # Remove duplicates while keeping order, then cap the request count.
    unique: list[dict[str, str]] = []
    for params in sets:
        if params not in unique:
            unique.append(params)
    return unique


class LinkedInSource(JobSource):
    name = "linkedin"
    label = "LinkedIn"
    needs_enrich = True

    def __init__(self, http: HttpClient) -> None:
        self.http = http

    async def fetch_result(self,query,window,*,board_due=None):
        units=[]
        for params in request_batch(self,query.cache_key,build_param_sets(query,window),MAX_REQUESTS_PER_FETCH):
            stable={k:v for k,v in params.items() if k!='f_TPR'}
            scope=hashlib.sha256(json.dumps(stable,sort_keys=True).encode()).hexdigest()[:24]
            unit=ScanUnit(scope);units.append(unit)
            try:
                html=await self.http.get_text(SEARCH_URL,params=params,block_retries=3)
                if re.search(r'captcha|sign in to see more',html,re.I):raise ValueError('public access restriction')
                unit.jobs=parse_search_html(html,utcnow())
            except (HttpError,ValueError) as exc:
                unit.complete=False;unit.error=type(exc).__name__;unit.blocked=isinstance(exc,BlockedError)
                unit.retry_after=getattr(exc,'retry_after',None)
                if unit.blocked:break
        return SourceBatch(units)

    async def fetch(self,query,window):
        batch=await self.fetch_result(query,window)
        if not batch.jobs and any(u.blocked for u in batch.units):raise BlockedError(SEARCH_URL,429,'public source blocked')
        return batch.jobs

    async def enrich(self, job: Job) -> Job | None:
        """Fetch the guest detail page and fill years when the listing states them.

        Always clears needs_detail. On 429/empty HTML the job is returned unchanged so the alert
        still posts — just without an experience line."""
        if not job.needs_detail:
            return job
        try:
            html = await self.http.get_text(
                DETAIL_URL.format(job_id=job.job_id), block_retries=2
            )
        except (BlockedError, HttpError) as exc:
            log.info("linkedin: could not enrich %s (%s); posting without years", job.job_id, exc)
            return replace(job, needs_detail=False)
        soup = BeautifulSoup(html, 'html.parser')
        desc = soup.select_one('div.show-more-less-html__markup')
        body = desc.get_text('\n', strip=True)[:30000] if desc else ''
        exp = parse_detail_html(html)
        return replace(job, description=body, yoe_min=exp[0] if exp else job.yoe_min,
                       yoe_max=exp[1] if exp else job.yoe_max, needs_detail=False)
