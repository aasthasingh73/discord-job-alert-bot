"""Synthetic fixtures exercise safety; they do not authorize real-template activation."""
import asyncio
import base64
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from conftest import run
from jobbot.alert_parsers import authenticated_sender, load_manifest, mime_bodies, parse_alert, parser_digest, posting_link
from jobbot.gmail_auth import GmailAuthError, SCOPE, TOKEN_URI, TokenProvider, secure_write
from jobbot.gmail_client import GmailError
from jobbot.gmail_config import GmailConfig
from jobbot.gmail_ingestion import GmailIngestion, GmailAlertSource
from jobbot.job_history import HistoryPlan, empty_history, compact_job
from jobbot.sources import build_sources
from test_company_registry import registry


def config(**kwargs):
    return replace(GmailConfig(True,'synthetic-jobs@gmail.com','Label_naukri','Label_cutshort','private.json','','manifest.json'),**kwargs)


def headers(provider='naukri'):
    domain='naukri.com' if provider=='naukri' else 'cutshort.io'
    return [{'name':'From','value':'alerts@'+domain}, {'name':'Authentication-Results',
        'value':f'mx.google.com; dkim=pass header.i=@{domain}; dmarc=pass header.from={domain}'}]


def link(provider):
    return 'https://www.naukri.com/job-listings-backend-123456789012' if provider=='naukri' else 'https://cutshort.io/job/backend-synthetic123'


def body(provider='naukri',kind='plain',company='Airbnb',official=True,location='Bengaluru, India',experience='3-5 years'):
    lines=[f'Company: {company}','Role: Backend Software Engineer II',f'Location: {location}',f'Experience: {experience}','Salary: INR 20-30 lakh']
    links=[link(provider)+'?auth=private-marker']
    if official:links.append('https://boards.greenhouse.io/airbnb/jobs/1234567?utm_source=alert')
    if kind=='html':return '<article>'+''.join('<div>'+line+'</div>' for line in lines)+''.join('<a href="'+u+'">Job</a>' for u in links)+'</article>'
    return '\n'.join(lines+links)


def payload(provider='naukri',kind='plain',**kwargs):
    return dict(mimeType='text/'+('html' if kind=='html' else 'plain'),headers=headers(provider),body={'data':base64.urlsafe_b64encode(body(provider,kind,**kwargs).encode()).decode()})


@pytest.mark.parametrize('provider',['naukri','cutshort'])
@pytest.mark.parametrize('kind',['plain','html'])
def test_synthetic_parser_fields_allowlist_and_safe_public_links(provider,kind):
    async def check():
        r=await registry();jobs=parse_alert(provider,mime_bodies(payload(provider,kind)),r)
        assert len(jobs)==1
        j=jobs[0]
        assert j.company=='Airbnb' and (j.yoe_min,j.yoe_max)==(3,5)
        assert j.salary_text=='INR 20-30 lakh' and j.official_application_verified
        assert not j.delivery_evidence_uncertain and '?' not in j.url
        assert 'private-marker' not in json.dumps(compact_job(j))
        assert not parse_alert(provider,[('plain',body(provider,company='Unapproved Company'))],r)
        assert 'Company:' not in compact_job(j)['policy_excerpt']
    run(check())


@pytest.mark.parametrize('overrides',[{'experience':'Not provided'},{'location':'Remote, India'}])
def test_incomplete_alert_evidence_is_quarantined(overrides):
    async def check():
        r=await registry();j=parse_alert('naukri',[('plain',body(**overrides))],r)[0]
        assert j.delivery_evidence_uncertain
    run(check())


@pytest.mark.parametrize('url',[
    'https://naukri.com.evil.test/job-listings-backend-123456789012',
    'https://www.naukri.com/unsubscribe/123456789012',
    'https://www.naukri.com/login?next=/job-listings-backend-123456789012',
    'http://www.naukri.com/job-listings-backend-123456789012',
    'https://user:secret@www.naukri.com/job-listings-backend-123456789012',
])
def test_unsafe_links_are_rejected(url):assert posting_link(url,'naukri') is None


