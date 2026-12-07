import asyncio
from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch

import pytest

from conftest import run
from jobbot.delivery import DeliveryResult
from jobbot.history_store import HistoryStore
from jobbot.job_history import canonical_url, identity_keys, HistoryPlan, compact_job, restore_job, empty_history
from jobbot.models import MatchClassification
from jobbot.poller import Poller
from jobbot.service import JobService
from jobbot.sources.base import ScanUnit, SourceBatch
from jobbot.store import Store, MemoryBackend, DatabaseError
from jobbot.util import utcnow
from test_allowlist import Source, fresh, QUERY
from test_company_registry import registry


class Publisher:
    def __init__(self):self.messages=[];self.outcomes=[];self.notices=[]
    async def deliver_group(self,watch,jobs):
        state=self.outcomes.pop(0) if self.outcomes else 'DELIVERED'
        if isinstance(state,BaseException):raise state
        if state=='DELIVERED':self.messages.extend((watch.channel_id,j.canonical_job_id) for j in jobs)
        return DeliveryResult(state,message_id=str(len(self.messages)) if state=='DELIVERED' else None)
    async def post_notice(self,channel,text):self.notices.append((channel,text))


async def setup(backend=None):
    r=await registry(backend);store=Store(r.backend);await store.start()
    watch=await store.add_watch(guild_id=1,channel_id=10,role='software engineer',yoe_min=2,yoe_max=6,
        location='India or remote',workplace='any',notify_role_id=None,created_by=1)
    source=Source('linkedin',[]);service=JobService([source],r);publisher=Publisher()
    return Poller(service,store,publisher),source,r,store,publisher,watch


async def cycle(poller,now):
    with patch('jobbot.poller.utcnow',return_value=now):return await poller.run_once()


def job(identifier='1',**kwargs):
    return fresh('linkedin',job_id=identifier,description='3–5 years of professional experience.',**kwargs)


@pytest.mark.parametrize('url,expected',[
    ('https://EXAMPLE.test/jobs/1?utm_source=x&gh_jid=42&gclid=y','https://example.test/jobs/1?gh_jid=42'),
    ('https://example.test/search?id=1&source=vacancy&ref=abc','https://example.test/search?id=1&ref=abc&source=vacancy'),
    ('https://example.test/jobs?gh_jid=42&utm_medium=x#anchor','https://example.test/jobs?gh_jid=42'),
])
def test_tracking_normalization_preserves_identity(url,expected):assert canonical_url(url)==expected


@pytest.mark.parametrize('mode,expected', [('source',1),('official',1),('requisition',1),('similar',2),('distinct_req',2),('reused_id_distinct_req',2)])
def test_strong_identity_only(mode,expected):
    async def check():
        r=await registry();a=r.accept(job('1'));b=replace(a,source='jobicy',job_id='2')
        if mode=='source':b=replace(b,source='linkedin',job_id='1')
        if mode=='official':
            a=replace(a,official_application_url='https://example.test/jobs?gh_jid=1&utm_source=x',official_application_verified=True)
            b=replace(b,official_application_url='https://example.test/jobs?gh_jid=1&utm_source=y',official_application_verified=True)
        if mode=='requisition':a=replace(a,employer_requisition_id='REQ1',employer_requisition_verified=True);b=replace(b,employer_requisition_id='REQ1',employer_requisition_verified=True)
        if mode in {'distinct_req','reused_id_distinct_req'}:a=replace(a,employer_requisition_id='REQ1',employer_requisition_verified=True);b=replace(b,employer_requisition_id='REQ2',employer_requisition_verified=True)
        if mode=='reused_id_distinct_req':b=replace(b,source=a.source,job_id=a.job_id)
        plan=HistoryPlan(empty_history(),utcnow());plan.observe(a);plan.observe(b)
        assert sum(not j['redirect_to'] for j in plan.state['jobs'].values())==expected
    run(check())


