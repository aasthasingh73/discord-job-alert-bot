"""Run the actual Poller/JobService/DiscordPublisher offline across eight cycles plus partial delivery."""
import asyncio
import copy
from dataclasses import replace
from datetime import timedelta
import json
from unittest.mock import patch
from task4_workloads import Harness, listing, NOW, ROOT


async def demonstrate(write=False):
    h=await Harness().start();rows=[]
    for i in range(110):
        location='London, UK' if i%3==1 else 'Remote India' if i%3==2 else 'Bangalore, India'
        h.add(listing('existing-'+str(i),location=location,remote=i%3==2))
    for i in range(10):
        unit=i%2;company='Microsoft' if unit==0 else 'Google';slug='mock-one' if unit==0 else 'mock-two'
        h.add(listing('board-existing-'+str(i),source='ashby',board=slug,company=company,posted_at=None),2,unit)
    rows.append(await h.cycle(1));assert rows[-1]['report']['posted']==0 and rows[-1]['baseline_suppressed']==120
    at=NOW+timedelta(hours=1)
    india=replace(listing('new-india',posted_at=at),official_application_url='https://example.test/official/new-india',official_application_verified=True)
    h.add(india);h.add(replace(india,source='jobicy',job_id='aggregator-copy'),1)
    h.add(listing('new-london',location='Dublin, Ireland',posted_at=at))
    h.add(listing('new-remote',location='Remote India',remote=True,posted_at=at))
    h.add(listing('unapproved',company='Unapproved Test Employer',posted_at=at))
    h.add(replace(listing('irrelevant',posted_at=at),title='Sales Manager'))
    rows.append(await h.cycle(2));assert rows[-1]['report']['posted']==3 and rows[-1]['duplicate_alerts']==0
    h.sources[1].units[0].complete=False;h.sources[1].units[0].error='mock source failure'
    h.sources[1].units[0].jobs=[]
    h.sources[2].units[1].complete=False;h.sources[2].units[1].error='mock board failure';h.sources[2].units[1].jobs=[]
    h.add(listing('healthy-source',posted_at=NOW+timedelta(hours=2)))
    h.add(listing('healthy-board',source='ashby',board='mock-one',posted_at=None),2,0)
    rows.append(await h.cycle(3));assert rows[-1]['report']['posted']==2 and set(rows[-1]['report']['errors'])=={'jobicy','ashby'}
    h.add(listing('retry-me',posted_at=NOW+timedelta(hours=3)));h.discord.outcomes=['429']
    rows.append(await h.cycle(4));assert rows[-1]['states']['RETRYABLE']==1
    await h.restart();rows.append(await h.cycle(5));assert rows[-1]['report']['posted']==1 and rows[-1]['retries']==1
    # Persist one alert without dispatch, then pause its company before the next poll.
    original=h.poller._deliver
    async def hold(report):pass
    h.poller._deliver=hold
    h.add(listing('pause-pending',company='Amazon',posted_at=NOW+timedelta(hours=5)))
    prepared=await h.cycle('6 preparation',NOW+timedelta(hours=5));assert prepared['states']['PENDING']==1
    h.poller._deliver=original;await h.registry.pause(h.registry.lookup('Amazon').company_id)
    rows.append(await h.cycle(6,NOW+timedelta(hours=5,minutes=1)))
    assert rows[-1]['report']['posted']==0 and rows[-1]['states']['SUPPRESSED']==121
    rows.append(await h.cycle(7,NOW+timedelta(days=20)));assert rows[-1]['report']['posted']==0
    before=copy.deepcopy(h.poller.history.state);before_backend=copy.deepcopy(h.backend._history_data)
    h.service._cache.clear()
    with patch('jobbot.service.utcnow',return_value=NOW+timedelta(days=20)):
        manual,_=await h.service.search(h.store.enabled_watches()[0].query,timedelta(days=30))
    assert manual and before==h.poller.history.state and before_backend==h.backend._history_data
    rows.append(dict(cycle=8,manual_results=len(manual),history_unchanged=True,database_operations=0,**{
        k:v for k,v in rows[-1].items() if k not in {'cycle','report','database_operations'}}))
    # Two separately acknowledged message groups: one accepted, one times out after acceptance.
    at=NOW+timedelta(days=20,hours=1)
    for i in range(22):h.add(listing('partial-'+str(i),posted_at=at))
    h.discord.outcomes=['ok','timeout_after_accept']
    rows.append(await h.cycle('partial and ambiguous',at))
    partial=rows[-1];assert partial['report']['posted']>0 and partial['report']['unknown']>0 and partial['report']['pending']==7
    await h.restart()
    rows.append(await h.cycle('overflow after restart',at+timedelta(hours=1)))
    assert rows[-1]['report']['posted']==7 and rows[-1]['duplicate_alerts']==0
    result=dict(backend='isolated in-memory backend shared across application restarts',
        approved_companies=95,real_http_requests=0,real_discord_messages=0,cycles=rows,
        total_poll_database_operations=sum(row['database_operations'] for row in rows)+prepared['database_operations'],
        suppressed_pending_company=True,manual_history_unchanged=True)
    if write:
        (ROOT/'docs/task4_mock_results.json').write_text(json.dumps(result,indent=2)+'\n')
        lines=['# Task 4 deterministic mock workflow','',
            'Executed by `PYTHONPATH=src .venv/bin/python scripts/demo_reliable_polling.py`. Uses actual JobService, Poller, HistoryStore and DiscordPublisher with three managed regional watches, 95 approved companies, synthetic sources and a mocked Discord transport. No network requests. State survives new registry/store/service/poller instances sharing the isolated backend. SQL durability is separately exercised in live PostgreSQL tests.','',
            '| Cycle | Source observations | Canonical vacancies | Baseline suppressed | New deliveries | Pending | Retryable | Unknown | Duplicates | DB operations |',
            '| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |']
        for row in rows:
            states=row['states'];report=row.get('report',{})
            values=[row['cycle'],row['observed_source_listings'],row['unique_canonical_vacancies'],row['baseline_suppressed'],
                report.get('posted',0),states.get('PENDING',0)+states.get('PROCESSING',0),states.get('RETRYABLE',0),states.get('DELIVERY_UNKNOWN',0),row['duplicate_alerts'],row['database_operations']]
            lines.append('| '+' | '.join(map(str,values))+' |')
        lines += ['',
            'Cycle 1 baselines 120 existing vacancies with zero alerts. Cycle 2 delivers India, Dublin and India-remote discoveries; the verified official URL merges the aggregator copy. Unapproved and irrelevant candidates are rejected. Cycle 3 fails one whole source and one ATS board while a healthy source and board each deliver a discovery. Cycle 4 records a mocked Discord 429 as retryable. Cycle 5 reconstructs application objects and delivers only the retry. Cycle 6 preparation durably queues an Amazon alert; pausing Amazon suppresses it before dispatch. Cycle 7 advances 20 days without replay. Cycle 8 manually searches existing listings without changing history or baselines.',
            '', 'The extra 22-job scenario sends one successful group, quarantines the group whose mocked transport accepted the message but lost its acknowledgment, and keeps seven overflow notifications pending. The next cycle delivers the seven. Unknown outcomes are never automatically replayed. Mock accepted cards can therefore exceed acknowledged DELIVERED rows; this is intentional.',
            '', 'Counts are cumulative except new deliveries, per-cycle policy rejections and DB operations. Source observations count retained approved source listings, including irrelevant roles; canonical vacancies count merged roots. Baseline suppression counts destination-specific notification tombstones. Each cycle’s detailed rejected counts, attempts, state totals and discovery counts are in `task4_mock_results.json`. Rejections include repeated candidates and region mismatches across the three watch scans. Memory operations are not SQL statements; PostgreSQL measurements are in `task4_database_benchmarks.json`.']
        (ROOT/'docs/task4_mock_workflow.md').write_text('\n'.join(lines)+'\n')
    return result


if __name__=='__main__':
    result=asyncio.run(demonstrate(write=True))
    print(json.dumps({k:v for k,v in result.items() if k!='cycles'},indent=2))
    print(json.dumps([{'cycle':r['cycle'],'states':r['states'],'duplicates':r['duplicate_alerts']} for r in result['cycles']],indent=2))
