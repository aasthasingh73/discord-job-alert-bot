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
    assert len(after)==106
    assert {(c.company_id,c.display_name,c.original_priority) for c in approved}=={(c.company_id,c.display_name,c.original_priority) for c in after}
    assert sum(any(b.enabled and b.verification_status=='verified' for b in c.boards) for c in after)==34
    assert len(json.loads(Path('docs/phase2_official_research.json').read_text()))==70


def original_records():
    # Reconstruct the relevant pre-migration state without depending on Git in CI.
    records=json.loads(Path('target_companies.json').read_text())
    for c in records:
        c['aliases']=[a for a in c['aliases'] if not any(a['name']==row['name'] and c['company_id']==row['company_id'] for row in MANIFEST.get('aliases',[]))]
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


def test_verified_alias_plan_preserves_namespace_and_removal_choices():
    from jobbot.mapping_migration import plan_aliases
    records=original_records();changes,skipped=plan_aliases(records,MANIFEST)
    assert {a['name'] for a in changes}=={'IMC','DoorDash India'}
    row=changes[0]
    additions,skips=plan_aliases(records,MANIFEST,[(row['company_id'],row['normalized_name'])])
    assert len(additions)==1 and any('never resurrected' in r['reason'] for r in skips)
    for addition in changes:
        company=next(c for c in records if c['company_id']==addition['company_id'])
        company['aliases'].append({k:addition[k] for k in ['name','evidence','verified_at']})
    assert not plan_aliases(records,MANIFEST)[0]


def test_public_feed_names_pass_strict_runtime_mapping():
    from datetime import timedelta
    from jobbot.company_registry import CompanyRegistry
    from jobbot.store import MemoryBackend
    from jobbot.sources.company_boards import GreenhouseSource
    class Http:
        async def get_json(self,url,**kwargs):
            slug=url.split('/boards/')[1].split('/')[0]
            name={'imc':'IMC','doordashindia':'DoorDash India'}[slug]
            return {'jobs':[dict(id=1234567,title='Backend Software Engineer II',company_name=name,
                absolute_url=f'https://boards.greenhouse.io/{slug}/jobs/1234567',
                location={'name':'Bengaluru, India'},content='Required experience: 3-5 years.')],'meta':{'total':1}}
    async def check():
        registry=CompanyRegistry(MemoryBackend());await registry.start('target_companies.json')
        result=await GreenhouseSource(Http(),registry).fetch_result(None,timedelta(hours=1),board_due=lambda s,b:b in {'imc','doordashindia'})
        assert len(result.units)==2 and all(u.complete and len(u.jobs)==1 for u in result.units)
        assert {j.company for j in result.jobs}=={'IMC Trading','DoorDash'}
    asyncio.run(check())


def test_unrelated_runtime_changes_do_not_turn_unverified_candidates_into_user_pauses():
    from jobbot.mapping_migration import untouched_bootstrap_candidates
    import copy
    before=original_records();after=copy.deepcopy(before)
    after[0]['enabled']=False
    audits=[dict(operation='pause',changes={'before':before,'after':after})]
    keys=untouched_bootstrap_candidates(before,after,audits)
    airbnb=next(c for c in before if c['display_name']=='Airbnb')
    assert (airbnb['company_id'],'greenhouse','airbnb') in keys
    audits.append(dict(operation='set_board',changes={'before':after,'after':after}))
    assert not untouched_bootstrap_candidates(before,after,audits)
