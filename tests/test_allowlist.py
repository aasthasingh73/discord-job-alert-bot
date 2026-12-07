import asyncio
from dataclasses import replace
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

from conftest import make_job, run
from jobbot.company_registry import CareerBoard, CompanyRegistry, RegistryError
from jobbot.filters import build_query
from jobbot.http import HttpError
from jobbot.poller import Poller
from jobbot.publisher import DiscordPublisher
from jobbot.service import JobService
from jobbot.sources.base import JobSource, SourceError
from jobbot.sources.company_boards import AshbySource, GreenhouseSource, LeverSource
from jobbot.sources import build_sources
from jobbot.store import MemoryBackend, Store
from jobbot.util import utcnow
from test_company_registry import registry, STAMP

SOURCES = ['linkedin', 'instahyre', 'remoteok', 'himalayas', 'jobicy', 'weworkremotely', 'ashby', 'greenhouse', 'lever']
QUERY = build_query('software engineer', 3, 10, 'India or remote', 'any')


class Source(JobSource):
    def __init__(self, name, jobs):
        self.name = self.label = name
        self.jobs = jobs
        self.fetches = self.enriches = 0
        self.callback = None

    async def fetch(self, query, window):
        self.fetches += 1
        return self.jobs

    async def enrich(self, job):
        self.enriches += 1
        if self.callback:
            return await self.callback(job)
        return replace(job, needs_detail=False)


async def board(r, company='Amazon', source='ashby', slug='mock'):
    c = r.lookup(company)
    await r.set_board(c.company_id, CareerBoard(source, slug, 'https://example.test/careers',
                      'verified', 'test official page links board; endpoint schema validated', STAMP, True))


def fresh(source, company='Amazon', **kwargs):
    return make_job(source=source, company=company, posted_at=utcnow() - timedelta(minutes=2), **kwargs)


@pytest.mark.parametrize('source', SOURCES)
@pytest.mark.parametrize('identity,accepted', [
    ('Amazon', True), (' amazon ', True), ('Unapproved', False), ('', False),
    (None, False), ('Amazon Staffing', False), ('Amazo', False), ('AWS', False),
])
def test_exact_identity_across_every_source(source, identity, accepted):
    async def check():
        r = await registry()
        if source in {'ashby', 'greenhouse', 'lever'}:
            await board(r, source=source)
        src = Source(source, [fresh(source, identity, board_identifier='mock')])
        jobs, errors = await JobService([src], r).search(QUERY, timedelta(hours=1))
        assert bool(jobs) is accepted and not errors
        if jobs:
            assert jobs[0].company_id == r.lookup('Amazon').company_id
            assert jobs[0].company_priority == r.lookup('Amazon').original_priority
    run(check())


@pytest.mark.parametrize('source', SOURCES)
def test_alias_pause_remove_and_cached_results(source):
    async def check():
        r = await registry()
        if source in {'ashby','greenhouse','lever'}:
            await board(r, source=source)
        c = r.lookup('Amazon')
        src = Source(source, [fresh(source, 'Verified Amazon', board_identifier='mock')])
        service = JobService([src], r)
        assert (await service.search(QUERY, timedelta(hours=1)))[0] == []
        await r.add_alias(c.company_id, 'Verified Amazon', 'official evidence', STAMP)
        assert len((await service.search(QUERY, timedelta(hours=1)))[0]) == 1
        await r.pause(c.company_id)
        assert (await service.search(QUERY, timedelta(hours=1)))[0] == []
        await r.resume(c.company_id)
        assert len((await service.search(QUERY, timedelta(hours=1)))[0]) == 1
        # Force an existing fetch cache to remain eligible for reuse after removal.
        cached = list(service._cache.values())[-1]
        await r.remove(c.company_id)
        key = (source, QUERY.cache_key + f'|registry:{r.revision}', 4)
        service._cache[key] = cached
        assert (await service.collect(QUERY, timedelta(hours=1))).jobs == []
    run(check())


@pytest.mark.parametrize('source', SOURCES)
def test_enrichment_revalidation_and_failure(source):
    async def check():
        r = await registry()
        if source in {'ashby','greenhouse','lever'}:
            await board(r, source=source)
        src = Source(source, [fresh(source, needs_detail=True, board_identifier='mock')])
        service = JobService([src], r)
        async def change(job):
            return replace(job, company='Unapproved', needs_detail=False)
        src.callback = change
        assert (await service.search(QUERY, timedelta(hours=1)))[0] == []
        async def remove_then_fail(job):
            await r.remove(r.lookup('Amazon').company_id)
            raise HttpError('mock', 500, 'mock failure')
        src.callback = remove_then_fail
        assert (await service.search(QUERY, timedelta(hours=1)))[0] == []
        assert (await service.enrich([fresh(source, 'Unapproved', needs_detail=True)], QUERY, budget=2)).accepted == []
        assert src.enriches == 2
    run(check())