def test_sender_spoofing_and_mime_attachments_fail_closed():
    valid=headers();assert authenticated_sender(valid,'naukri',['alerts@naukri.com'])
    assert not authenticated_sender(valid,'naukri',['other@naukri.com'])
    assert not authenticated_sender(valid+[valid[-1]],'naukri',['alerts@naukri.com'])
    assert not authenticated_sender([valid[0],dict(name='Authentication-Results',value=valid[1]['value'].replace('dmarc=pass','dmarc=fail'))],'naukri',['alerts@naukri.com'])
    p=payload();attached=dict(p,filename='private.txt')
    assert mime_bodies(attached)==[]
    assert mime_bodies(dict(mimeType='message/rfc822',parts=[p]))==[]
    with pytest.raises(ValueError):mime_bodies(dict(mimeType='multipart/mixed',parts=[p]*41))


def test_manifest_default_disabled_and_no_synthetic_activation(tmp_path):
    assert not GmailConfig.from_env().enabled
    for data in ({},[],dict(version=1,parser_sha256=parser_digest(),providers={})):
        path=tmp_path/'manifest.json';path.write_text(json.dumps(data))
        with pytest.raises(ValueError):load_manifest(path)
    async def check():
        r=await registry();settings=SimpleNamespace(gmail=config())
        assert not build_sources(None,[],r,settings=settings)
    run(check())
    assert 'synthetic-jobs@gmail.com' not in repr(config())


def test_private_token_permissions_and_scope_rejection(tmp_path):
    path=tmp_path/'secrets'/'gmail_token.json';secure_write(path,'synthetic')
    assert path.stat().st_mode & 0o777 == 0o600
    async def check():
        provider=TokenProvider(token_json=json.dumps(dict(scopes=['https://mail.google.com/'],token_uri=TOKEN_URI,refresh_token='synthetic')))
        with pytest.raises(GmailAuthError):await provider.token()
    run(check())


def test_refresh_runs_off_event_loop(monkeypatch):
    from google.oauth2.credentials import Credentials
    main_thread=threading.get_ident();calls=[]
    class Credential:
        valid=False;granted_scopes=[SCOPE];token='synthetic'
        def refresh(self,request):calls.append(threading.get_ident());self.valid=True
    monkeypatch.setattr(Credentials,'from_authorized_user_info',lambda *a,**kw:Credential())
    async def check():
        token=TokenProvider(token_json=json.dumps(dict(scopes=[SCOPE],token_uri=TOKEN_URI,refresh_token='synthetic')))
        assert await token.token()=='synthetic'
        assert await token.token()=='synthetic'
    run(check());assert len(calls)==1 and calls[0]!=main_thread


class FakeStore:
    def __init__(self,cursor=None):self.cursor=cursor;self.revision=1 if cursor else None;self.messages=[];self.saves=[];self.acks=[]
    async def load(self):return self.revision,self.cursor
    async def save(self,revision,cursor,messages):
        assert revision==self.revision
        self.cursor=json.loads(json.dumps(cursor));self.revision=(revision or 0)+1
        self.messages+=messages;self.saves.append((cursor,messages))
    async def pending(self):return {'naukri':[],'cutshort':[]}
    async def acknowledge(self,provider,versions):self.acks.append((provider,versions))


class Client:
    def __init__(self,results):self.results=results;self.calls=[]
    async def get(self,path,params=None):
        self.calls.append((path,params));result=self.results[path]
        if isinstance(result,list):result=result.pop(0)
        if isinstance(result,Exception):raise result
        return result
    async def close(self):pass


def cursor(**kwargs):
    return dict(history='1',page_token=None,pending=[],baseline_at=(datetime.now(timezone.utc)-timedelta(hours=1)).isoformat(),**kwargs)


def manifest():return {'providers':{p:{'senders':['alerts@'+d]} for p,d in [('naukri','naukri.com'),('cutshort','cutshort.io')]}}


def responses():
    return dict(profile=dict(emailAddress=config().account,historyId='10'),
        **{'labels/Label_naukri':dict(id='Label_naukri',type='user'),
           'labels/Label_cutshort':dict(id='Label_cutshort',type='user')})


def event(identifier='abc',label='Label_naukri'):
    return {'historyId':'20','history':[{'messagesAdded':[{'message':{'id':identifier,'labelIds':[label]}}]}]}


def test_initial_baseline_never_lists_old_mail():
    async def check():
        r=await registry();client=Client(responses());store=FakeStore()
        engine=GmailIngestion(config(),manifest(),r,client=client,store=store)
        await engine.sync();await engine.sync()
        assert len(client.calls)==3 and store.cursor['history']=='10' and store.messages==[]
        assert all(not p.startswith('messages') for p,_ in client.calls)
    run(check())


