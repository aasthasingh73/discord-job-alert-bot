"""Measure submitted SQL with asyncpg query loggers in disposable PostgreSQL schemas.

Only JOBBOT_TEST_DATABASE_URL ending in _test is accepted. No real source/Discord
requests. Pool reset SQL is counted separately and included in submitted statements.
"""
import asyncio
from collections import Counter
from datetime import timedelta
import json
import os
from urllib.parse import urlsplit
from uuid import uuid4
from unittest.mock import patch

import asyncpg
from jobbot.store import PostgresBackend
from task4_workloads import Harness, listing, NOW, ROOT


async def measure(name,dsn):
    schema='jobbot_benchmark_'+uuid4().hex
    control=await asyncpg.connect(dsn)
    await control.execute(f'CREATE SCHEMA "{schema}"')
    queries=[]
    original_pool=asyncpg.create_pool
    async def init(connection):connection.add_query_logger(lambda record:queries.append(record.query))
    async def pool(dsn,**kwargs):
        kwargs.update(server_settings={'search_path':schema},init=init)
        return await original_pool(dsn,**kwargs)
    backend=PostgresBackend(dsn)
    try:
        with patch('asyncpg.create_pool',pool):
            await backend.connect();h=await Harness().start(backend)
            if name!='500_existing_initial_baseline':
                for i in range(100):h.add(listing('existing-'+str(i)))
                await h.cycle(1)
            if name in {'10_new_jobs','50_new_jobs','partial_source_failure','notification_retry'}:
                count=50 if name=='50_new_jobs' else 10
                for i in range(count):h.add(listing('new-'+str(i),posted_at=NOW+timedelta(hours=1)))
            if name=='500_existing_initial_baseline':
                for i in range(500):h.add(listing('existing-'+str(i)))
            if name=='partial_source_failure':
                h.sources[2].units[1].complete=False;h.sources[2].units[1].error='mock board failure'
                h.sources[1].units[0].complete=False;h.sources[1].units[0].error='mock source failure'
            if name=='notification_retry':
                h.discord.outcomes=['429'];failed=await h.cycle(2)
                assert failed['states']['RETRYABLE']==10
            # Drain query logger callbacks before opening the measurement window.
            await asyncio.sleep(0);queries.clear()
            operations_before=backend.ops
            row=await h.cycle(3 if name=='notification_retry' else 2)
            await asyncio.sleep(0)
            captured=list(queries)
            statements=[s.strip() for q in captured for s in q.split(';') if s.strip()]
            resets=[s for s in statements if s.upper().startswith(('SELECT PG_ADVISORY_UNLOCK_ALL','CLOSE ALL','UNLISTEN','RESET ALL'))]
            controls=[s for s in statements if s.upper().startswith(('BEGIN','COMMIT','ROLLBACK'))]
            categories=Counter(s.split()[0].upper() for s in statements)
            return dict(workload=name,logical_database_operations=backend.ops-operations_before,
                driver_query_calls=len(captured),submitted_sql_statements=len(statements),
                pool_reset_statements=len(resets),transaction_control_statements=len(controls),
                statements_by_verb=dict(categories),monthly_submitted_sql_at_720_cycles=720*len(statements),
                result=row)
    finally:
        await backend.close()
        await control.execute(f'DROP SCHEMA "{schema}" CASCADE');await control.close()


async def benchmark():
    dsn=os.environ.get('JOBBOT_TEST_DATABASE_URL','')
    if not dsn or not urlsplit(dsn).path.rsplit('/',1)[-1].endswith('_test'):
        raise SystemExit('Set JOBBOT_TEST_DATABASE_URL to an explicitly isolated database ending in _test')
    rows=[]
    for name in ['no_new_jobs','10_new_jobs','50_new_jobs','500_existing_initial_baseline','partial_source_failure','notification_retry']:
        rows.append(await measure(name,dsn))
    result=dict(method='asyncpg connection query loggers; actual submitted SQL strings split at statement separators; includes transaction controls and pool reset commands; excludes startup, seed/registry setup, preparation cycles and schema cleanup',
        watches=3,approved_companies=95,cycles_per_30_day_month=720,
        provider_billed_operations='Not measured; provider-specific. No current free quota assumed.',
        rows=rows)
    (ROOT/'docs/task4_database_benchmarks.json').write_text(json.dumps(result,indent=2)+'\n')
    for row in rows:
        print(json.dumps({k:v for k,v in row.items() if k!='result'},sort_keys=True))
    return result


if __name__=='__main__':asyncio.run(benchmark())
