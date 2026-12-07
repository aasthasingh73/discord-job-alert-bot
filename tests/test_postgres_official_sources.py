"""Task 5 uses unique disposable PostgreSQL schemas, never the production database."""
import copy
from datetime import timedelta
import json
import pytest
from conftest import run
from test_postgres_registry import DSN,isolated
from test_reliable_polling import setup,cycle,job,Publisher
from test_official_sources import source_setup,posting
from jobbot.company_registry import CompanyRegistry
from jobbot.coverage_audit import apply_verified_proposals
from jobbot.poller import Poller
from jobbot.service import JobService
from jobbot.store import DatabaseError,Store
from jobbot.util import utcnow

pytestmark=pytest.mark.skipif(not DSN,reason='explicit isolated JOBBOT_TEST_DATABASE_URL required')


def test_pg_verified_mapping_merge_preserves_pauses_removed_companies_priorities_and_delivery_history(monkeypatch):
    async def check(backend,schema,control):
        p,s,r,store,pub,w=await setup(backend);now=utcnow();await cycle(p,now)
        s.jobs=[job('delivered-before-expansion')];assert (await cycle(p,now+timedelta(minutes=1))).posted==1
        await store.mark_seen(10,['linkedin:legacy-retained'])
        socure=r.lookup('Socure');original=socure.original_priority
        await r.pause(socure.company_id);await r.update_priority(socure.company_id,'Watch · custom retained')
        removed=r.lookup('AiPrise').company_id;await r.remove(removed);await r.add('Task Five Runtime Company','Tier 2')
        proposals=json.load(open('docs/task5_live_integration_results.json'))['verified_mapping_proposals']
        expected=sum(r.lookup(proposal['company'],enabled_only=False) is not None for proposal in proposals)
        changed=await apply_verified_proposals(r,proposals);assert changed==expected
        reloaded=CompanyRegistry(backend);await reloaded.start('not-a-seed-file')
        current=reloaded.lookup('Socure',enabled_only=False)
        assert current.original_priority==original and current.effective_priority=='Watch · custom retained' and not current.enabled
        assert reloaded.lookup('AiPrise',enabled_only=False) is None and reloaded.lookup('Task Five Runtime Company')
        assert len(reloaded.list_companies())==106
        assert reloaded.verified_boards('smartrecruiters') and any(b.board_id=='AristaNetworks' for c,b in reloaded.verified_boards('smartrecruiters'))
        assert await backend._pool.fetchval("SELECT count(*) FROM jobbot_notifications WHERE record->>'state'='DELIVERED'")==1
        assert await backend._pool.fetchval("SELECT count(*) FROM jobbot_seen WHERE job_id='legacy-retained'")==1
        assert store.get_watch(w.id)
    run(isolated(check,monkeypatch))


def test_pg_official_mapping_transaction_rolls_back_without_losing_history(monkeypatch):
    async def check(backend,schema,control):
        p,s,r,store,pub,w=await setup(backend);now=utcnow();await cycle(p,now)
        before=r.export_data();revision=r.revision
        proposal=copy.deepcopy(next(p for p in json.load(open('docs/task5_live_integration_results.json'))['verified_mapping_proposals'] if p['company']=='Arista Networks'))
        proposal['board']['evidence']+='; rollback verification fixture'
        await backend._pool.execute("""CREATE FUNCTION reject_task5_audit() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'synthetic rollback'; END $$;
            CREATE TRIGGER reject_task5_audit BEFORE INSERT ON jobbot_registry_audit
            FOR EACH ROW EXECUTE FUNCTION reject_task5_audit();""")
        with pytest.raises(DatabaseError):await apply_verified_proposals(r,[proposal])
        assert r.export_data()==before and r.revision==revision
        other=CompanyRegistry(backend);await other.start('ignored')
        assert other.export_data()==before and other.revision==revision
        assert await backend._pool.fetchval('SELECT count(*) FROM jobbot_scan_baselines')>0
    run(isolated(check,monkeypatch))


def test_pg_new_official_adapter_baseline_outbox_restart_and_canonical_identity(monkeypatch):
    async def check(backend,schema,control):
        source,r,c,b,http=await source_setup([posting('existing')],backend)
        store=Store(backend);await store.start()
        await store.add_watch(guild_id=1,channel_id=10,role='software engineer',yoe_min=2,yoe_max=6,
            location='India',workplace='any',notify_role_id=None,created_by=1)
        pub=Publisher();service=JobService([source],r);p=Poller(service,store,pub);now=utcnow()
        first=await cycle(p,now);assert first.completed and first.posted==0 and first.baselined==1
        http.items.append(posting('new'));source._cache=None
        second=await cycle(p,now+timedelta(hours=1));assert second.completed and second.posted==1
        fresh_store=Store(backend);await fresh_store.start();restarted=Poller(service,fresh_store,pub)
        source._cache=None;last=await cycle(restarted,now+timedelta(days=20))
        assert last.completed and last.posted==0 and len(pub.messages)==1
        rows=await backend._pool.fetch('SELECT record FROM jobbot_job_observations')
        assert len(rows)==2 and all(json.loads(row['record'])['source']=='smartrecruiters' for row in rows)
        assert restarted.history.summary()['DELIVERED']==1
    run(isolated(check,monkeypatch))