def test_unrelated_sender_never_fetches_full_body():
    async def check():
        r=await registry();data=responses();data['history']=event()
        data['messages/abc']=dict(id='abc',labelIds=['Label_naukri'],payload={'headers':[{'name':'From','value':'personal@example.test'}]})
        store=FakeStore(cursor());client=Client(data);engine=GmailIngestion(config(),manifest(),r,client=client,store=store)
        await engine.sync()
        assert not engine.error and len([p for p,_ in client.calls if p=='messages/abc'])==1
        assert store.messages[0]['state']=='rejected' and not store.messages[0]['jobs']
    run(check())


def test_verified_labeled_mail_commits_only_compact_jobs_with_cursor():
    async def check():
        r=await registry();data=responses();data['history']=event()
        meta=dict(id='abc',labelIds=['Label_naukri'],payload={'headers':headers()})
        full=dict(meta,internalDate=str(int(datetime.now(timezone.utc).timestamp()*1000)),payload=payload())
        data['messages/abc']=[meta,full];store=FakeStore(cursor());engine=GmailIngestion(config(),manifest(),r,client=Client(data),store=store)
        await engine.sync()
        assert not engine.error and store.cursor['history']=='20' and store.cursor['pending']==[]
        record=store.messages[0];assert record['state']=='parsed' and len(record['jobs'])==1
        assert set(record)=={'id','provider','received_at','state','jobs'}
        assert 'private-marker' not in json.dumps(compact_job(record['jobs'][0]))
    run(check())


@pytest.mark.parametrize('failure',[404,429])
def test_history_expiry_or_rate_limit_does_not_replay_mail(failure):
    async def check():
        r=await registry();data=responses();data['history']=GmailError(failure,7200)
        store=FakeStore(cursor());client=Client(data);engine=GmailIngestion(config(),manifest(),r,client=client,store=store)
        await engine.sync()
        if failure==404:assert store.cursor['history']=='10' and store.cursor['resynced']
        else:
            assert store.cursor['history']=='1' and store.cursor.get('retry_at')
            next_engine=GmailIngestion(config(),manifest(),r,client=client,store=store)
            count=len(client.calls);await next_engine.sync();assert len(client.calls)==count
        assert not any(p.startswith('messages') for p,_ in client.calls)
    run(check())


def test_account_mismatch_does_not_touch_messages():
    async def check():
        r=await registry();data=responses();data['profile']['emailAddress']='wrong@gmail.com'
        store=FakeStore();client=Client(data);engine=GmailIngestion(config(),manifest(),r,client=client,store=store)
        await engine.sync();assert engine.error=='GmailAuthError' and not store.saves and len(client.calls)==1
    run(check())


def test_official_and_email_identity_merge_and_versioned_ack():
    async def check():
        r=await registry();job=parse_alert('naukri',[('plain',body())],r)[0]
        job=replace(job,ingestion_revision=3)
        official=replace(job,source='greenhouse',job_id='1234567',url=job.official_application_url)
        plan=HistoryPlan(empty_history(),datetime.now(timezone.utc));plan.observe(official);plan.observe(job)
        assert sum(not j['redirect_to'] for j in plan.state['jobs'].values())==1
        engine=GmailIngestion(config(),manifest(),r,client=Client({}),store=FakeStore())
        source=GmailAlertSource(engine,'naukri');source._versions={job.job_id:3}
        await source.acknowledge_observed(plan.state)
        assert engine.store.acks==[('naukri',[(job.job_id,3)])]
        source._versions={job.job_id:4};await source.acknowledge_observed(plan.state)
        assert engine.store.acks[-1]==('naukri',[])
    run(check())


def test_history_pagination_and_bounded_batches_resume_without_loss():
    async def check():
        r=await registry();data=responses()
        first=event('one');first['nextPageToken']='page-2'
        second=event('two');second['nextPageToken']='page-3'
        data['history']=[first,second]
        for identifier in ('one','two'):
            data['messages/'+identifier]=dict(id=identifier,labelIds=[],payload={})
        store=FakeStore(cursor());client=Client(data);engine=GmailIngestion(config(),manifest(),r,client=client,store=store)
        await engine.sync()
        assert len([p for p,_ in client.calls if p=='history'])==2
        assert store.cursor['history']=='1' and store.cursor['page_token']=='page-3'
        assert {m['id'] for m in store.messages}=={'one','two'}
        data['history']=dict(historyId='30',history=[])
        engine._cached_until=0;await engine.sync()
        assert store.cursor['history']=='30' and store.cursor['page_token'] is None
    run(check())


