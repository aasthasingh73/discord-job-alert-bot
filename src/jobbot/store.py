"""State for the bot: watches, seen jobs, per-watch baselines and source health.

Writes use batches and short transactions. Task 4 adds a leased discovery snapshot
and compact durable delivery history. See docs/task4_database_benchmarks.json for
measured SQL counts; provider billing and free allowances are provider-specific.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Iterable, TypeVar

from .models import Watch
from .util import utcnow

log = logging.getLogger(__name__)

SEEN_RETENTION = timedelta(days=14)
T = TypeVar("T")


def _upgrade_priority_records(records, bootstrap):
    """Read historical imported priority from its audit, never from the seed file.

    Older versions used original_priority as the mutable current value. Restore the
    distinction in the loaded snapshot; the next audited write persists both fields.
    """
    originals = {row['company_id']:row['original_priority'] for row in bootstrap or []}
    for row in records:
        original = originals.get(row['company_id'])
        if 'current_priority' not in row and original is not None and row['original_priority'] != original:
            row['current_priority'] = row['original_priority']
            row['original_priority'] = original
    return records


class DatabaseError(Exception):
    """The database could not be reached or a statement failed."""


@dataclass(slots=True)
class SourceStatus:
    source: str
    last_ok_at: datetime | None = None
    consecutive_failures: int = 0
    last_error: str | None = None
    last_error_at: datetime | None = None
    notified: bool = False


# ------------------------------------------------------------------------ backends


class Backend(ABC):
    """Persistence. Registry writes additionally use explicit transactions."""

    ops = 0  # statements sent, for logging and the health endpoint

    @abstractmethod
    async def load_all(self) -> dict[str, list[Any]]:
        """Returns watches (dicts), seen ([channel, source, job_id, seen_at]), baselines, statuses."""

    @abstractmethod
    async def insert_watch(self, fields: dict[str, Any]) -> tuple[int, datetime]: ...

    @abstractmethod
    async def delete_watch(self, watch_id: int) -> None: ...

    @abstractmethod
    async def set_watch_enabled(self, watch_id: int, enabled: bool) -> None: ...

    @abstractmethod
    async def insert_seen(self, rows: list[tuple[int, str, str]]) -> None: ...

    @abstractmethod
    async def insert_baselines(self, rows: list[tuple[int, str]]) -> None: ...

    @abstractmethod
    async def upsert_statuses(self, statuses: list[SourceStatus]) -> None: ...

    @abstractmethod
    async def prune_seen(self, older_than: datetime) -> None: ...

    async def configure_managed_watches(self, specs):
        raise NotImplementedError

    async def load_registry(self):
        raise NotImplementedError

    async def removed_company_names(self):
        return set()

    async def save_registry(self, records, expected_revision, operation):
        raise NotImplementedError

    async def close(self) -> None:  # pragma: no cover - trivial
        return None


class MemoryBackend(Backend):
    """Keeps nothing on disk. Used by tests and when DATABASE_URL is not set."""

    def __init__(self) -> None:
        self.ops = 0
        self._registry = None
        self.registry_audit = []
        self._registry_lock = asyncio.Lock()
        self._next_id = 1
        self.watches: dict[int, dict[str, Any]] = {}
        self.seen: dict[tuple[int, str, str], datetime] = {}
        self.baselines: set[tuple[int, str]] = set()
        self.statuses: dict[str, SourceStatus] = {}

    async def load_all(self) -> dict[str, list[Any]]:
        self.ops += 1
        return {
            "watches": list(self.watches.values()),
            "seen": [[c, s, j, ts] for (c, s, j), ts in self.seen.items()],
            "baselines": [[w, s] for w, s in self.baselines],
            "statuses": list(self.statuses.values()),
        }

    async def insert_watch(self, fields: dict[str, Any]) -> tuple[int, datetime]:
        self.ops += 1
        watch_id = self._next_id
        self._next_id += 1
        created = utcnow()
        self.watches[watch_id] = {"id": watch_id, "created_at": created, "enabled": True, **fields}
        return watch_id, created

    async def delete_watch(self, watch_id: int) -> None:
        self.ops += 1
        self.watches.pop(watch_id, None)
        self.baselines = {b for b in self.baselines if b[0] != watch_id}

    async def set_watch_enabled(self, watch_id: int, enabled: bool) -> None:
        self.ops += 1
        if watch_id in self.watches:
            self.watches[watch_id]["enabled"] = enabled

    async def insert_seen(self, rows: list[tuple[int, str, str]]) -> None:
        self.ops += 1
        now = utcnow()
        for row in rows:
            self.seen.setdefault(row, now)

    async def insert_baselines(self, rows: list[tuple[int, str]]) -> None:
        self.ops += 1
        self.baselines.update(rows)

    async def upsert_statuses(self, statuses: list[SourceStatus]) -> None:
        self.ops += 1
        for status in statuses:
            self.statuses[status.source] = replace(status)

    async def prune_seen(self, older_than: datetime) -> None:
        self.ops += 1
        self.seen = {k: v for k, v in self.seen.items() if v >= older_than}

    async def configure_managed_watches(self, specs):
        result = []
        for fields in specs:
            previous = next((w for w in self.watches.values() if
                (w.get('guild_id'),w.get('managed_region')) == (fields['guild_id'],fields['managed_region'])), None)
            if previous is None:
                watch_id, _ = await self.insert_watch(fields)
                previous = self.watches[watch_id]
            else:
                previous.update(fields)  # Preserve enabled/created timestamp and the watch identity.
                self.ops += 1
            result.append(copy.deepcopy(previous))
        return result

    async def load_registry(self):
        self.ops += 1
        if self._registry is None:
            return None
        revision, records = copy.deepcopy(self._registry)
        bootstrap = next((a['after'] for a in self.registry_audit if a['operation']=='bootstrap'), [])
        return revision, _upgrade_priority_records(records,bootstrap)

    async def removed_company_names(self):
        from .company_registry import normalize_company
        names=set()
        for audit in self.registry_audit:
            after={c['company_id'] for c in audit['after']}
            for c in audit['before']:
                if c['company_id'] not in after:
                    names.update(normalize_company(n) for n in (c['display_name'], *(a['name'] for a in c.get('aliases',[]))))
        return names

    async def save_registry(self, records, expected_revision, operation):
        from .company_registry import RegistryConflict, validate_records
        async with self._registry_lock:
            current = self._registry[0] if self._registry else None
            if current != expected_revision:
                raise RegistryConflict('registry changed; reload and retry')
            validate_records(records, allow_empty=expected_revision is not None)
            revision = (current or 0) + 1
            snapshot = copy.deepcopy(records)
            audit = {'revision': revision, 'operation': operation, 'at': utcnow(),
                     'before': copy.deepcopy(self._registry[1]) if self._registry else [],
                     'after': copy.deepcopy(snapshot)}
            self._registry = (revision, snapshot)
            self.registry_audit.append(audit)
            self.ops += 1
            return revision


_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobbot_watches (
    id            BIGSERIAL PRIMARY KEY,
    guild_id      BIGINT NOT NULL,
    channel_id    BIGINT NOT NULL,
    role          TEXT NOT NULL,
    yoe_min       REAL NOT NULL,
    yoe_max       REAL NOT NULL,
    location      TEXT NOT NULL,
    workplace     TEXT NOT NULL,
    notify_role_id BIGINT,
    enabled       BOOLEAN NOT NULL DEFAULT TRUE,
    created_by    BIGINT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS jobbot_watches_channel_idx ON jobbot_watches (channel_id);
CREATE TABLE IF NOT EXISTS jobbot_seen (
    channel_id BIGINT NOT NULL,
    source     TEXT NOT NULL,
    job_id     TEXT NOT NULL,
    seen_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (channel_id, source, job_id)
);
CREATE INDEX IF NOT EXISTS jobbot_seen_seen_at_idx ON jobbot_seen (seen_at);
CREATE TABLE IF NOT EXISTS jobbot_baselines (
    watch_id BIGINT NOT NULL REFERENCES jobbot_watches (id) ON DELETE CASCADE,
    source   TEXT NOT NULL,
    PRIMARY KEY (watch_id, source)
);
CREATE TABLE IF NOT EXISTS jobbot_source_status (
    source               TEXT PRIMARY KEY,
    last_ok_at           TIMESTAMPTZ,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    last_error           TEXT,
    last_error_at        TIMESTAMPTZ,
    notified             BOOLEAN NOT NULL DEFAULT FALSE
);
"""

