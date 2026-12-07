# Task 4 implementation report

Validated locally on 7 December 2026. Task 4 is complete; no Task 5 work was started.

Branch: `feature/personal-sde2-tracker`. All prior Tasks 1–3 unstaged work remains in the existing repository. A pre-Task-4 file snapshot at `/tmp/jobbot-task4-before` was used to distinguish this task from inherited work. No files from that snapshot were deleted. Nothing was staged, committed, pushed, merged, deployed or sent to live Discord. No command synchronization, production database, RecoverFlow AI, paid service, new portal or job source was used. The disposable Task 4 PostgreSQL container was stopped after testing.

## Validation actually executed

| Check | Result |
| --- | --- |
| Baseline regression before edits | 551 passed, 6 PostgreSQL tests skipped, 1 existing audioop deprecation warning; 2.05 s |
| Original live PostgreSQL baseline integrations | 6 passed in the disposable local database |
| Final complete suite with live PostgreSQL enabled | **600 passed**, 0 skipped, 1 existing audioop deprecation warning; 5.40 s |
| New Task 4 tests | **43**: 39 identity/polling/source/eligibility/outbox tests and 4 PostgreSQL integration tests |
| Total live PostgreSQL coverage in final suite | **10 passed**: 6 existing + 4 Task 4, each in a unique disposable schema |
| Multi-cycle mock workflow | Passed, actual service/poller/persistence/publisher, 3 managed regional watches, 95 approved companies |
| Existing Task 2 and Task 3 offline demonstrations | Executed successfully against the updated pipeline; Task 3 historical payload artifact restored afterward |
| Six live PostgreSQL operation benchmarks | Executed successfully; unique disposable schema per workload |
| Docker build | `docker build -t jobbot-task4-local .` passed on final source |
| Network-disabled container smoke | `docker run --rm --network none ... jobbot-task4-local` passed; Python 3.13.18, 95 companies, 0 initial alerts, 0 known duplicate alerts, no real HTTP/Discord |
| Syntax checks | `python -m compileall -q src scripts` passed |
| Whitespace | `git diff --check` passed |

The live test database was explicitly `jobbot_task4_test` on localhost port 59724, never the production configuration. Tests require an `_test` database suffix, create/drop their own schemas and exercise actual asyncpg transactions, SQL locks, JSONB patches and rollback. Docker smoke mounts only the mock validation scripts read-only; application code and company data come from the built image. No Discord token or production environment file is passed to the container.

## Implementation

The existing scheduler, HTTP adapters, policy and regional management remain. Poller now guards overlapping work with an asyncio lock and an owner-token PostgreSQL lease. It refreshes the current PostgreSQL registry/watches, schedules due source/board slices, retains approved observations, enriches within the existing budget, applies shared personal matching and routes eligible jobs. A revision-fenced batch transaction persists discovery, baselines, health and pending work before any message is attempted. HTTP and Discord calls never run inside database transactions.

Seven additive tables support this path: `jobbot_poll_state`, `jobbot_jobs`, `jobbot_job_observations`, `jobbot_scan_baselines`, `jobbot_notifications`, `jobbot_poll_health`, and `jobbot_legacy_deliveries`. Five history tables use compact versioned JSONB records. The outbox has a PostgreSQL unique vacancy/channel index, state index and token-fenced transactional claims. Existing tables and registry audits remain intact. Legacy seen IDs are conservatively copied into durable suppression tombstones, never fabricated as successful deliveries. Retention of old legacy seen rows cannot erase new delivered identities. See [schema and migration](database_schema.md).

Strong canonical evidence consists of stable namespaced source IDs, verified employer requisitions within a company, and verified official application URLs. Known tracking parameters are removed while vacancy-bearing/unknown query parameters remain. Similar company/title/location combinations no longer merge vacancies. Distinct verified requisitions remain distinct even when a source ID is reused. Unqualified copies can bridge a verified requisition through the same verified official URL or stable source ID. Reused aliases conflicting across verified requisitions cannot pick either vacancy; uncertainty is retained rather than guessed. Official observations win descriptive conflicts; redirects preserve late-merged history and suppress unsent duplicates.

All dated and undated sources establish independent company/source/board/watch/query baselines. Failed/incomplete units cannot complete one. New companies, boards and rotated public-search slices establish only their own missing scopes. Previously delivered identities survive query changes and application restarts. Manual search is read-only with respect to baselines/outbox and still exposes existing matching catalogue entries. Source publication/update timestamps remain separate from bot discovery/last-seen timestamps. Greenhouse updates are not publication dates. New regional eligibility for an already observed old listing can produce an appropriately labelled discovery in a destination that has not received it.