def test_body_not_fetched_after_label_removal_or_ambiguous_labels():
    async def check():
        for labels in ([],['Label_naukri','Label_cutshort']):
            r=await registry();data=responses();data['history']=event()
            data['messages/abc']=dict(id='abc',labelIds=labels,payload={'headers':headers()})
            client=Client(data);engine=GmailIngestion(config(),manifest(),r,client=client,store=FakeStore(cursor()))
            await engine.sync()
            assert len([p for p,_ in client.calls if p=='messages/abc'])==1
    run(check())


def test_new_only_alert_uses_existing_routing_and_durable_outbox():
    from jobbot.sources.base import ScanUnit,SourceBatch
    from test_reliable_polling import setup,cycle
    async def check():
        poller,source,r,store,publisher,watch=await setup()
        source.name='gmail_naukri';poller.service._by_name={source.name:source}
        source.requires_validated_alert=True
        j=parse_alert('naukri',[('plain',body())],r)[0]
        source.jobs=[j]
        source.fetch_result=AsyncMock(return_value=SourceBatch([ScanUnit('verified-label-v1',[j],new_items_only=True,min_poll_interval_seconds=10800)]))
        ack=AsyncMock();source.acknowledge_observed=ack
        now=datetime.now(timezone.utc)
        first=await cycle(poller,now)
        assert first.completed and first.posted==1 and first.baselined==0
        assert ack.await_count==1
        health=next(iter(poller.history.state['health'].values()))
        assert datetime.fromisoformat(health['next_eligible_at'])==now+timedelta(hours=3)
        second=await cycle(poller,now+timedelta(hours=3))
        assert second.completed and second.posted==0 and len(publisher.messages)==1
    run(check())


def test_uncertain_email_cannot_queue_notification():
    from jobbot.sources.base import ScanUnit,SourceBatch
    from test_reliable_polling import setup,cycle
    async def check():
        poller,source,r,store,publisher,watch=await setup()
        source.name='gmail_naukri';poller.service._by_name={source.name:source};source.requires_validated_alert=True
        j=parse_alert('naukri',[('plain',body(experience='Not provided'))],r)[0]
        source.fetch_result=AsyncMock(return_value=SourceBatch([ScanUnit('verified-label-v1',[j],new_items_only=True)]))
        result=await cycle(poller,datetime.now(timezone.utc))
        assert result.completed and not publisher.messages and not poller.history.state['notifications']
    run(check())