_WATCH_MIGRATION = """
ALTER TABLE jobbot_watches ADD COLUMN IF NOT EXISTS managed_region TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS jobbot_managed_region_idx
 ON jobbot_watches(guild_id, managed_region) WHERE managed_region IS NOT NULL;
"""

# Additive migration is executed even when the original watch tables already exist.
_REGISTRY_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobbot_registry_state (
    singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
    initialized BOOLEAN NOT NULL DEFAULT FALSE,
    revision BIGINT NOT NULL DEFAULT 0
);
INSERT INTO jobbot_registry_state(singleton) VALUES (TRUE) ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS jobbot_target_companies (
    company_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    normalized_name TEXT NOT NULL UNIQUE DEFERRABLE INITIALLY DEFERRED,
    original_priority TEXT NOT NULL,
    priority_category TEXT NOT NULL,
    enabled BOOLEAN NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Canonical names share the alias namespace to prevent cross-table ambiguity.
CREATE TABLE IF NOT EXISTS jobbot_company_aliases (
    normalized_name TEXT PRIMARY KEY,
    company_id TEXT NOT NULL REFERENCES jobbot_target_companies(company_id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    canonical BOOLEAN NOT NULL DEFAULT FALSE,
    evidence TEXT NOT NULL,
    verified_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS jobbot_company_boards (
    source TEXT NOT NULL,
    board_key TEXT NOT NULL,
    board_id TEXT NOT NULL,
    company_id TEXT NOT NULL REFERENCES jobbot_target_companies(company_id) ON DELETE CASCADE,
    careers_url TEXT NOT NULL,
    verification_status TEXT NOT NULL,
    evidence TEXT NOT NULL,
    verified_at TIMESTAMPTZ,
    enabled BOOLEAN NOT NULL,
    PRIMARY KEY (source, board_key),
    CHECK (NOT enabled OR (verification_status = 'verified' AND evidence <> '' AND verified_at IS NOT NULL))
);
CREATE TABLE IF NOT EXISTS jobbot_registry_audit (
    id BIGSERIAL PRIMARY KEY,
    revision BIGINT NOT NULL UNIQUE,
    operation TEXT NOT NULL,
    changes JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""

_REGISTRY_LOAD = """
SELECT s.initialized, s.revision,
 (SELECT changes->'after' FROM jobbot_registry_audit WHERE operation='bootstrap' ORDER BY revision LIMIT 1) AS bootstrap_records,
 COALESCE((SELECT jsonb_agg(
   jsonb_build_object('company_id', c.company_id, 'display_name', c.display_name,
    'normalized_name', c.normalized_name, 'original_priority', c.original_priority,
    'priority_category', c.priority_category, 'enabled', c.enabled,
    'aliases', COALESCE((SELECT jsonb_agg(jsonb_build_object('name', a.name,
      'evidence', a.evidence, 'verified_at', a.verified_at)) FROM jobbot_company_aliases a
      WHERE a.company_id=c.company_id AND NOT a.canonical), '[]'::jsonb),
    'boards', COALESCE((SELECT jsonb_agg(jsonb_build_object('source', b.source,
      'board_id', b.board_id, 'careers_url', b.careers_url, 'verification_status', b.verification_status,
      'evidence', b.evidence, 'verified_at', b.verified_at, 'enabled', b.enabled))
      FROM jobbot_company_boards b WHERE b.company_id=c.company_id), '[]'::jsonb)
   ) || c.metadata ORDER BY c.company_id) FROM jobbot_target_companies c), '[]'::jsonb) AS records
FROM jobbot_registry_state s WHERE singleton=TRUE
"""

_LOAD_ALL = f"""
SELECT
  (SELECT COALESCE(json_agg(w), '[]'::json) FROM jobbot_watches w) AS watches,
  (SELECT COALESCE(json_agg(json_build_array(s.channel_id, s.source, s.job_id, s.seen_at)), '[]'::json)
     FROM jobbot_seen s WHERE s.seen_at > now() - interval '{SEEN_RETENTION.days} days') AS seen,
  (SELECT COALESCE(json_agg(json_build_array(b.watch_id, b.source)), '[]'::json)
     FROM jobbot_baselines b) AS baselines,
  (SELECT COALESCE(json_agg(t), '[]'::json) FROM jobbot_source_status t) AS statuses
"""


class PostgresBackend(Backend):
    """asyncpg against any Postgres, tuned for a metered hosted database."""

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn
        self.ops = 0
        self._pool: Any = None

    async def connect(self) -> None:
        import asyncpg  # imported lazily so tests and memory mode do not need a database

        kwargs: dict[str, Any] = {
            "min_size": 1,
            "max_size": 2,
            # The server drops idle connections after 60 minutes; recycle well before that.
            "max_inactive_connection_lifetime": 1800,
            "command_timeout": 30,
            "timeout": 20,
        }
        # A transaction-mode pooler (host "pooled.db.prisma.io") cannot keep prepared statements.
        if "pooled." in self.dsn:
            kwargs["statement_cache_size"] = 0
        try:
            self._pool = await asyncpg.create_pool(self.dsn, **kwargs)
            # One cheap statement tells us whether the tables exist; the schema runs only once.
            exists = await self._pool.fetchval("SELECT to_regclass('jobbot_watches') IS NOT NULL")
            self.ops += 1
            if not exists:
                log.info("creating database tables")
                await self._pool.execute(_SCHEMA)
                self.ops += 1
            await self._pool.execute(_WATCH_MIGRATION)
            self.ops += 1
            await self._pool.execute(_REGISTRY_SCHEMA)
            self.ops += 1
            from .company_exclusions import EXCLUSION_SCHEMA,seed_exclusions
            await self._pool.execute(EXCLUSION_SCHEMA)
            self.ops += 1
            await seed_exclusions(self._pool)
            self.ops += 1
            from .history_store import SCHEMA as HISTORY_SCHEMA
            await self._pool.execute(HISTORY_SCHEMA)
            self.ops += 1
        except Exception as exc:  # noqa: BLE001 - surface any connection/setup problem clearly
            if self._pool is not None:
                await self._pool.close()
            raise DatabaseError("cannot initialize database (connection details redacted)") from None

    async def _run(self, op: Callable[[Any], Awaitable[T]]) -> T:
        import asyncpg

        last: Exception | None = None
        for attempt in range(2):
            try:
                self.ops += 1
                return await op(self._pool)
            except (
                asyncpg.PostgresConnectionError,
                asyncpg.InterfaceError,
                ConnectionError,
                OSError,
                asyncio.TimeoutError,
            ) as exc:
                last = exc
                log.warning("database call failed (attempt %d; %s)", attempt + 1, type(exc).__name__)
                await asyncio.sleep(1.0)
            except asyncpg.PostgresError as exc:
                raise DatabaseError("database statement failed (details redacted)") from None
        raise DatabaseError("database unavailable (details redacted)") from None

    async def load_all(self) -> dict[str, list[Any]]:
        row = await self._run(lambda p: p.fetchrow(_LOAD_ALL))
        out: dict[str, list[Any]] = {}
        for key in ("watches", "seen", "baselines", "statuses"):
            value = row[key]
            out[key] = json.loads(value) if isinstance(value, str) else (value or [])
        for status in out["statuses"]:
            for field in ("last_ok_at", "last_error_at"):
                status[field] = _parse_ts(status.get(field))
        for item in out["seen"]:
            item[3] = _parse_ts(item[3])
        for watch in out["watches"]:
            watch["created_at"] = _parse_ts(watch.get("created_at"))
        out["statuses"] = [SourceStatus(**s) for s in out["statuses"]]
        return out

    async def insert_watch(self, fields: dict[str, Any]) -> tuple[int, datetime]:
        row = await self._run(
            lambda p: p.fetchrow(
                "INSERT INTO jobbot_watches (guild_id, channel_id, role, yoe_min, yoe_max, location,"
                " workplace, notify_role_id, created_by) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)"
                " RETURNING id, created_at",
                fields["guild_id"], fields["channel_id"], fields["role"], fields["yoe_min"],
                fields["yoe_max"], fields["location"], fields["workplace"],
                fields.get("notify_role_id"), fields.get("created_by"),
            )
        )
        return int(row["id"]), row["created_at"]

    async def delete_watch(self, watch_id: int) -> None:
        await self._run(lambda p: p.execute("DELETE FROM jobbot_watches WHERE id = $1", watch_id))

    async def set_watch_enabled(self, watch_id: int, enabled: bool) -> None:
        await self._run(
            lambda p: p.execute("UPDATE jobbot_watches SET enabled = $2 WHERE id = $1", watch_id, enabled)
        )

    async def insert_seen(self, rows: list[tuple[int, str, str]]) -> None:
        if not rows:
            return
        channels = [r[0] for r in rows]
        sources = [r[1] for r in rows]
        job_ids = [r[2] for r in rows]
        await self._run(
            lambda p: p.execute(
                "INSERT INTO jobbot_seen (channel_id, source, job_id)"
                " SELECT * FROM unnest($1::bigint[], $2::text[], $3::text[]) ON CONFLICT DO NOTHING",
                channels, sources, job_ids,
            )
        )

    async def insert_baselines(self, rows: list[tuple[int, str]]) -> None:
        if not rows:
            return
        await self._run(
            lambda p: p.execute(
                "INSERT INTO jobbot_baselines (watch_id, source)"
                " SELECT * FROM unnest($1::bigint[], $2::text[]) ON CONFLICT DO NOTHING",
                [r[0] for r in rows], [r[1] for r in rows],
            )
        )

    async def upsert_statuses(self, statuses: list[SourceStatus]) -> None:
        if not statuses:
            return
        await self._run(
            lambda p: p.execute(
                "INSERT INTO jobbot_source_status"
                " (source, last_ok_at, consecutive_failures, last_error, last_error_at, notified)"
                " SELECT * FROM unnest($1::text[], $2::timestamptz[], $3::int[], $4::text[],"
                " $5::timestamptz[], $6::bool[])"
                " ON CONFLICT (source) DO UPDATE SET last_ok_at = EXCLUDED.last_ok_at,"
                " consecutive_failures = EXCLUDED.consecutive_failures, last_error = EXCLUDED.last_error,"
                " last_error_at = EXCLUDED.last_error_at, notified = EXCLUDED.notified",
                [s.source for s in statuses],
                [s.last_ok_at for s in statuses],
                [s.consecutive_failures for s in statuses],
                [s.last_error for s in statuses],
                [s.last_error_at for s in statuses],
                [s.notified for s in statuses],
            )
        )

    async def prune_seen(self, older_than: datetime) -> None:
        await self._run(lambda p: p.execute("DELETE FROM jobbot_seen WHERE seen_at < $1", older_than))

    async def configure_managed_watches(self, specs):
        if not specs:
            return []
        return await self._run(lambda p: p.fetch("""
          INSERT INTO jobbot_watches(guild_id,channel_id,role,yoe_min,yoe_max,location,workplace,managed_region)
          SELECT guild_id,channel_id,role,yoe_min,yoe_max,location,workplace,managed_region
          FROM jsonb_to_recordset($1::jsonb) AS x(guild_id bigint,channel_id bigint,role text,
             yoe_min real,yoe_max real,location text,workplace text,managed_region text)
          ON CONFLICT(guild_id,managed_region) WHERE managed_region IS NOT NULL
          DO UPDATE SET channel_id=EXCLUDED.channel_id,role=EXCLUDED.role,yoe_min=EXCLUDED.yoe_min,
             yoe_max=EXCLUDED.yoe_max,location=EXCLUDED.location,workplace=EXCLUDED.workplace
          RETURNING *""", json.dumps(specs)))

    async def removed_company_names(self):
        rows = await self._run(lambda p: p.fetch("""
            SELECT DISTINCT n.name FROM jobbot_registry_audit a
            CROSS JOIN LATERAL jsonb_array_elements(COALESCE(a.changes->'before','[]'::jsonb)) b
            CROSS JOIN LATERAL (
                SELECT b->>'normalized_name' AS name
                UNION SELECT lower(value->>'name') FROM jsonb_array_elements(COALESCE(b->'aliases','[]'::jsonb))
            ) n
            WHERE NOT EXISTS (SELECT 1 FROM jsonb_array_elements(COALESCE(a.changes->'after','[]'::jsonb)) c
                              WHERE c->>'company_id'=b->>'company_id')
        """))
        from .company_registry import normalize_company
        return {normalize_company(r['name']) for r in rows}

    async def load_registry(self):
        row = await self._run(lambda p: p.fetchrow(_REGISTRY_LOAD))
        if row is None or not row['initialized']:
            return None
        records = row['records']
        records = json.loads(records) if isinstance(records,str) else records
        bootstrap = row['bootstrap_records']
        bootstrap = json.loads(bootstrap) if isinstance(bootstrap,str) else bootstrap
        return row['revision'], _upgrade_priority_records(records,bootstrap)

    async def save_registry(self, records, expected_revision, operation):
        from .company_registry import RegistryConflict, normalize_company, validate_records
        companies = validate_records(records, allow_empty=expected_revision is not None)
        # Do not retry a write whose COMMIT acknowledgement may have been lost.
        # The service retains the previous cache on any error; reload resolves uncertainty.
        try:
            async with self._pool.acquire() as conn:
                async with conn.transaction():
                    row = await conn.fetchrow('SELECT initialized, revision FROM jobbot_registry_state WHERE singleton=TRUE FOR UPDATE')
                    self.ops += 1
                    current = row['revision'] if row['initialized'] else None
                    if current != expected_revision:
                        raise RegistryConflict('registry changed; reload and retry')
                    before = await conn.fetchrow(_REGISTRY_LOAD)
                    self.ops += 1
                    await conn.execute('DELETE FROM jobbot_company_aliases; DELETE FROM jobbot_company_boards;')
                    self.ops += 1
                    await conn.execute('DELETE FROM jobbot_target_companies WHERE NOT (company_id = ANY($1::text[]))',
                                       [c.company_id for c in companies])
                    self.ops += 1
                    for c in companies:
                        metadata = {k: v for k, v in asdict(c).items() if k in
                                    ('careers_url', 'verification_status', 'verification_evidence', 'verified_at', 'current_priority', 'pending_careers_url', 'coverage_status', 'coverage_evidence', 'official_poll_interval_minutes')}
                        await conn.execute("""INSERT INTO jobbot_target_companies
                            (company_id,display_name,normalized_name,original_priority,priority_category,enabled,metadata)
                            VALUES ($1,$2,$3,$4,$5,$6,$7::jsonb) ON CONFLICT(company_id) DO UPDATE SET
                            display_name=EXCLUDED.display_name, normalized_name=EXCLUDED.normalized_name,
                            original_priority=EXCLUDED.original_priority, priority_category=EXCLUDED.priority_category,
                            enabled=EXCLUDED.enabled, metadata=EXCLUDED.metadata, updated_at=now()""",
                            c.company_id,c.display_name,c.normalized_name,c.original_priority,c.priority_category,c.enabled,json.dumps(metadata))
                        self.ops += 1
                        names = [(c.normalized_name, c.company_id, c.display_name, True, 'canonical approved identity', None)]
                        names += [(normalize_company(a.name), c.company_id, a.name, False, a.evidence, _parse_ts(a.verified_at)) for a in c.aliases]
                        await conn.executemany('INSERT INTO jobbot_company_aliases VALUES ($1,$2,$3,$4,$5,$6)', names)
                        self.ops += len(names)
                        for b in c.boards:
                            await conn.execute('INSERT INTO jobbot_company_boards VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)',
                                b.source,b.board_id.casefold(),b.board_id,c.company_id,b.careers_url,
                                b.verification_status,b.evidence,_parse_ts(b.verified_at),b.enabled)
                            self.ops += 1
                    revision = (current or 0) + 1
                    await conn.execute('UPDATE jobbot_registry_state SET initialized=TRUE, revision=$1 WHERE singleton=TRUE', revision)
                    self.ops += 1
                    old = before['records']
                    if isinstance(old, str):
                        old = json.loads(old)
                    await conn.execute('INSERT INTO jobbot_registry_audit(revision,operation,changes) VALUES($1,$2,$3::jsonb)',
                                       revision, operation, json.dumps({'before': old, 'after': records}))
                    self.ops += 1
                    self.ops += 2  # BEGIN and COMMIT
            return revision
        except RegistryConflict:
            raise
        except Exception:
            raise DatabaseError('registry transaction failed (connection details redacted)') from None

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()


def _parse_ts(value: Any) -> datetime | None:
    if value is None or isinstance(value, datetime):
        return value
    text = str(value).replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# --------------------------------------------------------------------------- store


class Store:
    """In-memory view of the state, written through to the backend."""

    def __init__(self, backend: Backend) -> None:
        self.backend = backend
        self._watches: dict[int, Watch] = {}
        self._seen: dict[tuple[int, str], datetime] = {}  # (channel_id, "source:job_id") -> when
        self._baselines: set[tuple[int, str]] = set()
        self._status: dict[str, SourceStatus] = {}
        self._last_prune = utcnow()

    @property
    def ops(self) -> int:
        return self.backend.ops

    async def start(self) -> None:
        data = await self.backend.load_all()
        for raw in data["watches"]:
            watch = self._watch_from_row(raw)
            self._watches[watch.id] = watch
        for channel_id, source, job_id, seen_at in data["seen"]:
            self._seen[(int(channel_id), f"{source}:{job_id}")] = seen_at or utcnow()
        self._baselines = {(int(w), s) for w, s in data["baselines"]}
        self._status = {s.source: s for s in data["statuses"]}
        log.info(
            "loaded %d watches, %d seen jobs, %d baselines",
            len(self._watches), len(self._seen), len(self._baselines),
        )

    @staticmethod
    def _watch_from_row(raw: dict[str, Any]) -> Watch:
        return Watch(
            id=int(raw["id"]),
            guild_id=int(raw["guild_id"]),
            channel_id=int(raw["channel_id"]),
            role=raw["role"],
            yoe_min=float(raw["yoe_min"]),
            yoe_max=float(raw["yoe_max"]),
            location=raw["location"],
            workplace=raw["workplace"],
            notify_role_id=int(raw["notify_role_id"]) if raw.get("notify_role_id") else None,
            enabled=bool(raw.get("enabled", True)),
            created_by=int(raw["created_by"]) if raw.get("created_by") else None,
            created_at=_parse_ts(raw.get("created_at")),
            managed_region=raw.get("managed_region"),
        )

    async def refresh_watches(self):
        """One bounded watch read for cross-instance configuration freshness."""
        if not hasattr(self.backend, '_pool'):
            return
        rows = await self.backend._run(lambda pool: pool.fetch('SELECT * FROM jobbot_watches'))
        self._watches = {int(row['id']):self._watch_from_row(dict(row)) for row in rows}

    async def configure_regions(self, settings):
        settings.validate_routing()
        from .routing import managed_specs
        rows = await self.backend.configure_managed_watches(managed_specs(settings))
        for row in rows:
            watch = self._watch_from_row(dict(row))
            self._watches[watch.id] = watch

    async def close(self) -> None:
        await self.backend.close()

    # ---- watches (reads never touch the database)

    def all_watches(self) -> list[Watch]:
        return sorted(self._watches.values(), key=lambda w: w.id)

    def enabled_watches(self) -> list[Watch]:
        return [w for w in self.all_watches() if w.enabled]

    def watches_for_channel(self, channel_id: int) -> list[Watch]:
        return [w for w in self.all_watches() if w.channel_id == channel_id]

    def watch_count(self, *, guild_id: int | None = None, channel_id: int | None = None) -> int:
        return sum(
            1
            for w in self._watches.values()
            if (guild_id is None or w.guild_id == guild_id)
            and (channel_id is None or w.channel_id == channel_id)
        )

    def get_watch(self, watch_id: int) -> Watch | None:
        return self._watches.get(watch_id)

    async def add_watch(
        self,
        *,
        guild_id: int,
        channel_id: int,
        role: str,
        yoe_min: float,
        yoe_max: float,
        location: str,
        workplace: str,
        notify_role_id: int | None,
        created_by: int | None,
    ) -> Watch:
        fields = {
            "guild_id": guild_id, "channel_id": channel_id, "role": role, "yoe_min": yoe_min,
            "yoe_max": yoe_max, "location": location, "workplace": workplace,
            "notify_role_id": notify_role_id, "created_by": created_by,
        }
        watch_id, created_at = await self.backend.insert_watch(fields)
        watch = Watch(id=watch_id, created_at=created_at, enabled=True, **fields)
        self._watches[watch_id] = watch
        return watch

    async def remove_watch(self, watch_id: int) -> bool:
        if watch_id not in self._watches:
            return False
        await self.backend.delete_watch(watch_id)
        del self._watches[watch_id]
        self._baselines = {b for b in self._baselines if b[0] != watch_id}
        return True

    async def set_enabled(self, watch_id: int, enabled: bool) -> bool:
        watch = self._watches.get(watch_id)
        if watch is None:
            return False
        if watch.enabled != enabled:
            await self.backend.set_watch_enabled(watch_id, enabled)
            watch.enabled = enabled
        return True

    # ---- seen jobs

    def is_seen(self, channel_id: int, uid: str) -> bool:
        if (channel_id,uid) in self._seen:return True
        history=getattr(self,'_delivery_history',None)
        if history is None:return False
        source,_,source_id=uid.partition(':')
        ids={o['job_id'] for o in history.state['observations'].values() if o['source']==source and o['source_id']==source_id}
        return any(n['channel_id']==channel_id and n['job_id'] in ids and n['state']=='DELIVERED' for n in history.state['notifications'].values())

    async def mark_seen(self, channel_id: int, uids: Iterable[str]) -> None:
        """Remember jobs. Memory is updated first so a database hiccup cannot cause a repost."""
        now = utcnow()
        fresh = [u for u in dict.fromkeys(uids) if (channel_id, u) not in self._seen]
        if not fresh:
            return
        for uid in fresh:
            self._seen[(channel_id, uid)] = now
        rows = []
        for uid in fresh:
            source, _, job_id = uid.partition(":")
            rows.append((channel_id, source, job_id))
        try:
            await self.backend.insert_seen(rows)
        except DatabaseError as exc:
            log.error("could not save %d seen jobs: %s", len(rows), exc)

    # ---- baselines

    def has_baseline(self, watch_id: int, source: str) -> bool:
        return (watch_id, source) in self._baselines

    async def add_baselines(self, rows: list[tuple[int, str]]) -> None:
        fresh = [r for r in rows if r not in self._baselines]
        if not fresh:
            return
        self._baselines.update(fresh)
        try:
            await self.backend.insert_baselines(fresh)
        except DatabaseError as exc:
            log.error("could not save baselines: %s", exc)

    # ---- source health

    def status(self, source: str) -> SourceStatus:
        return self._status.setdefault(source, SourceStatus(source=source))

    async def save_statuses(self, sources: Iterable[str]) -> None:
        statuses = [self.status(s) for s in sources]
        try:
            await self.backend.upsert_statuses(statuses)
        except DatabaseError as exc:
            log.error("could not save source status: %s", exc)

    # ---- housekeeping

    async def prune_if_due(self) -> None:
        now = utcnow()
        if now - self._last_prune < timedelta(days=1):
            return
        self._last_prune = now
        cutoff = now - SEEN_RETENTION
        self._seen = {k: v for k, v in self._seen.items() if v >= cutoff}
        try:
            await self.backend.prune_seen(cutoff)
        except DatabaseError as exc:
            log.error("could not prune old jobs: %s", exc)


async def open_store(database_url: str | None, *, allow_memory: bool = False) -> Store:
    if database_url:
        backend = PostgresBackend(database_url)
        await backend.connect()
    else:
        if not allow_memory:
            raise DatabaseError("DATABASE_URL is required; memory mode requires ALLOW_MEMORY_BACKEND=1")
        log.warning("DATABASE_URL is not set: data is kept in memory and lost on restart")
        backend = MemoryBackend()
    store = Store(backend)
    await store.start()
    return store
