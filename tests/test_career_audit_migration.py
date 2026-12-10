import importlib.util
import json
from pathlib import Path
from dataclasses import asdict,replace
from jobbot.company_registry import new_company

spec=importlib.util.spec_from_file_location('career_migration',Path('scripts/migrate_career_audit.py'))
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)


def test_audit_plan_preserves_settings_merges_aliases_and_is_idempotent():
 records=json.loads(Path('target_companies.json').read_text())
 audit=json.loads(Path('docs/career_portal_audit.json').read_text())
 walmart=next(c for c in records if c['display_name']=='Walmart Global Tech')
 original=walmart['original_priority'];walmart['enabled']=False
 records.append(asdict(new_company('walmart','Tier 2')))
 result,merged=m.plan_audit(records,audit)
 assert len(result)==106 and merged
 w=next(c for c in result if c['display_name']=='Walmart Global Tech')
 assert not w['enabled'] and w['original_priority']==original and w['current_priority']=='Tier 2'
 assert any(a['name']=='Walmart' for a in w['aliases'])
 six=next(c for c in result if c['display_name']=='6sense')
 assert {'Sixth Sense','6 Sense'}<={a['name'] for a in six['aliases']}
 assert any(b['enabled'] and b['board_id']=='6sense' for b in six['boards'])
 again,merged=m.plan_audit(result,audit)
 assert again==result and merged is None
 # Existing direct board settings, including explicit disables, are never overwritten.
 six['boards'][0]['enabled']=False
 after,_=m.plan_audit(result,audit)
 assert not next(c for c in after if c['display_name']=='6sense')['boards'][0]['enabled']
