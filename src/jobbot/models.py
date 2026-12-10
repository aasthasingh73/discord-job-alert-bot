from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

ONSITE = "onsite"
HYBRID = "hybrid"
REMOTE = "remote"
ALL_MODES = (ONSITE, HYBRID, REMOTE)
ANY = "any"
BOTH = "both"  # old name for "any", still accepted for watches saved earlier
# What the /watch add and /jobs dropdown offers.
WORKPLACE_PRESETS = (
    ANY, ONSITE, HYBRID, REMOTE, "onsite+hybrid", "hybrid+remote", "onsite+remote",
)

MAX_ROLES = 5
MAX_LOCATIONS = 4


class MatchClassification(StrEnum):
    HIGH_MATCH = "HIGH_MATCH"
    GOOD_MATCH = "GOOD_MATCH"
    STRETCH_MATCH = "STRETCH_MATCH"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    REJECTED = "REJECTED"


class TargetRegion(StrEnum):
    INDIA = "INDIA"
    LONDON_DUBLIN = "LONDON_DUBLIN"
    REMOTE_INDIA = "REMOTE_INDIA"


@dataclass(frozen=True, slots=True)
class JobLocation:
    name: str
    country_code: str = ""
    work_mode: str | None = None


@dataclass(frozen=True, slots=True)
class Job:
    """One job listing, normalised across all sources."""

    source: str  # stable key, e.g. "linkedin"
    source_label: str  # shown to users, e.g. "LinkedIn"
    job_id: str
    title: str
    company: str
    location: str
    url: str
    posted_at: datetime | None = None  # timezone aware, None when the site gives no date
    remote: bool | None = None  # None = unknown
    yoe_min: float | None = None  # None = unknown
    yoe_max: float | None = None  # None with yoe_min set = open ended ("5+ years")
    needs_detail: bool = False  # experience can only be read from a second request
    work_mode: str | None = None  # "onsite", "hybrid" or "remote" when the site says; None = unknown

    company_id: str | None = None
    company_identity: str | None = None  # original employer identity, retained for revalidation
    company_priority: str | None = None
    company_priority_category: str | None = None
    board_identifier: str | None = None

    # Evidence stays transient; no descriptions are persisted in PostgreSQL.
    description: str = ""
    required_qualifications: str = ""
    preferred_qualifications: str = ""
    structured_locations: tuple[JobLocation, ...] = ()
    eligible_countries: tuple[str, ...] = ()
    excluded_countries: tuple[str, ...] = ()
    worldwide_eligible: bool | None = None
    geographical_evidence: tuple[str, ...] = ()
    match_classification: MatchClassification | None = None
    match_reasons: tuple[str, ...] = ()
    target_regions: tuple[TargetRegion, ...] = ()
    published_experience_min: float | None = None
    published_experience_max: float | None = None
    experience_evidence_type: str = "unknown"
    remote_eligibility_status: str = "Unverified"
    remote_classification: str = "Unverified remote geography"
    employment_classification: str = "Not disclosed"
    relocation_status: str = "Not disclosed"
    sponsorship_status: str = "Unverified"
    work_authorization_requirement: str = "Unverified"
    role_category: str | None = None
    role_needs_review: bool = False
    seniority_label: str | None = None
    updated_at: datetime | None = None
    posting_date_evidence: str = "published"
    official_application_url: str | None = None
    official_application_verified: bool = False
    canonical_job_id: str | None = None
    canonical_posting_url: str | None = None
    employer_requisition_id: str | None = None
    employer_requisition_verified: bool = False
    first_seen_at: datetime | None = None
    last_seen_at: datetime | None = None
    delivery_evidence_uncertain: bool = False
    notification_label: str | None = None
    salary_text: str | None = None
    ingestion_revision: int | None = None
    fixed_comp_min_lpa: float | None = None
    fixed_comp_max_lpa: float | None = None
    total_comp_min_lpa: float | None = None
    total_comp_max_lpa: float | None = None
    annual_usd_min: float | None = None
    annual_usd_max: float | None = None
    compensation_evidence: str = ''
    compensation_status: str = 'Unknown fixed compensation'
    compensation_preference: str = 'Unknown / verify compensation'

    @property
    def uid(self) -> str:
        return f"{self.source}:{self.job_id}"

    @property
    def dedupe_key(self) -> tuple[str, str, str]:
        return (self.company.casefold(), self.title.casefold(), self.location.casefold())


@dataclass(frozen=True, slots=True)
class SearchQuery:
    """What a channel (or a one-off /jobs call) is looking for."""

    roles: tuple[str, ...]
    yoe_min: float = 0
    yoe_max: float = 50
    locations: tuple[str, ...] = ("India",)
    workplaces: tuple[str, ...] = ALL_MODES  # any subset of onsite / hybrid / remote

    @property
    def cache_key(self) -> str:
        return "|".join(
            (
                ",".join(self.roles),
                f"{self.yoe_min:g}-{self.yoe_max:g}",
                ",".join(self.locations),
                "+".join(self.workplaces),
            )
        ).casefold()

    def describe(self) -> str:
        yoe = (
            "any experience"
            if self.yoe_min <= 0 and self.yoe_max >= 50
            else f"{self.yoe_min:g}-{self.yoe_max:g} yrs"
        )
        where = " / ".join(self.locations)
        modes = [m for m in ALL_MODES if m in self.workplaces]
        if modes == [REMOTE]:
            where = f"remote ({where})"
        else:
            kinds = modes[0] if len(modes) == 1 else ", ".join(modes[:-1]) + f" or {modes[-1]}"
            where = f"{where}: {kinds}"
        return f"{', '.join(self.roles)} | {yoe} | {where}"


@dataclass(slots=True)
class Watch:
    """A saved search that is checked every hour and posted to a channel."""

    id: int
    guild_id: int
    channel_id: int
    role: str
    yoe_min: float
    yoe_max: float
    location: str
    workplace: str
    notify_role_id: int | None = None
    enabled: bool = True
    created_by: int | None = None
    created_at: datetime | None = None
    managed_region: str | None = None
    query: SearchQuery = field(init=False)

    def __post_init__(self) -> None:
        # Imported here to avoid a circular import (filters imports models).
        from .filters import build_query

        self.query = build_query(
            self.role, self.yoe_min, self.yoe_max, self.location, self.workplace
        )