def test_baseline_later_discovery_restart_and_old_active_dedup():
    async def check():
        p,s,r,store,pub,w=await setup();now=utcnow();s.jobs=[job(str(i)) for i in range(100)]
        first=await cycle(p,now);assert first.posted==0 and first.baselined==100
        s.jobs += [job('new')]
        second=await cycle(p,now+timedelta(minutes=1));assert second.posted==1
        assert len(pub.messages)==len(set(pub.messages))==1
        restarted=Poller(p.service,store,pub)
        third=await cycle(restarted,now+timedelta(days=20))
        assert third.posted==0 and len(pub.messages)==1
        assert restarted.history.summary()['DELIVERED']==1
        assert len(restarted.history.state['observations'])==101
    run(check())


def test_failed_first_scan_and_source_isolation():
    async def check():
        p,s,r,store,pub,w=await setup();now=utcnow()
        async def broken(*args,**kwargs):return SourceBatch([ScanUnit('all',complete=False,error='failure')])
        s.fetch_result=broken
        await cycle(p,now);assert not p.history.state['baselines']
        healthy=Source('jobicy',[]);p.service.sources.append(healthy);p.service._by_name['jobicy']=healthy
        await cycle(p,now+timedelta(minutes=2))
        assert any(b['source']=='jobicy' for b in p.history.state['baselines'].values())
        assert not any(b['source']=='linkedin' for b in p.history.state['baselines'].values())
        assert store.status('linkedin').last_ok_at is None
    run(check())


def test_retry_pending_survives_restart_and_no_false_delivery():
    async def check():
        p,s,r,store,pub,w=await setup();now=utcnow();await cycle(p,now)
        s.jobs=[job('new')];pub.outcomes=['RETRYABLE']
        failed=await cycle(p,now+timedelta(minutes=1));assert failed.posted==0 and failed.retryable==1
        assert not store.is_seen(10,'linkedin:new')
        other=Poller(p.service,store,pub)
        report=await cycle(other,now+timedelta(minutes=3));assert report.posted==1
        assert len(pub.messages)==1 and other.history.summary()['DELIVERED']==1
    run(check())


def test_partial_group_delivery_overflow_and_unknown_outcome():
    async def check():
        p,s,r,store,pub,w=await setup();now=utcnow();await cycle(p,now)
        s.jobs=[job(str(i)) for i in range(22)]
        pub.outcomes=['DELIVERED','DELIVERY_UNKNOWN']
        report=await cycle(p,now+timedelta(minutes=1))
        assert report.posted>0 and report.unknown>0 and report.pending==7
        delivered=len(pub.messages)
        await cycle(p,now+timedelta(minutes=3))
        assert len(pub.messages)==delivered+7
        assert len(pub.messages)==len(set(pub.messages))
        assert p.history.summary()['DELIVERY_UNKNOWN']==report.unknown
    run(check())


def test_paused_removed_disabled_and_registry_unavailable():
    async def check():
        p,s,r,store,pub,w=await setup();now=utcnow();await cycle(p,now)
        s.jobs=[job()];pub.outcomes=['RETRYABLE'];await cycle(p,now+timedelta(minutes=1))
        await r.pause(r.lookup('Amazon').company_id)
        result=await cycle(p,now+timedelta(minutes=3));assert result.posted==0 and result.suppressed==1
        await r.resume(r.lookup('Amazon',enabled_only=False).company_id)
        r.ready=False
        revision=p.history.version
        await cycle(p,now+timedelta(minutes=4));assert p.history.version==revision and not pub.messages
    run(check())


def test_manual_search_changes_no_delivery_or_baselines():
    async def check():
        p,s,r,store,pub,w=await setup();now=utcnow();await cycle(p,now)
        import copy
        state=copy.deepcopy(store.backend._history_data)
        s.jobs=[job()];p.service._cache.clear()
        result,_=await p.service.search(QUERY,timedelta(hours=1))
        assert result and state==store.backend._history_data
    run(check())


