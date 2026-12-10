"""Bounded, read-only audit. Public ownership evidence and operational feeds are separate.

Uses existing adapters only; never installs a mapping or bypasses a denied request.
"""
import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from urllib.parse import urljoin, urlsplit, urldefrag

import aiohttp
from bs4 import BeautifulSoup
from research_official_portals import Research
from jobbot.official_evidence import board_evidence
from jobbot.sources.company_boards import parse_ashby, parse_greenhouse, parse_lever

ROOT=Path(__file__).resolve().parents[1]
PRIORITY={
 'Salesforce':'https://salesforce.wd12.myworkdayjobs.com/External_Career_Site',
 'Walmart Global Tech':'https://walmart.wd504.myworkdayjobs.com/en-US/WalmartExternal',
 '6sense':'https://6sense.com/about-us/join-us',
}

class Audit(Research):
 async def company(self,c):
  targets={r['company_id']:r['candidate_url'] for r in json.loads((ROOT/'docs/task5_research_targets.json').read_text())}
  url=PRIORITY.get(c['display_name']) or c.get('careers_url') or targets.get(c['company_id']) or c.get('pending_careers_url')
  row=dict(company=c['display_name'],company_id=c['company_id'],enabled=c['enabled'],candidate_url=url,
           existing_integrations=[b for b in c['boards'] if b['enabled'] and b['verification_status']=='verified'],
           pages=[],board_candidates=[],feed_checks=[],portal_status='unverified')
  if not url:
   row['blocker']='No official URL available';self.results[c['company_id']]=row;return
  queue=[url];visited=set()
  for _ in range(3):
   if not queue:break
   link=queue.pop(0)
   if link in visited:continue
   visited.add(link);page=await self.page(link);body=page.pop('body','');row['pages'].append(page)
   if not body:continue
   soup=BeautifulSoup(body,'html.parser')
   title=soup.title.get_text(' ',strip=True) if soup.title else ''
   # A successful fetch is evidence of reachability, not employer ownership by itself.
   row['portal_status']='reachable_official_candidate';row['resolved_url']=page['url'];row['title']=title
   for b in board_evidence(body,page['url']):
    if b not in row['board_candidates']:row['board_candidates'].append(b)
   links=[]
   for a in soup.find_all(['a','iframe','script']):
    href=a.get('href') or a.get('src') or ''
    dest=urldefrag(urljoin(page['url'],href))[0]
    if not dest.startswith('https://'):continue
    if re.search(r'greenhouse|ashbyhq|lever\.co|smartrecruiters|workdayjobs',dest):links.append(dest)
    elif re.search(r'open.positions|open.roles|/jobs/?$|/careers/?$|join.us',dest+' '+a.get_text(' ',strip=True),re.I):links.append(dest)
   row.setdefault('career_links',[]).extend(links[:20])
   # Follow only official navigation, not individual job links or arbitrary third-party JS.
   queue.extend(u for u in dict.fromkeys(links) if u not in visited and u not in queue and not re.search(r'/jobs/\d|\.js(?:\?|$)',u))
  for b in row['board_candidates']:
   if b['source'] not in {'ashby','greenhouse','lever'}:continue
   slug=b['board_id'];source=b['source']
   api={'ashby':f'https://api.ashbyhq.com/posting-api/job-board/{slug}',
        'greenhouse':f'https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true',
        'lever':f'https://api.lever.co/v0/postings/{slug}?mode=json&limit=100&skip=0'}[source]
   # These are documented public ATS APIs. No credentials, login or internal endpoints.
   result=await self.get(api,robots=False);body=result.pop('body','');check=dict(source=source,board_id=slug,request=result,verified=False)
   try:
    if result.get('status')!=200:raise ValueError('Public endpoint unavailable')
    payload=json.loads(body);items=payload if source=='lever' else payload['jobs']
    if len(items)>450:raise ValueError('450 posting budget exceeded')
    if source=='lever' and len(items)>=100:raise ValueError('Pagination requires separate verification')
    if source=='greenhouse' and payload.get('meta',{}).get('total',len(items))!=len(items):raise ValueError('Incomplete catalogue')
    jobs={'ashby':parse_ashby,'greenhouse':parse_greenhouse,'lever':parse_lever}[source](slug,payload)
    expected=sum(not(source=='ashby' and j.get('isListed') is False) for j in items)
    if len(jobs)!=expected or len({j.job_id for j in jobs})!=len(jobs):raise ValueError('Invalid/missing/duplicate job identity')
    if any(not j.job_id or not j.url or not j.location or not j.description for j in jobs):raise ValueError('Missing posting details')
    allowed={'ashby':{'jobs.ashbyhq.com'},'greenhouse':{'boards.greenhouse.io','job-boards.greenhouse.io'},'lever':{'jobs.lever.co'}}[source]
    official_host=urlsplit(b['evidence_page']).hostname
    if any(urlsplit(j.url).hostname not in allowed|{official_host} for j in jobs):raise ValueError('Unverified posting host')
    names={j.get('company_name') for j in items if j.get('company_name')}
    known={c['display_name'].casefold(),*(a['name'].casefold() for a in c['aliases'])}
    if any(n.casefold() not in known for n in names):raise ValueError('Employer identity mismatch')
    check.update(verified=True,jobs=len(jobs),experience_published=sum(j.yoe_min is not None for j in jobs),
                 samples=[dict(id=j.job_id,url=j.url,location=j.location,yoe_min=j.yoe_min,yoe_max=j.yoe_max) for j in jobs[:3]],
                 pagination='Complete single documented public catalogue',ownership=b)
   except (ValueError,KeyError,TypeError) as exc:check['blocker']=str(exc)
   row['feed_checks'].append(check)
  if not row['board_candidates']:row['blocker']='No supported public ATS ownership reference in accessible official navigation'
  self.results[c['company_id']]=row
  self.save()
  print(row['company'],row['portal_status'],[(x['source'],x['board_id'],x['verified'],x.get('blocker','')) for x in row['feed_checks']],flush=True)
 def save(self):
  self.output.write_text(json.dumps(dict(checked_at=datetime.now(timezone.utc).isoformat(),companies=list(self.results.values())),indent=2)+'\n')
 async def run_audit(self,records,output):
  self.output=Path(output)
  async with aiohttp.ClientSession(headers={'User-Agent':'JobbotCoverageAudit/1.0 (public career research)'},timeout=aiohttp.ClientTimeout(total=20)) as self.session:
   sem=asyncio.Semaphore(3)
   async def one(c):
    async with sem:await self.company(c)
   records.sort(key=lambda c:(c['display_name'] not in PRIORITY,c['display_name']))
   await asyncio.gather(*(one(c) for c in records))
  self.save()

if __name__=='__main__':
 parser=argparse.ArgumentParser();parser.add_argument('--registry',default='target_companies.json');parser.add_argument('--output',default='docs/career_portal_audit.json')
 args=parser.parse_args();asyncio.run(Audit().run_audit(json.loads(Path(args.registry).read_text()),args.output))
