"""Validate both sanitized real alert formats against manually reviewed job facts.

Input cases JSON: [{provider, sample_path, format, expected_jobs}]. Expected jobs
contain public job_id/company/title/location/experience/salary/url fields only.
Does not authorize Gmail, change .env, fetch links or enable a source.
"""
import argparse
import asyncio
from dataclasses import asdict
from email import message_from_bytes, policy
from email.utils import getaddresses
import hashlib
import json
from pathlib import Path

from jobbot.alert_parsers import DOMAINS, parse_alert, parser_digest, load_manifest
from jobbot.company_registry import CompanyRegistry
from jobbot.store import MemoryBackend

FIELDS=('job_id','company','title','location','yoe_min','yoe_max','salary_text','url')


async def validate(args):
    if not args.attest_real_sanitized:
        raise ValueError('Real sanitized samples and manually reviewed expectations are required')
    registry=CompanyRegistry(MemoryBackend());await registry.start('target_companies.json')
    manifest=dict(version=1,parser_sha256=parser_digest(),providers={})
    for case in json.loads(Path(args.cases).read_text()):
        provider=case['provider']
        if provider not in DOMAINS or case['format'] not in {'html','plain'}:raise ValueError('Invalid case')
        raw=Path(case['sample_path']).read_bytes()
        if len(raw)>512*1024:raise ValueError('Sample size budget exceeded')
        email=message_from_bytes(raw,policy=policy.default)
        senders=getaddresses(email.get_all('From',[]))
        if len(senders)!=1:raise ValueError('Sample requires one sender')
        bodies=[]
        def visit(part,depth=0):
            if depth>8:raise ValueError('MIME depth exceeded')
            if part.get_filename() or part.get_content_disposition()=='attachment' or part.get_content_type()=='message/rfc822':return
            if part.is_multipart():
                for child in part.iter_parts():visit(child,depth+1)
            elif part.get_content_type() in {'text/plain','text/html'}:
                bodies.append(('html' if part.get_content_type()=='text/html' else 'plain',part.get_content()))
        visit(email)
        jobs=parse_alert(provider,[b for b in bodies if b[0]==case['format']],registry)
        actual=[{k:asdict(j)[k] for k in FIELDS} for j in jobs]
        if not actual or actual!=case['expected_jobs']:raise ValueError('Parsed facts differ from reviewed expectations')
        row=manifest['providers'].setdefault(provider,dict(validated=True,sample_origin='sanitized_real',formats=[],sample_hashes=[],senders=[]))
        row['formats']=sorted(set(row['formats'])|{case['format']})
        row['sample_hashes'].append(hashlib.sha256(raw).hexdigest())
        row['senders']=sorted(set(row['senders'])|{senders[0][1].lower()})
    Path(args.output).parent.mkdir(parents=True,exist_ok=True)
    # Validate fully before publishing an activation-capable manifest.
    temporary=Path(args.output+'.pending');temporary.write_text(json.dumps(manifest,indent=2)+'\n')
    try:load_manifest(temporary)
    finally:temporary.unlink(missing_ok=True)
    Path(args.output).write_text(json.dumps(manifest,indent=2)+'\n')
    print('Both real provider formats match reviewed facts. Manifest written; ingestion remains separately disabled.')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cases',required=True)
    parser.add_argument('--output',default='src/jobbot/data/gmail_parser_manifest.json')
    parser.add_argument('--attest-real-sanitized',action='store_true')
    try:asyncio.run(validate(parser.parse_args()))
    except Exception as exc:raise SystemExit('Template validation stopped: '+type(exc).__name__+'; no source enabled') from None
