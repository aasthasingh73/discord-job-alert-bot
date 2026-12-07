"""Read-only official integration audit. Does not read .env, connect to Discord or a database.

Usage: python -m jobbot.coverage_audit --dry-run
       python -m jobbot.coverage_audit --live --company 'Socure' --output /tmp/socure.json
Ownership research is evidence, not an independent allowlist. All membership comes from
CompanyRegistry. New mappings are tested only in a disposable memory registry; proposals
are written for review, never automatically applied to a running/production registry.
"""
import argparse
import asyncio
from collections import Counter
from dataclasses import asdict, replace
from datetime import datetime,timezone
import json
from pathlib import Path
import time
from urllib.parse import urlsplit

from .company_registry import CompanyRegistry, CareerBoard
from .http import HttpClient, HttpError
from .job_history import deduplicate_jobs
from .personal_policy import evaluate_job
from .models import MatchClassification
from .sources import build_sources
from .store import MemoryBackend

ROOT=Path(__file__).resolve().parents[2]
ADAPTERS=('ashby','greenhouse','lever','smartrecruiters')
DOCS={
 'ashby':'https://developers.ashbyhq.com/docs/public-job-posting-api',
 'greenhouse':'https://docs.greenhouse.io/job-board.html',
 'greenhouse_eu':'https://docs.greenhouse.io/job-board.html',
 'lever':'https://github.com/lever/postings-api',
 'lever_eu':'https://github.com/lever/postings-api',
 'smartrecruiters':'https://developers.smartrecruiters.com/docs/endpoints',
}


class AuditHttp(HttpClient):
    def __init__(self):super().__init__(min_delay=1,timeout=30);self.requests=[]
    async def _request(self,url,params,headers):
        # Record endpoint/outcome only, never headers, credentials or raw response bodies.
        if len(self.requests)>=1000:raise HttpError(url,None,'audit request budget exhausted')
        record={'url':url,'started_at':datetime.now(timezone.utc).isoformat()};self.requests.append(record)
        try:
            data=await super()._request(url,params,dict(headers or {},**{'User-Agent':'JobbotCoverageAudit/1.0'}))
            record.update(outcome='HTTP_200',bytes=len(data));return data
        except Exception as exc:
            record.update(outcome=type(exc).__name__,status=getattr(exc,'status',None));raise


def load_research(path):
    if not path.exists():return {}
    rows=json.loads(path.read_text())
    return {row['company_id']:row for row in rows}


