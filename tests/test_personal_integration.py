import asyncio
from dataclasses import replace
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

from conftest import make_job, run
from jobbot.filters import build_query, split_roles, parse_locations
from jobbot.models import MatchClassification as M, TargetRegion as R
from jobbot.service import JobService
from jobbot.sources.company_boards import parse_greenhouse
from jobbot.sources.remote_feeds import parse_himalayas, parse_jobicy, parse_remoteok, parse_wwr
from jobbot.sources.discovery import request_batch
from jobbot.sources.linkedin import LinkedInSource, build_param_sets
from jobbot.sources.instahyre import InstahyreSource
from test_allowlist import Source, board, fresh, SOURCES
from test_company_registry import registry

QUERY = build_query('software engineer',0,50,'India, London, Dublin or remote','any')


@pytest.mark.parametrize('source',SOURCES)
@pytest.mark.parametrize('title,description,location,remote,accepted',[
    ('SDE II','3–5 years of professional software engineering experience.','BLR',False,True),
    ('Staff Software Engineer','3–5 years experience.','India',False,False),
    ('Senior Software Engineer','8+ years of professional experience.','India',False,False),
    ('Software Engineer','','Remote',True,False),
    ('Software Engineer','3–5 years experience.','Worldwide',True,True),
    ('Software Engineer','3–5 years experience.','London, Ontario, Canada',False,False),
    ('Member of Technical Staff','3–5 years experience.','London, UK',False,True),
])
def test_all_sources_share_mandatory_personal_policy(source,title,description,location,remote,accepted):
    async def check():
        r=await registry()
        if source in {'ashby','greenhouse','lever'}:
            await board(r,source=source)
        src=Source(source,[fresh(source,title=title,description=description,location=location,
                                  remote=remote,board_identifier='mock')])
        service=JobService([src],r)
        jobs,_=await service.search(QUERY,timedelta(hours=1))
        assert bool(jobs) is accepted
        if accepted:
            assert jobs[0].match_classification != M.REJECTED
    run(check())


def test_policy_recalculates_after_enrichment_and_cached_responses():
    async def check():
        r=await registry()
        src=Source('linkedin',[fresh('linkedin',needs_detail=True,location='Remote',remote=True)])
        service=JobService([src],r)
        async def enrich(job):
            return replace(job,description='3–5 years of professional experience. Candidates based in India are eligible.',needs_detail=False)
        src.callback=enrich
        jobs,_=await service.search(QUERY,timedelta(hours=1))
        assert len(jobs)==1 and jobs[0].target_regions==(R.REMOTE_INDIA,)
        assert jobs[0].match_classification==M.HIGH_MATCH
        async def disqualify(job):
            return replace(job,description='8+ years of professional software engineering experience. US-only remote.',needs_detail=False)
        src.callback=disqualify
        assert not (await service.search(QUERY,timedelta(hours=1)))[0]
        assert src.fetches==1  # Cached source response cannot bypass post-detail policy.
    run(check())


def test_unknown_remote_fallback_and_no_detail_paths_fail_closed():
    async def check():
        r=await registry()
        src=Source('linkedin',[fresh('linkedin',needs_detail=True,location='Remote',remote=True)])
        service=JobService([src],r)
        result=await service.enrich(src.jobs,QUERY,budget=0)
        assert result.accepted==[]
        src.jobs=[fresh('linkedin',location='US-only',remote=True,needs_detail=False)]
        assert not (await service.search(QUERY,timedelta(hours=1)))[0]
    run(check())


def test_company_removal_inflight_still_wins():
    async def check():
        r=await registry(); started=asyncio.Event(); release=asyncio.Event()
        src=Source('linkedin',[fresh('linkedin',needs_detail=True)])
        async def enrich(job):
            started.set(); await release.wait()
            return replace(job,description='3–5 years of professional experience.',needs_detail=False)
        src.callback=enrich
        task=asyncio.create_task(JobService([src],r).search(QUERY,timedelta(hours=1)))
        await started.wait(); await r.remove(r.lookup('Amazon').company_id); release.set()
        assert not (await task)[0]
    run(check())


def test_missing_remote_locations_never_become_worldwide():
    jobs=[
        parse_remoteok([{'id':'1','position':'Software Engineer','company':'Amazon'}])[0],
        parse_jobicy({'jobs':[{'id':'1','jobTitle':'Software Engineer','companyName':'Amazon'}]})[0],
        parse_himalayas({'jobs':[{'guid':'1','title':'Software Engineer','companyName':'Amazon','locationRestrictions':[]}]})[0],
        parse_wwr('<rss><channel><item><title>Amazon: Software Engineer</title><link>https://example.test/1</link></item></channel></rss>')[0],
    ]
    from jobbot.personal_policy import evaluate_job
    for job in jobs:
        assert job.location==''
        assert evaluate_job(job).match_classification==M.REJECTED
        assert evaluate_job(job).remote_eligibility_status=='Unverified'


def test_source_restrictions_and_description_conflicts():
    from jobbot.personal_policy import evaluate_job
    job=parse_himalayas({'jobs':[{'guid':'1','title':'Software Engineer','companyName':'Amazon',
        'locationRestrictions':['India'],'description':'US-only remote. 3–5 years of professional experience.'}]})[0]
    assert job.eligible_countries==('India',)
    assert evaluate_job(job).match_classification==M.REJECTED
    assert evaluate_job(replace(job,description='3–5 years experience.')).target_regions==(R.REMOTE_INDIA,)