def test_local_authorization_writes_only_private_verified_token(monkeypatch,tmp_path,capsys):
    import importlib.util
    from google_auth_oauthlib.flow import InstalledAppFlow
    import requests
    spec=importlib.util.spec_from_file_location('authorize_jobbot_gmail','scripts/authorize_gmail.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    client=tmp_path/'client_secret.json';client.write_text(json.dumps({'installed':{'token_uri':TOKEN_URI,'auth_uri':'https://accounts.google.com/o/oauth2/auth'}}))
    refresh=[]
    class Credential:
        refresh_token='synthetic-refresh-secret';token='synthetic-access-secret';scopes=[SCOPE];granted_scopes=[SCOPE]
        def refresh(self,request):refresh.append(True)
        def to_json(self):return json.dumps(dict(refresh_token=self.refresh_token,token=self.token,scopes=[SCOPE],token_uri=TOKEN_URI))
    class Flow:
        def run_local_server(self,**kwargs):
            assert kwargs['host']=='127.0.0.1' and kwargs['port']==0 and kwargs['access_type']=='offline'
            return Credential()
    monkeypatch.setattr(InstalledAppFlow,'from_client_config',lambda data,scopes,**kw:Flow())
    calls=[]
    def get(url,**kwargs):
        calls.append(url);assert kwargs['allow_redirects'] is False and kwargs['timeout']==15
        data={'emailAddress':config().account} if url.endswith('profile') else {'labels':[
            {'id':'Label_naukri','name':'JobAlerts/Naukri','type':'user'},
            {'id':'Label_cutshort','name':'JobAlerts/Cutshort','type':'user'}]}
        return SimpleNamespace(status_code=200,json=lambda:data)
    monkeypatch.setattr(requests,'get',get)
    token=tmp_path/'secrets'/'gmail_token.json'
    args=SimpleNamespace(client_file=str(client),token_file=str(token),expected_account=config().account,
        naukri_label='JobAlerts/Naukri',cutshort_label='JobAlerts/Cutshort')
    import logging
    previous=logging.root.manager.disable
    try:module.main(args)
    finally:logging.disable(previous)
    assert refresh and config(token_file=str(token)).authorization_verified()
    output=capsys.readouterr().out
    assert 'secret' not in output and config().account not in output and 'GMAIL_NAUKRI_LABEL_ID=Label_naukri' in output
    assert len(calls)==2 and token.stat().st_mode&0o777==0o600


def test_portal_only_job_can_notify_and_remains_deduplicated_after_restart():
    from jobbot.sources.base import ScanUnit,SourceBatch
    from test_reliable_polling import setup,cycle
    from jobbot.poller import Poller
    async def check():
        p,s,r,store,pub,w=await setup()
        s.name='gmail_naukri';s.requires_validated_alert=True;p.service._by_name={s.name:s}
        j=parse_alert('naukri',[('plain',body(official=False))],r)[0]
        assert not j.official_application_verified and not j.delivery_evidence_uncertain
        s.fetch_result=AsyncMock(return_value=SourceBatch([ScanUnit('verified-label-v1',[j],new_items_only=True)]))
        now=datetime.now(timezone.utc);first=await cycle(p,now)
        assert first.completed and first.posted==1
        restarted=Poller(p.service,store,pub)
        again=await cycle(restarted,now+timedelta(hours=1))
        assert again.completed and again.posted==0 and len(pub.messages)==1
    run(check())


def test_fingerprint_is_uncertainty_signal_never_a_canonical_merge():
    async def check():
        r=await registry();now=datetime.now(timezone.utc)
        email=parse_alert('naukri',[('plain',body(official=False))],r)[0]
        official=replace(email,source='greenhouse',job_id='different',url='https://boards.greenhouse.io/airbnb/jobs/7654321',official_application_verified=True,official_application_url='https://boards.greenhouse.io/airbnb/jobs/7654321')
        plan=HistoryPlan(empty_history(),now);a=plan.observe(email);b=plan.observe(official)
        assert a!=b and plan.email_duplicate_uncertain(a,10) and not plan.email_duplicate_uncertain(b,10)
        from types import SimpleNamespace
        watch=SimpleNamespace(channel_id=10,guild_id=1,id=1)
        plan.queue(a,watch)
        restarted=HistoryPlan(plan.state,now+timedelta(hours=1))
        assert restarted.email_duplicate_uncertain(b,10)
        # Explicit distinct requisitions disambiguate otherwise identical public facts.
        email=replace(email,employer_requisition_verified=True,employer_requisition_id='R1')
        official=replace(official,employer_requisition_verified=True,employer_requisition_id='R2')
        fresh=HistoryPlan(empty_history(),now);a=fresh.observe(email);b=fresh.observe(official)
        assert not fresh.email_duplicate_uncertain(a,10)
    run(check())


def test_missing_salary_does_not_reject_valid_portal_alert():
    async def check():
        r=await registry();sample=body(official=False).replace('Salary: INR 20-30 lakh\n','')
        j=parse_alert('naukri',[('plain',sample)],r)[0]
        assert j.salary_text is None and not j.delivery_evidence_uncertain
        from jobbot.personal_policy import evaluate_job
        assert evaluate_job(j).match_classification.value!='REJECTED'
    run(check())


def test_history_plan_copy_on_write_preserves_failed_cycle_snapshot():
    import copy
    async def check():
        r=await registry();now=datetime.now(timezone.utc);j=parse_alert('naukri',[('plain',body())],r)[0]
        initial=HistoryPlan(empty_history(),now);initial.observe(j)
        snapshot=copy.deepcopy(initial.state)
        plan=HistoryPlan(initial.state,now+timedelta(hours=1));root=plan.observe(replace(j,title='Software Engineer II'))
        plan.queue(root,SimpleNamespace(channel_id=10,guild_id=1,id=1))
        assert initial.state==snapshot
        assert not initial.state['notifications'] and plan.state['notifications']
    run(check())
