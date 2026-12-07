"""Single local setup: OAuth, labels, bounded real-sample checks and private config."""
import argparse
import asyncio
from dataclasses import asdict
import hashlib
import json
import logging
from pathlib import Path
import re
import sys

from authorize_gmail import main as authorize
from jobbot.alert_parsers import DOMAINS, authenticated_sender, mime_bodies, parse_alert, parser_digest, load_manifest
from jobbot.company_registry import CompanyRegistry
from jobbot.gmail_auth import TokenProvider
from jobbot.store import MemoryBackend
from jobbot.gmail_auth import secure_write

PUBLIC_FIELDS=('job_id','company','title','location','yoe_min','yoe_max','salary_text','url')


async def prepare(args):
    import requests
    token=await TokenProvider(token_file=args.token_file).token()
    def get(path,params=None):
        # Only official Gmail GETs; no attachment, application or tracking-link access.
        with requests.get('https://gmail.googleapis.com/gmail/v1/users/me/'+path,
                params=params,headers={'Authorization':'Bearer '+token},timeout=15,
                allow_redirects=False,stream=True) as response:
            if response.status_code!=200:raise ValueError('Gmail sample request unavailable')
            chunks=[];size=0
            for chunk in response.iter_content(65536):
                size+=len(chunk)
                if size>512*1024:raise ValueError('Gmail sample budget exceeded')
                chunks.append(chunk)
            return json.loads(b''.join(chunks))
    profile=await asyncio.to_thread(get,'profile')
    if profile.get('emailAddress','').lower()!=args.expected_account.lower():raise ValueError('Mailbox mismatch')
    labels=await asyncio.to_thread(get,'labels')
    selected={}
    for provider,name in [('naukri',args.naukri_label),('cutshort',args.cutshort_label)]:
        matches=[r['id'] for r in labels.get('labels',[]) if r.get('name')==name and r.get('type')=='user']
        if len(matches)!=1:raise ValueError('Create both dedicated alert labels')
        selected[provider]=matches[0]
    if len(set(selected.values()))!=2:raise ValueError('Distinct provider labels required')
    registry=CompanyRegistry(MemoryBackend());await registry.start('target_companies.json')
    manifest=dict(version=1,parser_sha256=parser_digest(),providers={})
    diagnostics={}
    for provider,label in selected.items():
        listing=await asyncio.to_thread(get,'messages',{'labelIds':label,'maxResults':3,'includeSpamTrash':'false'})
        checked=matched=0;senders=set();hashes=[]
        for row in listing.get('messages',[])[:3]:
            identifier=row.get('id','')
            if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',identifier):continue
            meta=await asyncio.to_thread(get,'messages/'+identifier,[('format','metadata'),('metadataHeaders','From'),('metadataHeaders','Authentication-Results')])
            from email.utils import getaddresses
            headers=meta.get('payload',{}).get('headers',[])
            addresses=getaddresses([h.get('value','') for h in headers if h.get('name','').lower()=='from'])
            if len(addresses)!=1:continue
            sender=addresses[0][1].lower();domain=sender.rsplit('@',1)[-1]
            if domain!=DOMAINS[provider] and not domain.endswith('.'+DOMAINS[provider]):continue
            if set(meta.get('labelIds',[]))&set(selected.values())!={label} or not authenticated_sender(headers,provider,[sender]):continue
            full=await asyncio.to_thread(get,'messages/'+identifier,{'format':'full'})
            if full.get('id')!=identifier or set(full.get('labelIds',[]))&set(selected.values())!={label}:continue
            if not authenticated_sender(full.get('payload',{}).get('headers',[]),provider,[sender]):continue
            checked+=1
            try:
                bodies=mime_bodies(full['payload'])
                parsed={kind:parse_alert(provider,[b for b in bodies if b[0]==kind],registry) for kind in ('html','plain')}
                facts={kind:sorted([json.dumps({k:asdict(j)[k] for k in PUBLIC_FIELDS},sort_keys=True) for j in jobs]) for kind,jobs in parsed.items()}
                # Independent MIME alternatives must agree on every public fact. Partial,
                # ambiguous and unrecognized templates never produce activation evidence.
                if not facts['html'] or facts['html']!=facts['plain']:continue
                if any(j.yoe_min is None for j in parsed['html']):continue
                matched+=1;senders.add(sender)
                hashes.append(hashlib.sha256('\n'.join(facts['html']).encode()).hexdigest())
            except (ValueError,TypeError,KeyError):continue
            finally:
                # No raw bodies, subjects, headers or attachments are written to disk.
                full=None
        diagnostics[provider]=dict(authenticated_samples=checked,matching_multipart_samples=matched,
            ready=bool(matched))
        manifest['providers'][provider]=dict(validated=bool(matched),sample_origin='validated_real_api',
            validation_method='authenticated_multipart_agreement',formats=['html','plain'] if matched else [],
            sample_hashes=hashes,senders=sorted(senders))
    ready=all(r['ready'] for r in diagnostics.values())
    if ready:
        path=Path(args.manifest);path.parent.mkdir(parents=True,exist_ok=True)
        temporary=path.with_suffix('.pending');temporary.write_text(json.dumps(manifest,indent=2)+'\n')
        try:load_manifest(temporary)
        finally:temporary.unlink(missing_ok=True)
        path.write_text(json.dumps(manifest,indent=2)+'\n')
    configuration=dict(GMAIL_ENABLED='0',GMAIL_EXPECTED_ACCOUNT=args.expected_account.lower(),
        GMAIL_NAUKRI_LABEL_ID=selected['naukri'],GMAIL_CUTSHORT_LABEL_ID=selected['cutshort'],
        GMAIL_OAUTH_TOKEN_FILE=str(Path(args.token_file).resolve()),GMAIL_OAUTH_TOKEN_JSON='',
        GMAIL_PARSER_MANIFEST=str(Path(args.manifest).resolve()) if ready else '')
    secure_write(args.runtime_config,'\n'.join(k+'='+v for k,v in configuration.items())+'\n')
    secure_write(str(Path(args.runtime_config).with_suffix('.diagnostics.json')),json.dumps(diagnostics,indent=2)+'\n')
    print(json.dumps(dict(parser_validation=diagnostics,private_runtime_config_saved=True,
        gmail_enabled=False,raw_email_retained=False)))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--client-file',required=True)
    parser.add_argument('--expected-account',required=True)
    parser.add_argument('--token-file',default='.secrets/gmail_token.json')
    parser.add_argument('--naukri-label',default='JobAlerts/Naukri')
    parser.add_argument('--cutshort-label',default='JobAlerts/Cutshort')
    parser.add_argument('--manifest',default='src/jobbot/data/gmail_parser_manifest.json')
    parser.add_argument('--runtime-config',default='.secrets/gmail_runtime.env')
    args=parser.parse_args()
    logging.disable(logging.CRITICAL)
    try:
        authorize(args)
        asyncio.run(prepare(args))
    except (Exception,SystemExit) as exc:
        print('Setup incomplete: '+type(exc).__name__+'; private details redacted. Gmail remains disabled.')
        sys.exit(1)


if __name__=='__main__':main()
