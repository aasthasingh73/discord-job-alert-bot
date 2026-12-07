"""Append/verify reviewed ATS mappings without replacing the authoritative registry."""
from dataclasses import asdict, replace
import json
from datetime import datetime

from .company_registry import CareerBoard, validate_records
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
                            activates_unverified_bootstrap_candidate=initial_candidate))
    return changes, skipped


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
        # Revision one is the untouched bootstrap, not an administrative pause.
        # After any registry operation, existing disabled candidates stay disabled.
        candidates={(c['company_id'],b['source'],b['board_id'].casefold())
            for c in bootstrap for b in c.get('boards',[]) if b.get('verification_status')=='pending' and not b.get('enabled')}
        if revision!=1:candidates=set()
        removed = {(r['company_id'], r['source'], r['board_key']) for r in await conn.fetch(REMOVED)}
        changes, skipped = plan_mappings(records, manifest, removed,candidates)
        result = dict(revision=revision, changes=changes, skipped=skipped, applied=False)
        if not apply or not changes:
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
                WHERE company_id=$1 AND NOT (metadata ? 'official_poll_interval_minutes')''',
                change['company_id'],json.dumps({'official_poll_interval_minutes':180}))
        updated = await conn.fetchrow(_REGISTRY_LOAD)
        after = json.loads(updated['records']) if isinstance(updated['records'], str) else updated['records']
        revision += 1
        await conn.execute('UPDATE jobbot_registry_state SET revision=$1 WHERE singleton=TRUE', revision)
        await conn.execute('INSERT INTO jobbot_registry_audit(revision,operation,changes) VALUES($1,$2,$3::jsonb)',
                           revision, 'merge_verified_mappings', json.dumps({'before':records,'after':after}))
        return dict(result, revision=revision, applied=True)