def test_claim_recovery_concurrent_claims_and_dispatch_fencing():
    async def check():
        p,s,r,store,pub,w=await setup();now=utcnow();await cycle(p,now)
        # Persist discovery but simulate termination before the claim/delivery phase.
        original=p._deliver
        async def no_delivery(report):pass
        p._deliver=no_delivery;s.jobs=[job()];await cycle(p,now+timedelta(minutes=1));p._deliver=original
        a,b=HistoryStore(store.backend),HistoryStore(store.backend);await a.sync();await b.sync()
        claimed=await asyncio.gather(a.claim(now+timedelta(minutes=2)),b.claim(now+timedelta(minutes=2)))
        assert sum(len(rows) for rows in claimed)==1
        recovered=await a.claim(now+timedelta(minutes=10));assert len(recovered)==1
        await a.update_claims(recovered,now+timedelta(minutes=10),dispatch=True)
        assert await b.claim(now+timedelta(minutes=20))==[]
        assert b.summary()['DELIVERY_UNKNOWN']==1
    run(check())


def test_overlapping_cycles_skip_and_no_network_inside_transaction():
    async def check():
        p,s,r,store,pub,w=await setup();entered=asyncio.Event();release=asyncio.Event()
        async def fetch(*args):entered.set();await release.wait();return []
        s.fetch=fetch
        task=asyncio.create_task(p.run_once());await entered.wait()
        second=await p.run_once();assert second.skipped
        release.set();await task
    run(check())


def test_independent_board_baselines_failures_and_new_board():
    async def check():
        from test_allowlist import board
        from jobbot.sources.company_boards import AshbySource
        p,s,r,store,pub,w=await setup();await board(r,'Amazon','ashby','one');await board(r,'Google','ashby','two')
        class Http:
            failed=True
            async def get_json(self,url,**kwargs):
                if '/two' in url and self.failed:raise ValueError('partial failure')
                return {'jobs':[{'id':'existing','title':'Software Engineer II','jobUrl':url+'/existing',
                    'location':'Bangalore, India','descriptionPlain':'3–5 years of experience.'}]}
        http=Http();source=AshbySource(http,r);p.service.sources=[source];p.service._by_name={'ashby':source}
        now=utcnow();result=await cycle(p,now)
        assert result.completed and result.posted==0 and 'ashby' in result.errors
        assert 'one' in {b['board'] for b in p.history.state['baselines'].values()} and 'two' not in {b['board'] for b in p.history.state['baselines'].values()}
        assert {h['status'] for h in p.history.state['health'].values()}=={'complete','failed'}
        assert store.status('ashby').last_ok_at is None
        http.failed=False;source._cache=None
        result=await cycle(p,now+timedelta(hours=1));assert result.completed and result.posted==0
        assert {'one','two'} <= {b['board'] for b in p.history.state['baselines'].values()}
        before=set(p.history.state['baselines']);await board(r,'Microsoft','ashby','three')
        result=await cycle(p,now+timedelta(hours=2));assert result.completed and result.posted==0
        assert before < set(p.history.state['baselines'])
    run(check())


def test_independent_cadence_and_retry_after_are_persisted():
    async def check():
        from jobbot.config import Settings
        p,s,r,store,pub,w=await setup();now=utcnow()
        p.settings=Settings(discord_token='mock',source_poll_intervals={'linkedin':180})
        await cycle(p,now);assert s.fetches==1
        await cycle(p,now+timedelta(hours=1));assert s.fetches==1
        await cycle(p,now+timedelta(hours=3));assert s.fetches==2
        p.settings=None
        async def rate_limited(*args,**kwargs):return SourceBatch([ScanUnit('all',complete=False,blocked=True,retry_after=86400)])
        s.fetch_result=rate_limited
        await cycle(p,now+timedelta(hours=6));health=next(iter(p.history.state['health'].values()))
        assert health['next_eligible_at']==(now+timedelta(hours=30)).isoformat()
        assert health['last_success_at']==(now+timedelta(hours=3)).isoformat()
        assert health['rate_limited']
    run(check())


