import asyncio
import copy
from dataclasses import asdict,replace
from datetime import timedelta
import json
from pathlib import Path
from types import SimpleNamespace
import pytest

from conftest import run
from jobbot.company_registry import CareerBoard
from jobbot.http import BlockedError,HttpError
from jobbot.job_history import deduplicate_jobs
from jobbot.models import Job,MatchClassification
from jobbot.official_evidence import board_evidence
from jobbot.personal_policy import evaluate_job
from jobbot.poller import Poller
from jobbot.service import JobService
from jobbot.sources import build_sources
from jobbot.sources.smartrecruiters import SmartRecruitersSource,parse_posting
from jobbot.sources.company_boards import LeverSource
from jobbot.store import Store
from jobbot.util import utcnow
from test_company_registry import registry,STAMP
from test_reliable_polling import Publisher,cycle


def posting(identifier='1',*,country='in',city='Bengaluru',remote=False,details=False,title='Software Engineer II',company='Arista Networks',board='mock-arista'):
    value=dict(id=identifier,name=title,company=dict(identifier=board,name=company),
        location=dict(city=city,country=country,remote=remote),releasedDate=utcnow().isoformat(),
        refNumber='REF'+identifier,postingUrl=f'https://jobs.smartrecruiters.com/{board}/{identifier}',
        applyUrl=f'https://jobs.smartrecruiters.com/{board}/{identifier}?oga=true',active=True)
    if details:value['jobAd']=dict(sections=dict(jobDescription=dict(text='Build backend APIs and distributed software services.'),qualifications=dict(text='3–5 years of professional software engineering experience.'),additionalInformation=dict(text='Visa sponsorship is available.')))
    return value


class Http:
    def __init__(self,items=None):self.items=items or [];self.calls=[];self.failure=None;self.detail_failure=None
    async def get_json(self,url,**kwargs):
        self.calls.append((url,kwargs));params=kwargs.get('params',{})
        if params.get('destination')!='PUBLIC':raise AssertionError('must request only public postings')
        if self.failure and params.get('offset')==100:raise self.failure
        if 'offset' in params:
            offset=params['offset'];return dict(offset=offset,limit=100,totalFound=len(self.items),content=self.items[offset:offset+100])
        if self.detail_failure:raise self.detail_failure
        identifier=url.rsplit('/',1)[-1];item=next(i for i in self.items if i['id']==identifier)
        return dict(item,**{'jobAd':posting(details=True)['jobAd']})


async def source_setup(items=None,backend=None):
    r=await registry(backend);company=r.lookup('Arista Networks')
    for c,b in r.verified_boards('smartrecruiters'):await r.remove_board(c.company_id,b.source,b.board_id)
    board=CareerBoard('smartrecruiters','mock-arista','https://www.arista.com/en/careers','verified','Synthetic ownership evidence',STAMP,True)
    await r.set_board(company.company_id,board)
    http=Http(items);return SmartRecruitersSource(http,r),r,company,board,http


@pytest.mark.parametrize('country,city,remote,regions',[
 ('in','Bengaluru',False,{'INDIA'}),('gb','London',False,{'LONDON_DUBLIN'}),
 ('ie','Dublin',False,{'LONDON_DUBLIN'}),('in','India',True,{'REMOTE_INDIA'}),
 ('us','US-only remote',True,set()),('','Remote',True,set())])
def test_smart_metadata_shared_policy_and_regions(country,city,remote,regions):
    async def check():
        source,r,c,b,http=await source_setup();raw=posting(country=country,city=city,remote=remote,details=True)
        raw['updatedAt']='2026-12-07T00:00:00+00:00'
        job=parse_posting(raw,b,c);assessed=evaluate_job(job)
        assert set(assessed.target_regions)==regions and job.job_id=='1'
        assert job.employer_requisition_id=='REF1' and job.employer_requisition_verified
        assert job.posted_at.isoformat()==raw['releasedDate'] and job.updated_at.isoformat()==raw['updatedAt']
        assert job.official_application_verified and job.official_application_url.endswith('?oga=true')
        assert assessed.sponsorship_status=='Sponsorship explicitly available'
        assert assessed.published_experience_min==3 and assessed.published_experience_max==5
    run(check())


def test_smart_multiple_locations_missing_dates_and_experience():
    async def check():
        source,r,c,b,http=await source_setup();raw=posting(details=True);raw.pop('releasedDate');raw.pop('refNumber')
        raw['locations']=[dict(city='Dublin',country='ie')]
        raw['jobAd']['sections']['qualifications']['text']='Experience not specified.'
        job=parse_posting(raw,b,c);assessed=evaluate_job(job)
        assert len(job.structured_locations)==2 and job.posted_at is None and job.updated_at is None
        assert job.employer_requisition_id is None and not job.employer_requisition_verified
        assert assessed.published_experience_min is None
    run(check())