Outbox work transitions through PENDING, PROCESSING, DELIVERED, RETRYABLE, DELIVERY_UNKNOWN, SUPPRESSED and PERMANENT_FAILURE. Claims use SKIP LOCKED, a token and a five-minute lease. Dispatch intent commits before the external call. Unstarted expired claims safely recover; dispatched expired claims are quarantined. Each message group is acknowledged independently. At most 15 cards per destination are attempted per cycle, with groups capped at ten embeds/6,000 characters; overflow stays pending. Known failures use bounded exponential backoff, Retry-After and a five-attempt limit. Current approval, enabled state, policy, regional route and watch configuration are checked again before sending. Registry failure defers delivery without treating it as success. Cancellation/shutdown preserve conservative recovery and close resources after polling cancellation.

Per-source/request/board health records retain attempts, success/completion, failure, consecutive failures, rate-limit status, cooldown and counts. A failed board cannot hide successful sibling results, and partial sources are reported as partial. Known HTTP Retry-After is propagated into persisted cooldowns. Shared feed caches carry scheduling metadata into other regional watches without inventing a fresh HTTP success. Optional `SOURCE_POLL_INTERVAL_MINUTES` independently extends cadence. The hourly scheduler default remains 60 minutes. Operational outage notices are deduplicated and prefer the configured status channel. `/botstatus` reports cached cycle timing, health, baseline scopes, discoveries/deliveries, all outbox counts and operation counters within Discord limits.

Full architecture, date/repost semantics, state transitions, recovery trade-offs and baseline/watch interactions are in [polling and deduplication](polling_and_deduplication.md).

## Multi-cycle results

The deterministic demo uses 120 initial vacancies, then actual multi-watch collection, strong-evidence identity, durable queueing and DiscordPublisher with a mocked transport. The first scan produces **0 alerts**. Cycle 2 delivers 3 regional discoveries and merges the cross-source copy. A source and one ATS board fail in cycle 3 while two healthy discoveries deliver. Cycle 4 preserves one retryable notification; cycle 5 reconstructs the application and acknowledges that retry without replay. Cycle 6 suppresses an Amazon alert queued before the company is paused. Cycle 7 advances 20 days with no replay. Manual search in cycle 8 leaves baselines, history and outbox byte-for-byte unchanged.

The additional partial-delivery scenario leaves seven overflow cards queued and five ambiguous cards quarantined after the mock transport accepts a message then loses its acknowledgment. After another restart, only the seven overflow cards deliver. Final retained totals: **151 source observations, 150 canonical vacancies, 120 baseline-suppressed notifications, 121 total suppressed, 23 acknowledged delivered, 5 unknown, 0 pending/retryable, 1 completed retry and 0 known duplicate alerts**. The mocked Discord accepted 28 cards; five are deliberately not claimed delivered because their acknowledgment was lost. There are 576 completed company/source/board/watch scopes, including empty company scopes.

The workflow used 90 memory-backend operations across measured polling cycles including the cycle-6 preparation, not SQL statements. Per-cycle policy rejection counts include repeated candidates and region mismatches; these are recorded with discovered/observed/state/delivery counts in [machine-readable results](task4_mock_results.json). The initial 120 eligible jobs appear in three watch scans, yielding 240 regional rejections while producing 120 baseline tombstones, not 240 rejected vacancies. [Workflow details and counts](task4_mock_workflow.md).

## Actual SQL and 30-day estimates

Three managed watches and 95 approved companies were used for every PostgreSQL workload. asyncpg connection query loggers captured submitted SQL, including BEGIN/COMMIT and connection-pool reset commands. Startup/schema/bootstrap, workload preparation and cleanup are excluded. The initial-baseline workload includes its cold history snapshot. The counters and SQL counts differ because a driver reset call submits four SQL commands. These are measurements of submitted SQL, not measurements of a cloud provider’s billable operations; no current provider quota or free-tier allowance is assumed.

| Workload | Application DB counter | Driver query calls | Submitted SQL | Pool reset SQL included | SQL × 720 cycles |
| --- | ---: | ---: | ---: | ---: | ---: |
| no_new_jobs | 12 | 19 | 40 | 28 | 28800 |
| 10_new_jobs | 29 | 42 | 81 | 52 | 58320 |
| 50_new_jobs | 40 | 58 | 112 | 72 | 80640 |
| 500_existing_initial_baseline | 23 | 34 | 58 | 32 | 41760 |
| partial_source_failure | 29 | 42 | 81 | 52 | 58320 |
| notification_retry | 28 | 41 | 80 | 52 | 57600 |