@pytest.mark.parametrize('action',['remove','disable_watch','change_region'])
def test_pending_delivery_rechecks_current_eligibility(action):
    async def check():
        p,s,r,store,pub,w=await setup();now=utcnow();await cycle(p,now)
        s.jobs=[job()];pub.outcomes=['RETRYABLE'];await cycle(p,now+timedelta(minutes=1))
        if action=='remove':await r.remove(r.lookup('Amazon').company_id)
        elif action=='disable_watch':await store.set_enabled(w.id,False)
        else:s.jobs=[replace(s.jobs[0],location='US only',remote=True,eligible_countries=('US',))]
        result=await cycle(p,now+timedelta(minutes=3));assert result.completed and result.posted==0 and result.suppressed==1
    run(check())


def test_existing_old_listing_can_gain_regional_eligibility_without_fabricated_date():
    async def check():
        p,s,r,store,pub,w=await setup();now=utcnow();old=now-timedelta(days=30)
        s.jobs=[replace(job(),posted_at=old,location='US only',remote=True,eligible_countries=('US',))]
        await cycle(p,now);assert not pub.messages
        s.jobs=[replace(s.jobs[0],location='Remote India',eligible_countries=('IN',))]
        result=await cycle(p,now+timedelta(hours=1));assert result.completed and result.posted==1
        record=next(iter(p.history.state['jobs'].values()))
        assert record['posted_at']==old.isoformat() and record['first_seen_at']==now.isoformat()
    run(check())


@pytest.mark.parametrize('outcome',['PERMANENT_FAILURE','RETRYABLE'])
def test_bounded_failure_attempts_and_no_false_delivery(outcome):
    async def check():
        p,s,r,store,pub,w=await setup();now=utcnow();await cycle(p,now)
        s.jobs=[job()];pub.outcomes=[outcome]*8
        for i in range(1,8):await cycle(p,now+timedelta(hours=i))
        n=next(iter(p.history.state['notifications'].values()))
        assert n['state']=='PERMANENT_FAILURE' and n['attempts']==(5 if outcome=='RETRYABLE' else 1)
        assert not pub.messages and not store.is_seen(10,'linkedin:1')
    run(check())


def test_persistence_failure_before_dispatch_and_after_acceptance():
    async def check():
        p,s,r,store,pub,w=await setup();now=utcnow();await cycle(p,now);s.jobs=[job()]
        flush=p.history.flush
        async def unavailable(*args,**kwargs):raise DatabaseError('simulated database failure')
        p.history.flush=unavailable
        result=await cycle(p,now+timedelta(minutes=1));assert not result.completed and not pub.messages
        p.history.flush=flush;ack=p.history.update_claims
        async def fail_ack(rows,now,**kwargs):
            if kwargs.get('state')=='DELIVERED':raise DatabaseError('ack unavailable')
            return await ack(rows,now,**kwargs)
        p.history.update_claims=fail_ack
        result=await cycle(p,now+timedelta(minutes=2));assert not result.completed and len(pub.messages)==1
        restarted=Poller(p.service,store,pub)
        result=await cycle(restarted,now+timedelta(minutes=10))
        assert result.completed and result.unknown==1 and len(pub.messages)==1
    run(check())


def test_cancel_after_dispatch_quarantines_and_releases_cycle():
    async def check():
        p,s,r,store,pub,w=await setup();now=utcnow();await cycle(p,now)
        s.jobs=[job()];pub.outcomes=[asyncio.CancelledError()]
        with pytest.raises(asyncio.CancelledError):await cycle(p,now+timedelta(minutes=1))
        assert p.history.summary()['DELIVERY_UNKNOWN']==1 and store.backend._history_owner is None
        assert (await cycle(p,now+timedelta(minutes=10))).posted==0
    run(check())


def test_legacy_tombstones_survive_seen_pruning():
    async def check():
        p,s,r,store,pub,w=await setup();now=utcnow();await store.mark_seen(10,['linkedin:old'])
        await cycle(p,now);s.jobs=[job('old')]
        result=await cycle(p,now+timedelta(minutes=1));assert result.posted==0
        assert next(iter(p.history.state['notifications'].values()))['reason']=='legacy_seen'
        await store.backend.prune_seen(now+timedelta(days=20))
        restarted=Poller(p.service,store,pub)
        assert (await cycle(restarted,now+timedelta(days=20))).posted==0
    run(check())


