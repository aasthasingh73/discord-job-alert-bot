import asyncio
from dataclasses import replace
from datetime import timedelta
from unittest.mock import AsyncMock,patch
import pytest
from conftest import make_job,run
from jobbot.company_registry import CompanyRegistry
from jobbot.company_exclusions import POLICY
from jobbot.sources.base import FeedSource,ScanUnit,SourceBatch
from jobbot.service import JobService
from jobbot.store import MemoryBackend
from jobbot.models import SearchQuery
from jobbot.util import utcnow


@pytest.mark.parametrize('source',['linkedin','instahyre','remoteok','himalayas','jobicy','weworkremotely'])
def test_all_additions_and_exclusions_reuse_general_source_pipeline(source):
    async def check():
        r=CompanyRegistry(MemoryBackend());await r.start('target_companies.json')
        jobs=[make_job(source=source,job_id=str(i),posted_at=utcnow(),company=c['display_name'],title='Backend Software Engineer II',description='Build backend APIs. Required 3-5 years of professional software engineering experience.') for i,c in enumerate(POLICY['additions']+POLICY['excluded'])]
        class Source:
            name=source;min_poll_interval_seconds=0;undated=False
            def supports(self,q):return True
            async def fetch_result(self,*a,**kw):return SourceBatch([ScanUnit('all',jobs)])
        service=JobService([Source()],r)
        query=SearchQuery(roles=('software engineer',),yoe_min=2,yoe_max=6,locations=('India',))
        result=await service.collect(query,timedelta(days=1),now=utcnow())
        assert {j.company for j in result.observed_jobs}=={c['display_name'] for c in POLICY['additions']}
        assert len(result.jobs)==14 and len(next(iter(service._cache.values()))[1])==14
    run(check())


def test_feed_cache_drops_unapproved_descriptions_and_refreshes_after_company_change():
    async def check():
        r=CompanyRegistry(MemoryBackend());await r.start('target_companies.json')
        class Feed(FeedSource):
            async def load(self):return [make_job(company='Adyen'),make_job(company='Unapproved company')]
        feed=Feed();feed.registry=r;feed.load=AsyncMock(side_effect=feed.load)
        assert len(await feed.fetch(None,timedelta(hours=1)))==1
        assert len(feed._cache[1])==1
        await r.pause(r.lookup('Adyen').company_id)
        assert not await feed.fetch(None,timedelta(hours=1))
        assert feed.load.await_count==2
    run(check())


def test_background_lease_renews_during_long_source_wait_and_stops_after_cycle():
    from test_reliable_polling import setup,cycle
    async def check():
        p,s,r,store,pub,w=await setup()
        original=p.history.renew;p.history.renew=AsyncMock(side_effect=original)
        async def slow(*args,**kwargs):
            await asyncio.sleep(.05)
            return SourceBatch([ScanUnit('all',[])])
        s.fetch_result=slow
        with patch('jobbot.poller.LEASE_SECONDS',.03):
            result=await cycle(p,utcnow())
        assert result.completed and p.history.renew.await_count>=3
        count=p.history.renew.await_count;await asyncio.sleep(.03)
        assert p.history.renew.await_count==count
    run(check())


def test_policy_caches_are_bounded_and_reuse_identical_published_requirements():
    from jobbot.personal_policy import published_experience,role_suitability,_published_experience,_role_suitability
    _published_experience.cache_clear();_role_suitability.cache_clear()
    j=make_job(description='3-5 years of professional software engineering experience.')
    assert published_experience(j)==published_experience(replace(j,source='other'))
    assert role_suitability(j)==role_suitability(replace(j,source='other'))
    assert _published_experience.cache_info().hits==1 and _role_suitability.cache_info().hits==1
    assert _published_experience.cache_info().maxsize==256


def test_history_decoder_shares_only_bounded_field_names():
    from jobbot.history_store import _decode_record,_HISTORY_KEYS
    first=_decode_record('{"payload":{"description":"first"},"job_id":"a"}')
    second=_decode_record('{"payload":{"description":"second"},"job_id":"b"}')
    assert first=={'payload':{'description':'first'},'job_id':'a'}
    assert second['payload']['description']=='second'
    assert next(iter(first)) is next(iter(second))
    for n in range(300):_decode_record('{"distinct_field_'+str(n)+'":1}')
    assert len(_HISTORY_KEYS)<=256


def test_source_fetches_have_bounded_concurrency():
    async def check():
        r=CompanyRegistry(MemoryBackend());await r.start('target_companies.json')
        running=peak=0
        class Source:
            min_poll_interval_seconds=0;undated=False
            def __init__(self,n):self.name=str(n)
            def supports(self,q):return True
            async def fetch_result(self,*a,**kw):
                nonlocal running,peak
                running+=1;peak=max(peak,running)
                await asyncio.sleep(.01)
                running-=1
                return SourceBatch([ScanUnit('all',[])])
        service=JobService([Source(i) for i in range(10)],r)
        await service.collect(SearchQuery(roles=("software engineer",)),timedelta(hours=1),now=utcnow())
        assert peak==2
    run(check())


def test_expired_scan_payloads_are_released_before_next_fetch():
    import time,sys,gc
    async def check():
        r=CompanyRegistry(MemoryBackend());await r.start('target_companies.json')
        service=JobService([],r)
        job=make_job(company='Adyen',description='large published description '*1000)
        key=('old','query',0)
        service._cache[key]=(time.monotonic()-1,[job],None)
        service._scan_cache[key]=[ScanUnit('all',[job])]
        service._expire_fetch_cache()
        gc.collect()
        assert sys.getrefcount(job)==2 and not service._cache and not service._scan_cache
    run(check())


def test_complete_catalogue_compacts_rejected_descriptions_in_board_cache():
    from jobbot.sources.company_boards import AshbySource
    async def check():
        r=CompanyRegistry(MemoryBackend());await r.start('target_companies.json')
        company,board=r.verified_boards('ashby')[0]
        payload={'jobs':[dict(id=str(i),title='Software Engineer II' if i<10 else 'Sales Representative',
          location='Bengaluru, India',jobUrl=f'https://jobs.ashbyhq.com/{board.board_id}/{i}',
          descriptionPlain='3–5 years of professional experience. '+('Published responsibilities. '*1000)+str(i)) for i in range(300)]}
        http=type('Http',(),{'get_json':AsyncMock(return_value=payload)})()
        r.verified_boards=lambda source:((company,board),) if source=='ashby' else ()
        source=AshbySource(http,r)
        batch=await source.fetch_result(None,None)
        assert batch.units[0].complete and len(batch.jobs)==300
        assert len(source._cache[1])==300
        assert all(len(j.description)>2400 for j in source._cache[1][:10])
        assert all(len(j.description)<=2400 for j in source._cache[1][10:])
    run(check())
