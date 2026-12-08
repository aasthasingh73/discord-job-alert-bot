"""Batched history persistence and leased outbox using the existing asyncpg backend.

All HTTP/Discord work is outside these short transactions. Tables keep compact
records; indexed outbox states and channel identity are PostgreSQL constraints.
"""
import asyncio
import copy
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
import json
from uuid import uuid4

from .job_history import empty_history, HistoryConflict

TABLES={'jobs':'jobbot_jobs','observations':'jobbot_job_observations','baselines':'jobbot_scan_baselines',
        'notifications':'jobbot_notifications','health':'jobbot_poll_health'}
SCHEMA='''
CREATE TABLE IF NOT EXISTS jobbot_poll_state (
 id integer PRIMARY KEY CHECK(id=1),revision bigint NOT NULL DEFAULT 0,
 owner text,lease_until timestamptz,last_completed_at timestamptz
);
ALTER TABLE jobbot_poll_state ADD COLUMN IF NOT EXISTS last_completed_at timestamptz;
INSERT INTO jobbot_poll_state(id) VALUES(1) ON CONFLICT DO NOTHING;
'''+''.join(f'CREATE TABLE IF NOT EXISTS {table} (id text PRIMARY KEY,record jsonb NOT NULL,version bigint NOT NULL);\n' for table in TABLES.values())+'''
CREATE UNIQUE INDEX IF NOT EXISTS jobbot_notification_identity ON jobbot_notifications
 ((record->>'job_id'),((record->>'channel_id')::bigint));
CREATE INDEX IF NOT EXISTS jobbot_notification_state ON jobbot_notifications ((record->>'state'));
CREATE INDEX IF NOT EXISTS jobbot_observation_source ON jobbot_job_observations ((record->>'source'));
CREATE TABLE IF NOT EXISTS jobbot_legacy_deliveries (
 channel_id bigint NOT NULL,uid text NOT NULL,PRIMARY KEY(channel_id,uid)
);
INSERT INTO jobbot_legacy_deliveries(channel_id,uid)
 SELECT channel_id,source||':'||job_id FROM jobbot_seen ON CONFLICT DO NOTHING;
'''
SNAPSHOT_BATCH_SIZE=200

# Share only a bounded vocabulary of normalized record field names, never values.
_HISTORY_KEYS={}
def _record_object(items):
    result={}
    for key,value in items:
        if key in _HISTORY_KEYS:key=_HISTORY_KEYS[key]
        elif len(_HISTORY_KEYS)<256:_HISTORY_KEYS[key]=key
        result[key]=value
    return result

def _decode_record(raw):
    return json.loads(raw,object_pairs_hook=_record_object) if isinstance(raw,str) else raw

LEASE_SECONDS=1200
CLAIM_SECONDS=300
MAX_ATTEMPTS=5


def _now(value):
    return datetime.fromisoformat(value) if isinstance(value,str) else value


