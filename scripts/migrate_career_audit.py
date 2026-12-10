"""Revision/hash-guarded career audit merge; preserves watches and delivery history."""
import argparse
import asyncio
from dataclasses import asdict,replace
from datetime import datetime,timezone
import hashlib
import json
import os
from pathlib import Path

from jobbot.company_registry import Alias,CareerBoard,normalize_company,validate_records
from jobbot.config import _load_dotenv
from jobbot.store import PostgresBackend,_REGISTRY_LOAD


def plan_audit(records,audit):
 companies=list(validate_records(records));stamp=audit['checked_at']
 by_name={c.normalized_name:c for c in companies};duplicate=by_name.get('walmart');canonical=by_name.get('walmart global tech')
 merged_id=None
 if duplicate and canonical:
  if duplicate.boards or duplicate.aliases:raise ValueError('Duplicate Walmart has custom mappings: review required')
  merged_id=duplicate.company_id;companies.remove(duplicate)
  canonical=replace(canonical,enabled=canonical.enabled and duplicate.enabled,current_priority=duplicate.effective_priority,priority_category=duplicate.priority_category)
  companies=[canonical if c.company_id==canonical.company_id else c for c in companies]
 rows={v['company_id']:v for v in audit['companies']}
 result=[]
 for c in companies:
  row=rows.get(c.company_id)
  if not row:result.append(c);continue
  summary=f"2026-12-10 bounded public career audit: portal {row['portal_status']}; direct feed checks: "+('; '.join(f"{v['source']}/{v['board_id']}: "+('complete public feed verified' if v['verified'] else v.get('blocker','unavailable')) for v in row['feed_checks']) or 'no compatible feed verified')+'. See docs/career_portal_audit.json. Portal reachability and operational integration are separate.'
  c=replace(c,coverage_evidence=summary)
  if c.display_name in {'Salesforce','Walmart Global Tech','6sense'}:
   c=replace(c,careers_url=row['candidate_url'],verification_status='verified',verified_at=stamp,
             verification_evidence='Owner-supplied official career portal, live public page verified 2026-12-10; see docs/priority_ats_investigation.json.')
  wanted={'Walmart Global Tech':['Walmart'],'6sense':['Sixth Sense','6 Sense']}.get(c.display_name,[])
  aliases=list(c.aliases)
  for name in wanted:
   if normalize_company(name) not in {normalize_company(a.name) for a in aliases}:
    aliases.append(Alias(name,'Owner explicitly requested common employer alias; canonical existing company retained.',stamp))
  c=replace(c,aliases=tuple(aliases))
  if c.display_name=='6sense':
   feed=next((v for v in row['feed_checks'] if v['source']=='greenhouse' and v['board_id']=='6sense' and v['verified']),None)
   if feed is None:raise ValueError('6sense full public feed verification is required')
   if not any(b.source=='greenhouse' and b.board_id=='6sense' for b in c.boards):
    board=CareerBoard('greenhouse','6sense',c.careers_url,'verified',
      'Official OpenRoles widget data-props board=6sense and Greenhouse fallback text; public feed meta.total=38, all 38 IDs/locations/descriptions and official application URLs validated. docs/career_portal_audit.json.',stamp,True)
    c=replace(c,boards=(*c.boards,board),official_poll_interval_minutes=180,
              coverage_status='VERIFIED_OFFICIAL')
  result.append(c)
 return [asdict(c) for c in validate_records(result)],merged_id

async def main(args):
 import asyncpg
 _load_dotenv();audit=json.loads(Path(args.audit).read_text())
 conn=await asyncpg.connect(os.environ['DATABASE_URL'],timeout=20,server_settings={'default_transaction_read_only':'on'})
 try:
  row=await conn.fetchrow(_REGISTRY_LOAD);records=json.loads(row['records']) if isinstance(row['records'],str) else row['records']
  planned,merged_id=plan_audit(records,audit)
  # Never discard jobs/notifications or change existing historical company identities implicitly.
  associated=await conn.fetchval("SELECT count(*) FROM jobbot_jobs WHERE record->>'company_id'=$1",merged_id) if merged_id else 0
  if associated:raise ValueError('Duplicate employer has job history; explicit history merge required')
  counts={table:await conn.fetchval(f'SELECT count(*) FROM {table}') for table in ['jobbot_watches','jobbot_seen','jobbot_jobs','jobbot_job_observations','jobbot_notifications','jobbot_scan_baselines']}
  digest=hashlib.sha256(json.dumps(planned,sort_keys=True).encode()).hexdigest()
  report=dict(revision=row['revision'],before_count=len(records),after_count=len(planned),merged_duplicate_id=merged_id,
              new_integrations=['greenhouse/6sense'],sha256=digest,preserved_table_counts=counts,applied=False)
 finally:await conn.close()
 if args.apply:
  if args.expected_revision!=row['revision'] or args.confirm_sha256!=digest:raise ValueError('Review fresh revision/hash before applying')
  backend=PostgresBackend(os.environ['DATABASE_URL']);backend._pool=await asyncpg.create_pool(os.environ['DATABASE_URL'],min_size=1,max_size=1,timeout=20)
  try:
   lease=await backend._pool.fetchrow('SELECT owner,lease_until FROM jobbot_poll_state WHERE id=1')
   if lease and lease['owner'] and lease['lease_until'] and lease['lease_until']>datetime.now(timezone.utc):raise ValueError('Stop the production poller and wait for lease release before applying')
   revision=await backend.save_registry(planned,row['revision'],'career_audit_and_duplicate_alias_merge') if planned!=records else row['revision']
   after={table:await backend._pool.fetchval(f'SELECT count(*) FROM {table}') for table in counts}
   if after!=counts:raise ValueError('Preservation check changed; investigate before resume')
   report.update(applied=planned!=records,revision=revision,preservation_verified=True)
  finally:await backend.close()
 Path(args.report).write_text(json.dumps(report,indent=2)+'\n');print(json.dumps(report,indent=2))

if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--audit',default='docs/career_portal_audit.json');p.add_argument('--report',default='/tmp/jobbot-career-migration.json');p.add_argument('--apply',action='store_true');p.add_argument('--expected-revision',type=int);p.add_argument('--confirm-sha256')
 try:asyncio.run(main(p.parse_args()))
 except Exception as exc:raise SystemExit('Career audit migration stopped: '+type(exc).__name__+'; '+str(exc) if isinstance(exc,ValueError) else 'Career audit migration stopped; private details redacted') from None
