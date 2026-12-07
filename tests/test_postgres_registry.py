"""Opt-in live tests: a dedicated test DB plus a unique disposable schema per test."""
import json
import os
from uuid import uuid4
from urllib.parse import urlsplit

import pytest

from conftest import run
from jobbot.company_registry import CompanyRegistry, RegistryConflict
from jobbot.store import DatabaseError, PostgresBackend, Store, _SCHEMA

DSN = os.environ.get('JOBBOT_TEST_DATABASE_URL')
pytestmark = pytest.mark.skipif(not DSN, reason='JOBBOT_TEST_DATABASE_URL requires an isolated test database')


async def isolated(check, monkeypatch):
    import asyncpg
    if not urlsplit(DSN).path.rsplit('/',1)[-1].endswith('_test'):
        pytest.fail('Refusing database without _test suffix')
    schema = 'jobbot_test_' + uuid4().hex
    control = await asyncpg.connect(DSN)
    await control.execute(f'CREATE SCHEMA "{schema}"')
    original = asyncpg.create_pool
    async def pool(dsn, **kwargs):
        kwargs['server_settings'] = {'search_path': schema}
        return await original(dsn, **kwargs)
    monkeypatch.setattr(asyncpg, 'create_pool', pool)
    backend = PostgresBackend(DSN)
    try:
        await backend.connect()
        await check(backend, schema, control)
    finally:
        await backend.close()
        await control.execute(f'DROP SCHEMA "{schema}" CASCADE')
        await control.close()


def test_pg_initialization_persistence_audit_and_existing_data(monkeypatch):
    async def check(backend, schema, control):
        store = Store(backend); await store.start()
        watch = await store.add_watch(guild_id=1,channel_id=10,role='software engineer',
            yoe_min=3,yoe_max=10,location='India',workplace='any',notify_role_id=None,created_by=1)
        await store.mark_seen(10,['linkedin:existing'])
        await store.add_baselines([(watch.id,'linkedin')])
        r = CompanyRegistry(backend); await r.start('target_companies.json')
        assert len(r.list_companies()) == 106
        from jobbot.company_registry import Alias, CareerBoard
        from test_company_registry import STAMP
        amazon = r.lookup('Amazon')
        await r.add_alias(amazon.company_id, 'Verified Amazon', 'test evidence', STAMP)
        await r.set_board(amazon.company_id, CareerBoard('greenhouse','test-amazon',
            'https://example.test/careers','verified','test ownership and schema evidence',STAMP,True))
        await r.update_priority(amazon.company_id, 'Watch · persisted')
        await r.pause(r.lookup('Google').company_id)
        await r.remove(r.lookup('Meta').company_id)
        await r.add('Persistent New Employer','Watch')
        other_backend = PostgresBackend(DSN); await other_backend.connect()
        try:
            other = CompanyRegistry(other_backend); await other.start('missing-bootstrap')
            assert len(other.list_companies()) == 106
            assert other.lookup('Amazon').effective_priority == 'Watch · persisted'
            assert other.lookup('Amazon').original_priority == amazon.original_priority
            assert other.lookup('Google') is None and other.lookup('Meta') is None
            assert other.lookup('Persistent New Employer')
            assert other.lookup('Verified Amazon').company_id == amazon.company_id
            assert any(c.company_id == amazon.company_id and b.board_id == 'test-amazon'
                       for c,b in other.verified_boards('greenhouse'))
            reloaded = Store(other_backend); await reloaded.start()
            assert reloaded.get_watch(watch.id) and reloaded.is_seen(10,'linkedin:existing')
            assert reloaded.has_baseline(watch.id,'linkedin')
            rows = await other_backend._pool.fetch('SELECT operation,changes FROM jobbot_registry_audit ORDER BY revision')
            assert [row['operation'] for row in rows] == ['bootstrap','add_alias','set_board','priority','pause','remove','add']
            assert json.loads(rows[-1]['changes'])['after']
            # Removing everything is a persisted empty state, never a reason to seed again.
            # Use one atomic backend replacement for an intentionally empty administrative import.
            revision = await other_backend.save_registry([], other.revision, 'test_empty')
            await other.reload(); assert other.list_companies() == ()
            await other.start('target_companies.json'); assert other.revision == revision
        finally:
            await other_backend.close()
    run(isolated(check,monkeypatch))


def test_pg_real_transaction_rollback_and_revision_conflict(monkeypatch):
    async def check(backend, schema, control):
        r = CompanyRegistry(backend); await r.start('target_companies.json')
        snapshot = r.export_data(); state = await backend.load_registry()
        before = await backend._pool.fetchval('SELECT count(*) FROM jobbot_registry_audit')
        await backend._pool.execute("""CREATE FUNCTION reject_audit() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'simulated final-statement failure'; END $$;
            CREATE TRIGGER reject_audit BEFORE INSERT ON jobbot_registry_audit
            FOR EACH ROW EXECUTE FUNCTION reject_audit();""")
        with pytest.raises(DatabaseError):
            await r.remove(r.lookup('Amazon').company_id)
        assert r.export_data() == snapshot
        assert await backend.load_registry() == state
        assert await backend._pool.fetchval('SELECT count(*) FROM jobbot_registry_audit') == before
        await backend._pool.execute('DROP TRIGGER reject_audit ON jobbot_registry_audit')
        other = CompanyRegistry(backend); await other.start('target_companies.json')
        await r.add('Writer One', 'Watch')
        with pytest.raises(RegistryConflict):
            await other.add('Writer Two', 'Watch')
        await other.reload()
        assert other.lookup('Writer One') and not other.lookup('Writer Two')
    run(isolated(check,monkeypatch))


def test_pg_additive_migration_from_original_schema(monkeypatch):
    async def check(backend, schema, control):
        # Reconstruct the original application state with no registry tables.
        await backend._pool.execute('DROP TABLE jobbot_registry_audit, jobbot_company_boards, '
                                    'jobbot_company_aliases, jobbot_target_companies, jobbot_registry_state')
        await backend._pool.execute(_SCHEMA)
        await backend._pool.execute("INSERT INTO jobbot_seen VALUES (10,'linkedin','legacy',now())")
        second = PostgresBackend(DSN)
        try:
            await second.connect()
            assert await second.load_registry() is None
            r = CompanyRegistry(second); await r.start('target_companies.json')
            assert len(r.list_companies()) == 106
            assert await second._pool.fetchval("SELECT count(*) FROM jobbot_seen WHERE job_id='legacy'") == 1
        finally:
            await second.close()
    run(isolated(check,monkeypatch))
