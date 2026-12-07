"""Conservative identities and compact, description-free observation snapshots."""
from dataclasses import asdict, fields, replace
from datetime import datetime
import hashlib
import json
import re
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
from uuid import uuid5, NAMESPACE_URL

from .discord_safety import safe_url
from .models import Job, JobLocation, MatchClassification, TargetRegion
from .company_registry import ATS_SOURCES

TRACKING = {'fbclid','gclid','msclkid','gh_src','lever-source','trackingid','refid','trk','trkinfo'}


def canonical_url(value):
    value = safe_url(value)
    if not value:
        return None
    p=urlsplit(value)
    host=p.hostname.lower()
    port=p.port
    netloc=host if port is None or (p.scheme=='https' and port==443) or (p.scheme=='http' and port==80) else f'{host}:{port}'
    query=sorted((k,v) for k,v in parse_qsl(p.query,keep_blank_values=True)
                 if not k.lower().startswith('utm_') and k.lower() not in TRACKING)
    return urlunsplit((p.scheme.lower(),netloc,p.path or '/',urlencode(query,doseq=True),''))


def source_key(job, *, qualified=True):
    namespace=job.source+('/'+job.board_identifier if job.board_identifier else '')
    identity=job.job_id if job.job_id and not job.job_id.startswith(('http://','https://')) else canonical_url(job.url)
    if not identity:
        return None
    key = 'source:'+namespace+':'+str(identity)
    # An explicit distinct requisition can identify a new vacancy even if a portal reuses an ID.
    if qualified and job.employer_requisition_verified and job.employer_requisition_id:
        key += ':req:'+job.employer_requisition_id.strip()
    return key


def identity_keys(job):
    keys=[]
    if source_key(job):
        keys.append(source_key(job))
        if source_key(job,qualified=False)!=source_key(job):keys.append(source_key(job,qualified=False))
    if job.company_id and job.employer_requisition_id and job.employer_requisition_verified:
        keys.append('req:'+job.company_id+':'+job.employer_requisition_id.strip())
    official=canonical_url(job.canonical_posting_url or job.official_application_url) if job.official_application_verified else None
    if official and job.company_id:
        key='official:'+job.company_id+':'+official
        keys.append(key)
    return tuple(keys)


def internal_id(key):
    return str(uuid5(NAMESPACE_URL,'jobbot:'+key))


def scope_key(watch,source,unit,company_id):
    # Managed destination changes retain identity; query changes intentionally start a fresh scope.
    scope=f'{watch.guild_id}:{watch.managed_region or watch.id}:{watch.query.cache_key}:{source}:{unit}:{company_id}'
    return hashlib.sha256(scope.encode()).hexdigest()


def compact_job(job):
    data=asdict(job)
    # Persist only bounded policy-relevant evidence, never HTML or the full raw description.
    clauses=re.split(r'(?<=[.!?])\s+|\n',job.description+'\n'+job.required_qualifications+'\n'+job.preferred_qualifications)
    relevant=[c for c in clauses if re.search(r'experience|years|yrs|qualifications|prefer|backend|back.end|apis?\b|distributed|software|manual|manage|support|remote|hybrid|office|india|worldwide|eligible|sponsor|authori[sz]|only|excluded',c,re.I)]
    excerpt='\n'.join(relevant)
    data['description']=''
    data['required_qualifications']=''
    data['preferred_qualifications']=''
    data['policy_excerpt']=excerpt[:2400]
    data['evidence_truncated']=len(excerpt)>2400
    for name in ('posted_at','updated_at','first_seen_at','last_seen_at'):
        value=data.get(name)
        if isinstance(value,datetime):data[name]=value.isoformat()
    return json.loads(json.dumps(data))


