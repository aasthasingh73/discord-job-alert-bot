from __future__ import annotations

import logging

from ..http import HttpClient
from ..company_registry import CompanyRegistry
from .base import FeedSource, JobSource, SourceError
from .company_boards import AshbySource, GreenhouseSource, LeverSource
from .smartrecruiters import SmartRecruitersSource
from .instahyre import InstahyreSource
from .linkedin import LinkedInSource
from .remote_feeds import HimalayasSource, JobicySource, RemoteOKSource, WeWorkRemotelySource

log = logging.getLogger(__name__)

__all__ = ["FeedSource", "JobSource", "SourceError", "build_sources"]


def build_sources(
    http: HttpClient, enabled: list[str], registry: CompanyRegistry
) -> list[JobSource]:
    factories = {
        "linkedin": lambda: LinkedInSource(http),
        "instahyre": lambda: InstahyreSource(http),
        "remoteok": lambda: RemoteOKSource(http),
        "himalayas": lambda: HimalayasSource(http),
        "jobicy": lambda: JobicySource(http),
        "weworkremotely": lambda: WeWorkRemotelySource(http),
        "ashby": lambda: AshbySource(http, registry),
        "greenhouse": lambda: GreenhouseSource(http, registry),
        "lever": lambda: LeverSource(http, registry),
        "smartrecruiters": lambda: SmartRecruitersSource(http, registry),
    }
    sources: list[JobSource] = []
    for name in enabled:
        factory = factories.get(name)
        if factory is None:
            log.warning("unknown source %r in ENABLED_SOURCES, ignoring", name)
            continue
        sources.append(factory())
    return sources
