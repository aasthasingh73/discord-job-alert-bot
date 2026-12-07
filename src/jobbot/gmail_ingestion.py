"""Shared bounded Gmail intake and two normal source-interface adapters."""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import re
import time

from .alert_parsers import authenticated_sender, mime_bodies, parse_alert, parser_digest
from .gmail_auth import TokenProvider, GmailAuthError
from .gmail_client import GmailClient, GmailError
from .gmail_store import GmailStore
from .job_history import internal_id, source_key
from .sources.base import JobSource, ScanUnit, SourceBatch
from .store import DatabaseError


class GmailIngestion:
    def __init__(self, config, manifest, registry, *, client=None, store=None):
        self.config, self.manifest, self.registry = config, manifest, registry
        identity = config.account+'|'+','.join(sorted(config.labels.values()))+'|'+parser_digest()
        self.mailbox = hashlib.sha256(identity.encode()).hexdigest()
        self.client = client or GmailClient(TokenProvider(config.token_file,config.token_json))
        self.store = store or GmailStore(registry.backend,self.mailbox)
        self._lock, self._cached_until = asyncio.Lock(), 0
        self.jobs = {'naukri':[], 'cutshort':[]}
        self.error, self.retry_after, self._labels_verified = None, 0, False

    async def sync(self):
        async with self._lock:
            if time.monotonic() < self._cached_until:return
            self.error, self.retry_after = None, 0
            self._deadline = time.monotonic()+70
            try:
                async with asyncio.timeout(90):
                    await self._sync()
                self.jobs = await self.store.pending()
            except (GmailError,GmailAuthError,DatabaseError,ValueError,KeyError,TypeError,AttributeError,asyncio.TimeoutError) as exc:
                self.error = type(exc).__name__
                self.retry_after = max(3600,getattr(exc,'retry_after',0) or 0)
                # No in-memory fallback can consume or lose a persistent cursor.
                self.jobs = {'naukri':[], 'cutshort':[]}
                if isinstance(exc,GmailError):
                    try:
                        revision,cursor=await self.store.load()
                        now=datetime.now(timezone.utc)
                        cursor=cursor or dict(history=None,page_token=None,pending=[],baseline_at=now.isoformat())
                        cursor['retry_at']=(now+timedelta(seconds=self.retry_after)).isoformat()
                        await self.store.save(revision,cursor,[])
                    except (DatabaseError,ValueError):pass
            self._cached_until = time.monotonic()+3600

    async def request(self, path, params=None):
        remaining=self._deadline-time.monotonic()
        if remaining<=1:raise GmailError('batch_time_budget')
        try:
            async with asyncio.timeout(min(12,remaining)):
                return await self.client.get(path,params)
        except asyncio.TimeoutError:
            raise GmailError('request_timeout') from None

    async def _sync(self):
        revision, cursor = await self.store.load()
        now = datetime.now(timezone.utc)
        if cursor and cursor.get('retry_at') and datetime.fromisoformat(cursor['retry_at']) > now:
            self.error='provider_backoff';self.retry_after=(datetime.fromisoformat(cursor['retry_at'])-now).total_seconds();return
        profile = await self.request('profile')
        if profile.get('emailAddress','').lower() != self.config.account:
            raise GmailAuthError('Dedicated mailbox mismatch')
        history = str(profile.get('historyId',''))
        if not history.isdigit():raise ValueError('Missing Gmail history ID')
        if not self._labels_verified:
            for label in self.config.labels.values():
                result = await self.request('labels/'+label)
                if result.get('id') != label or result.get('type') != 'user':raise ValueError('A dedicated user label is required')
            self._labels_verified=True
        if cursor is None or not cursor.get('history'):
            await self.store.save(revision,{'history':history,'page_token':None,'pending':[],
                'baseline_at':now.isoformat()}, [])
            return
        messages=[]
        try:
            if not cursor['pending']:
                for _ in range(2):
                    params=[('startHistoryId',cursor['history']),('maxResults','100'),
                            ('historyTypes','messageAdded'),('historyTypes','labelAdded')]
                    if cursor.get('page_token'):params.append(('pageToken',cursor['page_token']))
                    try: page=await self.request('history',params)
                    except GmailError as exc:
                        if exc.status!=404:raise
                        # Expired cursors get a fresh baseline, never a full-mailbox replay.
                        cursor.update(history=history,page_token=None,pending=[],baseline_at=now.isoformat(),resynced=True)
                        break
                    found={item['id']:item for item in cursor['pending']}
                    if not isinstance(page.get('history',[]),list):raise ValueError('Invalid Gmail history')
                    for event in page.get('history',[]):
                        for field in ('messagesAdded','labelsAdded'):
                            for item in event.get(field,[]):
                                msg=item.get('message',{});labels=set(msg.get('labelIds',[]))|set(item.get('labelIds',[]))
                                if re.fullmatch(r'[A-Za-z0-9_-]{1,100}',str(msg.get('id',''))) and labels & set(self.config.labels.values()):
                                    old=found.setdefault(msg['id'],dict(id=msg['id'],labels=[],attempts=0))
                                    old['labels']=sorted(set(old['labels'])|labels)
                    if len(found)>200:raise ValueError('Gmail history batch exceeded intake budget')
                    cursor['pending']=list(found.values())
                    cursor['page_token']=page.get('nextPageToken')
                    if not cursor['page_token']:
                        next_history=str(page.get('historyId',history))
                        if not next_history.isdigit():raise ValueError('Invalid Gmail history cursor')
                        cursor['history']=next_history;break
            began=time.monotonic();job_count=0
            for item in list(cursor['pending'])[:20]:
                if time.monotonic()-began>45:break
                providers=[p for p,label in self.config.labels.items() if label in item['labels']]
                provider=providers[0] if len(providers)==1 else ''
                record=dict(id=item['id'],provider=provider,received_at=now,state='rejected',jobs=[])
                if provider:
                    try:
                        meta=await self.request('messages/'+item['id'], [('format','metadata'),
                            ('metadataHeaders','From'),('metadataHeaders','Authentication-Results')])
                        allowed=self.manifest['providers'][provider]['senders']
                        if meta.get('id')!=item['id']:raise ValueError('Message identity mismatch')
                        if ((set(meta.get('labelIds',[])) & set(self.config.labels.values()))=={self.config.labels[provider]}
                                and authenticated_sender(meta.get('payload',{}).get('headers',[]),provider,allowed)):
                            full=await self.request('messages/'+item['id'], {'format':'full'})
                            if full.get('id')!=item['id']:raise ValueError('Message identity mismatch')
                            received=datetime.fromtimestamp(int(full['internalDate'])/1000,timezone.utc)
                            record['received_at']=received
                            if (received<=now+timedelta(minutes=5) and received>=datetime.fromisoformat(cursor['baseline_at'])
                                    and received>=now-timedelta(days=30)
                                    and (set(full.get('labelIds',[])) & set(self.config.labels.values()))=={self.config.labels[provider]}
                                    and authenticated_sender(full.get('payload',{}).get('headers',[]),provider,allowed)):
                                jobs=parse_alert(provider,mime_bodies(full['payload']),self.registry)
                                if job_count+len(jobs)>100:break
                                job_count+=len(jobs);record.update(state='parsed',jobs=jobs)
                    except GmailError as exc:
                        if exc.status!=404:raise
                        record['state']='deleted'
                    except (ValueError,TypeError,KeyError):
                        record['state']='invalid_template'
                messages.append(record);cursor['pending'].remove(item)
        except GmailError as exc:
            cursor['retry_at']=(now+timedelta(seconds=exc.retry_after)).isoformat()
            self.error='GmailError';self.retry_after=exc.retry_after
        await self.store.save(revision,cursor,messages)

    async def close(self):
        await self.client.close()


class GmailAlertSource(JobSource):
    min_poll_interval_seconds = 3600
    undated = True
    requires_validated_alert = True

    def __init__(self, engine, provider):
        self.engine,self.provider=engine,provider
        self.name='gmail_'+provider;self.label=provider.title()+' email alerts'
        self._versions={}

    async def fetch(self, query, window):
        return (await self.fetch_result(query,window)).jobs

    async def fetch_result(self, query, window, *, board_due=None):
        await self.engine.sync()
        jobs=self.engine.jobs[self.provider]
        self._versions={j.job_id:j.ingestion_revision for j in jobs}
        return SourceBatch([ScanUnit('verified-label-v1',list(jobs),complete=not self.engine.error,
            error=self.engine.error,retry_after=self.engine.retry_after,new_items_only=True)])

    async def acknowledge_observed(self, history):
        versions=[]
        for row in history['observations'].values():
            if row['source']!=self.name:continue
            version=row['payload'].get('ingestion_revision')
            if version is not None and self._versions.get(row['source_id'])==version:
                versions.append((row['source_id'],version))
        await self.engine.store.acknowledge(self.provider,versions)

    async def close(self):
        await self.engine.close()