@pytest.mark.parametrize('mutation',['company','identifier','posting_url','application_url','missing_id'])
def test_smart_rejects_unowned_or_invalid_response(mutation):
    async def check():
        source,r,c,b,http=await source_setup();raw=posting(details=True)
        if mutation=='company':raw['company']['name']='Not Approved Employer'
        if mutation=='identifier':raw['company']['identifier']='another-company'
        if mutation=='posting_url':raw['postingUrl']='https://jobs.smartrecruiters.com/other/1'
        if mutation=='application_url':raw['applyUrl']='https://evil.example/application'
        if mutation=='missing_id':raw.pop('id')
        with pytest.raises(ValueError):parse_posting(raw,b,c)
    run(check())


def test_smart_pagination_details_cache_empty_and_dynamic_refresh():
    async def check():
        items=[posting(str(i)) for i in range(103)];source,r,c,b,http=await source_setup(items);source.detail_budget=200
        batch=await source.fetch_result(None,None);assert batch.units[0].complete and len(batch.jobs)==103
        assert source.detail_requests==103 and len([x for x in http.calls if 'offset' in x[1].get('params',{})])==2
        source._cache=None;await source.fetch_result(None,None)
        assert source.detail_requests==103  # Unchanged details are not downloaded again.
        await r.pause(c.company_id);assert not (await source.fetch_result(None,None)).units
        await r.resume(c.company_id);http.items=[]
        batch=await source.fetch_result(None,None);assert batch.units[0].complete and batch.jobs==[]
    run(check())


@pytest.mark.parametrize('failure',[HttpError('https://api.smartrecruiters.com',503,'synthetic'),BlockedError('https://api.smartrecruiters.com',429,'rate limited',retry_after=3600)])
def test_smart_partial_pagination_keeps_completed_portion(failure):
    async def check():
        source,r,c,b,http=await source_setup([posting(str(i),title='Sales Manager') for i in range(101)])
        http.failure=failure;batch=await source.fetch_result(None,None)
        assert not batch.units[0].complete and len(batch.jobs)==100
        assert batch.units[0].blocked==isinstance(failure,BlockedError)
        if isinstance(failure,BlockedError):assert batch.units[0].retry_after==3600
    run(check())


@pytest.mark.parametrize('mode',['detail_failure','detail_budget','invalid_schema','early_end','repeating','page_budget'])
def test_smart_incomplete_results_never_claim_complete(mode):
    async def check():
        source,r,c,b,http=await source_setup([posting('1'),posting('2')])
        if mode=='detail_failure':http.detail_failure=HttpError('https://api.smartrecruiters.com',401,'authentication required')
        elif mode=='detail_budget':source.detail_budget=1
        elif mode=='page_budget':source.max_pages=0
        else:
            async def broken(url,**kwargs):
                if mode=='invalid_schema':return {'content':[]}
                if mode=='early_end':return dict(offset=0,totalFound=2,content=[])
                return dict(offset=0,totalFound=2,content=[posting('1'),posting('1')])
            http.get_json=broken
        batch=await source.fetch_result(None,None);assert not batch.units[0].complete and batch.units[0].error
        if mode=='detail_budget':
            assert len(batch.jobs)==1
            source._cache=None;batch=await source.fetch_result(None,None)
            assert batch.units[0].complete and len(batch.jobs)==2
    run(check())


def test_new_official_adapter_baseline_policy_delivery_and_canonical_preference():
    async def check():
        source,r,c,b,http=await source_setup([posting('existing')]);store=Store(r.backend);await store.start()
        await store.add_watch(guild_id=1,channel_id=10,role='software engineer',yoe_min=2,yoe_max=6,location='India',workplace='any',notify_role_id=None,created_by=1)
        pub=Publisher();poller=Poller(JobService([source],r),store,pub);now=utcnow()
        first=await cycle(poller,now);assert first.completed and first.posted==0 and first.baselined==1
        source._cache=None;http.items += [posting('new'),posting('sales',title='Sales Manager')]
        second=await cycle(poller,now+timedelta(hours=1));assert second.completed and second.posted==1
        official=parse_posting(dict(posting('new'),jobAd=posting(details=True)['jobAd']),b,c)
        aggregator=replace(official,source='linkedin',job_id='aggregator-new',employer_requisition_id=None,employer_requisition_verified=False,official_application_url=official.url,canonical_posting_url=None)
        assert len(deduplicate_jobs([aggregator,official]))==1
        source._cache=None;assert (await cycle(Poller(poller.service,store,pub),now+timedelta(hours=2))).posted==0
        assert len(pub.messages)==1
    run(check())


@pytest.mark.parametrize('markup,source,identifier',[
 ('<a href="https://jobs.ashbyhq.com/Socure/123">Apply</a>','ashby','Socure'),
 ('<script src="https://boards.greenhouse.io/embed/job_board/js?for=towerresearchcapital"></script>','greenhouse','towerresearchcapital'),
 ('<a href="https://job-boards.eu.greenhouse.io/groww">Jobs</a>','greenhouse','groww'),
 ('<script src="https://static.smartrecruiters.com/job-widget/1.8.5/script/smart_widget.js"></script><script>widget({company_code:"AristaNetworks"})</script>','smartrecruiters','AristaNetworks'),
 ('<script>const boardToken="moloco"; const api="https://boards-api.greenhouse.io/v1/boards/";</script>','greenhouse','moloco')])