A quiet month at this workload therefore submits about 28,800 SQL statements. Repeating the 10-new workload every hour submits about 58,320; repeating the 50-new workload submits about 80,640 before any additional overflow-draining cycles. The initial-500 workload is normally a one-time cost (58 SQL), so its ×720 figure is only a comparison, not an expected repeating startup charge. A realistic month is the weighted sum of actual cycle types plus startup, admin/manual configuration, retries, restarts and maintenance. Query loggers do not count network-protocol frames, provider proxies, storage, bandwidth or provider-side accounting. Pool resets and billing rules may differ with hosting/pooling configuration. No paid service was introduced. [Exact measurement method, verb counts and state results](task4_database_benchmarks.json).

Batches avoid SQL per job/company. Repeated unchanged observations submit only last-seen patches rather than full snapshots; raw HTML is not stored. Status is cache-only. History reads paginate at 2,000 rows, health is capped at 2,000 scopes, and notification claims at 15 per destination. Compact durable identity still accumulates over time and the complete identity index remains memory-resident.

## Intentionally superseded Task 1–3 assertions

Existing tests now initialize an empty dated baseline before asserting later automatic delivery. The original undated-baseline safeguards remain. The overflow test now requires the deferred six jobs to deliver on the next cycle; they are no longer silently marked seen. Identical company/title/location entries from unrelated sources are expected to remain separate without strong evidence. Policy rejection is retained as an observation, not represented as a successful notification. Memory operation caps were adjusted for the durable cycle lifecycle and are explicitly not presented as SQL measurements; the new actual PostgreSQL benchmark replaces the old 1–4 statement claim. The status assertion now expects per-board health instead of “not monitored.” No role, allowlist, regional authorization or registry integrity assertion was relaxed. Existing Task 1–3 reports and Task 3 mock payload artifact remain historical records.

## Remaining limitations

- PostgreSQL and Discord do not share a transaction. Unknown acceptance is quarantined and may miss a card; it cannot guarantee exactly-once delivery. Discord SDK transport retries can also have external delivery ambiguity. A human must inspect unknown rows; no automatic resend command was added.
- Matching public pages/feeds remain bounded views. Successful parsing is not proof of an exhaustive portal-wide scan; unseen or temporarily unavailable jobs outside a view/window may be missed. No closure or reopening is inferred from absence. Same-requisition reopening does not trigger an automatic repeat alert.
- Without verified shared identity, cross-source records remain separate. Late evidence cannot undo already-sent duplicate-looking cards. When a reused alias maps to distinct verified requisitions, an unqualified observation cannot reliably choose either vacancy.
- The primary deployment remains a personal bot. Total historical cache memory grows with compact history; a very large/slow discovery can exceed the 20-minute lease and be deferred. State fields in JSONB use application-level invariants rather than SQL foreign keys/state enums.
- Local registry locking and fresh PostgreSQL configuration checks protect final eligibility. A separate administrator can still change external state immediately after the final snapshot; cross-system atomic revocation is unavailable.
- No live Discord, live public-source reliability, cloud billing, production migration or deployment was tested. Hosted free-tier sufficiency depends on the provider’s current limits and the actual workload; no claim of a verified free quota is made.

There are no unresolved local implementation or validation blockers.

## Task 4 file inventory

Compared with the pre-task snapshot: **14 added, 24 modified, 0 deleted**. The inherited changes remain uncommitted.

Added:

- `docs/database_schema.md`
- `docs/polling_and_deduplication.md`
- `docs/task4_database_benchmarks.json`
- `docs/task4_implementation_report.md`
- `docs/task4_mock_results.json`
- `docs/task4_mock_workflow.md`
- `scripts/benchmark_reliable_polling.py`
- `scripts/demo_reliable_polling.py`
- `scripts/task4_workloads.py`
- `src/jobbot/delivery.py`
- `src/jobbot/history_store.py`
- `src/jobbot/job_history.py`
- `tests/test_postgres_polling.py`
- `tests/test_reliable_polling.py`

Modified:

