"""Task 5 expanded-official workload: real PostgreSQL, real adapters, mocked HTTP/Discord."""
import asyncio
from collections import Counter
from datetime import timedelta
import json
import os
from pathlib import Path
import resource
import sys
import time
import tracemalloc
from urllib.parse import urlsplit
from uuid import uuid4
from unittest.mock import patch
import asyncpg

from jobbot.store import PostgresBackend
from task4_workloads import NOW,ROOT
from task5_workloads import OfficialHarness


async def measure(name,dsn):
    schema='task5_benchmark_'+uuid4().hex;control=await asyncpg.connect(dsn)
    await control.execute(f'CREATE SCHEMA "{schema}"');queries=[];original=asyncpg.create_pool
    async def init(connection):connection.add_query_logger(lambda record:queries.append(record.query))
    async def pool(dsn,**kwargs):
        kwargs.update(server_settings={'search_path':schema},init=init);return await original(dsn,**kwargs)
    async def storage():
        return int(await control.fetchval("SELECT COALESCE(sum(pg_total_relation_size(c.oid)),0) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=$1 AND c.relkind='r'",schema))
    backend=PostgresBackend(dsn)
    try:
        with patch('asyncpg.create_pool',pool):
            await backend.connect();total=500 if name=='initial_500_baseline' else 2000 if name=='unchanged_2000_listings' else 120
            h=await OfficialHarness().start(backend,total=total)
            if name!='initial_500_baseline':
                await h.cycle(1)
                # Required detail budgets can need a later successful scan before baseline completion.
                if name=='unchanged_2000_listings':h.expire_catalogue_cache();await h.cycle(2)
            if name in {'several_new_matches','partial_provider_failure','notification_retry'}:
                for i in range(10):h.transport.add(h.keys[i],f'new-{i}',region=['INDIA','LONDON_DUBLIN','REMOTE_INDIA'][i%3],posted_at=NOW+timedelta(hours=2))
            if name=='partial_provider_failure':h.transport.failed.add(h.keys[0])
            if name=='notification_retry':
                h.expire_catalogue_cache();h.discord.outcomes=['429'];failed=await h.cycle(3)
                assert failed['states'].get('RETRYABLE',0)>0
            h.expire_catalogue_cache();h.transport.requests.clear();before_bytes=await storage()
            await asyncio.sleep(0);queries.clear();before_ops=backend.ops
            tracemalloc.start();started=time.perf_counter()
            row=await h.cycle(5)
            duration=time.perf_counter()-started;_,peak=tracemalloc.get_traced_memory();tracemalloc.stop()
            await asyncio.sleep(0);captured=list(queries);after_bytes=await storage()
            statements=[s.strip() for query in captured for s in query.split(';') if s.strip()]
            health=list(h.poller.history.state['health'].values())
            latest={}
            for value in health:
                if not value.get('board'):continue
                key=(value['source'],value['board']);old=latest.get(key)
                if old is None or (value.get('last_attempt_at') or '')>(old.get('last_attempt_at') or ''):latest[key]=value
            successful={key for key,value in latest.items() if value['status']=='complete'}
            if name=='partial_provider_failure':assert len(successful)==len(h.keys)-1
            return dict(workload=name,configured_official_boards=len(h.keys),successfully_polled_boards=len(successful),
                mocked_http_requests=len(h.transport.requests),mocked_detail_requests=h.details,real_network_requests_to_providers=0,
                polling_duration_seconds=round(duration,4),logical_database_operations=backend.ops-before_ops,
                driver_query_calls=len(captured),submitted_sql_statements=len(statements),
                pool_reset_sql_statements=sum(s.upper().startswith(('SELECT PG_ADVISORY_UNLOCK_ALL','CLOSE ALL','UNLISTEN','RESET ALL')) for s in statements),
                monthly_submitted_sql_at_720_cycles=720*len(statements),
                schema_storage_bytes_before=before_bytes,schema_storage_bytes_after=after_bytes,physical_schema_growth_bytes=after_bytes-before_bytes,
                peak_traced_python_allocations_bytes=peak,process_peak_rss_kib=round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/(1024 if sys.platform=='darwin' else 1)),
                canonical_vacancies=row['unique_canonical_vacancies'],relevant_destination_notifications=sum(row['states'].values()),result=row)
    finally:
        await backend.close();await control.execute(f'DROP SCHEMA "{schema}" CASCADE');await control.close()


async def benchmark():
    dsn=os.environ.get('JOBBOT_TEST_DATABASE_URL','')
    if not dsn or not urlsplit(dsn).path.rsplit('/',1)[-1].endswith('_test'):raise SystemExit('Explicit isolated _test database required')
    rows=[]
    for name in ['quiet_polling','initial_500_baseline','several_new_matches','partial_provider_failure','notification_retry','unchanged_2000_listings']:
        result=await measure(name,dsn);rows.append(result)
        print(json.dumps({k:v for k,v in result.items() if k!='result'}),flush=True)
    data=dict(generated_at=__import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat(),
        method='Actual asyncpg submitted SQL via query loggers, including transaction controls and pool reset statements; actual application adapters with synthetic transport; no public provider traffic or Discord. Startup, setup/preparation and storage probes excluded from statement counts.',
        memory_method='Per-cycle tracemalloc peak is Python allocations after workload preparation; RSS is cumulative process high-water mark. PostgreSQL physical relation growth includes pages, indexes, TOAST/MVCC and is not logical payload size or provider billing.',
        provider_billed_operations='Not measured; no current free allowance assumed.',rows=rows)
    (ROOT/'docs/task5_database_benchmarks.json').write_text(json.dumps(data,indent=2)+'\n')


if __name__=='__main__':asyncio.run(benchmark())
