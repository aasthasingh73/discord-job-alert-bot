"""Compact durable Gmail intake in the existing PostgreSQL database only."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json

from .job_history import compact_job, restore_job
from .store import DatabaseError

SCHEMA = '''CREATE TABLE IF NOT EXISTS jobbot_gmail_state (
 mailbox text PRIMARY KEY, revision bigint NOT NULL, cursor jsonb NOT NULL);
CREATE TABLE IF NOT EXISTS jobbot_gmail_messages (
 mailbox text NOT NULL,message_id text NOT NULL,provider text NOT NULL,
 received_at timestamptz NOT NULL,state text NOT NULL,PRIMARY KEY(mailbox,message_id));
CREATE TABLE IF NOT EXISTS jobbot_gmail_jobs (
 mailbox text NOT NULL,provider text NOT NULL,job_id text NOT NULL,
 version bigint NOT NULL DEFAULT 1,payload jsonb NOT NULL,
 received_at timestamptz NOT NULL,acked_at timestamptz,
 PRIMARY KEY(mailbox,provider,job_id));'''


class GmailStore:
    def __init__(self, backend, mailbox):
        self.backend, self.mailbox, self.ready = backend, mailbox, False

    async def initialize(self):
        if getattr(self.backend, '_pool', None) is None:
            raise DatabaseError('Gmail ingestion requires persistent PostgreSQL')
        if not self.ready:
            await self.backend._run(lambda pool: pool.execute(SCHEMA))
            self.ready = True

    async def load(self):
        await self.initialize()
        row = await self.backend._run(lambda pool: pool.fetchrow(
            'SELECT revision,cursor FROM jobbot_gmail_state WHERE mailbox=$1', self.mailbox))
        return (row['revision'], json.loads(row['cursor'])) if row else (None, None)

    async def save(self, revision, cursor, messages):
        async def operation(pool):
            async with pool.acquire() as conn, conn.transaction():
                await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1,0))", 'jobbot:gmail:'+self.mailbox)
                old = await conn.fetchval('SELECT revision FROM jobbot_gmail_state WHERE mailbox=$1 FOR UPDATE', self.mailbox)
                if old != revision:
                    raise DatabaseError('Gmail cursor changed concurrently; retry without advancing')
                for message in messages:
                    inserted = await conn.fetchval('''INSERT INTO jobbot_gmail_messages VALUES($1,$2,$3,$4,$5)
                        ON CONFLICT DO NOTHING RETURNING message_id''', self.mailbox, message['id'],
                        message['provider'], message['received_at'], message['state'])
                    if not inserted:continue
                    for job in message['jobs']:
                        payload = json.dumps(compact_job(job), sort_keys=True)
                        await conn.execute('''INSERT INTO jobbot_gmail_jobs
                            (mailbox,provider,job_id,payload,received_at) VALUES($1,$2,$3,$4::jsonb,$5)
                            ON CONFLICT(mailbox,provider,job_id) DO UPDATE SET
                            version=jobbot_gmail_jobs.version+1,payload=EXCLUDED.payload,
                            received_at=EXCLUDED.received_at,acked_at=NULL
                            WHERE jobbot_gmail_jobs.payload IS DISTINCT FROM EXCLUDED.payload''',
                            self.mailbox, message['provider'], job.job_id, payload, message['received_at'])
                new_revision = (revision or 0)+1
                await conn.execute('''INSERT INTO jobbot_gmail_state VALUES($1,$2,$3::jsonb)
                    ON CONFLICT(mailbox) DO UPDATE SET revision=EXCLUDED.revision,cursor=EXCLUDED.cursor''',
                    self.mailbox, new_revision, json.dumps(cursor))
                # Only compact intake bookkeeping; canonical jobs/notifications are untouched.
                cutoff = datetime.now(timezone.utc)-timedelta(days=30)
                await conn.execute('DELETE FROM jobbot_gmail_messages WHERE mailbox=$1 AND received_at<$2', self.mailbox, cutoff)
                await conn.execute('DELETE FROM jobbot_gmail_jobs WHERE mailbox=$1 AND received_at<$2', self.mailbox, cutoff)
        await self.backend._run(operation)

    async def pending(self):
        rows = await self.backend._run(lambda pool: pool.fetch('''SELECT provider,job_id,version,payload
            FROM jobbot_gmail_jobs WHERE mailbox=$1 AND acked_at IS NULL ORDER BY received_at,job_id LIMIT 200''', self.mailbox))
        result = {'naukri':[], 'cutshort':[]}
        for row in rows:
            payload = json.loads(row['payload'])
            result[row['provider']].append(replace(restore_job(payload), ingestion_revision=row['version']))
        return result

    async def acknowledge(self, provider, versions):
        if not versions:return
        async def operation(pool):
            async with pool.acquire() as conn:
                await conn.executemany('''UPDATE jobbot_gmail_jobs SET acked_at=now()
                    WHERE mailbox=$1 AND provider=$2 AND job_id=$3 AND version=$4 AND acked_at IS NULL''',
                    [(self.mailbox,provider,identifier,version) for identifier,version in versions])
        await self.backend._run(operation)