def test_late_identity_bridge_suppresses_pending_duplicate_and_compact_evidence_fails_closed():
    async def check():
        p,s,r,store,pub,w=await setup();now=utcnow();await cycle(p,now)
        s.jobs=[job('1')];await cycle(p,now+timedelta(minutes=1))
        a=r.accept(s.jobs[0]);b=replace(a,source='jobicy',job_id='2')
        plan=HistoryPlan(p.history.state,now);other=plan.observe(b);plan.queue(other,w)
        url='https://example.test/jobs/req1'
        plan.observe(replace(a,official_application_url=url,official_application_verified=True))
        root=plan.observe(replace(b,official_application_url=url,official_application_verified=True))
        plan.queue(root,w)
        assert sum(not j.get('redirect_to') for j in plan.state['jobs'].values())==1
        assert restore_job(compact_job(replace(a,description='3 years of experience. '*200))).delivery_evidence_uncertain
    run(check())


@pytest.mark.parametrize('adapter',['instahyre','himalayas','weworkremotely'])
def test_public_request_slices_preserve_partial_success(adapter):
    async def check():
        from jobbot.sources.instahyre import InstahyreSource
        from jobbot.sources.remote_feeds import HimalayasSource, WeWorkRemotelySource
        from jobbot.http import HttpError
        from jobbot.filters import build_query
        class Http:
            calls=0
            async def get_json(self,*args,**kwargs):
                self.calls+=1
                if self.calls==2:raise HttpError('https://example.test',503,'mock error',retry_after=120)
                return {'objects':[]} if adapter=='instahyre' else {'jobs':[]}
            async def get_text(self,*args,**kwargs):
                self.calls+=1
                if self.calls==2:raise HttpError('https://example.test',503,'mock error')
                return '<rss><channel></channel></rss>'
        cls={'instahyre':InstahyreSource,'himalayas':HimalayasSource,'weworkremotely':WeWorkRemotelySource}[adapter]
        source=cls(Http());query=build_query('software engineer or devops engineer',2,6,'India','remote')
        batch=await source.fetch_result(query,timedelta(hours=1))
        assert any(u.complete for u in batch.units) and any(not u.complete for u in batch.units)
        assert len({u.scope for u in batch.units})==len(batch.units)
    run(check())


@pytest.mark.parametrize('value,valid',[('jobicy:180',True),('not-a-source:60',False),('linkedin:0',False),('remoteok:10081',False)])
def test_independent_source_interval_configuration(monkeypatch,value,valid):
    from jobbot import config
    monkeypatch.setattr(config,'_load_dotenv',lambda:None)
    monkeypatch.setenv('DISCORD_TOKEN','mock');monkeypatch.setenv('ALLOW_MEMORY_BACKEND','1');monkeypatch.setenv('SOURCE_POLL_INTERVAL_MINUTES',value)
    if valid:assert config.Settings.from_env().source_poll_intervals=={'jobicy':180}
    else:
        with pytest.raises(SystemExit,match='SOURCE_POLL_INTERVAL_MINUTES'):config.Settings.from_env()


def test_baseline_company_addition_does_not_reset_other_companies():
    async def check():
        p,s,r,store,pub,w=await setup();now=utcnow();await cycle(p,now);before=set(p.history.state['baselines'])
        await r.add('Task Four New Company','Watch');s.jobs=[job('new-company',company='Task Four New Company'),job('existing-company-new')]
        result=await cycle(p,now+timedelta(minutes=1))
        assert result.completed and result.posted==1 and result.baselined==1
        assert before < set(p.history.state['baselines'])
        assert next(n for n in p.history.state['notifications'].values() if n['state']=='DELIVERED')
    run(check())


