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


def test_registry():
    """Explicit synthetic allowlist for pre-existing regression fixtures only."""
    from dataclasses import asdict
    from jobbot.company_registry import CompanyRegistry, new_company
    from jobbot.store import MemoryBackend
    backend = MemoryBackend()
    names = ['Acme', 'Zeta', 'Other', 'A', 'B', 'C', 'Fresh Co', 'Old Co',
             'Coa', 'Cob', 'Coc', 'CoNew', 'CoOk', 'CoJr', *[f'Co{i}' for i in range(30)]]
    run(backend.save_registry([asdict(new_company(n, 'Watch')) for n in names], None, 'bootstrap'))
    registry = CompanyRegistry(backend)
    run(registry.reload())
    return registry

test_registry.__test__ = False


@pytest.fixture(autouse=True)
def forbid_real_http_and_discord(monkeypatch):
    """Automated tests must never contact job sites or send Discord notifications."""
    import aiohttp
    import discord.http

    async def blocked(*args, **kwargs):
        raise AssertionError('Real HTTP/Discord traffic is forbidden in automated tests')

    monkeypatch.setattr(aiohttp.ClientSession, '_request', blocked)
    monkeypatch.setattr(discord.http.HTTPClient, 'request', blocked)
