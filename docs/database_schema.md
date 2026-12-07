# PostgreSQL schema and migration

The existing asyncpg backend performs additive, idempotent initialization. It preserves original watch IDs, watch pauses, regional configuration, registry/audits, legacy seen rows, legacy baselines and aggregate source status. Task 4 introduces no ORM, extension, external queue or destructive migration. Run startup with the bot stopped when upgrading an existing installation, retain a normal database backup, then start the application normally. Tests exercise fresh initialization, repeated initialization, rollback and legacy data preservation in disposable schemas.

## Existing tables retained

| Table | Purpose |
| --- | --- |
| `jobbot_watches` | User and managed regional watches; existing IDs and enabled state retained |
| `jobbot_seen` | Historical source/channel IDs; original 14-day cleanup remains for this legacy cache |
| `jobbot_baselines` | Original watch/source markers, retained without trusting them as complete Task 4 baselines |
| `jobbot_source_status` | Existing aggregate success/error/outage-notice state |
| `jobbot_registry_state` | Registry initialization marker and revision |
| `jobbot_target_companies` | Canonical company records, original and current priorities |
| `jobbot_company_aliases` | Verified aliases and shared exact identity namespace |
| `jobbot_company_boards` | Approved, verified/enabled ATS mappings and ownership evidence |
| `jobbot_registry_audit` | Transactional administrative revision history |

## Task 4 tables

| Table | Structure and role |
| --- | --- |
| `jobbot_poll_state` | Singleton `id=1`, monotonic `revision`, owner token, lease expiry and persisted `last_completed_at` |
| `jobbot_jobs` | `id text PRIMARY KEY`, compact `record jsonb`, `version bigint`; canonical vacancy, company, strong keys, preferred payload, first/last seen, posted/updated and optional redirect |
| `jobbot_job_observations` | Same envelope; per-source/board listing ID, canonical job ID, original/canonical/verified official URLs, verified requisition, source dates, first/last observed and bounded policy evidence |
| `jobbot_scan_baselines` | Same envelope; hashed company/source/board/request/watch-query scope and completion timestamp |
| `jobbot_notifications` | Same envelope; job/channel/guild/watch identity, state, reason, created/delivered/retry times, attempt count, error class summary, message ID, claim token, lease and dispatch intent |
| `jobbot_poll_health` | Same envelope; bounded per-watch/source/request-slice/board health; success/failure/cooldown and fetched/accepted metrics |
| `jobbot_legacy_deliveries` | `(channel_id bigint, uid text)` composite primary key; compact conservative historical suppression tombstones |

The JSONB envelopes reuse a small batch persistence abstraction across five logical tables. Their primary keys, monotonic versions and PostgreSQL outbox constraints are real database structures, not process-local state. This avoids many evolving optional columns and keeps compact payloads straightforward. State transitions and referential consistency are enforced by the revision-fenced application transaction; JSON fields do not have SQL foreign keys or an SQL state enum. Manual SQL edits must preserve these invariants.

`jobbot_notifications` has a unique expression index on `(record->>'job_id', (record->>'channel_id')::bigint)`. An index on notification state supports pending/processing recovery, and an observation-source index supports inspection. Concurrent claim transactions first serialize the revision update, then select bounded due work with `FOR UPDATE SKIP LOCKED`. Channel/claim tokens fence acknowledgments. Canonical redirects preserve old unique notification identities; merged lineages are checked before dispatch so pending old IDs cannot bypass delivered/unknown lineage history.

## Migration and retention

Startup executes `CREATE TABLE/INDEX IF NOT EXISTS` and `ADD COLUMN IF NOT EXISTS` for the completed-cycle timestamp. It copies legacy seen identifiers to `jobbot_legacy_deliveries` with `INSERT ... ON CONFLICT DO NOTHING`, preserving the original rows too. Legacy identifiers cannot prove Discord acknowledgment: they become `SUPPRESSED / legacy_seen`, never fabricated DELIVERED rows. Identifiers already deleted before this upgrade cannot be recovered; all-source first-run baselines provide a second conservative safeguard.

Legacy `jobbot_baselines` do not prove a complete board/company/request scan. They remain untouched while Task 4 establishes its own independently scoped baselines. Adding a company or verified board creates only its missing scopes. Query changes create new scopes. Notification history remains keyed to vacancy/destination even if a watch is changed or removed. Managed region changes and new destinations are described in [polling behavior](polling_and_deduplication.md).

Task 4 canonical jobs, observations, baselines, delivery records, unknown outcomes and legacy tombstones are not subject to the 14-day deletion. Full HTML/raw responses are never stored. Job snapshots keep structured policy fields and a policy-relevant excerpt capped at 2,400 characters. Truncated evidence is marked uncertain and fails closed during delivery; five insufficient-evidence attempts can end in permanent failure unless a fresh observation supplies complete evidence first. Repeated unchanged observations update only last-seen through a small JSON patch in SQL; PostgreSQL still incurs its normal JSONB row/MVCC write cost.

Only health history is bounded, at 2,000 current/recent scopes. Health deletion is batched and a subsequent cross-worker sync reloads that bounded table; durable identity and notification records are never deleted. Other tables accumulate compact historical records for this personal workload. Startup rebuilds the identity cache in pages of 2,000; total cache memory still scales with historical records. No claim is made that the cache supports an unlimited multi-tenant catalogue.

## Transactions and failure behavior

Discovery commits all changed logical tables in one transaction after checking cycle owner, lease and expected revision. Batch JSON inserts/upserts avoid queries per fetched listing. The cache is replaced only after commit. A failure rolls back jobs, observations, baselines, health, notifications and revision together. A read snapshot is repeatable-read and read-only. API calls never occur inside these transactions.

Claim and acknowledgment are separate short transactions. A processing claim records token, lease and attempt count; dispatch intent must commit before Discord is called. Recovery requeues expired unstarted claims and quarantines expired dispatched claims. A stale token cannot mark another worker's claim delivered. Independent claim workers invalidate their partial snapshot so their next cycle reloads complete state. On a discovery snapshot failure the cycle attempts to release its lease; expiry remains the fallback if PostgreSQL is unavailable.

Connection errors and operational summaries redact connection details. No credentials or database URL are written to history, reports or benchmark artifacts. The test/benchmark scripts accept only an explicit disposable database whose name ends in `_test`, create unique schemas and drop them afterward. They do not read `.env` or access the production database.

See [actual SQL measurements](task4_database_benchmarks.json). Logical operation counters include explicit application transactions; asyncpg pool reset commands are measured separately in that artifact and are not silently equated to provider-billed operations.
