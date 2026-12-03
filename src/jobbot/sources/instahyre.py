from __future__ import annotations

import logging
import math
from collections import OrderedDict
from dataclasses import replace
from datetime import timedelta
from typing import Any

from ..filters import is_india
from ..http import HttpClient, HttpError
from ..models import HYBRID, ONSITE, REMOTE, Job, SearchQuery
from ..util import clean
from .base import JobSource

log = logging.getLogger(__name__)

SEARCH_URL = "https://www.instahyre.com/api/v1/job_search/"
DETAIL_URL = "https://www.instahyre.com/api/v1/employer_public_jobs/{id}"
HEADERS = {
    "Referer": "https://www.instahyre.com/search-jobs/",
    "Accept": "application/json",
}
MAX_REQUESTS_PER_FETCH = 6
PAGE_SIZE = 35
_CITY_NAMES = {"bengaluru": "bangalore", "gurugram": "gurgaon", "bombay": "mumbai"}
_INSTAHYRE_CITIES = {
    "bangalore", "mumbai", "hyderabad", "pune", "chennai", "gurgaon", "noida", "kolkata",
    "ahmedabad", "delhi", "jaipur", "kochi", "chandigarh", "indore", "coimbatore",
}


def years_to_query(query: SearchQuery) -> list[int]:
    """Instahyre's `years` filter keeps jobs whose range contains that number, so ask for
    the ends (and middle) of the wanted range and let the experience filter do the rest."""
    low = int(math.floor(query.yoe_min))
    high = int(math.ceil(min(query.yoe_max, 30)))
    values = {low, high, (low + high) // 2}
    return sorted(values)[:3]


def city_for_instahyre(query: SearchQuery) -> str | None:
    """A city Instahyre understands, or None meaning 'all of India'."""
    for place in query.locations:
        low = place.strip().lower()
        low = _CITY_NAMES.get(low, low)
        if low in _INSTAHYRE_CITIES:
            return low.title()
        if low in {"ncr", "delhi ncr", "new delhi"}:
            return "Delhi"
    return None


def parse_search_json(payload: dict[str, Any]) -> list[Job]:
    jobs: list[Job] = []
    for obj in payload.get("objects") or []:
        job_id = obj.get("id")
        title = clean(obj.get("title") or obj.get("candidate_title"))
        if not job_id or not title:
            continue
        location = clean(obj.get("locations"))
        employer = obj.get("employer") or {}
        remote = "work from home" in location.lower()
        jobs.append(
            Job(
                source="instahyre",
                source_label="Instahyre",
                job_id=str(job_id),
                title=title,
                company=clean(employer.get("company_name")),
                location=location,
                url=obj.get("public_url") or f"https://www.instahyre.com/job-{job_id}/",
                posted_at=None,
                remote=remote,
                needs_detail=True,
            )
        )
    return jobs


class InstahyreSource(JobSource):
    name = "instahyre"
    label = "Instahyre"
    undated = True
    needs_enrich = True

    def __init__(self, http: HttpClient) -> None:
        self.http = http
        self._detail_cache: OrderedDict[str, tuple[float | None, float | None, bool]] = OrderedDict()

    def supports(self, query: SearchQuery) -> bool:
        return is_india(query.locations)

    async def fetch(self, query: SearchQuery, window: timedelta) -> list[Job]:
        found: dict[str, Job] = {}
        requests = 0
        city = city_for_instahyre(query)
        locations: list[str | None]
        wants_place = ONSITE in query.workplaces or HYBRID in query.workplaces
        if not wants_place:
            locations = ["Work From Home"]
        elif REMOTE not in query.workplaces:
            locations = [city]
        else:
            locations = [city] if city else [None]
            locations.append("Work From Home")
        for role in query.roles:
            for location in locations:
                for years in years_to_query(query):
                    if requests >= MAX_REQUESTS_PER_FETCH:
                        return list(found.values())
                    params: dict[str, Any] = {
                        "skills": role,
                        "years": years,
                        "offset": 0,
                        "limit": PAGE_SIZE,
                    }
                    if location:
                        params["location"] = location
                    requests += 1
                    payload = await self.http.get_json(SEARCH_URL, params=params, headers=HEADERS)
                    for job in parse_search_json(payload):
                        found.setdefault(job.job_id, job)
        return list(found.values())

    async def enrich(self, job: Job) -> Job | None:
        cached = self._detail_cache.get(job.job_id)
        if cached is None:
            try:
                detail = await self.http.get_json(
                    DETAIL_URL.format(id=job.job_id), headers=HEADERS
                )
            except HttpError as exc:
                if exc.status == 404:
                    return None
                raise
            low = detail.get("workex_min")
            high = detail.get("workex_max")
            cached = (
                float(low) if low is not None else None,
                float(high) if high is not None else None,
                bool(detail.get("is_active", True)),
            )
            self._detail_cache[job.job_id] = cached
            while len(self._detail_cache) > 3000:
                self._detail_cache.popitem(last=False)
        low, high, active = cached
        if not active:
            return None
        return replace(job, yoe_min=low, yoe_max=high, needs_detail=False)
