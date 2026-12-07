"""Documented, keyless PUBLIC Posting API. No internal postings or candidate APIs.

https://developers.smartrecruiters.com/docs/endpoints
https://developers.smartrecruiters.com/reference/v1listpostings
"""
from collections import OrderedDict
from dataclasses import replace
import hashlib
import json
import time
from urllib.parse import quote, urlsplit

from ..discord_safety import safe_url
from ..http import BlockedError
from ..models import Job, JobLocation
from ..personal_policy import assign_regions, role_suitability
from ..util import clean, parse_datetime, strip_html
from .base import scan_failure_kind, FeedSource, ScanUnit, SourceBatch

API='https://api.smartrecruiters.com/v1/companies/{board}/postings'
PAGE_SIZE=100
MAX_PAGES=20
DETAIL_BUDGET=60
DETAIL_TTL=24*3600


def parse_posting(item, board, company):
    if not isinstance(item,dict) or not item.get('id') or not item.get('name'):
        raise ValueError('invalid public posting')
    employer=item.get('company') or {}
    if str(employer.get('identifier','')).casefold()!=board.board_id.casefold():
        raise ValueError('posting employer identifier mismatch')
    # Exact ownership was verified before enabling this board; the response must retain it.
    if employer.get('name') and employer['name'].strip().casefold()!=company.display_name.casefold():
        known={company.normalized_name,*(a.name.casefold() for a in company.aliases)}
        if employer['name'].strip().casefold() not in known:raise ValueError('posting employer name mismatch')
    primary=item.get('location') or {}
    locations=[primary,*(item.get('locations') or [])]
    structured=tuple(JobLocation(clean(loc.get('fullLocation') or ', '.join(str(loc.get(k) or '') for k in ['city','region','country'])).strip(', '),str(loc.get('country') or '').upper()) for loc in locations if isinstance(loc,dict))
    remote=primary.get('remote')
    hybrid=primary.get('hybrid')
    mode='remote' if remote is True else 'hybrid' if hybrid is True else 'onsite' if remote is False else None
    sections=(item.get('jobAd') or {}).get('sections') or {}
    def section(key):return strip_html((sections.get(key) or {}).get('text') or '')[:30000]
    description='\n'.join(filter(None,[section('jobDescription'),section('additionalInformation')]))
    posting=safe_url(item.get('postingUrl'))
    application=safe_url(item.get('applyUrl'))
    # Summary URLs are explicitly constructed from documented public IDs, never external refs.
    posting=posting or f'https://jobs.smartrecruiters.com/{quote(board.board_id)}/{quote(str(item["id"]))}'
    def owned(url):
        parsed=urlsplit(url)
        return parsed.scheme=='https' and parsed.hostname in {'jobs.smartrecruiters.com','www.smartrecruiters.com'} and parsed.path.strip('/').split('/')[0].casefold()==board.board_id.casefold()
    if not owned(posting) or (application and not owned(application)):raise ValueError('unowned application URL')
    return Job('smartrecruiters','SmartRecruiters',str(item['id']),clean(item['name']),company.display_name,
        '; '.join(dict.fromkeys(loc.name for loc in structured if loc.name)),posting,
        company_id=company.company_id,company_identity=company.display_name,board_identifier=board.board_id,
        posted_at=parse_datetime(item.get('releasedDate')),updated_at=parse_datetime(item.get('updatedAt')),
        posting_date_evidence='published release',remote=remote,work_mode=mode,structured_locations=structured,
        description=description,required_qualifications=section('qualifications'),
        employer_requisition_id=clean(item.get('refNumber')) or None,
        employer_requisition_verified=bool(item.get('refNumber')),
        canonical_posting_url=posting,official_application_url=application or posting,
        official_application_verified=True,needs_detail=not bool(sections))


