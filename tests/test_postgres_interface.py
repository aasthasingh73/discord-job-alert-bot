import json

from conftest import run
from jobbot.company_registry import CompanyRegistry
from jobbot.store import Store, PostgresBackend
from test_postgres_registry import isolated, DSN, pytestmark
from test_discord_interface import bot_fixture, settings, company_command, Interaction


def test_pg_managed_watches_survive_restart_preserve_pause_and_users(monkeypatch):
    async def check(backend,schema,control):
        store=Store(backend);await store.start()
        user=await store.add_watch(guild_id=1,channel_id=99,role='software engineer',yoe_min=3,yoe_max=5,
                location='India',workplace='any',notify_role_id=None,created_by=7)
        await store.mark_seen(99,['linkedin:legacy'])
        await store.configure_regions(settings())
        india=next(w for w in store.all_watches() if w.managed_region=='INDIA')
        ids={w.id for w in store.all_watches()}
        await store.set_enabled(india.id,False)
        reloaded=Store(backend);await reloaded.start();await reloaded.configure_regions(settings())
        assert {w.id for w in reloaded.all_watches()}==ids
        assert not reloaded.get_watch(india.id).enabled
        assert reloaded.get_watch(user.id).managed_region is None
        assert reloaded.is_seen(99,'linkedin:legacy')
        assert await backend._pool.fetchval('SELECT count(*) FROM jobbot_watches WHERE managed_region IS NOT NULL')==3
    run(isolated(check,monkeypatch))


def test_pg_actual_company_commands_confirmed_import_rollback_and_reload(monkeypatch):
    async def check(backend,schema,control):
        bot=await bot_fixture(backend=backend)
        r=bot.service.registry
        await company_command(bot,'add',name='PG Employer',priority='Watch',careers_url='https://example.test/careers')
        await company_command(bot,'priority',company='PG Employer',priority='Tier 1')
        await company_command(bot,'pause',company='PG Employer')
        await company_command(bot,'resume',company='PG Employer')
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        payload=b'[{"name":"PG Imported","priority":"Tier 2"}]'
        result=await company_command(bot,'import',attachment=SimpleNamespace(size=len(payload),read=AsyncMock(return_value=payload)))
        view=result.messages[-1]['view'];await view.confirm.callback(Interaction())
        loaded=CompanyRegistry(backend);await loaded.start('missing')
        c=loaded.lookup('PG Employer')
        assert c.original_priority=='Watch' and c.current_priority=='Tier 1' and c.pending_careers_url
        assert loaded.lookup('PG Imported')
        exported=await company_command(bot,'export');data=exported.messages[-1]['file'].fp.getvalue()
        assert len(json.loads(data))==108
        snapshot=await backend.load_registry();cache=r.export_data()
        await backend._pool.execute("""CREATE FUNCTION reject_task3() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'injected task3 audit failure'; END $$;
            CREATE TRIGGER reject_task3 BEFORE INSERT ON jobbot_registry_audit FOR EACH ROW EXECUTE FUNCTION reject_task3();""")
        result=await company_command(bot,'import',attachment=SimpleNamespace(size=len(payload),read=AsyncMock(return_value=payload)))
        await result.messages[-1]['view'].confirm.callback(Interaction())
        assert r.export_data()==cache and await backend.load_registry()==snapshot
        await backend._pool.execute('DROP TRIGGER reject_task3 ON jobbot_registry_audit')
        removal=await company_command(bot,'remove',company='PG Imported')
        assert r.lookup('PG Imported')
        await removal.messages[-1]['view'].confirm.callback(Interaction())
        await loaded.reload();assert loaded.lookup('PG Imported') is None
        operations=await backend._pool.fetch('SELECT operation FROM jobbot_registry_audit ORDER BY revision')
        assert [row['operation'] for row in operations]==['bootstrap','add','priority','pause','resume','import','remove']
        await bot.web.close()  # isolated() owns this backend/pool.
    run(isolated(check,monkeypatch))


def test_pg_legacy_mutable_priority_recovers_original_from_audit(monkeypatch):
    async def check(backend,schema,control):
        r=CompanyRegistry(backend);await r.start('target_companies.json')
        c=r.lookup('Amazon')
        await backend._pool.execute("UPDATE jobbot_target_companies SET original_priority='Secondary',priority_category='Secondary',metadata=metadata-'current_priority' WHERE company_id=$1",c.company_id)
        await r.reload()
        assert r.lookup('Amazon').original_priority==c.original_priority
        assert r.lookup('Amazon').current_priority=='Secondary'
        await r.pause(c.company_id)
        raw=await backend._pool.fetchrow('SELECT original_priority,metadata FROM jobbot_target_companies WHERE company_id=$1',c.company_id)
        assert raw['original_priority']==c.original_priority
        assert json.loads(raw['metadata'])['current_priority']=='Secondary'
    run(isolated(check,monkeypatch))
