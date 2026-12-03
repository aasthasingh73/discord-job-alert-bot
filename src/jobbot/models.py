from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

ONSITE = "onsite"
REMOTE = "remote"
BOTH = "both"
WORKPLACES = (ONSITE, REMOTE, BOTH)

MAX_ROLES = 5
MAX_LOCATIONS = 4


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
    workplace: str = BOTH

    @property
    def cache_key(self) -> str:
        return "|".join(
            (
                ",".join(self.roles),
                f"{self.yoe_min:g}-{self.yoe_max:g}",
                ",".join(self.locations),
                self.workplace,
            )
        ).casefold()

    def describe(self) -> str:
        yoe = (
            "any experience"
            if self.yoe_min <= 0 and self.yoe_max >= 50
            else f"{self.yoe_min:g}-{self.yoe_max:g} yrs"
        )
        where = " / ".join(self.locations)
        if self.workplace == REMOTE:
            where = f"remote ({where})"
        elif self.workplace == BOTH:
            where = f"{where} or remote"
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
    query: SearchQuery = field(init=False)

    def __post_init__(self) -> None:
        # Imported here to avoid a circular import (filters imports models).
        from .filters import build_query

        self.query = build_query(
            self.role, self.yoe_min, self.yoe_max, self.location, self.workplace
        )
