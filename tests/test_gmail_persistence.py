import asyncio
import json
from datetime import datetime,timezone

import pytest

from jobbot.gmail_store import GmailStore
from jobbot.store import DatabaseError
from test_gmail_alerts import body
from jobbot.alert_parsers import parse_alert
from test_company_registry import registry


class Connection:
    def __init__(self):self.calls=[];self.revision=None;self.fail=False
    async def __aenter__(self):return self
    async def __aexit__(self,*args):pass
    def transaction(self):return self
    def acquire(self):return self
    async def execute(self,sql,*args):
        self.calls.append((sql,args))
        if self.fail and sql.startswith('INSERT INTO jobbot_gmail_state'):raise DatabaseError('synthetic write failure')
    async def fetchval(self,sql,*args):
        self.calls.append((sql,args))
        if 'SELECT revision' in sql:return self.revision
        return 'new-message'
    async def executemany(self,sql,args):self.calls.append((sql,args))


class Backend:
    def __init__(self):self._pool=Connection()
    async def _run(self,operation):return await operation(self._pool)


def test_gmail_save_uses_one_transaction_lock_and_compact_payload():
    async def check():
        r=await registry();j=parse_alert('naukri',[('plain',body())],r)[0]
        backend=Backend();store=GmailStore(backend,'synthetic-hash')
        await store.save(None,dict(history='10'),[dict(id='abc',provider='naukri',received_at=datetime.now(timezone.utc),state='parsed',jobs=[j])])
        calls=backend._pool.calls
        assert 'pg_advisory_xact_lock' in calls[0][0]
        payload=next(args[3] for sql,args in calls if 'INSERT INTO jobbot_gmail_jobs' in sql)
        data=json.loads(payload)
        assert data['description']=='' and 'private-marker' not in payload and 'Company:' not in payload
        assert any('INSERT INTO jobbot_gmail_state' in sql for sql,_ in calls)
        assert all('jobbot_gmail_' in sql or 'pg_advisory_xact_lock' in sql for sql,_ in calls)
        await store.acknowledge('naukri',[(j.job_id,3)])
        assert 'version=$4' in calls[-1][0] and calls[-1][1][0][-1]==3
    asyncio.run(check())


def test_gmail_cursor_cas_fails_before_insert():
    async def check():
        backend=Backend();backend._pool.revision=2;store=GmailStore(backend,'synthetic-hash')
        with pytest.raises(DatabaseError):await store.save(1,dict(history='10'),[])
        assert not any('INSERT' in sql for sql,_ in backend._pool.calls)
    asyncio.run(check())


def test_gmail_refuses_memory_only_persistence():
    from jobbot.store import MemoryBackend
    async def check():
        with pytest.raises(DatabaseError):await GmailStore(MemoryBackend(),'synthetic').load()
    asyncio.run(check())
