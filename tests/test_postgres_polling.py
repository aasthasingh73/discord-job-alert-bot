"""Task 4 integration checks use the existing disposable schema fixture only."""
import asyncio
import json
from datetime import timedelta
import pytest
from conftest import run
from test_postgres_registry import DSN, isolated
from test_reliable_polling import setup, cycle, job
from jobbot.history_store import HistoryStore
from jobbot.job_history import HistoryPlan, HistoryConflict
from jobbot.poller import Poller
from jobbot.store import DatabaseError, PostgresBackend, Store
from jobbot.util import utcnow

pytestmark=pytest.mark.skipif(not DSN,reason='isolated JOBBOT_TEST_DATABASE_URL required')


def test_pg_durable_restart_baseline_delivery_touch_and_cross_instance_lease(monkeypatch):
    async def check(backend,schema,control):
        p,s,r,store,pub,w=await setup(backend);now=utcnow();s.jobs=[job('existing')]
        assert (await cycle(p,now)).baselined==1
        s.jobs.append(job('new'));assert (await cycle(p,now+timedelta(minutes=1))).posted==1
        restarted=Poller(p.service,store,pub)
        result=await cycle(restarted,now+timedelta(days=20))
        assert result.completed and result.posted==0 and restarted.last_completed_at
        rows=await backend._pool.fetch('SELECT record FROM jobbot_job_observations')
        assert len(rows)==2 and all(json.loads(row['record'])['last_seen_at']==(now+timedelta(days=20)).isoformat() for row in rows)
        assert all('_touch' not in json.loads(row['record']) for row in rows)
        a,b=HistoryStore(backend),HistoryStore(backend)
        assert await a.acquire_cycle(now+timedelta(days=21))
        assert not await b.acquire_cycle(now+timedelta(days=21))
        await a.release_cycle()
        assert await b.acquire_cycle(now+timedelta(days=21));await b.release_cycle()
        assert len(r.list_companies())==106 and store.get_watch(w.id)
    run(isolated(check,monkeypatch))


def test_pg_concurrent_claims_expiry_fencing_and_ambiguous_ack(monkeypatch):
    async def check(backend,schema,control):
        p,s,r,store,pub,w=await setup(backend);now=utcnow();await cycle(p,now)
        async def no_delivery(report):pass
        p._deliver=no_delivery;s.jobs=[job('new')]
        assert (await cycle(p,now+timedelta(minutes=1))).pending==1
        a,b=HistoryStore(backend),HistoryStore(backend);await a.sync();await b.sync()
        results=await asyncio.gather(a.claim(now+timedelta(minutes=2)),b.claim(now+timedelta(minutes=2)))
        assert sum(map(len,results))==1
        stale=next(rows for rows in results if rows)
        recovered=await b.claim(now+timedelta(minutes=10));assert len(recovered)==1 and recovered[0]['attempts']==1
        with pytest.raises(HistoryConflict):await a.update_claims(stale,now+timedelta(minutes=10),state='DELIVERED')
        await b.update_claims(recovered,now+timedelta(minutes=10),dispatch=True)
        assert await a.claim(now+timedelta(minutes=20))==[]
        row=await backend._pool.fetchval('SELECT record FROM jobbot_notifications')
        assert json.loads(row)['state']=='DELIVERY_UNKNOWN'
    run(isolated(check,monkeypatch))


def test_pg_history_rollback_idempotent_migration_and_legacy_retention(monkeypatch):
    async def check(backend,schema,control):
        p,s,r,store,pub,w=await setup(backend);now=utcnow()
        await store.mark_seen(10,['linkedin:legacy'])
        second=PostgresBackend(DSN);await second.connect();await second.close()
        assert await backend._pool.fetchval('SELECT count(*) FROM jobbot_legacy_deliveries')==1
        await cycle(p,now)
        await backend._pool.execute("""CREATE FUNCTION reject_notification() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'simulated transaction failure'; END $$;
            CREATE TRIGGER reject_notification BEFORE INSERT ON jobbot_notifications
            FOR EACH ROW EXECUTE FUNCTION reject_notification();""")
        s.jobs=[job('legacy')];before=p.history.version
        result=await cycle(p,now+timedelta(minutes=1));assert not result.completed and not pub.messages
        assert await backend._pool.fetchval('SELECT count(*) FROM jobbot_jobs')==0
        assert await backend._pool.fetchval('SELECT revision FROM jobbot_poll_state')==before
        await backend._pool.execute('DROP TRIGGER reject_notification ON jobbot_notifications')
        result=await cycle(p,now+timedelta(minutes=2));assert result.completed and result.posted==0
        assert next(iter(p.history.state['notifications'].values()))['reason']=='legacy_seen'
        await backend.prune_seen(now+timedelta(days=20))
        assert await backend._pool.fetchval('SELECT count(*) FROM jobbot_legacy_deliveries')==1
        assert store.get_watch(w.id) and len(r.list_companies())==106
    run(isolated(check,monkeypatch))


def test_pg_no_database_transaction_during_fetch_or_delivery_and_configuration_refresh(monkeypatch):
    async def check(backend,schema,control):
        p,s,r,store,pub,w=await setup(backend);now=utcnow()
        async def no_open_tx():
            assert await control.fetchval("SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND state='idle in transaction'")==0
        fetch=s.fetch
        async def checked_fetch(*args):await no_open_tx();return await fetch(*args)
        s.fetch=checked_fetch
        deliver=pub.deliver_group
        async def checked_deliver(*args):await no_open_tx();return await deliver(*args)
        pub.deliver_group=checked_deliver
        assert (await cycle(p,now)).completed
        s.jobs=[job('new')];assert (await cycle(p,now+timedelta(minutes=1))).posted==1
        await backend._pool.execute('UPDATE jobbot_watches SET enabled=false WHERE id=$1',w.id)
        s.jobs.append(job('newer'));result=await cycle(p,now+timedelta(minutes=2))
        assert result.completed and result.watches==0 and result.posted==0
    run(isolated(check,monkeypatch))
