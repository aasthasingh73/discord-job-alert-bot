"""Build comprehensive coverage artifacts from actual research/live evidence.

Explicit local bootstrap update only. No production database or live network calls.
Original approved company IDs, full priorities, aliases and enabled flags are preserved.
"""
import asyncio
from collections import Counter
from dataclasses import asdict,replace
from datetime import datetime,timezone
import hashlib
import html
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from jobbot.company_registry import CompanyRegistry,load_approved
from jobbot.coverage_audit import apply_verified_proposals,DOCS
from jobbot.store import MemoryBackend

ROOT=Path(__file__).resolve().parents[1]


def page_platforms(row):
    found={}
    patterns={'Workday':r'https?://[A-Za-z0-9_.-]+\.(?:myworkdayjobs|myworkdaysite)\.com[^\s<>"\x27\\]*',
              'Eightfold':r'https?://[A-Za-z0-9_.-]+\.eightfold\.ai[^\s<>"\x27\\]*',
              'Oracle Recruiting Cloud':r'https?://[A-Za-z0-9_.-]+\.oraclecloud\.com[^\s<>"\x27\\]*',
              'iCIMS':r'https?://[A-Za-z0-9_.-]+\.icims\.com[^\s<>"\x27\\]*',
              'Avature':r'https?://[A-Za-z0-9_.-]+\.avature\.net[^\s<>"\x27\\]*',
              'SmartRecruiters':r'https?://[A-Za-z0-9_.-]+\.smartrecruiters\.com[^\s<>"\x27\\]*'}
    for page in row.get('pages',[]):
        path=Path('/tmp/task5_public_pages')/(hashlib.sha256(page['url'].encode()).hexdigest()+'.html')
        if not path.exists():continue
        body=html.unescape(path.read_text()).replace('\\/','/').replace('\\u002F','/')
        for vendor,pattern in patterns.items():
            links=re.findall(pattern,body)
            if links:found[vendor]=list(dict.fromkeys(links))[:3]
    return found


def cell(value):return html.escape(str(value)).replace('|','\\|').replace('\n',' ')


