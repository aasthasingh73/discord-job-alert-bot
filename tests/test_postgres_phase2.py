"""Opt-in Phase 2 checks use the existing dedicated test DSN and isolated schema."""
import json
from pathlib import Path

from conftest import run
from jobbot.gmail_store import GmailStore
from jobbot.mapping_migration import migrate_mappings
from jobbot.company_registry import CompanyRegistry,CareerBoard
from jobbot.store import Store
from test_postgres_registry import isolated,pytestmark
from test_phase2_mapping import original_records
from test_gmail_alerts import body
from jobbot.alert_parsers import parse_alert
from datetime import datetime,timezone

MANIFEST=json.loads(Path('docs/phase2_mapping_manifest.json').read_text())


def test_pg_mapping_migration_preserves_runtime_state_and_removal_audit(monkeypatch):
    async def check(backend,schema,control):
        await backend.save_registry(original_records(),None,'bootstrap')
        registry=CompanyRegistry(backend);await registry.start('missing.json')
        imc=registry.lookup('IMC Trading');await registry.pause(imc.company_id)
        dd=registry.lookup('DoorDash');await registry.update_priority(dd.company_id,'Watch · retained')
        mapping=next(m for m in MANIFEST['mappings'] if m['company_id']==dd.company_id)
        await registry.set_board(dd.company_id,CareerBoard(**mapping['board']))
        await registry.remove_board(dd.company_id,'greenhouse','doordashindia')
        store=Store(backend);await store.start()
        watch=await store.add_watch(guild_id=1,channel_id=10,role='software engineer',yoe_min=2,yoe_max=6,location='India',workplace='any',notify_role_id=None,created_by=1)
        await store.mark_seen(10,['linkedin:existing']);await store.add_baselines([(watch.id,'linkedin')])
        before=registry.export_data()
        async with backend._pool.acquire() as conn:
            dry=await migrate_mappings(conn,MANIFEST)
            assert len(dry['changes'])==2 and not dry['applied']
            applied=await migrate_mappings(conn,MANIFEST,apply=True,expected_revision=dry['revision'])
            assert applied['applied']
            again=await migrate_mappings(conn,MANIFEST,apply=True,expected_revision=applied['revision'])
            assert not again['changes'] and not again['applied']
        await registry.reload();after=registry.export_data()
        keep=('company_id','original_priority','current_priority','priority_category','enabled')
        assert [{k:c[k] for k in keep} for c in before]==[{k:c[k] for k in keep} for c in after]
        for previous in before:
            current=next(c for c in after if c['company_id']==previous['company_id'])
            assert all(alias in current['aliases'] for alias in previous['aliases'])
        assert registry.lookup('IMC',enabled_only=False).company_id==imc.company_id
        assert registry.lookup('DoorDash India').company_id==dd.company_id
        airbnb=registry.lookup('Airbnb',enabled_only=False)
        assert not next(b for b in airbnb.boards if b.board_id=='airbnb').enabled
        assert not registry.lookup('IMC Trading',enabled_only=False).enabled
        assert not any(b.board_id=='doordashindia' for b in registry.lookup('DoorDash').boards)
        reloaded=Store(backend);await reloaded.start()
        assert reloaded.get_watch(watch.id) and reloaded.is_seen(10,'linkedin:existing') and reloaded.has_baseline(watch.id,'linkedin')
    run(isolated(check,monkeypatch))


def test_pg_gmail_restart_atomic_cursor_staging_and_versioned_ack(monkeypatch):
    async def check(backend,schema,control):
        registry=CompanyRegistry(backend);await registry.start('target_companies.json')
        job=parse_alert('naukri',[('plain',body())],registry)[0]
        store=GmailStore(backend,'synthetic-mailbox-hash')
        assert await store.load()==(None,None)
        message=dict(id='synthetic-message',provider='naukri',received_at=datetime.now(timezone.utc),state='parsed',jobs=[job])
        await store.save(None,dict(history='10'),[message])
        restarted=GmailStore(backend,'synthetic-mailbox-hash')
        assert await restarted.load()==(1,dict(history='10'))
        pending=await restarted.pending();assert len(pending['naukri'])==1
        restored=pending['naukri'][0];assert restored.ingestion_revision==1 and restored.job_id==job.job_id
        await restarted.acknowledge('naukri',[(job.job_id,2)])
        assert len((await restarted.pending())['naukri'])==1
        await restarted.acknowledge('naukri',[(job.job_id,1)])
        assert not (await restarted.pending())['naukri']
        await restarted.save(1,dict(history='11'),[message])
        assert not (await restarted.pending())['naukri']
        assert await backend._pool.fetchval('SELECT count(*) FROM jobbot_gmail_messages')==1
    run(isolated(check,monkeypatch))


def test_pg_untouched_bootstrap_can_activate_verified_candidate_only(monkeypatch):
    async def check(backend,schema,control):
        await backend.save_registry(original_records(),None,'bootstrap')
        async with backend._pool.acquire() as conn:
            dry=await migrate_mappings(conn,MANIFEST)
            assert sum(c['activates_unverified_bootstrap_candidate'] for c in dry['changes'])==1
            result=await migrate_mappings(conn,MANIFEST,apply=True,expected_revision=1)
            assert len(result['changes'])==3
            again=await migrate_mappings(conn,MANIFEST)
            assert not again['changes'] and not again['alias_changes']
        registry=CompanyRegistry(backend);await registry.start('missing.json')
        assert sum(any(b.enabled for b in c.boards) for c in registry.list_companies())==34
    run(isolated(check,monkeypatch))
