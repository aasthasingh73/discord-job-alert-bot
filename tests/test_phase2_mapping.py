import asyncio
import copy
from dataclasses import asdict, replace
import json
from pathlib import Path

import pytest

from jobbot.company_registry import load_bootstrap
from jobbot.mapping_migration import migrate_mappings, plan_mappings

MANIFEST=json.loads(Path('docs/phase2_mapping_manifest.json').read_text())


def test_seed_preserves_all_company_identities_and_priorities():
    from jobbot.company_registry import load_approved
    approved=load_approved('approved_companies.json')
    after=load_bootstrap('target_companies.json')
    assert len(after)==95
    assert {(c.company_id,c.display_name,c.original_priority) for c in approved}=={(c.company_id,c.display_name,c.original_priority) for c in after}
    assert sum(any(b.enabled and b.verification_status=='verified' for b in c.boards) for c in after)==28
    assert len(json.loads(Path('docs/phase2_official_research.json').read_text()))==70


def original_records():
    # Reconstruct the relevant pre-migration state without depending on Git in CI.
    records=json.loads(Path('target_companies.json').read_text())
    for row in MANIFEST['mappings']:
        c=next(c for c in records if c['company_id']==row['company_id'])
        if c['display_name']=='Airbnb':
            b=next(b for b in c['boards'] if b['board_id']=='airbnb')
            b.update(enabled=False,verification_status='pending',evidence='',verified_at=None)
        else:
            c['boards']=[b for b in c['boards'] if b['board_id']!=row['board']['board_id']]
    return records


def test_mapping_does_not_resurrect_or_override_runtime_choices():
    records=original_records()
    airbnb=next(c for c in records if c['display_name']=='Airbnb')
    airbnb['enabled']=False;airbnb['current_priority']=airbnb['original_priority']
    snapshot=copy.deepcopy(records)
    changes,skipped=plan_mappings(records,MANIFEST)
    row=next(c for c in changes if c['company_id']==airbnb['company_id'])
    assert not row['board']['enabled'] and not row['company_enabled'] and row['preserves_disabled_board']
    assert records==snapshot
    imc=next(m for m in MANIFEST['mappings'] if m['board']['board_id']=='imc')
    records=[c for c in records if c['company_id']!=imc['company_id']]
    changes,skipped=plan_mappings(records,MANIFEST)
    assert any('never resurrected' in s['reason'] and s['company_id']==imc['company_id'] for s in skipped)
    dd=next(m for m in MANIFEST['mappings'] if m['board']['board_id']=='doordashindia')
    changes,skipped=plan_mappings(records,MANIFEST,[(dd['company_id'],'greenhouse','doordashindia')])
    assert any('previously removed' in s['reason'] for s in skipped)


def test_mapping_conflicts_and_idempotency():
    records=original_records();changes,_=plan_mappings(records,MANIFEST)
    for change in changes:
        company=next(c for c in records if c['company_id']==change['company_id'])
        company['boards']=[b for b in company['boards'] if b['board_id']!=change['board_id']]+[change['board']]
    changes,skipped=plan_mappings(records,MANIFEST)
    assert not changes and len(skipped)==3
    imc=MANIFEST['mappings'][0]
    records=original_records();records[0]['boards'].append(imc['board'])
    changes,skipped=plan_mappings(records,MANIFEST)
    assert any('another runtime company' in s['reason'] for s in skipped)


class Connection:
    def __init__(self):self.records=original_records();self.writes=[];self.readonly=None;self.revision=8
    def transaction(self,readonly):self.readonly=readonly;return self
    async def __aenter__(self):return self
    async def __aexit__(self,*args):pass
    async def fetchrow(self,sql):
        if 'SELECT initialized' in sql:return dict(initialized=True,revision=self.revision)
        return dict(records=self.records)
    async def fetch(self,sql):return []
    async def execute(self,sql,*args):self.writes.append((sql,args))


def test_migration_dry_run_and_revision_guard():
    async def check():
        conn=Connection();result=await migrate_mappings(conn,MANIFEST)
        assert conn.readonly and not conn.writes and len(result['changes'])==3
        with pytest.raises(ValueError):await migrate_mappings(conn,MANIFEST,apply=True,expected_revision=7)
        assert not conn.writes
        result=await migrate_mappings(conn,MANIFEST,apply=True,expected_revision=8)
        assert result['applied'] and result['revision']==9 and not conn.readonly
        statements='\n'.join(s for s,_ in conn.writes)
        assert 'DELETE' not in statements and 'jobbot_watches' not in statements and 'notification' not in statements
        upsert=conn.writes[0][0].split('DO UPDATE SET')[1]
        assert 'enabled=CASE WHEN $10' in upsert and 'company_id=' not in upsert.split('WHERE')[0]
        assert all(args[-1] is False for sql,args in conn.writes if 'INSERT INTO jobbot_company_boards' in sql)
    asyncio.run(check())