- `.env.example`
- `README.md`
- `scripts/demo_discord_interface.py`
- `scripts/demo_personal_matching.py`
- `src/jobbot/bot.py`
- `src/jobbot/config.py`
- `src/jobbot/formatting.py`
- `src/jobbot/http.py`
- `src/jobbot/models.py`
- `src/jobbot/poller.py`
- `src/jobbot/publisher.py`
- `src/jobbot/service.py`
- `src/jobbot/sources/base.py`
- `src/jobbot/sources/company_boards.py`
- `src/jobbot/sources/discovery.py`
- `src/jobbot/sources/instahyre.py`
- `src/jobbot/sources/linkedin.py`
- `src/jobbot/sources/remote_feeds.py`
- `src/jobbot/status.py`
- `src/jobbot/store.py`
- `tests/test_allowlist.py`
- `tests/test_discord_interface.py`
- `tests/test_poller.py`
- `tests/test_service.py`

## Final Git state

No index changes (`git diff --cached --stat` was empty). The tracked-only diff below includes inherited Tasks 1–3; Git does not include untracked files in this stat. The separate Task 4 inventory above includes new files.

```text
.dockerignore                        |   9 +
 .env.example                         |  27 ++-
 .gitignore                           |   9 +
 Dockerfile                           |   5 +-
 README.md                            | 344 +++++++++++++++++++++++++---
 docker-compose.yml                   |   6 +-
 src/jobbot/bot.py                    |  12 +-
 src/jobbot/commands.py               | 105 ++++++---
 src/jobbot/config.py                 |  69 +++++-
 src/jobbot/filters.py                | 154 ++-----------
 src/jobbot/formatting.py             |  88 ++++---
 src/jobbot/http.py                   |  21 +-
 src/jobbot/main.py                   |  19 +-
 src/jobbot/models.py                 |  63 +++++
 src/jobbot/poller.py                 | 429 ++++++++++++++++++++++-------------
 src/jobbot/publisher.py              |  90 +++++++-
 src/jobbot/service.py                | 116 +++++++---
 src/jobbot/sources/__init__.py       |  14 +-
 src/jobbot/sources/base.py           |  35 ++-
 src/jobbot/sources/company_boards.py | 110 ++++++---
 src/jobbot/sources/instahyre.py      |  49 ++--
 src/jobbot/sources/linkedin.py       |  54 +++--
 src/jobbot/sources/remote_feeds.py   |  92 ++++----
 src/jobbot/store.py                  | 277 ++++++++++++++++++++--
 tests/conftest.py                    |  29 +++
 tests/test_bot.py                    |  10 +-
 tests/test_filters.py                |  28 +--
 tests/test_poller.py                 |  36 ++-
 tests/test_service.py                |  12 +-
 tests/test_sources.py                |   8 +-
 30 files changed, 1693 insertions(+), 627 deletions(-)
```

Full short status:

```text
M .dockerignore
 M .env.example
 M .gitignore
 M Dockerfile
 M README.md
 M docker-compose.yml
 M src/jobbot/bot.py
 M src/jobbot/commands.py
 M src/jobbot/config.py
 M src/jobbot/filters.py
 M src/jobbot/formatting.py
 M src/jobbot/http.py
 M src/jobbot/main.py
 M src/jobbot/models.py
 M src/jobbot/poller.py
 M src/jobbot/publisher.py
 M src/jobbot/service.py
 M src/jobbot/sources/__init__.py
 M src/jobbot/sources/base.py
 M src/jobbot/sources/company_boards.py
 M src/jobbot/sources/instahyre.py
 M src/jobbot/sources/linkedin.py
 M src/jobbot/sources/remote_feeds.py
 M src/jobbot/store.py
 M tests/conftest.py
 M tests/test_bot.py
 M tests/test_filters.py
 M tests/test_poller.py
 M tests/test_service.py
 M tests/test_sources.py
?? approved_companies.json
?? docs/
?? scripts/
?? src/jobbot/company_commands.py
?? src/jobbot/company_registry.py
?? src/jobbot/delivery.py
?? src/jobbot/discord_safety.py
?? src/jobbot/experience.py
?? src/jobbot/history_store.py
?? src/jobbot/job_history.py
?? src/jobbot/personal_policy.py
?? src/jobbot/routing.py
?? src/jobbot/sources/discovery.py
?? src/jobbot/status.py
?? target_companies.json
?? tests/fixtures/personal_jobs.json
?? tests/test_allowlist.py
?? tests/test_company_registry.py
?? tests/test_discord_interface.py
?? tests/test_personal_integration.py
?? tests/test_personal_policy.py
?? tests/test_postgres_interface.py
?? tests/test_postgres_polling.py
?? tests/test_postgres_registry.py
?? tests/test_reliable_polling.py
```