def test_update_time_is_not_original_posting_time():
    job=parse_greenhouse('test',{'jobs':[{'id':1,'title':'Software Engineer','absolute_url':'https://example.test/1',
                          'location':{'name':'India'},'updated_at':'2026-12-07T00:00:00Z'}]})[0]
    assert job.posted_at is None and job.updated_at is not None


def test_detail_enrichment_retains_responsibilities_and_eligibility():
    async def check():
        http=type('HTTP',(),{'get_json':AsyncMock(return_value={'workex_min':3,'workex_max':5,
            'description':'Build backend APIs. Remote India. 3–5 years of professional experience.',
            'locations':'Remote India'})})()
        source=InstahyreSource(http)
        job=fresh('instahyre',needs_detail=True,location='Work From Home',remote=True)
        one=await source.enrich(job);two=await source.enrich(job)
        assert one.description==two.description and one.location=='Remote India'
        http.get_json.assert_awaited_once()
        from jobbot.personal_policy import evaluate_job
        assert evaluate_job(one).match_classification==M.HIGH_MATCH
    run(check())


def test_query_lists_are_preserved_and_bounded_discovery_rotates():
    roles=['software engineer','backend engineer','platform engineer','member of technical staff',
           'distributed systems engineer','systems software engineer','infrastructure software engineer']
    places=['India','London','Dublin','Bangalore','Hyderabad','Pune']
    query=build_query(', '.join(roles),2,6,', '.join(places),'onsite')
    assert len(query.roles)==7 and len(query.locations)==6
    plan=build_param_sets(query,timedelta(hours=1))
    assert len(plan)==42
    source=type('Source',(),{'name':'linkedin'})()
    seen=[]
    for _ in range(11):
        batch=request_batch(source,query.cache_key,plan,4)
        assert len(batch)==4
        seen.extend(batch)
    assert all(item in seen for item in plan)


def test_deterministic_mock_workflow_uses_manual_and_hourly_policy():
    import importlib.util
    from pathlib import Path
    spec=importlib.util.spec_from_file_location('demo_personal',Path('scripts/demo_personal_matching.py'))
    demo=importlib.util.module_from_spec(spec);spec.loader.exec_module(demo)
    result=run(demo.demonstrate())
    assert result['total']==40 and result['accepted']==18 and result['rejected']==22
    assert result['manual_eligible']==result['hourly_eligible']==18
    assert result['hourly_shown']==15 and result['hourly_more']==3
    assert result['real_messages_sent']==0


def test_manual_command_obeys_mandatory_exclusions():
    from types import SimpleNamespace
    from jobbot.bot import JobBot
    from jobbot.config import Settings
    from jobbot.http import HttpClient
    from jobbot.store import Store
    async def check():
        r=await registry();store=Store(r.backend);await store.start()
        src=Source('linkedin',[
            fresh('linkedin',title='Software Engineer II',description='3–5 years of professional experience.'),
            fresh('linkedin',title='Staff Software Engineer',description='3–5 years of professional experience.',job_id='staff'),
            fresh('linkedin',title='Software Engineer',yoe_min=8,job_id='senior'),
            fresh('linkedin',location='Remote',remote=True,job_id='remote'),
        ])
        bot=JobBot(Settings(discord_token='mock'),store,JobService([src],r),HttpClient())
        send=AsyncMock()
        interaction=SimpleNamespace(channel_id=10,response=SimpleNamespace(defer=AsyncMock(),send_message=AsyncMock()),
                                    followup=SimpleNamespace(send=send))
        await bot.tree.get_command('jobs').callback(interaction,role='software engineer',yoe_min=0,yoe_max=50)
        embeds=[e for call in send.call_args_list for e in call.kwargs.get('embeds',[])]
        assert len(embeds)==1 and embeds[0].title=='Software Engineer II'
        assert 'HIGH_MATCH' in embeds[0].description
        await bot.close()
    run(check())


def test_remote_enrichment_failure_never_becomes_eligible():
    from jobbot.http import HttpError
    async def check():
        r=await registry();src=Source('linkedin',[fresh('linkedin',location='Remote',remote=True,needs_detail=True)])
        async def fail(job):
            raise HttpError('https://example.test',503,'mock failure')
        src.callback=fail
        assert not (await JobService([src],r).search(QUERY,timedelta(hours=1)))[0]
    run(check())


def test_explanatory_embed_batches_respect_character_limit():
    from jobbot.formatting import chunk_embeds, job_embed
    from jobbot.personal_policy import evaluate_job
    jobs=[evaluate_job(make_job(title='Software Engineer '+('X'*180),company='A'*80,
                      location='London, UK; '+('X'*110),description='3–5 years experience. Visa sponsorship is available.')) for _ in range(20)]
    batches=list(chunk_embeds([job_embed(j) for j in jobs]))
    assert sum(len(b) for b in batches)==20
    assert all(len(b)<=10 and sum(len(e) for e in b)<=6000 for b in batches)