async def build():
    registry=CompanyRegistry(MemoryBackend());await registry.start(ROOT/'target_companies.json')
    original=registry.export_data();live=json.loads((ROOT/'docs/task5_live_integration_results.json').read_text())
    research={r['company_id']:r for r in json.loads((ROOT/'docs/task5_portal_research.json').read_text())}
    await apply_verified_proposals(registry,live['verified_mapping_proposals'])
    coverage=[];metadata=[]
    for company in registry.list_companies():
        row=research.get(company.company_id,{});checks=[r for r in live['results'] if r['company_id']==company.company_id]
        successful=[p for p in row.get('pages',[]) if p.get('status')==200 and p.get('outcome')=='success']
        restrictions=[p for p in row.get('pages',[]) if p.get('status') in {401,403,429} or p.get('robots_status') in {200,401,403,429} and p.get('outcome')=='robots_restricted_or_unavailable']
        hints=page_platforms(row);verified=[c for c in checks if c['integration_status'] in {'VERIFIED_OFFICIAL','VERIFIED_OFFICIAL_EMPTY'}]
        if verified:
            status='VERIFIED_OFFICIAL_EMPTY' if all(c['empty'] for c in verified) else 'VERIFIED_OFFICIAL';reason=None
        elif restrictions:
            status='ACCESS_RESTRICTED';reason='Public retrieval stopped on robots/access restriction. No authentication, CAPTCHA or bot controls bypassed.'
        elif checks or any(b.verification_status!='verified' for b in company.boards):
            status='IMPLEMENTED_UNVERIFIED';reason='A supported adapter/candidate exists, but complete current official ownership and live validation are not established.'
        elif successful:
            status='CUSTOM_INTEGRATION_REQUIRED';reason='Official public careers page inspected; no implemented and permitted keyless catalogue integration verified in this audit.'
        else:
            status='PENDING_RESEARCH';reason='Bounded read-only research attempted; URL/network/ownership verification remains unresolved. Candidate URL is not proof of integration.'
        careers_url=company.careers_url or (successful[0]['url'] if successful else None)
        stamp=max((p.get('checked_at','') for p in row.get('pages',[])),default='') or row.get('checked_at')
        sources=sorted({c['source'] for c in verified})
        metadata_available=(['canonical company','stable source job ID','title','location','description when supplied','experience evidence when stated','official posting/application URL','publication/release timestamp when supplied','explicit source update timestamp when supplied','sponsorship/work authorization evidence when stated'] if verified else [])
        record=dict(company_id=company.company_id,company=company.display_name,original_priority=company.original_priority,priority_category=company.priority_category,
            official_website=('https://'+urlsplit(row.get('candidate_url','')).netloc) if successful else None,
            official_careers_url=careers_url,career_url_candidate=row.get('candidate_url'),
            portal_type=', '.join(sources or hints.keys()) or 'Unknown/custom public portal',
            verified_boards=[dict(source=c['source'],board_id=c['board_id']) for c in verified],adapter_names=sources,
            access_method='Documented unauthenticated public GET API; only published postings' if verified else 'Public career-page research only; automatic job retrieval disabled/unverified',
            authentication_required=False if verified else 'Not established; never attempted login',
            automated_retrieval_permission='Documented public API' if verified else 'Not established for job retrieval; restrictions honored',
            verification_evidence=[c['ownership_evidence'] for c in verified],verification_timestamp=max((c['verified_at'] for c in verified),default=None),
            research_timestamp=stamp,research_pages=row.get('pages',[]),platform_evidence=hints,
            latest_observed_health=[dict(source=c['source'],board=c['board_id'],complete=c['complete'],empty=c['empty'],jobs_fetched=c['jobs_fetched'],distinct_canonical_jobs=c['distinct_canonical_jobs'],matching_jobs=c['matching_jobs'],regions=c['regions'],error=c['error'],sample_application_check=c.get('sample_application_check')) for c in checks],
            available_job_metadata=metadata_available,
            metadata_limitations=('Greenhouse original posting dates are often missing; updated_at is kept separate. Ashby publishedAt is the last publication/release, not proof of original creation. SmartRecruiters releasedDate is release time; details are fetched only for potentially relevant shared-policy roles/regions, with explicit incomplete status on budgets/failures.' if verified else 'Not verified; do not assume descriptions, experience, dates or regional metadata are available.'),
            pagination='Greenhouse/Ashby full documented catalogue response with schema/truncation checks; Lever limit/skip up to 20 pages; SmartRecruiters offset/totalFound up to 20 pages, required details bounded' if verified else 'Not verified; no complete catalogue claimed',
            geographical_filters='Local shared policy; SmartRecruiters documents country/region/city filters, not required for the verified 223-job board' if verified else 'Not verified',
            regional_coverage_limitations='Only published explicit evidence qualifies India, London/Dublin or India-eligible remote. Remote alone never proves India eligibility. Availability is point-in-time.' if verified else 'No reliable official regional discovery claimed',
            supported_polling_frequency='Hourly scheduler; source intervals configurable; SmartRecruiters minimum 60 minutes; one request per host at a time with delay/backoff' if verified else 'Disabled; no permitted automated cadence verified',
            known_restrictions=[dict(url=p['url'],outcome=p['outcome'],http_status=p.get('status'),robots_status=p.get('robots_status')) for p in restrictions],
            integration_status=status,unsupported_reason=reason,
            general_source_observation_evidence=None)
        coverage.append(record)
        updated=replace(company,coverage_status=status,coverage_evidence='Task 5 evidence-backed audit: '+(reason or 'Live documented endpoint and public application URL verified.'))
        if careers_url and not updated.careers_url:
            updated=replace(updated,careers_url=careers_url,verification_status='verified',verification_evidence='Official career-page read-only research: '+careers_url,verified_at=stamp)
        metadata.append(asdict(updated))
    await registry.import_data(metadata,expected_revision=registry.revision)
    approved=load_approved(ROOT/'approved_companies.json');export=registry.export_data()
    assert {c.company_id:c.original_priority for c in approved}=={c['company_id']:c['original_priority'] for c in export}
    assert {c['company_id']:c['aliases'] for c in original}=={c['company_id']:c['aliases'] for c in export}
    assert {c['company_id']:c['enabled'] for c in original}=={c['company_id']:c['enabled'] for c in export}
    (ROOT/'target_companies.json').write_text(json.dumps(export,ensure_ascii=False,indent=2)+'\n')
    counts=Counter(c['integration_status'] for c in coverage);verified_count=counts['VERIFIED_OFFICIAL']+counts['VERIFIED_OFFICIAL_EMPTY']
    result=dict(generated_at=datetime.now(timezone.utc).isoformat(),companies_investigated=len(coverage),original_approved_companies=95,
        before=dict(verified_official=4,pending=87,custom_required=4,percentage=round(400/95,2)),
        after=dict(counts,verified_official_total=verified_count,percentage=round(100*verified_count/95,2)),
        priority_breakdown={category:dict(Counter(c['integration_status'] for c in coverage if c['priority_category']==category)) for category in ['Tier 1','Tier 2','Watch','Opportunistic','Secondary']},
        companies=coverage)
    (ROOT/'docs/company_coverage.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    lines=['# Official career coverage — Task 5','',f'{len(coverage)}/95 approved companies individually investigated. Verified official coverage: **4/95 (4.21%) → {verified_count}/95 ({100*verified_count/95:.2f}%)**. '+', '.join(f'{k}: {v}' for k,v in sorted(counts.items()))+'.','',
        'These are point-in-time findings, not guaranteed openings or future API availability. Candidate URLs and general-source eligibility do not prove monitoring. Disabled/unverified mappings remain disabled. No production database was modified. Exact evidence, metadata limits, access restrictions, timestamps and per-board live results for every company are in [company_coverage.json](company_coverage.json).','',
        '| Company | Original priority | Official careers URL | ATS / verified board | Status | Evidence / limitation |',
        '| --- | --- | --- | --- | --- | --- |']
    for c in coverage:
        board=', '.join(b['source']+'/'+b['board_id'] for b in c['verified_boards']) or c['portal_type']
        evidence='Live API and application URL verified '+str(c['verification_timestamp']) if c['verified_boards'] else c['unsupported_reason']
        if c['integration_status']=='VERIFIED_OFFICIAL_EMPTY':evidence+='; valid empty catalogue, no active vacancies claimed'
        url=c['official_careers_url'] or ('Candidate only: '+str(c['career_url_candidate']))
        lines.append('| '+' | '.join(cell(v) for v in [c['company'],c['original_priority'],url,board,c['integration_status'],evidence])+' |')
    (ROOT/'docs/company_coverage.md').write_text('\n'.join(lines)+'\n')
    lines=['# Task 5 actual live matching vacancies','',f'Retrieved through permitted public APIs; report generated {live["generated_at"]}. These are actual retrieved jobs, never mock data. No applications or Discord notifications were sent. Matching includes NEEDS_REVIEW when required evidence is absent; each card still needs human review. Publication/release dates remain distinct from update/discovery dates.','',
        '| Company | Title | Location | Published experience | Classification | Job ID | Official application URL | Posting/release date | Original priority | Sponsorship / remote eligibility |',
        '| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |']
    by_id={c.company_id:c for c in registry.list_companies()};seen=set()
    for job in live['matches']:
        key=(job['company_id'],job['source'],job['job_id'])
        if key in seen:continue
        seen.add(key);low=job.get('published_experience_min');high=job.get('published_experience_max')
        experience='Not published' if low is None else str(low)+('+' if high is None else '–'+str(high))+' years'
        lines.append('| '+' | '.join(cell(v) for v in [job['company'],job['title'],job['location'],experience,job['match_classification'],job['job_id'],job.get('official_application_url') or job['url'],job.get('posted_at') or 'Not supplied',by_id[job['company_id']].original_priority,job.get('sponsorship_status','Unverified')+' / '+job.get('remote_eligibility_status','Unverified')])+' |')
    (ROOT/'docs/task5_live_matching_jobs.md').write_text('\n'.join(lines)+'\n')
    print(json.dumps(dict(companies=len(coverage),counts=dict(counts),verified=verified_count,matches=len(seen)),indent=2))


if __name__=='__main__':asyncio.run(build())