def restore_job(data):
    raw=dict(data)
    excerpt=raw.pop('policy_excerpt','')
    truncated=raw.pop('evidence_truncated',False)
    raw['description']=excerpt
    if truncated:
        # A clipped proof must not become a more permissive automatic delivery decision.
        raw['delivery_evidence_uncertain']=True
    for name in ('posted_at','updated_at','first_seen_at','last_seen_at'):
        if raw.get(name):raw[name]=datetime.fromisoformat(raw[name])
    raw['structured_locations']=tuple(JobLocation(**loc) for loc in raw.get('structured_locations',[]))
    for name in ('eligible_countries','excluded_countries','geographical_evidence','match_reasons','target_regions'):
        raw[name]=tuple(raw.get(name,()))
    if raw.get('match_classification'):raw['match_classification']=MatchClassification(raw['match_classification'])
    return Job(**{k:v for k,v in raw.items() if k in {f.name for f in fields(Job)}})


class HistoryConflict(Exception):
    pass


def empty_history():
    return {name:{} for name in ('jobs','observations','baselines','notifications','health')}


class HistoryPlan:
    def __init__(self,state,now):
        import copy
        self.original=state
        self.state=copy.deepcopy(state)
        self.now=now.isoformat()
        self.changes=empty_history()
        self.new_jobs=0
        self.rejected=0
        self.aliases={}
        for record in self.state['jobs'].values():
            for key in record['keys']:self.aliases.setdefault(key,set()).add(self.root(record['id']))
        self.index={key:next(iter(roots)) for key,roots in self.aliases.items() if len(roots)==1}

    def root(self,job_id):
        visited=set()
        while self.state['jobs'].get(job_id,{}).get('redirect_to') and job_id not in visited:
            visited.add(job_id);job_id=self.state['jobs'][job_id]['redirect_to']
        return job_id

    def put(self,table,record):
        self.state[table][record['id']]=record
        old=self.original[table].get(record['id'])
        if table in {'jobs','observations'} and old and {k:v for k,v in old.items() if k!='last_seen_at'}=={k:v for k,v in record.items() if k!='last_seen_at'}:
            self.changes[table][record['id']]={'id':record['id'],'last_seen_at':record['last_seen_at'],'_touch':True}
        else:self.changes[table][record['id']]=record

    def observe(self,job):
        keys=identity_keys(job)
        if not keys or not job.company_id:
            self.rejected+=1;return None
        matches=set()
        requisition=('req:'+job.company_id+':'+job.employer_requisition_id.strip()
                     if job.employer_requisition_verified and job.employer_requisition_id else None)
        for key in keys:
            roots={self.root(i) for i in self.aliases.get(key,set())}
            if any(self.state['jobs'][i]['company_id']!=job.company_id for i in roots):
                self.rejected+=1;return None
            if requisition:
                # Explicit distinct requisitions override a reused source ID or application URL.
                roots={i for i in roots if not {k for k in self.state['jobs'][i]['keys'] if k.startswith('req:')} - {requisition}}
            elif len(roots)>1:
                # A reused weak alias cannot map an unqualified observation to either vacancy.
                continue
            matches.update(roots)
        if matches:
            # Preserve an already delivered canonical lineage when late strong evidence bridges records.
            delivered={self.root(n['job_id']) for n in self.state['notifications'].values() if n['state']=='DELIVERED'}
            chosen=min(matches,key=lambda i:(i not in delivered,self.state['jobs'][i]['first_seen_at'],i))
        else:
            fresh=next((key for key in keys if key not in self.aliases),None)
            if fresh is None:
                self.rejected+=1;return None
            chosen=internal_id(fresh);self.new_jobs+=1
            self.put('jobs',dict(id=chosen,company_id=job.company_id,keys=[],payload={},first_seen_at=self.now,last_seen_at=self.now,redirect_to=None))
        record=dict(self.state['jobs'][chosen])
        all_keys=set(keys)|set(record['keys'])
        for other in matches-{chosen}:
            old=dict(self.state['jobs'][other]);all_keys.update(old['keys']);old['redirect_to']=chosen;self.put('jobs',old)
        record['keys']=sorted(all_keys);record['last_seen_at']=self.now
        # Official observations win descriptive ties; last observation timestamps remain separate.
        score=(8 if job.source in ATS_SOURCES else 4 if job.official_application_verified else 1)+int(job.employer_requisition_verified)
        if score>=record.get('quality',0):
            record['payload']=compact_job(replace(job,canonical_job_id=chosen));record['quality']=score
        record['updated_at']=job.updated_at.isoformat() if job.updated_at else record.get('updated_at')
        record['posted_at']=job.posted_at.isoformat() if job.posted_at else record.get('posted_at')
        self.put('jobs',record)
        for key in all_keys:
            roots={self.root(i) for i in self.aliases.get(key,set())}|{chosen}
            self.aliases[key]=roots
            if len(roots)==1:self.index[key]=chosen
            else:self.index.pop(key,None)
        obs_id=internal_id(source_key(job))
        old=self.state['observations'].get(obs_id)
        self.put('observations',dict(id=obs_id,job_id=chosen,source=job.source,source_id=job.job_id,
            board=job.board_identifier,original_url=safe_url(job.url),canonical_posting_url=canonical_url(job.url),
            official_url=canonical_url(job.canonical_posting_url or job.official_application_url) if job.official_application_verified else None,
            requisition_id=job.employer_requisition_id if job.employer_requisition_verified else None,
            first_seen_at=old['first_seen_at'] if old else self.now,last_seen_at=self.now,
            posted_at=job.posted_at.isoformat() if job.posted_at else None,
            updated_at=job.updated_at.isoformat() if job.updated_at else None,payload=compact_job(job)))
        return chosen

    def queue(self,job_id,watch,baseline=False,legacy=False):
        root=self.root(job_id)
        equivalents=[n for n in self.state['notifications'].values() if self.root(n['job_id'])==root and n['channel_id']==watch.channel_id]
        if any(n['state'] in {'DELIVERED','DELIVERY_UNKNOWN','PERMANENT_FAILURE'} or n.get('reason') in {'baseline','legacy_seen'} for n in equivalents):
            for n in equivalents:
                if n['state'] in {'PENDING','RETRYABLE'}:
                    self.put('notifications',dict(n,state='SUPPRESSED',reason='merged duplicate'))
            return
        if equivalents:
            keep=min(equivalents,key=lambda n:n['id'])
            for n in equivalents:
                if n['id']!=keep['id'] and n['state'] not in {'DELIVERED','DELIVERY_UNKNOWN'}:
                    self.put('notifications',dict(n,state='SUPPRESSED',reason='merged duplicate'))
            if keep['state']=='SUPPRESSED' and keep.get('reason')=='eligibility':
                self.put('notifications',dict(keep,state='PENDING',next_retry_at=self.now,reason='eligibility confirmed'))
            return
        nid=internal_id(f'notify:{root}:{watch.channel_id}')
        self.put('notifications',dict(id=nid,job_id=root,channel_id=watch.channel_id,guild_id=watch.guild_id,
            watch_id=watch.id,state='SUPPRESSED' if baseline or legacy else 'PENDING',
            reason='legacy_seen' if legacy else 'baseline' if baseline else 'newly eligible/discovered',
            created_at=self.now,attempts=0,next_retry_at=self.now,last_error=None,delivered_at=None,
            message_id=None,claim_token=None,lease_until=None,dispatch_started=False))


def deduplicate_jobs(jobs):
    """Read-only strong-evidence union; manual search never changes durable state."""
    from datetime import timezone
    plan=HistoryPlan(empty_history(),datetime.now(timezone.utc))
    resolved=[];uncertain=[]
    for job in jobs:
        canonical=plan.observe(job)
        if canonical is None:uncertain.append(job)
        else:resolved.append((canonical,job))
    groups={}
    for canonical,job in resolved:groups.setdefault(plan.root(canonical),[]).append(job)
    return [max(values,key=lambda j:(j.source in ATS_SOURCES,j.official_application_verified,j.posted_at.timestamp() if j.posted_at else 0))
            for values in groups.values()]+uncertain
