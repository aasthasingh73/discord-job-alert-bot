import asyncio,json,copy
from dataclasses import asdict
from pathlib import Path
import pytest
from conftest import make_job
from jobbot.company_registry import CompanyRegistry,new_company,RegistryError,load_bootstrap
from jobbot.company_exclusions import POLICY,is_excluded
from jobbot.registry_expansion import expansion_plan
from jobbot.store import MemoryBackend


def previous_records():
    records=json.loads(Path('target_companies.json').read_text())
    additions={r['company_id'] for r in POLICY['additions']}
    records=[c for c in records if c['company_id'] not in additions]
    for row in POLICY['excluded']:
        records.append(asdict(new_company(row['display_name'],'Watch')))
    return records


def test_expansion_has_all_14_and_removes_only_requested_three():
    before=previous_records();snapshot=copy.deepcopy(before)
    plan=expansion_plan(before,POLICY)
    assert len(plan['records'])==106 and len(plan['added'])==14
    assert {c['display_name'] for c in plan['removed']}=={'Spreetail','Barracuda Networks','YipitData'}
    assert before==snapshot
    assert not expansion_plan(plan['records'],POLICY)['added']
    assert not expansion_plan(plan['records'],POLICY)['removed']
    assert {c['display_name'] for c in plan['added']}=={'Adyen','BitGo','Binance','Datadog','PostHog','Elastic','Temporal','Fireblocks','Plaid','Robinhood','Figma','Render','Railway','WorkOS'}


def test_unrelated_priority_pause_alias_changes_and_later_removals_preserved():
    before=previous_records();company=next(c for c in before if c['display_name']=='Airbnb')
    company['enabled']=False
    after=expansion_plan(before,POLICY)['records']
    assert json.loads(json.dumps(next(c for c in after if c['company_id']==company['company_id'])))==company
    bitgo=next(c for c in after if c['display_name']=='BitGo')
    after=[c for c in after if c['company_id']!=bitgo['company_id']]
    repeated=expansion_plan(after,POLICY,[bitgo['company_id']])
    assert not repeated['added'] and len(repeated['records'])==105


@pytest.mark.parametrize('name',['Spreetail','Barracuda Networks','YipitData',' ＹｉｐｉｔＤａｔａ '])
def test_permanent_exclusions_reject_discord_add_and_discovery(name):
    async def check():
        registry=CompanyRegistry(MemoryBackend());await registry.start('target_companies.json')
        assert registry.accept(make_job(company=name)) is None
        with pytest.raises(RegistryError):await registry.add(name,'Watch')
    asyncio.run(check())


def test_all_new_companies_participate_in_general_discovery():
    async def check():
        r=CompanyRegistry(MemoryBackend());await r.start('target_companies.json')
        for c in POLICY['additions']:
            assert r.accept(make_job(source='linkedin',company=c['display_name'])) is not None
        assert r.lookup('Adyen').priority_category=='Tier 1'
        assert all(r.lookup(c['display_name']).priority_category=='Opportunistic' for c in POLICY['additions'] if c['display_name']!='Adyen')
    asyncio.run(check())


def test_excluded_aliases_cannot_reapprove_removed_employers():
    async def check():
        r=CompanyRegistry(MemoryBackend());await r.start('target_companies.json')
        with pytest.raises(RegistryError):await r.add_alias(r.lookup('Adyen').company_id,'Spreetail','Synthetic proof','2026-12-08T00:00:00+00:00')
        assert r.lookup('Spreetail') is None
    asyncio.run(check())


def test_old_seed_and_import_cannot_restore_permanent_removals(tmp_path):
    async def check():
        old=tmp_path/'old_seed.json';old.write_text(json.dumps(previous_records()))
        r=CompanyRegistry(MemoryBackend());await r.start(old)
        assert all(not is_excluded(c.company_id,c.display_name) for c in r.list_companies())
        removed=asdict(new_company('Spreetail','Watch'))
        with pytest.raises(RegistryError):await r.import_data([removed])
        restarted=CompanyRegistry(r.backend);await restarted.start(old)
        assert restarted.lookup('Spreetail',enabled_only=False) is None
    asyncio.run(check())


@pytest.mark.parametrize('provider',['naukri','cutshort'])
@pytest.mark.parametrize('company',['Spreetail','Barracuda Networks','YipitData'])
def test_gmail_parser_cannot_rediscover_permanently_removed_companies(provider,company):
    from jobbot.alert_parsers import parse_alert
    from test_gmail_alerts import body
    async def check():
        r=CompanyRegistry(MemoryBackend());await r.start('target_companies.json')
        assert not parse_alert(provider,[('plain',body(provider,company=company))],r)
    asyncio.run(check())
