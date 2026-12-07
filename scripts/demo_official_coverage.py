"""Actual adapters plus mocked public HTTP/Discord across 24 configured official boards."""
import asyncio
import copy
from dataclasses import replace
from datetime import timedelta
import json
from unittest.mock import patch

from jobbot.models import Job
from jobbot.sources.base import ScanUnit
from task4_workloads import NOW,ROOT,MockSource
from task5_workloads import OfficialHarness


async def demonstrate(write=False):
    h=await OfficialHarness().start();general=MockSource('linkedin');general.units=[ScanUnit('all')]
    h.sources.append(general);await h.rebind();rows=[]
    rows.append(await h.cycle(1));assert rows[-1]['report']['posted']==0 and rows[-1]['baseline_suppressed']==120
    representatives={source:next(key for key in h.keys if key[0]==source) for source in ['ashby','greenhouse','lever','smartrecruiters']}
    for source,key in representatives.items():h.transport.add(key,'new-'+source,posted_at=NOW+timedelta(hours=1))
    ashby=representatives['ashby'];company=next(c for c in h.registry.list_companies() if any(b.source==ashby[0] and b.board_id==ashby[1] for b in c.boards))
    canonical=f'https://jobs.ashbyhq.com/{ashby[1]}/new-ashby'
    copy_job=Job('linkedin','Mock general source','copy-new','Software Engineer II',company.display_name,'Bangalore, India','https://example.test/general-copy',
        posted_at=NOW+timedelta(hours=1),description='3–5 years of professional software engineering experience.',official_application_url=canonical,official_application_verified=True)
    general.units[0].jobs=[copy_job,replace(copy_job,job_id='unapproved',company='Unapproved Synthetic Employer',company_id=None,official_application_verified=False)]
    h.transport.add(representatives['greenhouse'],'irrelevant',title='Sales Manager',posted_at=NOW+timedelta(hours=1))
    h.expire_catalogue_cache();rows.append(await h.cycle(2));assert rows[-1]['report']['posted']==4 and rows[-1]['duplicate_alerts']==0
    h.transport.failed.add(representatives['greenhouse']);h.transport.add(ashby,'healthy-new',posted_at=NOW+timedelta(hours=2))
    h.expire_catalogue_cache();rows.append(await h.cycle(3));assert rows[-1]['report']['posted']==1 and 'greenhouse' in rows[-1]['report']['errors']
    h.transport.add(ashby,'retry-new',posted_at=NOW+timedelta(hours=3));h.discord.outcomes=['429']
    h.expire_catalogue_cache();rows.append(await h.cycle(4));assert rows[-1]['report']['retryable']==1
    await h.restart();h.expire_catalogue_cache();rows.append(await h.cycle(5));assert rows[-1]['report']['posted']==1
    socure=next(key for key in h.keys if key==('ashby','socure'));h.transport.add(socure,'paused-pending',posted_at=NOW+timedelta(hours=5))
    dispatch=h.poller._deliver
    async def hold(report):pass
    h.poller._deliver=hold;h.expire_catalogue_cache();prepared=await h.cycle('6 preparation',NOW+timedelta(hours=5))
    assert prepared['report']['pending']==1
    h.poller._deliver=dispatch;await h.registry.pause(h.registry.lookup('Socure').company_id)
    h.expire_catalogue_cache();rows.append(await h.cycle(6,NOW+timedelta(hours=5,minutes=1)));assert rows[-1]['report']['posted']==0
    h.expire_catalogue_cache();rows.append(await h.cycle(7,NOW+timedelta(days=20)));assert rows[-1]['report']['posted']==0
    before=copy.deepcopy(h.backend._history_data)
    with patch('jobbot.service.utcnow',return_value=NOW+timedelta(days=20)):
        results,_=await h.service.search(h.store.enabled_watches()[0].query,timedelta(days=30))
    assert results and before==h.backend._history_data
    rows.append(dict(cycle=8,manual_results=len(results),history_unchanged=True))
    data=dict(mock=True,configured_official_boards=len(h.keys),approved_companies=95,actual_adapter_types=list(representatives),
        real_provider_requests=0,real_discord_messages=0,cycles=rows,preparation=prepared,
        mocked_http_requests=len(h.transport.requests),mocked_detail_requests=h.details,
        duplicate_alerts=rows[-2]['duplicate_alerts'],final_states=rows[-2]['states'])
    if write:(ROOT/'docs/task5_mock_workflow.json').write_text(json.dumps(data,indent=2)+'\n')
    return data


if __name__=='__main__':
    result=asyncio.run(demonstrate(write=True));print(json.dumps({k:v for k,v in result.items() if k not in {'cycles','preparation'}},indent=2))
