from __future__ import annotations

import logging
import math
import re
from datetime import datetime, timedelta

from bs4 import BeautifulSoup

from ..http import BlockedError, HttpClient
from ..models import HYBRID, ONSITE, REMOTE, Job, SearchQuery
from ..util import clean, parse_relative_time, utcnow
from .base import JobSource

log = logging.getLogger(__name__)

SEARCH_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
INDIA_GEO_ID = "102713980"
MAX_REQUESTS_PER_FETCH = 4


# LinkedIn's work-type filter: 1 on-site, 2 remote, 3 hybrid (comma separated for several).
_WT_CODES = {ONSITE: "1", REMOTE: "2", HYBRID: "3"}
_SINGLE_WT_MODE = {code: mode for mode, code in _WT_CODES.items()}


def parse_search_html(html: str, now: datetime, work_mode: str | None = None) -> list[Job]:
    """Parse the HTML fragment returned by LinkedIn's logged-out search.

    `work_mode` is set when the search was filtered to a single work type, so every card has it."""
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
                remote=True if "remote" in low or work_mode == REMOTE else None,
                work_mode=work_mode,
            )
        )
    return jobs


def build_param_sets(query: SearchQuery, window: timedelta) -> list[dict[str, str]]:
    """One request per (role, place). The hour window goes to LinkedIn as f_TPR=r<seconds>."""
    seconds = max(3600, int(math.ceil(window.total_seconds() / 300.0) * 300))
    base = {"f_TPR": f"r{seconds}", "start": "0"}
    sets: list[dict[str, str]] = []
    modes = set(query.workplaces)
    in_place = [m for m in (ONSITE, HYBRID) if m in modes]
    for role in query.roles:
        if in_place:
            for place in query.locations:
                params = {**base, "keywords": role}
                if len(modes) < 3:
                    # A subset of work types: let LinkedIn do the filtering.
                    params["f_WT"] = ",".join(_WT_CODES[m] for m in in_place)
                if place.lower() in {"india", "bharat"}:
                    params.update(location="India", geoId=INDIA_GEO_ID)
                else:
                    params["location"] = place
                sets.append(params)
        if REMOTE in modes:
            place = query.locations[0]
            params = {**base, "keywords": role, "f_WT": "2", "location": place}
            if place.lower() in {"india", "bharat"}:
                params["geoId"] = INDIA_GEO_ID
            sets.append(params)
    # Remove duplicates while keeping order, then cap the request count.
    unique: list[dict[str, str]] = []
    for params in sets:
        if params not in unique:
            unique.append(params)
    return unique[:MAX_REQUESTS_PER_FETCH]


class LinkedInSource(JobSource):
    name = "linkedin"
    label = "LinkedIn"

    def __init__(self, http: HttpClient) -> None:
        self.http = http

    async def fetch(self, query: SearchQuery, window: timedelta) -> list[Job]:
        jobs: dict[str, Job] = {}
        now = utcnow()
        blocked: BlockedError | None = None
        for params in build_param_sets(query, window):
            try:
                # LinkedIn answers a share of guest requests with a random 429, so retry before giving up.
                html = await self.http.get_text(SEARCH_URL, params=params, block_retries=3)
            except BlockedError as exc:
                blocked = exc
                break
            for job in parse_search_html(html, now, _SINGLE_WT_MODE.get(params.get("f_WT", ""))):
                jobs.setdefault(job.job_id, job)
        if blocked and not jobs:
            raise blocked
        if blocked:
            log.warning("linkedin: blocked part-way, using %d jobs from earlier requests", len(jobs))
        return list(jobs.values())
