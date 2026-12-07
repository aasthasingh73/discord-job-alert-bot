"""Revision-locked expansion and permanent exclusions, preserving runtime settings."""
from dataclasses import asdict
import json

from .company_registry import normalize_company,validate_records
from .company_exclusions import EXCLUSION_SCHEMA
from .mapping_migration import migrate_mappings,plan_mappings,plan_aliases,REMOVED,untouched_bootstrap_candidates
from .store import _REGISTRY_LOAD


def expansion_plan(records,policy,removed_ids=()):
    companies=validate_records(records,allow_empty=True)
    excluded_ids={r['company_id'] for r in policy['excluded']}
    excluded_names={name for r in policy['excluded'] for name in r['normalized_names']}
    removed=[c for c in companies if c.company_id in excluded_ids or c.normalized_name in excluded_names]
    retained=[c for c in companies if c not in removed]
    names={name:c.company_id for c in retained for name in [c.normalized_name,*[normalize_company(a.name) for a in c.aliases]]}
    ids={c.company_id for c in retained};added=[];skipped=[]
    for company in validate_records(policy['additions'],allow_empty=True):
        if company.company_id in excluded_ids or company.normalized_name in excluded_names:
            raise ValueError('Expansion cannot re-add a permanently excluded company')
        if company.company_id in ids or company.normalized_name in names:
            skipped.append(company.display_name);continue
        if company.company_id in removed_ids:
            skipped.append(company.display_name+' (owner removed; not resurrected)');continue
        added.append(company);retained.append(company)
        names[company.normalized_name]=company.company_id;ids.add(company.company_id)
    validate_records(retained,allow_empty=True)
    return dict(records=[asdict(c) for c in retained],removed=[asdict(c) for c in removed],
                added=[asdict(c) for c in added],preserved_existing=skipped)


def decoded(value):return json.loads(value) if isinstance(value,str) else value


async def migrate_expansion(conn,policy,manifest,*,apply=False,expected_revision=None):
    async with conn.transaction(readonly=not apply):
        state=await conn.fetchrow('SELECT initialized,revision FROM jobbot_registry_state WHERE singleton=TRUE'+(' FOR UPDATE' if apply else ''))
        if not state or not state['initialized']:raise ValueError('An initialized runtime registry is required')
        revision=state['revision']
        if apply and revision!=expected_revision:raise ValueError('Registry changed; review a fresh dry run')
        registry_row=await conn.fetchrow(_REGISTRY_LOAD)
        records=decoded(registry_row['records'])
        removed_ids=set()
        audits=await conn.fetch('SELECT operation,changes FROM jobbot_registry_audit')
        for audit in audits:
            if audit['operation']=='expand_registry_and_exclude':continue
            data=decoded(audit['changes'])
            removed_ids.update({c['company_id'] for c in data.get('before') or []}-{c['company_id'] for c in data.get('after') or []})
        plan=expansion_plan(records,policy,removed_ids)
        bootstrap=decoded(registry_row.get('bootstrap_records') or [])
        candidates=untouched_bootstrap_candidates(bootstrap,plan['records'],audits)
        removed_boards={(r['company_id'],r['source'],r['board_key']) for r in await conn.fetch(REMOVED)}
        mapping_changes,mapping_skips=plan_mappings(plan['records'],manifest,removed_boards,candidates)
        removed_aliases=set()
        for audit in audits:
            if audit['operation']=='bootstrap':continue
            data=decoded(audit['changes'])
            def keys(rows):return {(c['company_id'],normalize_company(a['name'])) for c in rows or [] for a in c.get('aliases',[])}
            removed_aliases.update(keys(data.get('before'))-keys(data.get('after')))
        aliases,alias_skips=plan_aliases(plan['records'],manifest,removed_aliases)
        result=dict(revision=revision,before_count=len(records),after_count=len(plan['records']),
            added=[c['display_name'] for c in plan['added']],removed=[c['display_name'] for c in plan['removed']],
            preserved_existing=plan['preserved_existing'],mapping_changes=mapping_changes,alias_changes=aliases,
            mapping_skips=mapping_skips,alias_skips=alias_skips,applied=False)
        if not apply:return result
        await conn.execute(EXCLUSION_SCHEMA)
        exclusion_changed=False
        for excluded in policy['excluded']:
            names=set(excluded['normalized_names'])
            affected=[c for c in plan['removed'] if c['company_id']==excluded['company_id'] or c['normalized_name'] in names]
            for company in affected:names.update(normalize_company(a['name']) for a in company['aliases'])
            for company_id in {excluded['company_id'],*[c['company_id'] for c in affected]}:
                tag=await conn.execute('''INSERT INTO jobbot_company_exclusions
                    (company_id,normalized_names,display_name,reason) VALUES($1,$2,$3,$4)
                    ON CONFLICT(company_id) DO UPDATE SET normalized_names=(
                      SELECT ARRAY(SELECT DISTINCT unnest(jobbot_company_exclusions.normalized_names||EXCLUDED.normalized_names) ORDER BY 1))
                    WHERE NOT (EXCLUDED.normalized_names <@ jobbot_company_exclusions.normalized_names)''',
                    company_id,sorted(names),excluded['display_name'],excluded['reason'])
                exclusion_changed|=tag!='INSERT 0 0'
        for company in plan['removed']:
            await conn.execute('DELETE FROM jobbot_target_companies WHERE company_id=$1',company['company_id'])
        for company in plan['added']:
            metadata={k:v for k,v in company.items() if k not in {'company_id','display_name','normalized_name','original_priority','priority_category','enabled','aliases','boards'}}
            await conn.execute('''INSERT INTO jobbot_target_companies
                (company_id,display_name,normalized_name,original_priority,priority_category,enabled,metadata)
                VALUES($1,$2,$3,$4,$5,$6,$7::jsonb)''',company['company_id'],company['display_name'],company['normalized_name'],
                company['original_priority'],company['priority_category'],company['enabled'],json.dumps(metadata))
            await conn.execute('''INSERT INTO jobbot_company_aliases
                (normalized_name,company_id,name,canonical,evidence) VALUES($1,$2,$3,TRUE,$4)''',
                company['normalized_name'],company['company_id'],company['display_name'],'Explicit owner-approved expansion')
        if plan['removed'] or plan['added'] or exclusion_changed:
            after=decoded((await conn.fetchrow(_REGISTRY_LOAD))['records']);revision+=1
            await conn.execute('UPDATE jobbot_registry_state SET revision=$1 WHERE singleton=TRUE',revision)
            await conn.execute('INSERT INTO jobbot_registry_audit(revision,operation,changes) VALUES($1,$2,$3::jsonb)',
                revision,'expand_registry_and_exclude',json.dumps(dict(before=records,after=after,permanent_exclusions=policy['excluded'])))
        mapped=await migrate_mappings(conn,manifest,apply=True,expected_revision=revision)
        return dict(result,revision=mapped['revision'],applied=bool(plan['removed'] or plan['added'] or exclusion_changed or mapped['applied']),mapping_result=mapped)