class HistoryStore:
    def __init__(self,backend):
        self.backend=backend;self.state=empty_history();self.version=-1;self.legacy=set()
        self.owner=str(uuid4());self.ready=False;self.last_completed_at=None;self._active_cycle=False
        self.memory=not hasattr(backend,'_pool')
        if self.memory and not hasattr(backend,'_history_data'):
            backend._history_data=empty_history();backend._history_version=0
            backend._history_owner=None;backend._history_lease=None
            backend._history_lock=asyncio.Lock();backend._legacy_deliveries=set()

    async def _execute(self,conn,query,*args,fetch=False):
        self.backend.ops+=1
        return await (conn.fetch(query,*args) if fetch else conn.execute(query,*args))

    async def sync(self):
        if self.memory:
            self.backend.ops+=1
            self.backend._legacy_deliveries.update((c,f'{s}:{j}') for c,s,j in self.backend.seen)
            self.state=copy.deepcopy(self.backend._history_data);self.version=self.backend._history_version
            self.legacy=set(self.backend._legacy_deliveries);self.last_completed_at=getattr(self.backend,"_history_completed_at",None);self.ready=True;return
        # Paginated consistent database snapshot; no network APIs are called within it.
        try:
            async with self.backend._pool.acquire() as conn:
                async with conn.transaction(isolation='repeatable_read',readonly=True):
                    self.backend.ops+=2
                    rows=await self._execute(conn,'SELECT revision,last_completed_at FROM jobbot_poll_state WHERE id=1',fetch=True)
                    version=rows[0]['revision'];self.last_completed_at=rows[0]['last_completed_at']
                    if version!=self.version:
                        for name,table in TABLES.items():
                            if name=='health':self.state[name]={}
                            lower=-1 if name=='health' else self.version
                            cursor=''
                            while True:
                                rows=await self._execute(conn,f'SELECT id,record FROM {table} WHERE version>$1 AND version<=$2 AND id>$3 ORDER BY id LIMIT {SNAPSHOT_BATCH_SIZE}',lower,version,cursor,fetch=True)
                                for row in rows:self.state[name][row['id']]=_decode_record(row['record'])
                                if len(rows)<SNAPSHOT_BATCH_SIZE:break
                                cursor=rows[-1]['id']
                    if not self.ready:
                        cursor=(-1,'')
                        while True:
                            rows=await self._execute(conn,'SELECT channel_id,uid FROM jobbot_legacy_deliveries WHERE (channel_id,uid)>($1,$2) ORDER BY channel_id,uid LIMIT 2000',*cursor,fetch=True)
                            self.legacy.update((r['channel_id'],r['uid']) for r in rows)
                            if len(rows)<2000:break
                            cursor=(rows[-1]['channel_id'],rows[-1]['uid'])
            self.version=version;self.ready=True
        except Exception:
            self.ready=False
            from .store import DatabaseError
            raise DatabaseError('history snapshot unavailable (details redacted)') from None

    async def acquire_cycle(self,now):
        if self.memory:
            async with self.backend._history_lock:
                self.backend.ops+=1
                if self.backend._history_owner and self.backend._history_lease>now:return False
                self.backend._history_owner=self.owner;self.backend._history_lease=now+timedelta(seconds=LEASE_SECONDS)
                revision=self.backend._history_version
        else:
            rows=await self.backend._run(lambda p:p.fetch('UPDATE jobbot_poll_state SET owner=$1,lease_until=$2 WHERE id=1 AND (owner IS NULL OR lease_until<=$3) RETURNING revision',self.owner,now+timedelta(seconds=LEASE_SECONDS),now))
            if not rows:return False
            revision=rows[0]['revision']
        try:
            if not self.ready or revision!=self.version:await self.sync()
        except BaseException:
            try:await asyncio.shield(self.release_cycle())
            except Exception:pass  # The owner-token lease still bounds recovery if release is unavailable.
            raise
        self._active_cycle=True
        return True

    def _claim_version(self,version):
        # Independent claim workers may have missed another worker's changes.
        # Only an exclusive cycle can advance a complete cached snapshot.
        self.version=version if self._active_cycle else -1
        if not self._active_cycle:self.ready=False

    async def release_cycle(self,completed_at=None):
        if self.memory:
            self.backend.ops+=1
            if self.backend._history_owner==self.owner:
                self.backend._history_owner=None
                if completed_at:self.backend._history_completed_at=completed_at
        else:
            await self.backend._run(lambda p:p.execute('UPDATE jobbot_poll_state SET owner=NULL,lease_until=NULL,last_completed_at=COALESCE($2,last_completed_at) WHERE id=1 AND owner=$1',self.owner,completed_at))

        self._active_cycle=False

    async def renew(self,now):
        if self.memory:
            self.backend.ops+=1
            if self.backend._history_owner!=self.owner or self.backend._history_lease<=now:raise HistoryConflict('cycle lease expired')
            self.backend._history_lease=now+timedelta(seconds=LEASE_SECONDS)
        else:
            rows=await self.backend._run(lambda p:p.fetch('UPDATE jobbot_poll_state SET lease_until=$2 WHERE id=1 AND owner=$1 AND lease_until>$3 RETURNING revision',self.owner,now+timedelta(seconds=LEASE_SECONDS),now))
            if not rows:raise HistoryConflict('cycle lease expired')

    async def flush(self,changes,now):
        if not any(changes.values()):return
        if self.memory:
            async with self.backend._history_lock:
                if self.backend._history_owner!=self.owner or self.backend._history_lease<=now or self.backend._history_version!=self.version:raise HistoryConflict('history changed/lease expired')
                new=copy.deepcopy(self.backend._history_data)
                for name,records in changes.items():
                    for key,record in records.items():
                        if record is None:new[name].pop(key,None)
                        elif record.get('_touch'):new[name][key]['last_seen_at']=record['last_seen_at']
                        else:new[name][key]=copy.deepcopy(record)
                self.backend._history_data=new;self.backend._history_version+=1;self.backend.ops+=1
                self.version=self.backend._history_version;self.state=copy.deepcopy(new)
            return
        try:
            async with self.backend._pool.acquire() as conn:
                async with conn.transaction():
                    self.backend.ops+=2
                    rows=await self._execute(conn,'UPDATE jobbot_poll_state SET revision=revision+1 WHERE id=1 AND owner=$1 AND lease_until>$2 AND revision=$3 RETURNING revision',self.owner,now,self.version,fetch=True)
                    if not rows:raise HistoryConflict('history version/lease changed')
                    version=rows[0]['revision']
                    for name,records in changes.items():
                        if not records:continue
                        table=TABLES[name]
                        deleted=[key for key,value in records.items() if value is None]
                        if deleted:await self._execute(conn,f'DELETE FROM {table} WHERE id=ANY($1::text[])',deleted)
                        records={key:value for key,value in records.items() if value is not None}
                        if not records:continue
                        batch=list(records.values())
                        for offset in range(0,len(batch),SNAPSHOT_BATCH_SIZE):
                            await self._execute(conn,f'''INSERT INTO {table}(id,record,version)
                              SELECT value->>'id',value,$2 FROM jsonb_array_elements($1::jsonb)
                              ON CONFLICT(id) DO UPDATE SET record=CASE WHEN EXCLUDED.record ? '_touch' THEN jsonb_set({table}.record,'{{last_seen_at}}',EXCLUDED.record->'last_seen_at') ELSE EXCLUDED.record END,version=EXCLUDED.version''',json.dumps(batch[offset:offset+SNAPSHOT_BATCH_SIZE]),version)
            for name,records in changes.items():
                for key,record in records.items():
                    if record is None:self.state[name].pop(key,None)
                    elif record.get('_touch'):self.state[name][key]['last_seen_at']=record['last_seen_at']
                    else:self.state[name][key]=copy.deepcopy(record)
            self.version=version
        except HistoryConflict:raise
        except Exception:
            from .store import DatabaseError
            raise DatabaseError('history transaction failed (details redacted)') from None

    async def claim(self,now,limit=15,channel_id=None,worker=None):
        token=worker or str(uuid4())
        def eligible(n):return n['state'] in {'PENDING','RETRYABLE'} and _now(n['next_retry_at'])<=now and n['attempts']<MAX_ATTEMPTS and (channel_id is None or n['channel_id']==channel_id)
        if self.memory:
            async with self.backend._history_lock:
                recovered={}
                for n in self.backend._history_data['notifications'].values():
                    if n['state']=='PROCESSING' and _now(n['lease_until'])<=now:
                        n.update(state='DELIVERY_UNKNOWN' if n.get('dispatch_started') else 'RETRYABLE',
                                 last_error='expired dispatched claim' if n.get('dispatch_started') else 'expired unstarted claim',next_retry_at=now.isoformat(),
                                 attempts=n['attempts'] if n.get('dispatch_started') else max(0,n['attempts']-1))
                        recovered[n['id']]=copy.deepcopy(n)
                rows=sorted((n for n in self.backend._history_data['notifications'].values() if eligible(n)),key=lambda n:(n['created_at'],n['id']))[:limit]
                for n in rows:n.update(state='PROCESSING',claim_token=token,lease_until=(now+timedelta(seconds=CLAIM_SECONDS)).isoformat(),dispatch_started=False,attempts=n['attempts']+1)
                self.backend._history_version+=1;self.backend.ops+=1
                self._claim_version(self.backend._history_version)
                self.state['notifications'].update(recovered)
                self.state['notifications'].update({n['id']:copy.deepcopy(n) for n in rows})
                return copy.deepcopy(rows)
        try:
            async with self.backend._pool.acquire() as conn:
                async with conn.transaction():
                    self.backend.ops+=2
                    version=(await self._execute(conn,'UPDATE jobbot_poll_state SET revision=revision+1 WHERE id=1 RETURNING revision',fetch=True))[0]['revision']
                    recovered=await self._execute(conn,"""UPDATE jobbot_notifications SET record=record||jsonb_build_object(
                        'state',CASE WHEN (record->>'dispatch_started')::boolean THEN 'DELIVERY_UNKNOWN' ELSE 'RETRYABLE' END,
                        'last_error','expired processing claim','next_retry_at',$1::text,
                        'attempts',CASE WHEN (record->>'dispatch_started')::boolean THEN (record->>'attempts')::int ELSE greatest(0,(record->>'attempts')::int-1) END),version=$2
                        WHERE record->>'state'='PROCESSING' AND (record->>'lease_until')::timestamptz<=$1::text::timestamptz RETURNING record""",now.isoformat(),version,fetch=True)
                    rows=await self._execute(conn,"""WITH candidates AS (
                        SELECT id FROM jobbot_notifications WHERE record->>'state' IN ('PENDING','RETRYABLE')
                        AND (record->>'next_retry_at')::timestamptz<=$1::text::timestamptz AND (record->>'attempts')::int<$4
                        AND ($5::bigint IS NULL OR (record->>'channel_id')::bigint=$5)
                        ORDER BY record->>'created_at',id LIMIT $2 FOR UPDATE SKIP LOCKED)
                        UPDATE jobbot_notifications n SET record=n.record||jsonb_build_object('state','PROCESSING',
                          'claim_token',$3::text,'lease_until',$6::text,'dispatch_started',false,'attempts',(n.record->>'attempts')::int+1),version=$7
                        FROM candidates c WHERE n.id=c.id RETURNING n.record""",now.isoformat(),limit,token,MAX_ATTEMPTS,channel_id,(now+timedelta(seconds=CLAIM_SECONDS)).isoformat(),version,fetch=True)
            decode=lambda row:_decode_record(row['record'])
            values=[decode(r) for r in rows]
            self.state['notifications'].update({n['id']:n for n in [*(decode(r) for r in recovered),*values]});self._claim_version(version)
            return values
        except Exception:
            from .store import DatabaseError
            raise DatabaseError('notification claim failed (details redacted)') from None

    async def update_claims(self,rows,now,*,dispatch=False,state=None,message_id=None,error=None,retry_after=None):
        updates=[]
        for original in rows:
            n=dict(original)
            if dispatch:n['dispatch_started']=True
            else:
                n.update(state=state,last_error=error,message_id=str(message_id) if message_id is not None else None)
                if state=='DELIVERED':n['delivered_at']=now.isoformat()
                if state=='RETRYABLE':
                    if error=='registry unavailable':n['attempts']=max(0,n['attempts']-1)
                    if n['attempts']>=MAX_ATTEMPTS:n['state']='PERMANENT_FAILURE'
                    wait=max(min(3600,60*2**max(0,n['attempts']-1)),min(86400,retry_after or 0))
                    n['next_retry_at']=(now+timedelta(seconds=wait)).isoformat()
                if state=='SUPPRESSED':n['reason']='eligibility'
            updates.append(n)
        if not updates:return
        if self.memory:
            async with self.backend._history_lock:
                for n in updates:
                    current=self.backend._history_data['notifications'][n['id']]
                    if current['state']!='PROCESSING' or current['claim_token']!=n['claim_token']:raise HistoryConflict('lost notification claim')
                self.backend._history_data['notifications'].update({n['id']:copy.deepcopy(n) for n in updates})
                self.backend._history_version+=1;self.backend.ops+=1;self._claim_version(self.backend._history_version)
        else:
            try:
                async with self.backend._pool.acquire() as conn:
                    async with conn.transaction():
                        self.backend.ops+=2
                        version=(await self._execute(conn,'UPDATE jobbot_poll_state SET revision=revision+1 WHERE id=1 RETURNING revision',fetch=True))[0]['revision']
                        changed=await self._execute(conn,"""WITH incoming AS (SELECT value AS r FROM jsonb_array_elements($1::jsonb))
                          UPDATE jobbot_notifications n SET record=i.r,version=$2 FROM incoming i WHERE n.id=i.r->>'id'
                          AND n.record->>'state'='PROCESSING' AND n.record->>'claim_token'=i.r->>'claim_token' RETURNING n.id""",json.dumps(updates),version,fetch=True)
                        if len(changed)!=len(updates):raise HistoryConflict('lost notification claim')
                self._claim_version(version)
            except HistoryConflict:raise
            except Exception:
                from .store import DatabaseError
                raise DatabaseError('notification acknowledgment unavailable (details redacted)') from None
        self.state['notifications'].update({n['id']:n for n in updates})

    def summary(self):
        from collections import Counter
        counts=Counter(n['state'] for n in self.state['notifications'].values())
        return dict(vacancies=sum(not j.get('redirect_to') for j in self.state['jobs'].values()),
                    observations=len(self.state['observations']),baselines=len(self.state['baselines']),**counts)
