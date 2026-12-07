"""Synthetic official endpoint transports for actual adapters, registry, policy and outbox.

No HTTP socket is opened. Request counts are actual calls to the mocked HTTP
transport, distinguished from live network measurements in Task 5 reports.
"""
from dataclasses import replace
from datetime import timedelta
import re
from urllib.parse import urlsplit

from task4_workloads import Harness,NOW
from jobbot.http import HttpError
from jobbot.poller import Poller
from jobbot.publisher import DiscordPublisher
from jobbot.service import JobService
from jobbot.sources import build_sources


class OfficialTransport:
    def __init__(self,registry):
        self.registry=registry;self.records={};self.requests=[];self.failed=set()
        for company in registry.list_companies():
            for board in company.boards:
                if board.enabled and board.verification_status=='verified':self.records[(board.source,board.board_id)]=[]

    def add(self,key,identifier,*,region='INDIA',title='Software Engineer II',posted_at=NOW):
        source,slug=key
        company=next(c for c in self.registry.list_companies() if any(b.source==source and b.board_id==slug for b in c.boards))
        self.records.setdefault(key,[]).append(dict(id=str(identifier),title=title,region=region,posted_at=posted_at,company=company.display_name))

    async def get_json(self,url,**kwargs):
        params=kwargs.get('params') or {};self.requests.append((url,dict(params)))
        parsed=urlsplit(url);parts=parsed.path.strip('/').split('/')
        if parsed.hostname=='api.ashbyhq.com':key=('ashby',parts[-1])
        elif parsed.hostname=='boards-api.greenhouse.io':key=('greenhouse',parts[2])
        elif parsed.hostname=='api.lever.co':key=('lever',parts[2])
        elif parsed.hostname=='api.smartrecruiters.com':key=('smartrecruiters',parts[2])
        else:raise AssertionError('unexpected mocked official host')
        if key in self.failed:raise HttpError(url,503,'mock official board failure')
        records=self.records.get(key,[])
        if key[0]=='smartrecruiters':
            def item(row,details=False):
                region=row['region'];country='in' if region in {'INDIA','REMOTE_INDIA'} else 'ie';city='Bengaluru' if region=='INDIA' else 'India' if region=='REMOTE_INDIA' else 'Dublin'
                value=dict(id=row['id'],name=row['title'],refNumber='REF-'+row['id'],releasedDate=row['posted_at'].isoformat(),
                    company=dict(identifier=key[1],name=row['company']),location=dict(city=city,country=country,remote=region=='REMOTE_INDIA'),
                    postingUrl=f'https://jobs.smartrecruiters.com/{key[1]}/{row["id"]}',applyUrl=f'https://jobs.smartrecruiters.com/{key[1]}/{row["id"]}?oga=true',active=True)
                if details:value['jobAd']=dict(sections=dict(jobDescription=dict(text='Build backend APIs and distributed software.'),qualifications=dict(text='3–5 years of professional software engineering experience.')))
                return value
            if len(parts)>4:
                row=next(r for r in records if r['id']==parts[-1]);return item(row,True)
            offset=params['offset'];return dict(offset=offset,totalFound=len(records),limit=100,content=[item(r) for r in records[offset:offset+100]])
        output=[]
        for row in records:
            region=row['region'];place='Bangalore, India' if region=='INDIA' else 'Remote India' if region=='REMOTE_INDIA' else 'Dublin, Ireland'
            description='3–5 years of professional software engineering experience. Build backend APIs and distributed systems.'
            if key[0]=='ashby':
                output.append(dict(id=row['id'],title=row['title'],jobUrl=f'https://jobs.ashbyhq.com/{key[1]}/{row["id"]}',applyUrl=f'https://jobs.ashbyhq.com/{key[1]}/{row["id"]}/apply',
                    location=place,workplaceType='Remote' if region=='REMOTE_INDIA' else 'OnSite',descriptionPlain=description,publishedAt=row['posted_at'].isoformat()))
            elif key[0]=='greenhouse':
                output.append(dict(id=row['id'],title=row['title'],absolute_url=f'https://job-boards.greenhouse.io/{key[1]}/jobs/{row["id"]}',
                    location=dict(name=place),content=description,first_published=row['posted_at'].isoformat()))
            else:
                output.append(dict(id=row['id'],text=row['title'],hostedUrl=f'https://jobs.lever.co/{key[1]}/{row["id"]}',categories=dict(location=place),
                    workplaceType='remote' if region=='REMOTE_INDIA' else 'onsite',descriptionPlain=description,createdAt=int(row['posted_at'].timestamp()*1000)))
        if key[0]=='lever':return output[params.get('skip',0):params.get('skip',0)+params.get('limit',100)]
        return {'jobs':output}


class OfficialHarness(Harness):
    async def start(self,backend=None,*,regional=True,total=120):
        await super().start(backend,regional=regional)
        # The Task 4 harness adds two synthetic boards; this workflow uses precisely
        # the expanded official mappings in the seed, without extra companies/boards.
        for company,board in list(self.registry.verified_boards('ashby')):
            if board.board_id in {'mock-one','mock-two'}:await self.registry.remove_board(company.company_id,board.source,board.board_id)
        self.transport=OfficialTransport(self.registry)
        self.keys=sorted(self.transport.records)
        assert len(self.keys)==25
        for i in range(total):
            key=self.keys[i%len(self.keys)];region=['INDIA','LONDON_DUBLIN','REMOTE_INDIA'][i%3]
            self.transport.add(key,f'baseline-{i}',region=region)
        self.sources=build_sources(self.transport,['ashby','greenhouse','lever','smartrecruiters'],self.registry)
        await self.rebind()
        return self

    async def rebind(self):
        self.service=JobService(self.sources,self.registry)
        self.poller=Poller(self.service,self.store,DiscordPublisher(self.discord,self.store,self.registry,self.settings),self.settings)

    def expire_catalogue_cache(self):
        for source in self.sources:source._cache=None

    @property
    def details(self):return sum('/postings/' in url and 'api.smartrecruiters.com' in url for url,_ in self.transport.requests)

    async def restart(self):
        extra=[source for source in getattr(self,'sources',[]) if source.name not in {'ashby','greenhouse','lever','smartrecruiters'}]
        await super().restart()
        if hasattr(self,'transport'):
            self.transport.registry=self.registry
            self.sources=build_sources(self.transport,['ashby','greenhouse','lever','smartrecruiters'],self.registry)+extra
            await self.rebind()
