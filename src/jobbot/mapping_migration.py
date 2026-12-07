"""Append/verify reviewed ATS mappings without replacing the authoritative registry."""
from dataclasses import asdict, replace
import json
from datetime import datetime

from .company_registry import Alias, CareerBoard, normalize_company, validate_records
from .store import _REGISTRY_LOAD

REMOVED = '''WITH before AS (
 SELECT a.revision,c->>'company_id' company_id,b->>'source' source,lower(b->>'board_id') board_key
 FROM jobbot_registry_audit a,
 LATERAL jsonb_array_elements(COALESCE(a.changes->'before','[]'::jsonb)) c,
 LATERAL jsonb_array_elements(COALESCE(c->'boards','[]'::jsonb)) b
), after AS (
 SELECT a.revision,c->>'company_id' company_id,b->>'source' source,lower(b->>'board_id') board_key
 FROM jobbot_registry_audit a,
 LATERAL jsonb_array_elements(COALESCE(a.changes->'after','[]'::jsonb)) c,
 LATERAL jsonb_array_elements(COALESCE(c->'boards','[]'::jsonb)) b
) SELECT DISTINCT company_id,source,board_key FROM
 (SELECT * FROM before EXCEPT SELECT * FROM after) removed'''


def validate_manifest(data):
    if data.get('version') != 1 or not isinstance(data.get('mappings'), list):
        raise ValueError('Unsupported mapping manifest')
    result, seen = [], set()
    for row in data['mappings']:
        if not isinstance(row.get('company_id'), str):
            raise ValueError('Mapping requires an existing company ID')
        board = CareerBoard(**row['board'])
        if board.source not in {'ashby', 'greenhouse', 'lever', 'smartrecruiters'}:
            raise ValueError('No implemented public adapter for mapping')
        if not board.enabled or board.verification_status != 'verified':
            raise ValueError('Manifest accepts verified mappings only')
        if not row.get('ownership_evidence') or not row.get('live_verification'):
            raise ValueError('Mapping requires ownership and live evidence')
        key = board.source, board.board_id.casefold()
        if key in seen:
            raise ValueError('Duplicate mapping in manifest')
        seen.add(key)
        result.append((row['company_id'], board))
    return result


def plan_mappings(records, manifest, removed=(), bootstrap_candidates=()):
    companies = validate_records(records, allow_empty=True)
    by_id = {c.company_id: c for c in companies}
    owners = {(b.source, b.board_id.casefold()): c.company_id for c in companies for b in c.boards}
    removed = set(removed)
    bootstrap_candidates=set(bootstrap_candidates)
    activate={row['company_id'] for row in manifest['mappings'] if row.get('activate_bootstrap_candidate') is True}
    changes, skipped = [], []
    for company_id, board in validate_manifest(manifest):
        key = board.source, board.board_id.casefold()
        public = dict(company_id=company_id, source=board.source, board_id=board.board_id)
        if company_id not in by_id:
            skipped.append(dict(public, reason='company removed or absent; never resurrected'))
            continue
        if key in owners and owners[key] != company_id:
            skipped.append(dict(public, reason='mapping owned by another runtime company'))
            continue
        old = next((b for b in by_id[company_id].boards if (b.source, b.board_id.casefold()) == key), None)
        if old is None and (company_id, *key) in removed:
            skipped.append(dict(public, reason='mapping previously removed; never resurrected'))
            continue
        initial_candidate=bool(old and old.verification_status=='pending' and not old.enabled
            and company_id in activate and (company_id,*key) in bootstrap_candidates)
        desired = replace(board, enabled=old.enabled) if old and not initial_candidate else board
        def normalized(value):
            data=asdict(value)
            if data['verified_at']:data['verified_at']=datetime.fromisoformat(data['verified_at'].replace('Z','+00:00')).isoformat()
            return data
        if old is not None and normalized(old) == normalized(desired):
            skipped.append(dict(public, reason='already applied'))
            continue
        changes.append(dict(public, board=asdict(desired), company_enabled=by_id[company_id].enabled,
                            preserves_disabled_board=bool(old and not old.enabled and not initial_candidate),
                            activates_unverified_bootstrap_candidate=initial_candidate,
                            set_initial_cadence=not any(b.enabled and b.verification_status=='verified' for b in by_id[company_id].boards)))
    return changes, skipped


def plan_aliases(records,manifest,removed=()):
    companies=validate_records(records,allow_empty=True)
    by_id={c.company_id:c for c in companies}
    owners={normalize_company(name):c.company_id for c in companies
        for name in [c.display_name,*[a.name for a in c.aliases]]}
    changes=[];skipped=[]
    for row in manifest.get('aliases',[]):
        alias=Alias(row['name'],row['evidence'],row['verified_at'])
        company_id=row['company_id'];key=normalize_company(alias.name)
        if company_id not in by_id or (company_id,key) in removed:
            skipped.append(dict(company_id=company_id,name=alias.name,reason='absent company or removed alias; never resurrected'))
        elif key in owners:
            skipped.append(dict(company_id=company_id,name=alias.name,reason='already present' if owners[key]==company_id else 'alias belongs to another company'))
        else:
            changes.append(dict(company_id=company_id,normalized_name=key,**asdict(alias)))
            owners[key]=company_id
    return changes,skipped