async def audit(*,bootstrap,research_path,live=False,company=None,priority=None):
    registry=CompanyRegistry(MemoryBackend());await registry.start(bootstrap)
    companies=list(registry.list_companies())
    if company:
        companies=[c for c in companies if c.company_id==company or c.display_name.casefold()==company.casefold()]
        if not companies:raise ValueError('company is not approved in the supplied registry')
    if priority:companies=[c for c in companies if c.priority_category==priority]
    companies.sort(key=lambda c:({'Tier 1':0,'Tier 2':1,'Watch':2,'Opportunistic':3,'Secondary':4}.get(c.priority_category,5),c.display_name))
    research=load_research(research_path);candidates={};proposals=[]
    for c in companies:
        row=research.get(c.company_id,{})
        successful={p['url']:p for p in row.get('pages',[]) if p.get('status')==200 and p.get('outcome')=='success'}
        for candidate in row.get('board_candidates',[]):
            source=candidate['source'];slug=candidate['board_id'].rstrip('.')
            page=candidate.get('evidence_page');proof=candidate.get('evidence') or candidate.get('linked_url')
            if source not in ADAPTERS or not successful.get(page) or not proof:continue
            checked=successful[page].get('checked_at') or row['checked_at']
            board=CareerBoard(source,slug,page,'verified',f'Official published ownership evidence: {proof}; page {page}; HTTP 200, SHA256 {successful[page].get("sha256","not recorded")}.',checked,True)
            candidates[(c.company_id,source,slug.casefold())]=dict(company=c,board=board,ownership=candidate)
        for b in c.boards:
            if b.enabled and b.verification_status=='verified':
                candidates.setdefault((c.company_id,b.source,b.board_id.casefold()),dict(company=c,board=b,ownership={'kind':'existing_verified_registry_mapping','evidence':b.evidence,'evidence_page':b.careers_url}))
    # Provisional ownership mappings exist only in an explicitly disposable backend.
    for candidate in candidates.values():await registry.set_board(candidate['company'].company_id,candidate['board'])
    http=AuditHttp();sources={s.name:s for s in build_sources(http,list(ADAPTERS),registry)}
    # A bounded one-time live audit can inspect more details than an hourly cycle.
    sources['smartrecruiters'].detail_budget=200
    results=[];matches=[];started=time.perf_counter()
    try:
        if live:
            for name,source in sources.items():
                if not any(key[1]==name for key in candidates):continue
                count_before=len(http.requests);at=time.perf_counter()
                batch=await source.fetch_result(None,None)
                for unit in batch.units:
                    candidate=next((v for k,v in candidates.items() if k[0]==unit.company_id and k[1]==name and k[2]==unit.board.casefold()),None)
                    if candidate is None:continue
                    assessed=[evaluate_job(j) for j in registry.filter_jobs(unit.jobs)]
                    canonical=deduplicate_jobs(assessed)
                    accepted=[j for j in canonical if j.match_classification!=MatchClassification.REJECTED]
                    for job in accepted:
                        data=asdict(job)
                        for key in ['description','required_qualifications','preferred_qualifications']:data.pop(key,None)
                        for key in ['posted_at','updated_at','first_seen_at','last_seen_at']:
                            if data.get(key):data[key]=data[key].isoformat()
                        matches.append(data)
                    result=dict(company_id=unit.company_id,company=candidate['company'].display_name,source=name,board_id=unit.board,
                        official_careers_url=candidate['board'].careers_url,ownership_evidence=candidate['ownership'],
                        verified_at=datetime.now(timezone.utc).isoformat(),complete=unit.complete,empty=unit.complete and not unit.jobs,
                        jobs_fetched=len(unit.jobs),distinct_canonical_jobs=len(canonical),matching_jobs=len(accepted),
                        regions=dict(Counter(region for job in accepted for region in job.target_regions)),
                        error=unit.error,blocked=unit.blocked,retry_after=unit.retry_after,health_kind=unit.health_kind or ('empty' if unit.complete and not unit.jobs else 'complete' if unit.complete else 'partial' if unit.jobs else 'failed'),
                        endpoint_documentation=DOCS[name],request_count_for_source=len(http.requests)-count_before,
                        source_duration_seconds=round(time.perf_counter()-at,3))
                    # A public application's URL ownership and reachability are separately recorded.
                    # The documented API itself provides public posting/application URLs; only GET pages.
                    if unit.jobs:
                        from urllib.robotparser import RobotFileParser
                        sample=next((j for j in unit.jobs if j.official_application_url),unit.jobs[0])
                        url=sample.official_application_url or sample.url
                        root='https://'+urlsplit(url).netloc
                        try:
                            robots=await http.get_text(root+'/robots.txt',retries=0)
                            parser=RobotFileParser();parser.parse(robots.splitlines())
                            if not parser.can_fetch('JobbotCoverageAudit',url):
                                result['sample_application_check']='robots_disallowed'
                            else:
                                content=await http.get_text(url,retries=0)
                                result['sample_application_check']='HTTP_200' if content.strip() else 'empty_content'
                        except Exception as exc:
                            status=getattr(exc,'status',None)
                            # Missing robots is not a restriction, but never ignore access failures.
                            if status==404:
                                try:
                                    content=await http.get_text(url,retries=0)
                                    result['sample_application_check']='HTTP_200' if content.strip() else 'empty_content'
                                except Exception as check_exc:result['sample_application_check']=type(check_exc).__name__
                            else:result['sample_application_check']=type(exc).__name__
                        result['sample_application_url']=url
                    result['unverified_application_urls']=sum(not j.official_application_verified for j in unit.jobs)
                    verified=unit.complete and not result['unverified_application_urls'] and (not unit.jobs or result.get('sample_application_check')=='HTTP_200')
                    result['integration_status']=('VERIFIED_OFFICIAL_EMPTY' if not unit.jobs else 'VERIFIED_OFFICIAL') if verified else 'IMPLEMENTED_UNVERIFIED'
                    if verified:proposals.append(dict(company_id=unit.company_id,company=candidate['company'].display_name,board=asdict(candidate['board']),validation=result))
                    results.append(result)
                    print(f'{candidate["company"].display_name}: {result["integration_status"]}; {len(unit.jobs)} jobs, {len(accepted)} matches; complete={unit.complete}',flush=True)
    finally:await http.close()
    return dict(generated_at=datetime.now(timezone.utc).isoformat(),mode='live read-only' if live else 'dry-run; no network',
        approved_companies=len(companies),registry_companies=len(registry.list_companies()),
        companies=[dict(company_id=c.company_id,company=c.display_name,original_priority=c.original_priority,
            priority_category=c.priority_category,enabled=c.enabled,stored_coverage_status=c.coverage_status,
            existing_board_verification=[asdict(b) for b in c.boards],
            research_status=[dict(url=p['url'],outcome=p.get('outcome'),status=p.get('status'),robots_status=p.get('robots_status')) for p in research.get(c.company_id,{}).get('pages',[])],
            this_audit='live_checked' if any(r['company_id']==c.company_id for r in results) else 'no_live_integration_check',
            live_board_checks=[r for r in results if r['company_id']==c.company_id]) for c in companies],
        candidates=[dict(company_id=v['company'].company_id,company=v['company'].display_name,board=asdict(v['board']),ownership=v['ownership']) for v in candidates.values()],
        results=results,matches=matches,verified_mapping_proposals=proposals,
        http_requests=http.requests,duration_seconds=round(time.perf_counter()-started,3),
        production_registry_modified=False,discord_messages=0)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bootstrap',type=Path,default=ROOT/'target_companies.json')
    parser.add_argument('--research',type=Path,default=ROOT/'docs/task5_portal_research.json')
    parser.add_argument('--markdown',type=Path,help='Optional sanitized company-by-company Markdown report')
    parser.add_argument('--company');parser.add_argument('--priority',choices=['Tier 1','Tier 2','Watch','Opportunistic','Secondary'])
    mode=parser.add_mutually_exclusive_group();mode.add_argument('--live',action='store_true');mode.add_argument('--dry-run',action='store_true')
    parser.add_argument('--output',type=Path,default=Path('/tmp/jobbot_coverage_audit.json'))
    args=parser.parse_args()
    try:result=asyncio.run(audit(bootstrap=args.bootstrap,research_path=args.research,live=args.live,company=args.company,priority=args.priority))
    except ValueError as exc:parser.error(str(exc))
    args.output.parent.mkdir(parents=True,exist_ok=True);args.output.write_text(json.dumps(result,indent=2)+'\n')
    if args.markdown:
        import html
        def cell(value):return html.escape(str(value)).replace('|','\\|').replace('\n',' ')
        lines=['# Official coverage audit','',result['generated_at']+' — '+result['mode'],'','| Company | Original priority | Stored coverage | This audit | Verified/pending mappings |','| --- | --- | --- | --- | --- |']
        for row in result['companies']:
            boards=', '.join(b['source']+'/'+b['board_id']+':'+b['verification_status'] for b in row['existing_board_verification']) or 'None'
            lines.append('| '+' | '.join(cell(row[k]) for k in ['company','original_priority','stored_coverage_status','this_audit'])+' | '+cell(boards)+' |')
        args.markdown.parent.mkdir(parents=True,exist_ok=True);args.markdown.write_text('\n'.join(lines)+'\n')
    print(json.dumps(dict(output=str(args.output),approved_companies=result['approved_companies'],candidate_boards=len(result['candidates']),live_checks=len(result['results']),requests=len(result['http_requests']))))


