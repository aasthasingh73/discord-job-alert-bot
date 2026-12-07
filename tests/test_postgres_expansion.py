import json
from pathlib import Path
from dataclasses import asdict
import asyncpg
import pytest
from conftest import run,make_job
from test_postgres_registry import isolated,pytestmark
from test_registry_expansion import previous_records
from jobbot.company_registry import CompanyRegistry,RegistryError
from jobbot.company_exclusions import POLICY
from jobbot.registry_expansion import migrate_expansion
from jobbot.store import Store
from jobbot.history_store import HistoryStore
from jobbot.job_history import HistoryPlan
from jobbot.util import utcnow

EMPTY=dict(version=1,mappings=[],aliases=[])


def test_pg_expansion_idempotency_exclusions_and_runtime_preservation(monkeypatch):
    async def check(backend,schema,control):
        # Simulate the older production schema before permanent exclusions existed.
        await backend._pool.execute('TRUNCATE jobbot_company_exclusions')
        await backend.save_registry(previous_records(),None,'bootstrap')
        store=Store(backend);await store.start()
        for region in ['India','London','Dublin']:
            await store.add_watch(guild_id=1,channel_id=len(store.all_watches())+10,role='software engineer',yoe_min=2,yoe_max=6,location=region,workplace='any',notify_role_id=None,created_by=1)
        await store.mark_seen(10,['linkedin:existing']);await store.add_baselines([(store.all_watches()[0].id,'linkedin')])
        # Preserve a real durable canonical history and baseline suppression.
        history=HistoryStore(backend);now=utcnow();assert await history.acquire_cycle(now)
        company=next(c for c in previous_records() if c['display_name']=='Airbnb')
        job=make_job(company='Airbnb',company_id=company['company_id'])
        plan=HistoryPlan(history.state,now);root=plan.observe(job);plan.queue(root,store.all_watches()[0],baseline=True)
        await history.flush(plan.changes,now);await history.release_cycle(now)
        before={t:await backend._pool.fetchval('SELECT jsonb_agg(to_jsonb(t)) FROM '+t+' t') for t in ['jobbot_jobs','jobbot_job_observations','jobbot_notifications','jobbot_scan_baselines','jobbot_watches','jobbot_seen','jobbot_baselines']}
        async with backend._pool.acquire() as conn:
            dry=await migrate_expansion(conn,POLICY,EMPTY)
            assert dry['after_count']==106 and len(dry['added'])==14 and len(dry['removed'])==3
            result=await migrate_expansion(conn,POLICY,EMPTY,apply=True,expected_revision=dry['revision'])
            revision=result['revision']
            again=await migrate_expansion(conn,POLICY,EMPTY,apply=True,expected_revision=revision)
            assert not again['applied'] and again['revision']==revision
        after={t:await backend._pool.fetchval('SELECT jsonb_agg(to_jsonb(t)) FROM '+t+' t') for t in before}
        assert before==after
        assert await backend._pool.fetchval('SELECT count(*) FROM jobbot_target_companies')==106
        assert await backend._pool.fetchval('SELECT count(*) FROM jobbot_company_exclusions')==3
        registry=CompanyRegistry(backend);await registry.start('missing.json')
        assert len(registry.list_companies())==106
        for excluded in POLICY['excluded']:
            assert registry.accept(make_job(company=excluded['display_name'])) is None
            with pytest.raises(RegistryError):await registry.add(excluded['display_name'],'Watch')
            async with backend._pool.acquire() as conn:
                with pytest.raises(asyncpg.CheckViolationError):
                    await conn.execute('INSERT INTO jobbot_target_companies(company_id,display_name,normalized_name,original_priority,priority_category,enabled) VALUES($1,$2,$3,$4,$5,TRUE)',excluded['company_id'],excluded['display_name'],excluded['normalized_names'][0],'Watch','Watch')
        bitgo=registry.lookup('BitGo');await registry.remove(bitgo.company_id)
        async with backend._pool.acquire() as conn:
            final=await migrate_expansion(conn,POLICY,EMPTY,apply=True,expected_revision=registry.revision)
            assert not final['added'] and final['after_count']==105
    run(isolated(check,monkeypatch))


def test_pg_full_expansion_enables_only_verified_mappings_and_preserves_runtime_preferences(monkeypatch):
    async def check(backend,schema,control):
        from jobbot.company_registry import new_company
        await backend._pool.execute('TRUNCATE jobbot_company_exclusions')
        records=[c for c in previous_records() if c['display_name']!='YipitData']
        zeta=next(c for c in records if c['display_name']=='Zeta')
        for b in zeta['boards']:b.update(verification_status='pending',enabled=False,verified_at=None,evidence='')
        proposals=json.loads(Path('docs/task5_live_integration_results.json').read_text())['verified_mapping_proposals']
        spreetail=next(c for c in records if c['display_name']=='Spreetail')
        spreetail['boards']=[next(p['board'] for p in proposals if p['company']=='Spreetail')]
        amazon=next(c for c in records if c['display_name']=='Amazon');amazon['current_priority']='Watch · owner preference';amazon['priority_category']='Watch'
        await backend.save_registry(records,None,'bootstrap')
        manifest=json.loads(Path('docs/registry_expansion_mappings.json').read_text())
        async with backend._pool.acquire() as conn:
            dry=await migrate_expansion(conn,POLICY,manifest)
            assert dry['before_count']==94 and dry['after_count']==106
            assert next(c for c in dry['mapping_changes'] if c['board_id']=='zeta')['board']['enabled'] is True
            applied=await migrate_expansion(conn,POLICY,manifest,apply=True,expected_revision=dry['revision'])
            repeated=await migrate_expansion(conn,POLICY,manifest,apply=True,expected_revision=applied['revision'])
            assert not repeated['applied'] and repeated['revision']==applied['revision']
        r=CompanyRegistry(backend);await r.start('missing.json')
        assert r.lookup('Amazon').effective_priority=='Watch · owner preference'
        assert len(r.list_companies())==106
        assert sum(any(b.enabled and b.verification_status=='verified' for b in c.boards) for c in r.list_companies())==34
        assert r.lookup('Zeta').official_poll_interval_minutes==180
        assert any(b.board_id=='zeta' and b.enabled for b in r.lookup('Zeta').boards)
        assert all(r.lookup(row['display_name']) for row in POLICY['additions'])
    run(isolated(check,monkeypatch))
