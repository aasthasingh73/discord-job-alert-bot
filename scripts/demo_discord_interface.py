"""Offline Task 3 demonstration of actual commands and DiscordPublisher; never connects."""
import asyncio
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jobbot.bot import JobBot
from jobbot.company_commands import parse_import
from jobbot.company_registry import CompanyRegistry
from jobbot.config import Settings
from jobbot.http import HttpClient
from jobbot.models import Job
from jobbot.publisher import DiscordPublisher
from jobbot.service import JobService
from jobbot.sources.base import JobSource
from jobbot.store import Store, MemoryBackend
from jobbot.filters import build_query

ROOT=Path(__file__).resolve().parents[1]
NOW=datetime(2026,12,7,0,0,tzinfo=timezone.utc)


class MockInteraction:
    def __init__(self,user=7,channel=40):
        self.user=SimpleNamespace(id=user,guild_permissions=SimpleNamespace(administrator=False))
        self.guild_id=1;self.guild=SimpleNamespace(id=1,owner_id=9);self.channel_id=channel
        self.messages=[];self.done=False
        async def send(*args,**kwargs):
            self.done=True
            self.messages.append(dict(kwargs,content=kwargs.get('content',args[0] if args else '')))
        async def defer(**kwargs):self.done=True
        self.response=SimpleNamespace(send_message=send,defer=defer,is_done=lambda:self.done)
        self.followup=SimpleNamespace(send=send)


class MockSource(JobSource):
    name=label='linkedin'
    def __init__(self,jobs):self.jobs=jobs
    async def fetch(self,*args):return self.jobs


