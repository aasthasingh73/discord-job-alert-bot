from __future__ import annotations

import logging

from ..http import HttpClient
from .base import FeedSource, JobSource, SourceError
from .company_boards import AshbySource, GreenhouseSource, LeverSource, load_companies
from .instahyre import InstahyreSource
from .linkedin import LinkedInSource
from .remote_feeds import HimalayasSource, JobicySource, RemoteOKSource, WeWorkRemotelySource

log = logging.getLogger(__name__)

__all__ = ["FeedSource", "JobSource", "SourceError", "build_sources"]


def build_sources(
    http: HttpClient, enabled: list[str], companies: dict[str, list[str]]
) -> list[JobSource]:
    factories = {
        "linkedin": lambda: LinkedInSource(http),
        "instahyre": lambda: InstahyreSource(http),
        "remoteok": lambda: RemoteOKSource(http),
        "himalayas": lambda: HimalayasSource(http),
        "jobicy": lambda: JobicySource(http),
        "weworkremotely": lambda: WeWorkRemotelySource(http),
        "ashby": lambda: AshbySource(http, companies.get("ashby", [])),
        "greenhouse": lambda: GreenhouseSource(http, companies.get("greenhouse", [])),
        "lever": lambda: LeverSource(http, companies.get("lever", [])),
    }
    sources: list[JobSource] = []
    for name in enabled:
        factory = factories.get(name)
        if factory is None:
            log.warning("unknown source %r in ENABLED_SOURCES, ignoring", name)
            continue
        if name in ("ashby", "greenhouse", "lever") and not companies.get(name):
            log.info("source %s has no companies configured, skipping", name)
            continue
        sources.append(factory())
    return sources