def test_explicit_published_board_ownership_extraction(markup,source,identifier):
    assert any(b['source']==source and b['board_id']==identifier for b in board_evidence(markup,'https://official.example/careers'))


def test_company_name_alone_never_invents_board_and_dry_audit_never_networks(tmp_path):
    assert board_evidence('<h1>Arista Networks Careers</h1>','https://official.example')==[]
    from jobbot.coverage_audit import audit
    result=run(audit(bootstrap=Path('target_companies.json'),research_path=tmp_path/'missing',company='Arista Networks'))
    assert not result['http_requests'] and not result['production_registry_modified'] and result['discord_messages']==0
    with pytest.raises(ValueError):run(audit(bootstrap=Path('target_companies.json'),research_path=tmp_path/'missing',company='Unapproved Company'))


def test_regional_factory_and_legacy_paginated_failures():
    async def check():
        r=await registry();factories=build_sources(SimpleNamespace(),['greenhouse','lever','smartrecruiters'],r)
        assert {source.name for source in factories}=={'greenhouse','lever','smartrecruiters'}
        class LeverHttp:
            async def get_json(self,url,**kwargs):
                if kwargs['params']['skip']:raise HttpError(url,503,'synthetic page failure')
                return [dict(id=str(i),text='Software Engineer II',hostedUrl=f'https://jobs.lever.co/demo/{i}',categories=dict(location='Bengaluru, India')) for i in range(100)]
        source=LeverSource(LeverHttp(),r)
        from jobbot.sources.base import ScanUnit
        unit=ScanUnit('demo');payload=await source.board_payload('demo',unit)
        assert len(payload)==100 and not unit.complete and unit.error
    run(check())


@pytest.mark.parametrize('action',['pause','remove'])
def test_dynamic_registry_exclusion_before_official_fetch(action):
    async def check():
        source,r,c,b,http=await source_setup([posting()])
        await getattr(r,action)(c.company_id)
        assert not (await source.fetch_result(None,None)).jobs and not http.calls
    run(check())


def test_one_bad_official_board_does_not_stop_another_and_auth_kind_is_retained():
    async def check():
        source,r,c,b,http=await source_setup([posting()])
        await r.set_board(r.lookup('Google').company_id,replace(b,board_id='broken-google'))
        original=http.get_json
        async def request(url,**kwargs):
            if 'broken-google' in url:raise HttpError(url,401,'authentication required')
            return await original(url,**kwargs)
        http.get_json=request
        batch=await source.fetch_result(None,None)
        assert len(batch.jobs)==1 and len(batch.units)==2
        assert {u.complete for u in batch.units}=={True,False}
        assert next(u for u in batch.units if not u.complete).health_kind=='authentication_required'
    run(check())


def test_explicit_verified_proposal_preserves_runtime_mutations_and_removed_companies():
    async def check():
        from jobbot.coverage_audit import apply_verified_proposals
        source,r,c,b,http=await source_setup();await r.pause(c.company_id);await r.update_priority(c.company_id,'Watch · retained')
        await r.add('Runtime User Added Company','Tier 2')
        proposal=dict(company_id=c.company_id,company=c.display_name,board=asdict(b),validation=dict(company_id=c.company_id,source=b.source,board_id=b.board_id,
            integration_status='VERIFIED_OFFICIAL_EMPTY',complete=True,jobs_fetched=0,unverified_application_urls=0,verified_at=STAMP))
        original=r.lookup('Arista Networks',enabled_only=False).original_priority
        assert await apply_verified_proposals(r,[proposal])==1
        current=r.lookup('Arista Networks',enabled_only=False)
        assert not current.enabled and current.effective_priority=='Watch · retained' and current.original_priority==original
        assert r.lookup('Runtime User Added Company') and len(r.list_companies())==107
        await r.remove(c.company_id);assert await apply_verified_proposals(r,[proposal])==0
        assert r.lookup('Arista Networks',enabled_only=False) is None
        bad=copy.deepcopy(proposal);bad['validation']['complete']=False
        # A removed company is never resurrected, even by stale proposals.
        assert await apply_verified_proposals(r,[bad])==0
    run(check())


def test_official_metadata_wins_even_when_aggregator_has_verified_application_mapping():
    async def check():
        source,r,c,b,http=await source_setup()
        official=parse_posting(posting(details=True),b,c)
        aggregator=replace(official,source='linkedin',job_id='copy',title='Software Engineer',description='Incomplete aggregator copy.')
        jobs=deduplicate_jobs([official,aggregator])
        assert len(jobs)==1 and jobs[0].source=='smartrecruiters' and jobs[0].title==official.title
    run(check())
