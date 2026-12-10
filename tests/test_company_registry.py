import asyncio
import json
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from conftest import make_job, run
from jobbot.company_registry import (
    Alias, CareerBoard, CompanyRegistry, RegistryConflict, RegistryError,
    load_approved, load_bootstrap, new_company, normalize_company, validate_records,
)
from jobbot.store import DatabaseError, MemoryBackend, open_store

STAMP = '2026-12-07T00:00:00+00:00'
BOOTSTRAP = Path(__file__).parents[1] / 'target_companies.json'


async def registry(backend=None):
    backend = backend or MemoryBackend()
    result = CompanyRegistry(backend)
    await result.start(BOOTSTRAP)
    return result


def test_all_95_and_exact_priorities():
    async def count():
        r = await registry()
        approved = load_approved('approved_companies.json')
        assert len(r.list_companies()) == 106
        assert {c.display_name: c.original_priority for c in r.list_companies()} == {
            c.display_name: c.original_priority for c in approved}
        validate_records(json.loads(json.dumps(r.export_data())))
    run(count())


@pytest.mark.parametrize('data', [[], {}, [{'name': 'X'}], [{'name':'X','priority':'Watch'}]*95])
def test_invalid_approved(tmp_path, data):
    p = tmp_path / 'approved.json'; p.write_text(json.dumps(data))
    with pytest.raises(RegistryError):
        load_approved(p)


@pytest.mark.parametrize('content', [None, 'not-json', '[]', '{}', '[{}]'])
def test_invalid_bootstrap_fail_closed(tmp_path, content):
    p = tmp_path / 'missing.json'
    if content is not None:
        p.write_text(content)
    async def check():
        r = CompanyRegistry(MemoryBackend())
        with pytest.raises(RegistryError):
            await r.start(p)
        assert not r.ready and r.accept(make_job(company='Amazon')) is None
        assert await r.backend.load_registry() is None
    run(check())


def test_duplicates_and_alias_namespace():
    c = new_company('Test Co', 'Watch')
    with pytest.raises(RegistryError):
        validate_records([c, c])
    with pytest.raises(RegistryError):
        validate_records([c, new_company('Ｔｅｓｔ  CO', 'Watch')])
    with pytest.raises(RegistryError):
        validate_records([replace(c, aliases=(Alias('Other', 'official proof', STAMP),)),
                          new_company('Other', 'Watch')])
    with pytest.raises(RegistryError):
        Alias('Other', '', STAMP)
    assert normalize_company(' ＡＣＭＥ\t Inc. ') == 'acme inc.'
    assert normalize_company('A.B') != normalize_company('AB')


def test_runtime_updates_restart_and_intentionally_empty(tmp_path):
    async def check():
        r = await registry()
        c = await r.add('New Employer', 'Tier 2 · custom original')
        assert r.lookup('NEW EMPLOYER') == c
        assert c.boards == ()
        await r.pause(c.company_id); assert r.lookup(c.display_name) is None
        await r.resume(c.company_id); assert r.lookup(c.display_name)
        await r.update_priority(c.company_id, 'Watch · changed')
        await r.add_alias(c.company_id, 'Verified New', 'official name evidence', STAMP)
        assert r.lookup('Verified New').company_id == c.company_id
        await r.remove_alias(c.company_id, 'Verified New'); assert r.lookup('Verified New') is None
        amazon = r.lookup('Amazon')
        await r.remove(amazon.company_id)
        await r.pause(r.lookup('Google').company_id)
        restarted = CompanyRegistry(r.backend)
        await restarted.start(tmp_path / 'absent.json')  # Initialized state never needs seed again.
        assert restarted.lookup('Amazon') is None and restarted.lookup('Google') is None
        assert restarted.lookup('New Employer').effective_priority == 'Watch · changed'
        assert restarted.lookup('New Employer').original_priority == 'Tier 2 · custom original'
        rev = restarted.revision
        await restarted.start(BOOTSTRAP)
        assert restarted.revision == rev and restarted.lookup('Amazon') is None
        for company in restarted.list_companies():
            await restarted.remove(company.company_id)
        empty = CompanyRegistry(r.backend); await empty.start(BOOTSTRAP)
        assert empty.ready and empty.list_companies() == ()
        assert empty.accept(make_job(company='Amazon')) is None
        assert r.backend.registry_audit[-1]['operation'] == 'remove'
    run(check())


def test_mutation_failure_preserves_cache_and_audit():
    async def check():
        r = await registry()
        before = r.export_data(); revision = r.revision
        count = len(r.backend.registry_audit)
        r.backend.save_registry = AsyncMock(side_effect=DatabaseError('simulated rollback'))
        with pytest.raises(DatabaseError):
            await r.remove(r.lookup('Amazon').company_id)
        assert r.export_data() == before and r.revision == revision
        assert len(r.backend.registry_audit) == count
        assert r.lookup('Amazon')
    run(check())


