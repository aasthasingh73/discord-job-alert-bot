"""Deterministic offline workflow: actual JobService + Poller, mock source/publisher."""
import asyncio
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from unittest.mock import patch

from jobbot.company_registry import CompanyRegistry
from jobbot.filters import build_query
from jobbot.models import Job, MatchClassification
from jobbot.poller import Poller
from jobbot.service import JobService
from jobbot.sources.base import JobSource
from jobbot.store import MemoryBackend, Store

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026,12,7,0,0,tzinfo=timezone.utc)


class MockSource(JobSource):
    name = label = 'linkedin'

    def __init__(self,jobs):
        self.jobs = jobs

    async def fetch(self,query,window):
        return self.jobs


class MockPublisher:
    def __init__(self):
        self.jobs=[]
        self.more=0

    async def post_jobs(self,watch,jobs,more):
        self.jobs.extend(jobs); self.more+=more
        return True

    async def post_notice(self,*args):
        pass


async def demonstrate(*,write=False):
    records=json.loads((ROOT/'tests/fixtures/personal_jobs.json').read_text())
    jobs=[Job(source='linkedin',source_label='Mock LinkedIn',url=f'https://example.test/{r["job_id"]}',
              posted_at=NOW-timedelta(minutes=int(r['job_id'])),**r) for r in records]
    registry=CompanyRegistry(MemoryBackend());await registry.start(ROOT/'target_companies.json')
    service=JobService([MockSource(jobs)],registry)
    query=build_query('software engineer',0,50,'India, London, Dublin or remote','any')
    with patch('jobbot.service.utcnow',return_value=NOW), patch('jobbot.poller.utcnow',return_value=NOW):
        manual,errors=await service.search(query,timedelta(hours=1))
        assert not errors
        decisions=[service.assess(j,query,now=NOW,window=timedelta(hours=1)) for j in jobs]
        accepted=[j for j in decisions if j.match_classification!=MatchClassification.REJECTED]
        assert {j.uid for j in accepted}=={j.uid for j in manual}
        store=Store(registry.backend);await store.start()
        await store.add_watch(guild_id=1,channel_id=10,role='software engineer',yoe_min=0,yoe_max=50,
            location='India, London, Dublin or remote',workplace='any',notify_role_id=None,created_by=1)
        publisher=MockPublisher()
        poller=Poller(service,store,publisher)
        service.sources[0].jobs=[]
        await poller.run_once()  # Task 4: existing vacancies are baseline-suppressed on first scan.
        service.sources[0].jobs=jobs
        poll=await poller.run_once()
        assert len(publisher.jobs)+publisher.more==len(manual)
        assert all(job.uid in {j.uid for j in manual} for job in publisher.jobs)
        assert poll.posted==len(publisher.jobs)
    counts=Counter(j.match_classification.value for j in decisions)
    summary={'total':len(jobs),'accepted':len(accepted),'rejected':len(jobs)-len(accepted),
             'classifications':dict(counts),'manual_eligible':len(manual),'hourly_eligible':len(publisher.jobs)+publisher.more,
             'hourly_shown':len(publisher.jobs),'hourly_more':publisher.more,'real_messages_sent':0}
    if write:
        lines=['# Task 2 deterministic mock workflow','',json.dumps(summary,sort_keys=True),'',
               'Forty synthetic listings were run through the actual shared JobService and Poller. The existing hourly cap is preserved; deferred display counts are not policy rejections. The clock is fixed to 7 December 2026 UTC. No HTTP requests or Discord messages are sent.','',
               '| ID | Company | Title | Published experience | Location | Classification | Regions | Decision | Reasons |',
               '| --- | --- | --- | --- | --- | --- | --- | --- | --- |']
        for j in decisions:
            exp='Unknown'
            if j.published_experience_min is not None:
                exp=f'{j.published_experience_min:g}+' if j.published_experience_max is None else f'{j.published_experience_min:g}–{j.published_experience_max:g}'
            fields=[j.job_id,j.company,j.title,exp,j.location,j.match_classification.value,', '.join(j.target_regions) or 'None',
                    'Rejected' if j.match_classification==MatchClassification.REJECTED else 'Accepted',' '.join(j.match_reasons)]
            lines.append('| '+' | '.join(str(f).replace('|','\\|').replace('\n',' ') for f in fields)+' |')
        (ROOT/'docs/task2_mock_results.md').write_text('\n'.join(lines)+'\n')
    return summary


if __name__=='__main__':
    print(json.dumps(asyncio.run(demonstrate(write=True)),indent=2,sort_keys=True))