def untouched_bootstrap_candidates(bootstrap,current,audits):
    def boards(rows):
        result={}
        for company in rows or []:
            for raw in company.get('boards',[]):
                board=asdict(CareerBoard(**raw))
                if board['verified_at']:board['verified_at']=datetime.fromisoformat(board['verified_at'].replace('Z','+00:00')).isoformat()
                result[(company['company_id'],board['source'],board['board_id'].casefold())]=board
        return result
    initial=boards(bootstrap);present=boards(current)
    candidates={key for key,b in initial.items() if b['verification_status']=='pending' and not b['enabled'] and present.get(key)==b}
    for audit in audits:
        if audit.get('operation')=='bootstrap':continue
        if audit.get('operation') in {'set_board','remove_board','import'}:
            # These full-snapshot audit operations cannot prove which board an
            # unchanged explicit disable targeted. Preserve every such choice.
            return set()
        data=json.loads(audit['changes']) if isinstance(audit['changes'],str) else audit['changes']
        before,after=boards(data.get('before')),boards(data.get('after'))
        candidates-={key for key in candidates if before.get(key)!=after.get(key)}
    return candidates


async def migrate_mappings(conn, manifest, *, apply=False, expected_revision=None):
    async with conn.transaction(readonly=not apply):
        state = await conn.fetchrow('SELECT initialized,revision FROM jobbot_registry_state WHERE singleton=TRUE'+
                                    (' FOR UPDATE' if apply else ''))
        if not state or not state['initialized']:
            raise ValueError('Runtime registry must already exist; migration cannot bootstrap it')
        revision = state['revision']
        if apply and expected_revision != revision:
            raise ValueError('Runtime revision changed; review a fresh dry run')
        row = await conn.fetchrow(_REGISTRY_LOAD)
        records = json.loads(row['records']) if isinstance(row['records'], str) else row['records']
        bootstrap=row.get('bootstrap_records') or []
        if isinstance(bootstrap,str):bootstrap=json.loads(bootstrap)
        audits=await conn.fetch('SELECT operation,changes FROM jobbot_registry_audit ORDER BY revision')
        candidates=untouched_bootstrap_candidates(bootstrap,records,audits)
        removed = {(r['company_id'], r['source'], r['board_key']) for r in await conn.fetch(REMOVED)}
        changes, skipped = plan_mappings(records, manifest, removed,candidates)
        removed_aliases=set()
        if manifest.get('aliases'):
            for audit in audits:
                if audit['operation']=='bootstrap':continue
                data=json.loads(audit['changes']) if isinstance(audit['changes'],str) else audit['changes']
                def keys(rows):
                    return {(c['company_id'],normalize_company(a['name'])) for c in rows or [] for a in c.get('aliases',[])}
                removed_aliases.update(keys(data.get('before'))-keys(data.get('after')))
        alias_changes,alias_skipped=plan_aliases(records,manifest,removed_aliases)
        result = dict(revision=revision, changes=changes, skipped=skipped, alias_changes=alias_changes,
                      alias_skipped=alias_skipped,applied=False)
        if not apply or not (changes or alias_changes):
            return result
        for change in changes:
            b = change['board']
            await conn.execute('''INSERT INTO jobbot_company_boards
                (source,board_key,board_id,company_id,careers_url,verification_status,evidence,verified_at,enabled)
                VALUES($1,$2,$3,$4,$5,$6,$7,$8::text::timestamptz,$9)
                ON CONFLICT(source,board_key) DO UPDATE SET
                board_id=EXCLUDED.board_id,careers_url=EXCLUDED.careers_url,
                verification_status=EXCLUDED.verification_status,evidence=EXCLUDED.evidence,
                verified_at=EXCLUDED.verified_at,enabled=CASE WHEN $10 THEN EXCLUDED.enabled
                    ELSE jobbot_company_boards.enabled END
                WHERE jobbot_company_boards.company_id=EXCLUDED.company_id''',
                b['source'], b['board_id'].casefold(), b['board_id'], change['company_id'],
                b['careers_url'], b['verification_status'], b['evidence'], b['verified_at'], b['enabled'],
                change['activates_unverified_bootstrap_candidate'])
            await conn.execute('''UPDATE jobbot_target_companies SET metadata=metadata||$2::jsonb
                WHERE company_id=$1 AND (NOT (metadata ? 'official_poll_interval_minutes') OR $3)''',
                change['company_id'],json.dumps({'official_poll_interval_minutes':180}),change['set_initial_cadence'])
        for alias in alias_changes:
            await conn.execute('''INSERT INTO jobbot_company_aliases
                (normalized_name,company_id,name,canonical,evidence,verified_at)
                VALUES($1,$2,$3,FALSE,$4,$5::text::timestamptz)
                ON CONFLICT(normalized_name) DO NOTHING''',alias['normalized_name'],alias['company_id'],
                alias['name'],alias['evidence'],alias['verified_at'])
        updated = await conn.fetchrow(_REGISTRY_LOAD)
        after = json.loads(updated['records']) if isinstance(updated['records'], str) else updated['records']
        revision += 1
        await conn.execute('UPDATE jobbot_registry_state SET revision=$1 WHERE singleton=TRUE', revision)
        await conn.execute('INSERT INTO jobbot_registry_audit(revision,operation,changes) VALUES($1,$2,$3::jsonb)',
                           revision, 'merge_verified_mappings', json.dumps({'before':records,'after':after}))
        return dict(result, revision=revision, applied=True)