def test_duplicate_runtime_mutations_and_concurrency():
    async def check():
        r = await registry()
        before=r.revision
        assert (await r.add('AMAZON', 'Watch')).display_name == 'Amazon'
        assert r.revision == before
        amazon = r.lookup('Amazon')
        with pytest.raises(RegistryError):
            await r.add_alias(amazon.company_id, 'Google', 'proof', STAMP)
        outcomes = await asyncio.gather(r.add('Concurrent', 'Watch'), r.add('Concurrent', 'Watch'), return_exceptions=True)
        assert all(x.company_id == outcomes[0].company_id for x in outcomes)
        assert len([c for c in r.list_companies() if c.display_name=="Concurrent"]) == 1
        other = await registry(r.backend)
        await r.update_priority(amazon.company_id, 'Secondary')
        with pytest.raises(RegistryConflict):
            await other.pause(amazon.company_id)
        await other.reload()
        assert other.lookup('Amazon').effective_priority == 'Secondary'
        assert other.lookup('Amazon').original_priority == amazon.original_priority
    run(check())


def test_import_export_and_board_management():
    async def check():
        r = await registry(); company = r.lookup('Amazon')
        baseline = r.verified_boards('ashby')
        pending = CareerBoard('ashby', 'test-amazon')
        await r.set_board(company.company_id, pending)
        assert r.verified_boards('ashby') == baseline
        with pytest.raises(RegistryError):
            CareerBoard('ashby', 'test', enabled=True)
        board = replace(pending, verification_status='verified', careers_url='https://example.test/careers',
                        evidence='official link + endpoint schema checked (test)', verified_at=STAMP, enabled=True)
        await r.set_board(company.company_id, board)
        assert len(r.verified_boards('ashby')) == len(baseline) + 1
        other = r.lookup('Google')
        with pytest.raises(RegistryError):
            await r.set_board(other.company_id, board)
        await r.remove_board(company.company_id, 'ashby', 'test-amazon')
        assert r.verified_boards('ashby') == baseline
        incoming = asdict(new_company('Imported Employer', 'Opportunistic · Original'))
        await r.import_data([incoming])
        assert r.lookup('Imported Employer')
        await r.import_data(r.export_data())
        assert len(r.list_companies()) == 107 and len(r.coverage()) == 107
    run(check())


def test_reload_failure_closes_output():
    async def check():
        r = await registry()
        r.backend.load_registry = AsyncMock(side_effect=DatabaseError('unavailable'))
        with pytest.raises(DatabaseError):
            await r.reload()
        assert r.accept(make_job(company='Amazon')) is None
    run(check())


def test_production_requires_postgres():
    with pytest.raises(DatabaseError):
        run(open_store(None))
    store = run(open_store(None, allow_memory=True))
    assert isinstance(store.backend, MemoryBackend)


def test_entirely_disabled_registry_stays_disabled():
    async def check():
        r = await registry()
        for company in r.list_companies():
            await r.pause(company.company_id)
        other = CompanyRegistry(r.backend); await other.start(BOOTSTRAP)
        assert len(other.list_companies()) == 106
        assert not any(c.enabled for c in other.list_companies())
        assert not other.filter_jobs([make_job(company='Amazon')])
    run(check())


def test_failed_first_write_never_marks_bootstrap_complete():
    async def check():
        backend = MemoryBackend()
        original = backend.save_registry
        backend.save_registry = AsyncMock(side_effect=DatabaseError('injected initialization failure'))
        r = CompanyRegistry(backend)
        with pytest.raises(DatabaseError):
            await r.start(BOOTSTRAP)
        assert not r.ready and await backend.load_registry() is None
        backend.save_registry = original
        await r.start(BOOTSTRAP)
        assert len(r.list_companies()) == 106
        assert len(backend.registry_audit) == 1
    run(check())


def test_coverage_accounts_for_exact_membership():
    approved = load_approved('approved_companies.json')
    bootstrap = load_bootstrap(BOOTSTRAP)
    assert {c.company_id for c in approved} == {c.company_id for c in bootstrap}
    from html import unescape
    report = unescape(Path('docs/company_coverage.md').read_text())
    rows = [line for line in report.splitlines() if line.startswith('| ')][2:]
    assert len(rows) == 95
    # This report is the archived Task 5 snapshot; current coverage is separate.
    current=json.loads(Path('docs/current_company_coverage.json').read_text())
    assert current['companies']==len(approved)
    assert set(current['verified_companies'])|set(current['pending_companies'])=={c.display_name for c in approved}
    # Task 5 remains a historical 25-company snapshot; current verified seed coverage is 34.
    assert len([c for c in bootstrap if any(b.enabled for b in c.boards)]) == 34
    assert len([row for row in rows if '| PENDING_RESEARCH |' in row]) == 8
    assert len([row for row in rows if '| IMPLEMENTED_UNVERIFIED |' in row]) == 10
    assert len([row for row in rows if '| CUSTOM_INTEGRATION_REQUIRED |' in row]) == 36
    assert len([row for row in rows if '| ACCESS_RESTRICTED |' in row]) == 16
    assert len([row for row in rows if '| VERIFIED_OFFICIAL_EMPTY |' in row]) == 1
    assert len([row for row in rows if '| VERIFIED_OFFICIAL |' in row]) == 24