class SmartRecruitersSource(FeedSource):
    name='smartrecruiters'
    label='SmartRecruiters'
    min_poll_interval_seconds=3600
    def __init__(self,http,registry):
        super().__init__();self.http=http;self.registry=registry
        self._details=OrderedDict();self._revision=None;self._units=[]
        self.network_requests=0;self.detail_requests=0
        self.max_pages=MAX_PAGES;self.detail_budget=DETAIL_BUDGET

    async def request(self,url,**kwargs):
        self.network_requests+=1
        return await self.http.get_json(url,delay=1,retries=1,**kwargs)

    async def scan(self,company,board):
        unit=ScanUnit(board.board_id,board=board.board_id,company_id=company.company_id)
        url=API.format(board=quote(board.board_id,safe=''));seen=set();offset=0;total=None;used=0
        try:
            for page in range(self.max_pages):
                payload=await self.request(url,params={'limit':PAGE_SIZE,'offset':offset,'destination':'PUBLIC'})
                if not isinstance(payload,dict) or not isinstance(payload.get('content'),list) or type(payload.get('totalFound')) is not int or payload.get('offset')!=offset:
                    raise ValueError('invalid pagination response')
                if total is None:total=payload['totalFound']
                if total!=payload['totalFound'] or total<0:raise ValueError('catalogue changed during pagination')
                items=payload['content']
                if not items and offset<total:raise ValueError('pagination ended early')
                for item in items:
                    summary=parse_posting(item,board,company)
                    if summary.job_id in seen:raise ValueError('duplicate/repeating pagination')
                    seen.add(summary.job_id)
                    role,uncertain,_=role_suitability(summary)
                    requires_detail=summary.needs_detail and (role is not None or uncertain) and (bool(assign_regions(summary)[0]) or summary.remote is True or not summary.location)
                    if not requires_detail:
                        unit.jobs.append(replace(summary,needs_detail=False));continue
                    signature=hashlib.sha256(json.dumps(item,sort_keys=True).encode()).hexdigest()
                    key=(board.board_id,summary.job_id);cached=self._details.get(key)
                    if cached and cached[0]>time.monotonic() and cached[1]==signature:
                        unit.jobs.append(cached[2]);self._details.move_to_end(key);continue
                    if used>=self.detail_budget:
                        unit.complete=False;unit.error='required detail request budget exhausted';continue
                    used+=1;self.detail_requests+=1
                    try:
                        detail=await self.request(url+'/'+quote(summary.job_id,safe=''),params={'destination':'PUBLIC'})
                        job=parse_posting(detail,board,company)
                        if job.job_id!=summary.job_id or job.needs_detail:raise ValueError('required job detail missing')
                        if detail.get('active') is False:continue
                        self._details[key]=(time.monotonic()+DETAIL_TTL,signature,job)
                        while len(self._details)>3000:self._details.popitem(last=False)
                        unit.jobs.append(job)
                    except Exception as exc:
                        unit.complete=False;unit.error='detail '+type(exc).__name__;unit.health_kind=scan_failure_kind(exc)
                        unit.blocked=isinstance(exc,BlockedError);unit.retry_after=getattr(exc,'retry_after',None)
                        if unit.blocked:return unit
                offset+=len(items)
                if offset==total:return unit
                if offset>total:raise ValueError('pagination exceeds declared total')
            unit.complete=False;unit.error='pagination budget exhausted'
        except Exception as exc:
            unit.complete=False;unit.error=type(exc).__name__;unit.health_kind=scan_failure_kind(exc);unit.blocked=isinstance(exc,BlockedError)
            unit.retry_after=getattr(exc,'retry_after',None)
        return unit

    async def fetch_result(self,query,window,*,board_due=None):
        async with self._lock:
            if self._revision!=self.registry.revision:self._cache=None;self._revision=self.registry.revision
            if self._cache and time.monotonic()-self._cache[0]<self.ttl_seconds:
                return SourceBatch([replace(unit,cached=True) for unit in self._units])
            self._units=[]
            for company,board in self.registry.verified_boards(self.name):
                if board_due is None or board_due(self.name,board.board_id):self._units.append(await self.scan(company,board))
            # Reuse partial evidence across regional watches without calling it complete.
            self._cache=(time.monotonic(),[])
            return SourceBatch(self._units)

    async def load(self):return (await self.fetch_result(None,None)).jobs