def test_feed_cache_does_not_bypass_cadence_in_other_regional_watches():
    async def check():
        from jobbot.config import Settings
        from jobbot.sources.base import FeedSource
        p,s,r,store,pub,w=await setup()
        settings=Settings(discord_token='mock',allow_memory_backend=True,discord_guild_id=1,
            discord_india_channel_id=10,discord_london_dublin_channel_id=20,discord_remote_channel_id=30,
            source_poll_intervals={'jobicy':180})
        # Remove the user watch; use the three managed scopes sharing a single feed cache.
        await store.remove_watch(w.id);await store.configure_regions(settings)
        class Feed(FeedSource):
            name=label='jobicy'
            calls=0
            async def load(self):self.calls+=1;return []
        feed=Feed();p=Poller(JobService([feed],r),store,pub,settings);now=utcnow()
        assert (await cycle(p,now)).completed and feed.calls==1
        assert len(p.history.state['health'])==3
        assert (await cycle(p,now+timedelta(hours=1))).completed and feed.calls==1
        feed._cache=None
        assert (await cycle(p,now+timedelta(hours=3))).completed and feed.calls==2
    run(check())


def test_verified_requisition_bridges_unqualified_source_and_official_url_without_merging_conflicts():
    async def check():
        from jobbot.job_history import deduplicate_jobs
        r=await registry();base=r.accept(job('id'))
        url='https://example.test/jobs/reused'
        a=replace(base,official_application_url=url,official_application_verified=True)
        verified=replace(a,employer_requisition_id='R1',employer_requisition_verified=True)
        copy=replace(a,source='jobicy',job_id='copy')
        plan=HistoryPlan(empty_history(),utcnow())
        first=plan.observe(a);assert plan.observe(verified)==first and plan.observe(copy)==first
        distinct=replace(verified,employer_requisition_id='R2')
        second=plan.observe(distinct);assert second!=first
        assert plan.observe(verified)==first and plan.observe(distinct)==second
        unknown=replace(copy,job_id='unknown-copy')
        assert plan.observe(unknown) not in {first,second}
        assert len(deduplicate_jobs([verified,copy]))==1
        assert len(deduplicate_jobs([verified,distinct]))==2
        assert len(deduplicate_jobs([verified,distinct,unknown]))==3
    run(check())


def test_old_dated_initial_catalogue_stays_suppressed_after_restart():
    async def check():
        p,s,r,store,pub,w=await setup();now=utcnow()
        s.jobs=[replace(job('old-existing'),posted_at=now-timedelta(days=30))]
        first=await cycle(p,now)
        assert first.completed and first.posted==0 and first.baselined==1
        restarted=Poller(p.service,store,pub)
        second=await cycle(restarted,now+timedelta(hours=1))
        assert second.completed and second.posted==0 and not pub.messages
    run(check())


def test_old_unseen_listing_after_baseline_is_not_announced_on_second_observation():
    async def check():
        p,s,r,store,pub,w=await setup();now=utcnow();await cycle(p,now)
        s.jobs=[replace(job('late-old'),posted_at=now-timedelta(days=30))]
        assert (await cycle(p,now+timedelta(hours=1))).posted==0
        assert (await cycle(p,now+timedelta(hours=2))).posted==0
        assert not pub.messages
    run(check())


def test_slow_regional_scans_renew_lease_before_next_watch(monkeypatch):
    async def check():
        p, source, registry, store, publisher, watch = await setup()
        for channel in (20, 30):
            await store.add_watch(guild_id=1, channel_id=channel, role='software engineer',
                                  yoe_min=2, yoe_max=6, location='India', workplace='any',
                                  notify_role_id=None, created_by=1)
        clock = [utcnow()]
        monkeypatch.setattr('jobbot.poller.utcnow', lambda: clock[0])
        original = p.service.collect

        async def slow_collect(*args, **kwargs):
            result = await original(*args, **kwargs)
            clock[0] += timedelta(minutes=9)
            return result

        monkeypatch.setattr(p.service, 'collect', slow_collect)
        result = await p.run_once()
        assert result.completed and not result.errors
        assert result.watches == 3
        assert p.last_completed_at == clock[0]

    run(check())