@pytest.mark.parametrize('source', SOURCES)
def test_inflight_removal_and_no_detail_path(source):
    async def check():
        r = await registry()
        if source in {'ashby','greenhouse','lever'}:
            await board(r, source=source)
        c = r.lookup('Amazon')
        src = Source(source, [fresh(source, needs_detail=True, board_identifier='mock'),
                              fresh(source, needs_detail=False, board_identifier='mock', job_id='no-detail')])
        service = JobService([src], r)
        started, release = asyncio.Event(), asyncio.Event()
        async def enrich(job):
            started.set(); await release.wait()
            return replace(job, needs_detail=False)
        src.callback = enrich
        search = asyncio.create_task(service.search(QUERY, timedelta(hours=1)))
        await started.wait(); await r.remove(c.company_id); release.set()
        assert (await search)[0] == []
    run(check())


def test_general_source_new_employer_without_board_and_reload():
    async def check():
        r = await registry()
        src = Source('linkedin', [fresh('linkedin', 'New Employer')])
        service = JobService([src], r)
        assert not (await service.search(QUERY, timedelta(hours=1)))[0]
        c = await r.add('New Employer', 'Watch')
        assert len((await service.search(QUERY, timedelta(hours=1)))[0]) == 1
        assert not any(c.company_id == company.company_id for name in SOURCES for company,b in r.verified_boards(name))
        await r.pause(c.company_id)
        assert not (await service.search(QUERY, timedelta(hours=1)))[0]
        await r.resume(c.company_id)
        other = CompanyRegistry(r.backend); await other.start('missing-file.json')
        assert other.lookup('New Employer')
        await r.remove(c.company_id)
        assert not (await service.search(QUERY, timedelta(hours=1)))[0]
    run(check())


def test_enrichment_failure_fallback_requires_approval():
    async def check():
        r = await registry()
        src = Source('linkedin', [fresh('linkedin', needs_detail=True)])
        async def fail(job):
            raise SourceError('linkedin', 'mock unavailable')
        src.callback = fail
        service = JobService([src], r)
        assert len((await service.search(QUERY, timedelta(hours=1)))[0]) == 1
        await r.pause(r.lookup('Amazon').company_id)
        assert not (await service.search(QUERY, timedelta(hours=1)))[0]
    run(check())


@pytest.mark.parametrize('source_class,payload', [
    (AshbySource, {'jobs':[{'id':'1','title':'Software Engineer','jobUrl':'https://example.test/1','location':'India'}]}),
    (GreenhouseSource, {'jobs':[{'id':'1','title':'Software Engineer','absolute_url':'https://example.test/1','location':{'name':'India'}}]}),
    (LeverSource, [{'id':'1','text':'Software Engineer','hostedUrl':'https://example.test/1','categories':{'location':'India'}}]),
])
def test_runtime_boards_pending_verified_conflicting_and_refresh(source_class, payload):
    async def check():
        r = await registry()
        # Remove bootstrap verified mappings so this test is independent of live coverage.
        for company in r.list_companies():
            for b in company.boards:
                await r.remove_board(company.company_id, b.source, b.board_id)
        http = type('HTTP', (), {'get_json': AsyncMock(return_value=payload)})()
        src = source_class(http, r)
        assert await src.fetch(QUERY, timedelta(hours=1)) == []
        http.get_json.assert_not_called()
        c = r.lookup('Amazon')
        await r.set_board(c.company_id, CareerBoard(src.name, 'mock'))
        assert await src.fetch(QUERY, timedelta(hours=1)) == []
        await board(r, source=src.name)
        jobs = await src.fetch(QUERY, timedelta(hours=1))
        assert len(jobs) == 1 and jobs[0].company == 'Amazon' and jobs[0].board_identifier == 'mock'
        await r.pause(c.company_id)
        assert await src.fetch(QUERY, timedelta(hours=1)) == []
        await r.resume(c.company_id)
        assert len(await src.fetch(QUERY, timedelta(hours=1))) == 1
        item = payload[0] if isinstance(payload,list) else payload['jobs'][0]
        item['company_name'] = 'Google'  # Another approved employer still conflicts with mapping.
        src._cache = None
        with pytest.raises(SourceError):
            await src.fetch(QUERY, timedelta(hours=1))
        item.pop('company_name')
        await r.remove_board(c.company_id, src.name, 'mock')
        assert await src.fetch(QUERY, timedelta(hours=1)) == []
    run(check())


