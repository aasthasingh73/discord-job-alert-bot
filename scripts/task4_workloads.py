"""Deterministic fixtures for Task 4; all sources and Discord transports are local mocks."""
import asyncio
from collections import Counter
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import discord
from jobbot.company_registry import CompanyRegistry, CareerBoard
from jobbot.config import Settings
from jobbot.models import Job
from jobbot.poller import Poller
from jobbot.publisher import DiscordPublisher
from jobbot.service import JobService
from jobbot.sources.base import JobSource, ScanUnit, SourceBatch
from jobbot.store import MemoryBackend, Store

ROOT=Path(__file__).resolve().parents[1]
NOW=datetime(2026,12,7,0,0,tzinfo=timezone.utc)


def listing(identifier, *, source='linkedin', company='Microsoft', location='Bangalore, India', remote=False, board=None, posted_at=NOW):
    return Job(source,source,str(identifier),'Software Engineer II',company,location,
               'https://example.test/'+source+'/'+str(identifier),posted_at=posted_at,remote=remote,
               description='3–5 years of professional software engineering experience.',board_identifier=board)


class MockSource(JobSource):
    def __init__(self,name):self.name=self.label=name;self.units=[];self.fetches=0
    async def fetch(self,*args):return [j for u in self.units for j in u.jobs]
    async def fetch_result(self,*args,board_due=None):
        self.fetches+=1
        return SourceBatch([replace(u,jobs=list(u.jobs)) for u in self.units
                            if not u.board or board_due is None or board_due(self.name,u.board)])


class MockDiscord:
    def __init__(self):self.outcomes=[];self.messages=[];self.attempts=0;self.notices=[]
    def get_channel(self,channel_id):
        async def send(*args,**kwargs):
            embeds=kwargs.get('embeds',[])
            if not embeds:self.notices.append(channel_id);return SimpleNamespace(id=0)
            self.attempts+=1
            state=self.outcomes.pop(0) if self.outcomes else 'ok'
            if state=='429':raise discord.HTTPException(SimpleNamespace(status=429,reason='mock rate limit'),{'message':'mock rate limit','code':0})
            if state=='403':raise discord.Forbidden(SimpleNamespace(status=403,reason='mock forbidden'),'mock forbidden')
            self.messages.append({'channel_id':channel_id,'urls':[e.url for e in embeds],
                                  'count':len(embeds),'id':len(self.messages)+1})
            if state=='timeout_after_accept':raise asyncio.TimeoutError()
            return SimpleNamespace(id=len(self.messages))
        return SimpleNamespace(guild=SimpleNamespace(id=1),send=send)


class Harness:
    async def start(self,backend=None,*,regional=True):
        self.backend=backend or MemoryBackend();self.discord=MockDiscord()
        self.settings=Settings(discord_token='mock',allow_memory_backend=True,discord_guild_id=1,
            discord_india_channel_id=10,discord_london_dublin_channel_id=20 if regional else None,
            discord_remote_channel_id=30 if regional else None,discord_status_channel_id=50)
        self.sources=[MockSource(name) for name in ('linkedin','jobicy','ashby')]
        await self.restart()
        for company,slug in [('Microsoft','mock-one'),('Google','mock-two')]:
            await self.registry.set_board(self.registry.lookup(company).company_id,CareerBoard('ashby',slug,
                'https://example.test/careers','verified','synthetic test ownership and schema',NOW.isoformat(),True))
        self.sources[0].units=[ScanUnit('all')];self.sources[1].units=[ScanUnit('all')]
        self.sources[2].units=[ScanUnit(slug,board=slug,company_id=self.registry.lookup(company).company_id)
                              for company,slug in [('Microsoft','mock-one'),('Google','mock-two')]]
        return self

    async def restart(self):
        self.registry=CompanyRegistry(self.backend);await self.registry.start(ROOT/'target_companies.json')
        self.store=Store(self.backend);await self.store.start();await self.store.configure_regions(self.settings)
        self.service=JobService(self.sources,self.registry)
        publisher=DiscordPublisher(self.discord,self.store,self.registry,self.settings)
        self.poller=Poller(self.service,self.store,publisher,self.settings)

    async def cycle(self,number,at=None):
        at=at or NOW+timedelta(hours=number-1)
        with patch('jobbot.poller.utcnow',return_value=at),patch('jobbot.service.utcnow',return_value=at):
            report=await self.poller.run_once()
        assert report.completed,report.errors
        summary=self.poller.history.summary()
        notifications=list(self.poller.history.state['notifications'].values())
        pairs=[(m['channel_id'],url) for m in self.discord.messages for url in m['urls']]
        return dict(cycle=number,report=asdict(report),unique_canonical_vacancies=summary['vacancies'],
            observed_source_listings=summary['observations'],completed_baseline_scopes=summary['baselines'],
            baseline_suppressed=sum(n.get('reason')=='baseline' for n in notifications),
            states=dict(Counter(n['state'] for n in notifications)),
            retries=sum(max(0,n['attempts']-1) for n in notifications),
            mock_messages=len(self.discord.messages),mock_delivered_cards=len(pairs),
            duplicate_alerts=len(pairs)-len(set(pairs)),database_operations=report.db_ops)

    def add(self,job,source=0,unit=0):self.sources[source].units[unit].jobs.append(job)