async def apply_verified_proposals(registry, proposals):
    """Explicit caller-only transactional merge; never adds an absent/removed company.

    The CLI never invokes this against a database. Runtime administrators can use
    this service after independently approving the live evidence. Pauses, priorities,
    aliases, user-added companies and unrelated boards are retained.
    """
    changes=[]
    for proposal in proposals:
        current=next((c for c in registry.list_companies() if c.company_id==proposal['company_id']),None)
        if current is None:continue
        validation=proposal.get('validation',{})
        if proposal.get('company')!=current.display_name or validation.get('company_id')!=current.company_id:
            raise ValueError('proposal company identity mismatch')
        if validation.get('integration_status') not in {'VERIFIED_OFFICIAL','VERIFIED_OFFICIAL_EMPTY'} or not validation.get('complete') or validation.get('unverified_application_urls',0):
            raise ValueError('proposal lacks complete live verification')
        if validation.get('jobs_fetched') and validation.get('sample_application_check')!='HTTP_200':
            raise ValueError('proposal lacks application verification')
        board=CareerBoard(**proposal['board'])
        if validation.get('source')!=board.source or str(validation.get('board_id','')).casefold()!=board.board_id.casefold():raise ValueError('proposal board identity mismatch')
        if board.source not in ADAPTERS or not board.enabled or board.verification_status!='verified':raise ValueError('unsupported or unverified board')
        boards=tuple(b for b in current.boards if (b.source,b.board_id.casefold())!=(board.source,board.board_id.casefold()))+(board,)
        # Multiple proposals for a single company are folded before one transactional import.
        earlier=next((c for c in changes if c.company_id==current.company_id),None)
        if earlier:
            boards=tuple(b for b in earlier.boards if (b.source,b.board_id.casefold())!=(board.source,board.board_id.casefold()))+(board,)
            changes.remove(earlier)
        changes.append(replace(current,boards=boards,careers_url=board.careers_url,
            verification_status='verified',verification_evidence=board.evidence,verified_at=board.verified_at,
            coverage_status=validation['integration_status'],coverage_evidence='Live public endpoint and application validation: '+validation['verified_at']))
    if changes:await registry.import_data([asdict(c) for c in changes],expected_revision=registry.revision)
    return len(changes)


if __name__=='__main__':main()
