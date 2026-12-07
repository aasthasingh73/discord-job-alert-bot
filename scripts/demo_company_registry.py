"""Offline Task 1 demonstration: mock job source, no Discord client or network."""
import asyncio
from dataclasses import replace
from datetime import timedelta

from jobbot.company_registry import CompanyRegistry
from jobbot.filters import build_query
from jobbot.models import Job
from jobbot.service import JobService
from jobbot.sources.base import JobSource
from jobbot.store import MemoryBackend
from jobbot.util import utcnow


class MockSource(JobSource):
    name = label = 'linkedin'

    def __init__(self):
        self.jobs = []
        self.fetches = 0

    async def fetch(self, query, window):
        self.fetches += 1
        return self.jobs


async def main():
    backend = MemoryBackend()
    registry = CompanyRegistry(backend)
    await registry.start('target_companies.json')
    source = MockSource()
    service = JobService([source], registry)
    query = build_query('software engineer', 3, 10, 'India', 'any')
    job = Job('linkedin','Mock LinkedIn','1','Software Engineer II','Amazon','India',
              'https://example.test/job', posted_at=utcnow())
    source.jobs = [job, replace(job,job_id='2',company='Unapproved Employer')]

    async def search():
        return (await service.search(query,timedelta(hours=1)))[0]

    jobs = await search()
    assert [j.company for j in jobs] == ['Amazon']
    print('Scenario 1 PASS: approved Amazon accepted; identical unapproved role rejected.')
    company = await registry.add('Demonstration Employer','Watch · Demo')
    source.jobs = [replace(job,company=company.display_name)]
    assert len(await search()) == 1
    print('Scenario 2 PASS: newly added employer eligible without restart.')
    fetches = source.fetches
    cached = await search()
    assert source.fetches == fetches
    await registry.pause(company.company_id)
    assert not await search() and not registry.filter_jobs(cached)
    await registry.resume(company.company_id)
    assert len(await search()) == 1
    print('Scenario 3 PASS: pause rejects current and previously cached jobs; resume restores eligibility.')
    await registry.update_priority(company.company_id, 'Secondary · retained')
    reloaded = CompanyRegistry(backend); await reloaded.start('not-used-on-restart.json')
    assert reloaded.lookup(company.display_name).effective_priority == 'Secondary · retained'
    assert reloaded.lookup(company.display_name).original_priority == 'Watch · Demo'
    print('Scenario 4 PASS: reload retains priority and runtime addition in the same memory backend.')
    assert len(await search()) == 1
    assert reloaded.lookup(company.display_name).boards == ()
    assert all(c.company_id != company.company_id for ats in ('ashby','greenhouse','lever')
               for c,b in reloaded.verified_boards(ats))
    print('Scenario 5 PASS: general-source eligibility without any unverified ATS integration.')
    await registry.remove(company.company_id)
    assert not await search() and not registry.filter_jobs(cached)
    print('Removal PASS: cached and future results rejected. No Discord messages sent.')


if __name__ == '__main__':
    asyncio.run(main())
