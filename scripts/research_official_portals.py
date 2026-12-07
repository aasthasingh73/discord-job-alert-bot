"""Bounded read-only career ownership research. Never installs mappings or calls Discord.

Candidates are research inputs, not company approvals. Respect robots and access errors;
record actual GET outcomes. No login, internal API, JS execution, proxy or CAPTCHA bypass.
"""
import asyncio
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlsplit,urljoin,unquote,urldefrag
from urllib.robotparser import RobotFileParser
import aiohttp
from bs4 import BeautifulSoup

ROOT=Path(__file__).resolve().parents[1]
AGENT='JobbotCoverageAudit'
MAX_BYTES=4*1024*1024
ATS_PATTERNS={
 'ashby':r'https://jobs\.ashbyhq\.com/([A-Za-z0-9_.-]+)',
 'greenhouse':r'https://(?:boards|job-boards)\.greenhouse\.io/(?:embed/job_board\?for=)?([A-Za-z0-9_.-]+)',
 'lever':r'https://jobs\.lever\.co/([A-Za-z0-9_.-]+)',
 'smartrecruiters':r'https://(?:jobs|careers)\.smartrecruiters\.com/([A-Za-z0-9_.-]+)',
}


class Research:
 def __init__(self):self.host_locks={};self.robots={};self.results={};self.session=None
 async def get(self,url,*,robots=True):
  parts=urlsplit(url);host=parts.netloc
  if parts.scheme!='https' or parts.username or parts.password:return dict(url=url,outcome='unsafe_url')
  if robots:
   if host not in self.robots:
    robot=await self.get('https://'+host+'/robots.txt',robots=False)
    for _ in range(3):
     if not robot.get('redirect'):break
     robot=await self.get(robot['redirect'],robots=False)
    parser=RobotFileParser();parser.parse(robot.get('body','').splitlines())
    self.robots[host]=(robot,parser)
   record,parser=self.robots[host]
   if record.get('status') not in {200,404} or (record.get('status')==200 and not parser.can_fetch(AGENT,url)):
    return dict(url=url,outcome='robots_restricted_or_unavailable',robots_url=record['url'],robots_status=record.get('status'))
  lock=self.host_locks.setdefault(host,asyncio.Lock())
  async with lock:
   await asyncio.sleep(1)
   try:
    async with self.session.get(url,allow_redirects=False) as response:
     result=dict(url=url,status=response.status,checked_at=datetime.now(timezone.utc).isoformat(),content_type=response.headers.get('Content-Type',''))
     if response.status in {301,302,303,307,308}:
      result.update(outcome='redirect',redirect=urljoin(url,response.headers.get('Location','')));return result
     if response.status!=200:result['outcome']='access_restricted' if response.status in {401,403,429} else 'endpoint_unavailable';return result
     chunks=[];size=0
     async for chunk in response.content.iter_chunked(65536):
      chunks.append(chunk);size+=len(chunk)
      if size>MAX_BYTES:break
     body=b''.join(chunks)
     if len(body)>MAX_BYTES:result['outcome']='body_budget_exceeded';return result
     folder=Path('/tmp/task5_public_pages');folder.mkdir(exist_ok=True)
     (folder/(hashlib.sha256(url.encode()).hexdigest()+'.html')).write_bytes(body)
     result['bytes']=len(body)
     result.update(outcome='success',body=body.decode('utf-8',errors='replace'),sha256=hashlib.sha256(body).hexdigest())
     return result
   except (aiohttp.ClientError,asyncio.TimeoutError) as exc:return dict(url=url,outcome=type(exc).__name__)
 async def page(self,url):
  trail=[]
  for _ in range(4):
   record=await self.get(url);trail.append({k:v for k,v in record.items() if k!='body'})
   if record.get('redirect'):url=record['redirect'];continue
   record['trail']=trail;return record
  return dict(url=url,outcome='redirect_budget_exceeded',trail=trail)
 async def company(self,company):
  checked=[];boards=[];portal_links=[];queue=[company['candidate_url']];visited=set()
  for _ in range(3):
   if not queue:break
   url=urldefrag(queue.pop(0))[0]
   if url in visited:continue
   visited.add(url);result=await self.page(url);body=result.pop('body','');checked.append(result)
   if not body:continue
   text=unquote(body.replace('\\/','/').replace('\\u002F','/').replace('\\u002f','/').replace('&amp;','&'))
   from jobbot.official_evidence import board_evidence
   for board in board_evidence(text,result['url']):
    if not any((old['source'],old['board_id'])==(board['source'],board['board_id']) for old in boards):boards.append(board)
   soup=BeautifulSoup(body,'html.parser')
   for a in soup.find_all(['a','iframe'],href=True)+soup.find_all('iframe',src=True):
    link=urldefrag(urljoin(result['url'],a.get('href') or a.get('src')))[0];label=a.get_text(' ',strip=True).lower()
    if not link.startswith('https://'):continue
    if re.search('career|job|open.position|opportunit|join.us',link+' '+label,re.I):
     if link not in portal_links:portal_links.append(link)
   # Only public navigation, prioritizing explicit job/career listings; do not follow job details here.
   next_links=[u for u in portal_links if u not in visited and not any(h in u for h in ['linkedin.com','facebook.com','mailto:'])]
   next_links.sort(key=lambda u:(not any(s in u for s in ['ashbyhq.com','greenhouse.io','lever.co','smartrecruiters.com']),not any(s in u for s in ['open-positions','open-roles','opportunities','/jobs','/positions']),len(u)))
   queue.extend(next_links[:2])
  output=dict(company,checked_at=datetime.now(timezone.utc).isoformat(),pages=checked,board_candidates=boards,career_links=portal_links[:40])
  self.results[company['company_id']]=output
  (ROOT/'docs/task5_portal_research.json').write_text(json.dumps(list(self.results.values()),indent=2)+'\n')
  print(company['company'],[(p.get('status'),p['outcome']) for p in checked],[(b['source'],b['board_id']) for b in boards],flush=True)
 async def run(self):
  previous=ROOT/'docs/task5_portal_research.json'
  if previous.exists():self.results={r['company_id']:r for r in json.loads(previous.read_text())}
  companies=json.loads((ROOT/'target_companies.json').read_text());targets={r['company_id']:r for r in json.loads((ROOT/'docs/task5_research_targets.json').read_text())}
  companies.sort(key=lambda c:({'Tier 1':0,'Tier 2':1,'Watch':2,'Opportunistic':3,'Secondary':4}[c['priority_category']],c['display_name']))
  async with aiohttp.ClientSession(headers={'User-Agent':AGENT+'/1.0 (read-only public career research)'},timeout=aiohttp.ClientTimeout(total=25)) as self.session:
   semaphore=asyncio.Semaphore(4)
   async def one(c):
    async with semaphore:
     old=self.results.get(c['company_id'])
     if old and not any(p.get('status')==200 for p in old['pages']):return
     await self.company(targets[c['company_id']])
   await asyncio.gather(*(one(c) for c in companies))

if __name__=='__main__':asyncio.run(Research().run())