def test_poller_and_discord_final_boundary():
    async def check():
        r = await registry(); store = Store(r.backend); await store.start()
        watch = await store.add_watch(guild_id=1, channel_id=10, role='software engineer',
                    yoe_min=3, yoe_max=10, location='India',workplace='any',notify_role_id=None,created_by=1)
        src = Source('linkedin', [fresh('linkedin'), fresh('linkedin','Unapproved',job_id='2')])
        service = JobService([src], r)
        publisher = type('Publisher', (), {'post_jobs': AsyncMock(return_value=True), 'post_notice': AsyncMock()})()
        poller=Poller(service,store,publisher)
        initial=src.jobs;src.jobs=[]
        assert (await poller.run_once()).posted==0
        src.jobs=initial
        assert (await poller.run_once()).posted == 1
        assert len(publisher.post_jobs.call_args.args[1]) == 1
        await r.pause(r.lookup('Amazon').company_id)
        assert (await Poller(service, store, publisher).run_once()).posted == 0
        await r.resume(r.lookup('Amazon', enabled_only=False).company_id)
        accepted = r.filter_jobs(src.jobs)
        channel = type('Channel', (), {'send': AsyncMock()})()
        client = type('Client', (), {'get_channel': lambda self, x: None})()
        async def fetch_channel(channel_id):
            await r.remove(r.lookup('Amazon').company_id)
            return channel
        client.fetch_channel = fetch_channel
        discord_publisher = DiscordPublisher(client, store, r)
        assert await discord_publisher.post_jobs(watch, accepted, 0)
        channel.send.assert_not_called()
    run(check())


def test_output_lock_orders_removal_after_send():
    async def check():
        r = await registry(); c = r.lookup('Amazon')
        async with r.output([fresh('linkedin')]) as jobs:
            assert len(jobs) == 1
            mutation = asyncio.create_task(r.remove(c.company_id))
            await asyncio.sleep(0)
            assert not mutation.done()
        await mutation
        assert not r.filter_jobs(jobs)
    run(check())


def test_all_sources_remain_registered_when_no_boards():
    async def check():
        r = await registry()
        assert {s.name for s in build_sources(None, SOURCES, r)} == set(SOURCES)
    run(check())


def test_manual_jobs_command_filters_and_rechecks_each_message():
    from types import SimpleNamespace
    from jobbot.bot import JobBot
    from jobbot.config import Settings
    from jobbot.http import HttpClient

    async def check():
        r = await registry(); store = Store(r.backend); await store.start()
        src = Source('linkedin', [fresh('linkedin'),fresh('linkedin','Unapproved',job_id='2')])
        service = JobService([src],r)
        bot = JobBot(Settings(discord_token='test'),store,service,HttpClient())
        sent = []
        async def send(*args, **kwargs):
            sent.extend(kwargs.get('embeds',[]))
        interaction = SimpleNamespace(channel_id=10,
            response=SimpleNamespace(defer=AsyncMock(),send_message=AsyncMock()),
            followup=SimpleNamespace(send=send))
        command = bot.tree.get_command('jobs')
        await command.callback(interaction,role='software engineer')
        assert len(sent) == 1 and 'Amazon' in sent[0].description
        # A multi-watch manual search can finish one query before another awaits.
        watch = await store.add_watch(guild_id=1,channel_id=10,role='software engineer',
                yoe_min=0,yoe_max=50,location='India',workplace='any',notify_role_id=None,created_by=1)
        await store.add_watch(guild_id=1,channel_id=10,role='software developer',
                yoe_min=0,yoe_max=50,location='India',workplace='any',notify_role_id=None,created_by=1)
        original = service.search; calls=0
        async def search(*args,**kwargs):
            nonlocal calls
            calls+=1
            result=await original(*args,**kwargs)
            if calls==2:
                await r.remove(r.lookup('Amazon').company_id)
            return result
        service.search=search;sent.clear()
        await command.callback(interaction)
        assert sent == []
        await bot.close()
    run(check())


def test_removing_alias_during_enrichment_rejects_old_identity():
    async def check():
        r = await registry(); c = r.lookup('Amazon')
        await r.add_alias(c.company_id,'Verified Amazon','proof',STAMP)
        src = Source('linkedin',[fresh('linkedin','Verified Amazon',needs_detail=True)])
        async def enrich(job):
            await r.remove_alias(c.company_id,'Verified Amazon')
            return replace(job,needs_detail=False)
        src.callback=enrich
        assert (await JobService([src],r).search(QUERY,timedelta(hours=1)))[0] == []
    run(check())