async def demonstrate(write=False):
    config=Settings(discord_token='mock',allow_memory_backend=True,discord_guild_id=1,
        discord_india_channel_id=10,discord_london_dublin_channel_id=20,discord_remote_channel_id=30,
        discord_control_channel_id=40,discord_status_channel_id=50,discord_admin_user_ids=(7,))
    r=CompanyRegistry(MemoryBackend());await r.start(ROOT/'target_companies.json')
    store=Store(r.backend);await store.start();await store.configure_regions(config)
    specs=[('1','Microsoft','Software Engineer II','Bangalore, India',False),
           ('2','Google','Backend Engineer','London, UK',False),
           ('3','Amazon','SDE II','Remote India',True),
           ('4','Adobe','Software Engineer','US-only remote',True),
           ('5','Demonstration Employer','Backend Engineer','Bangalore, India',False)]
    jobs=[Job('linkedin','Mock LinkedIn',jobid,title,company,location,'https://example.test/listing/'+jobid,
              posted_at=NOW-timedelta(minutes=int(jobid)),remote=remote,
              description='3–5 years of professional software engineering experience.') for jobid,company,title,location,remote in specs]
    bot=JobBot(config,store,JobService([MockSource(jobs)],r),HttpClient())
    group=bot.tree.get_command('companies');steps=[];alerts=[]
    async def command(command_name,interaction=None,**kwargs):
        interaction=interaction or MockInteraction()
        await group.get_command(command_name).callback(group,interaction,**kwargs)
        return interaction
    def record(label,interaction):
        steps.append({'step':label,'responses':[{'content':m.get('content',''),
             'embeds':[e.to_dict() for e in m.get('embeds',[])],
             'confirmation_required':'view' in m,'attachment':m['file'].filename if 'file' in m else None,
             'ephemeral':m.get('ephemeral',False)} for m in interaction.messages]})
    def channel(number):
        async def send(**kwargs):
            alerts.append({'channel_id':number,'content':kwargs.get('content'),
                'embeds':[e.to_dict() for e in kwargs.get('embeds',[])],
                'allowed_mentions':kwargs['allowed_mentions'].to_dict()})
        return SimpleNamespace(guild=SimpleNamespace(id=1),send=send)
    channels={n:channel(n) for n in (10,20,30,50)}
    publisher=DiscordPublisher(SimpleNamespace(get_channel=lambda n:channels.get(n)),store,r,config)
    bot.poller.publisher=publisher
    with patch('jobbot.service.utcnow',return_value=NOW),patch('jobbot.poller.utcnow',return_value=NOW):
        record('1 companies list',await command('list',page=1))
        record('2 companies add',await command('add',name='Demonstration Employer',priority='Watch',careers_url='https://example.test/careers'))
        query=build_query('software engineer',0,50,'India','any')
        matches,_=await bot.service.search(query,timedelta(hours=1));assert any(j.company=='Demonstration Employer' for j in matches)
        steps.append({'step':'3 newly added company eligible without restart','eligible':True})
        record('4 companies pause',await command('pause',company='Demonstration Employer'))
        india=next(w for w in store.all_watches() if w.managed_region=='INDIA')
        before=len(alerts);await publisher.post_jobs(india,[jobs[-1]],0);assert len(alerts)==before
        record('5 companies resume',await command('resume',company='Demonstration Employer'))
        assert bot.service.assess(jobs[-1]).match_classification!='REJECTED'
        before_names=[j.company for j in (await bot.service.search(query,timedelta(hours=1)))[0]]
        record('6 companies priority',await command('priority',company='Demonstration Employer',priority='Tier 1'))
        after_names=[j.company for j in (await bot.service.search(query,timedelta(hours=1)))[0]]
        assert after_names[0]=='Demonstration Employer' and before_names[0]!='Demonstration Employer'
        payload=b'[{"name":"Imported Demonstration Employer","priority":"Tier 2"}]'
        async def read():return payload
        result=await command('import',attachment=SimpleNamespace(size=len(payload),read=read))
        record('7 import dry run with confirmation',result);assert r.lookup('Imported Demonstration Employer') is None
        confirm=MockInteraction();await result.messages[-1]['view'].confirm.callback(confirm)
        record('7b authorized import confirmation',confirm);assert r.lookup('Imported Demonstration Employer')
        exported=await command('export');record('8 sanitized export',exported)
        data=exported.messages[-1]['file'].fp.getvalue();assert len(parse_import(data,r))==len(r.list_companies())
        result=MockInteraction(channel=10);await bot.tree.get_command('jobs').callback(result,region='India')
        record('9 jobs region India',result)
        assert all('INDIA' in e.description and 'REMOTE_INDIA' not in e.description for m in result.messages for e in m.get('embeds',[]))
        result=MockInteraction(channel=10);await bot.tree.get_command('jobs').callback(result,company='Microsoft')
        record('10 jobs company Microsoft',result)
        assert all('Microsoft' in e.description for m in result.messages for e in m.get('embeds',[]))
        initial=bot.service.sources[0].jobs;bot.service.sources[0].jobs=[]
        await bot.poller.run_once()  # Task 4 initializes every source/region baseline first.
        bot.service.sources[0].jobs=initial
        await bot.poller.run_once()
        assert any(a['channel_id']==20 and any('Google' in e['description'] for e in a['embeds']) for a in alerts)
        assert any(a['channel_id']==30 and any('Amazon' in e['description'] for e in a['embeds']) for a in alerts)
        assert not any('Adobe' in e['description'] for a in alerts for e in a['embeds'])
        steps += [{'step':'11 London routed','channel_id':20},{'step':'12 India remote routed','channel_id':30},
                  {'step':'13 US-only remote excluded','excluded':True}]
        denied=await command('add',MockInteraction(user=8),name='Unauthorized Employer',priority='Watch')
        record('14 unauthorized administration denied',denied);assert r.lookup('Unauthorized Employer') is None
        bot.store.status('linkedin').consecutive_failures=1
        result=MockInteraction();await bot.tree.get_command('botstatus').callback(result)
        record('15 botstatus',result)
    result={'synthetic':True,'network_requests':0,'live_discord_messages':0,'live_command_syncs':0,
            'runtime_company_count':len(r.list_companies()),'steps':steps,'mock_channel_messages':alerts,
            'export_sample':json.loads(data)[:2],'export_record_count':len(json.loads(data))}
    if write:(ROOT/'docs/task3_mock_discord.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    await bot.close()
    return result


if __name__=='__main__':
    result=asyncio.run(demonstrate(write=True))
    print(json.dumps({'steps':len(result['steps']),'mock_channel_messages':len(result['mock_channel_messages']),
        'export_records':result['export_record_count'],'live_messages':0,'live_command_syncs':0},indent=2))
