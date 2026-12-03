import asyncio
from datetime import datetime, timezone

import pytest

from jobbot.models import Job

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def now():
    return NOW


def make_job(**overrides) -> Job:
    base = dict(
        source="test",
        source_label="Test",
        job_id="1",
        title="Software Engineer",
        company="Acme",
        location="Bangalore, India",
        url="https://example.com/1",
        posted_at=NOW,
        remote=None,
        yoe_min=None,
        yoe_max=None,
    )
    base.update(overrides)
    return Job(**base)
