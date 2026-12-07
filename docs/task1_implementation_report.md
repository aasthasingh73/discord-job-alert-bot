# Task 1 implementation report

Completed locally on 7 December 2026 (Asia/Kolkata). No commits, pushes, PRs, merges, deployment, or real Discord notifications.

## 1–3. Repository, branch and baseline

- Repository: `/Users/aasthasingh/Documents/Codex/DiscordJobAlert`.
- Verified origin: `https://github.com/aasthasingh73/discord-job-alert-bot.git` (fetch and push).
- Branch: `feature/personal-sde2-tracker`. It was created locally from the clean clone during the first attempt; inspected and reused for this implementation. No pre-existing uncommitted user changes were present.
- Initial default Python 3.9.6 could not execute the suite: pytest was absent and the project requires Python 3.11+. Created an ignored local `.venv` with Python 3.12.16 and existing development requirements.
- Executed baseline before source edits: **110 passed**, one `audioop` deprecation warning, in 1.86 seconds.

## 4. Architecture findings and implementation

Existing discord.py commands, scheduler, async HTTP retries/rate limits, feed caches and asyncpg/MemoryBackend persistence were retained. Original PostgreSQL tables store watches, seen jobs, baselines and source health. Original database startup checked only for watch-table existence; the new additive registry migration runs even on an existing installation.

`CompanyRegistry` now owns immutable cache snapshots, conservative exact Unicode matching, explicit aliases, sanitized import/export, runtime administration, coverage and verified board mappings. JobService requires this registry. Every source is filtered before detail requests, after enrichment/fallbacks and when cached results are used. Accepted jobs retain original employer identity plus canonical company/priority metadata. Manual and hourly Discord output recheck each batch while holding the registry mutation lock. Pauses, removals and board changes take effect without restarting.

The existing ATS parser display fallback remains compatible with parser fixtures, but runtime attribution always comes from a verified mapping. Conflicting explicit employer identities are rejected and recorded in logs. Adapters invalidate their feed cache on registry revisions. All nine source adapters remain registered even when no official boards are enabled. New providers inherit the shared allowlist; optional provider result-cache intervals and existing feed TTLs accommodate different polling rates.

## 5. Files added and modified

Added:

- `approved_companies.json`
- `docs/board_verification.json`
- `docs/company_coverage.md`
- `docs/task1_implementation_report.md`
- `scripts/build_company_registry.py`
- `scripts/demo_company_registry.py`
- `src/jobbot/company_registry.py`
- `target_companies.json`
- `tests/test_allowlist.py`
- `tests/test_company_registry.py`
- `tests/test_postgres_registry.py`

Modified:

- `.dockerignore`
- `.env.example`
- `.gitignore`
- `Dockerfile`
- `README.md`
- `docker-compose.yml`
- `src/jobbot/bot.py`
- `src/jobbot/commands.py`
- `src/jobbot/config.py`
- `src/jobbot/main.py`
- `src/jobbot/models.py`
- `src/jobbot/poller.py`
- `src/jobbot/publisher.py`
- `src/jobbot/service.py`
- `src/jobbot/sources/__init__.py`
- `src/jobbot/sources/base.py`
- `src/jobbot/sources/company_boards.py`
- `src/jobbot/store.py`
- `tests/conftest.py`
- `tests/test_bot.py`
- `tests/test_poller.py`
- `tests/test_service.py`

## 6. Database tables

Five additive tables were created and exercised only in isolated test schemas:

- `jobbot_target_companies`: canonical names, full priorities, category, status, metadata and timestamps.
- `jobbot_company_aliases`: one unique namespace for canonical identities and verified aliases.
- `jobbot_company_boards`: unique ATS mappings with URL, evidence, verification time and enabled state.
- `jobbot_registry_state`: explicit bootstrap-completed marker and locked revision.
- `jobbot_registry_audit`: operation, revision, timestamp and sanitized before/after snapshots.

A locked singleton row and revision compare-and-swap protect management transactions. Import/bootstrap, aliases, boards, audit and completion marker commit together. Management writes replace a validated snapshot; only removed registry records are deleted. Watch and seen-job tables are not cleared or rebuilt. Infrequent management writes cost more SQL statements than hourly polling. No new runtime dependencies were added.

## 7–8. Imported membership and original priorities

Exactly **95 unique approved companies** were validated and copied from the supplied Downloads file into the repository, generated into the bootstrap registry, and imported successfully in the in-memory and isolated PostgreSQL tests. No production database was initialized. Original names and complete priority strings were preserved. Initial verified aliases are empty; no aliases were inferred from company names or slugs.

Normalized categories: Tier 1 **13**, Tier 2 **37**, Watch **29**, Opportunistic **15**, Secondary **1**.

| Complete original priority | Count |
| --- | ---: |
| Tier 2 · Priority watch | 19 |
| Watch | 29 |
| Tier 1 · Salary evidence; openings live | 1 |
| Tier 1 · Salary evidence | 2 |
| Tier 2 · Apply-worthy | 3 |
| Tier 1 · Salary research | 10 |
| Tier 2 · Stretch salary watch | 8 |
| Opportunistic · Role-fit watch | 12 |
| Secondary | 1 |
| Tier 2 · Salary-conditional | 6 |
| Opportunistic · Role-fit | 2 |
| Opportunistic · Apply-worthy | 1 |
| Tier 2 · Salary validation watch | 1 |

## 9–10. Official ATS and coverage results

All 136 historical ATS candidates were compared against approved membership. Twenty-one approved ownership candidates were checked against public official careers pages and public endpoint schemas. Four passed official-link, endpoint-schema and existing-parser checks:

| Company | ATS | Verified board | Listings parsed during verification |
| --- | --- | --- | ---: |
| Sarvam AI | Ashby | sarvam | 47 |
| Zapier | Ashby | zapier | 6 |
| Supabase | Ashby | supabase | 83 |
| Apollo.io | Ashby | apollo | 36 |

The remaining **17 matched candidates remain pending and disabled**. The other **115 historical candidates have no established approved-company mapping** and are excluded. None grants automatic membership. Endpoint HTTP success alone did not enable a board.

[Coverage report](company_coverage.md) accounts for all 95 companies: **4 verified working official integrations, 87 pending verification, 4 no verified coverage / custom integration required**, and **0 general-source-discovery-only claims backed by observed general-source listings**. The four custom/unsupported cases are Microsoft, Google, Amazon and Meta. Official careers URLs were inspected for the first three; Meta's portal could not be read by the web tool. No unsupported ATS or custom portal adapter was added.

[Verification evidence](board_verification.json) includes ownership pages, endpoint outcomes, timestamps and parser results. Some pages did not expose an exact board link, Rubrik refused public access, and GitLab/ClickHouse responses exceeded the existing HTTP header limit. These remain pending without bypassing restrictions. Evidence is point-in-time and is not continuous board monitoring. Runtime company verification status can describe an official URL; only individual verified/enabled board records grant official integration.

## 11. Initialization and restart persistence

PostgreSQL 16 was run in a new temporary container dedicated to this bot, bound only to localhost. Each live test used a uniquely named schema in a dedicated database ending `_test`. Tests created and cleaned up their own schemas. No existing database, RecoverFlow service or unrelated application was accessed.

Executed live tests proved 95-company initialization, restart/reload with missing bootstrap file, persistence of priority changes, verified aliases, verified board mappings, additions, pauses and removals, and intentionally empty state without repopulation. Existing watches, seen-job records and baselines survived. An injected audit-insert failure after registry writes proved full transaction rollback and retained the prior cache and audit history. Concurrent stale writers were rejected. Memory tests additionally covered all-disabled state and initialization retry after a failed first write.

No `.env` or process `DATABASE_URL` was configured for the bot. A temporary explicit test URL was used only for isolated integration tests and is not saved in tracked files. Production startup now requires PostgreSQL; memory requires `ALLOW_MEMORY_BACKEND=1`. A persistent local development/hosted database and actual Discord startup were not configured or tested.

## 12. Offline demonstration

Executed `PYTHONPATH=src .venv/bin/python scripts/demo_company_registry.py` successfully:

1. Approved Amazon accepted; identical unapproved role rejected.
2. Newly added mock employer eligible without restart.
3. Pause rejected current and cached results; resume restored eligibility; removal rejected cached and future results.
4. Registry reload retained the added employer and modified priority using the same MemoryBackend. Live database restart persistence was validated separately.
5. New employer with no official board remained eligible via a mocked general source; no unverified official integration enabled.

No Discord client was connected and no messages were sent.

## 13–15. Automated and packaging results

- Final complete run, with the isolated PostgreSQL test URL: **242 passed**, **0 failed**, **0 skipped**, one existing `audioop` deprecation warning; 2.01 seconds in the final run.
- This includes all **110 original regression cases** plus **132 new cases**, including **3 live PostgreSQL integration tests**.
- New cases cover strict matching across all nine sources, verified/unverified aliases, cached results, enrichment failure and identity changes, in-flight removals, actual mocked `/jobs` callback, hourly polling, Discord publisher final boundary, output/mutation lock ordering, registry CRUD, duplicate names/IDs/boards, cache preservation, seed errors, audits, imports and coverage accounting.
- An autouse fixture blocks real aiohttp and Discord HTTP calls during automated tests. PostgreSQL connections are separate and explicitly isolated.
- Python compile checks passed for `src`, `tests` and `scripts`.
- Local Docker build succeeded with existing Python 3.13 base. A network-disabled container smoke check imported `jobbot.main`, loaded 95 bootstrap records, confirmed no `.env` inside the image, and confirmed UID 10001. The bot was never started. The final image was rebuilt after output-boundary refinements.

## 16. Limitations and incomplete verification

No failing tests remain. Seventeen candidate board ownership mappings and other unverified companies remain explicitly pending. No live general-source company coverage was asserted. No real Discord end-to-end notification test or hosted PostgreSQL/pooler validation was performed. Task 2/3 features and additional providers remain deferred.

The existing single-instance deployment model remains required. Registry mutations must use the running shared service; direct SQL or another process requires `reload`. Revision checks prevent lost writes but do not implement distributed cache invalidation. A removal waits for an already protected send to finish; already-sent messages are not recalled. A failed mutation retains the previous cache; after uncertain commit acknowledgement, reload before further management operations. Failed reload disables matching.

## 17–18. Git state and whitespace check

All changes are local and unstaged, with added files untracked. No commit, push, merge, PR or deployment was performed. `git diff --check` executed successfully with no output.

Tracked-file diff summary (new files are listed separately above and are not included by Git until staged):

```text
.dockerignore                        |   9 ++
 .env.example                         |  11 ++-
 .gitignore                           |   9 ++
 Dockerfile                           |   5 +-
 README.md                            | 129 +++++++++++++++++++++++--
 docker-compose.yml                   |   6 +-
 src/jobbot/bot.py                    |   2 +-
 src/jobbot/commands.py               |  23 +++--
 src/jobbot/config.py                 |   4 +
 src/jobbot/main.py                   |  17 +++-
 src/jobbot/models.py                 |   6 ++
 src/jobbot/poller.py                 |   2 +-
 src/jobbot/publisher.py              |  27 ++++--
 src/jobbot/service.py                |  31 ++++--
 src/jobbot/sources/__init__.py       |  14 ++-
 src/jobbot/sources/base.py           |   1 +
 src/jobbot/sources/company_boards.py |  44 +++++++--
 src/jobbot/store.py                  | 180 +++++++++++++++++++++++++++++++++--
 tests/conftest.py                    |  29 ++++++
 tests/test_bot.py                    |   8 +-
 tests/test_poller.py                 |   8 +-
 tests/test_service.py                |   8 +-
 22 files changed, 494 insertions(+), 79 deletions(-)
```

Final porcelain status (directory entries include the listed new documentation and scripts):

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
 M src/jobbot/main.py
 M src/jobbot/models.py
 M src/jobbot/poller.py
 M src/jobbot/publisher.py
 M src/jobbot/service.py
 M src/jobbot/sources/__init__.py
 M src/jobbot/sources/base.py
 M src/jobbot/sources/company_boards.py
 M src/jobbot/store.py
 M tests/conftest.py
 M tests/test_bot.py
 M tests/test_poller.py
 M tests/test_service.py
?? approved_companies.json
?? docs/
?? scripts/
?? src/jobbot/company_registry.py
?? target_companies.json
?? tests/test_allowlist.py
?? tests/test_company_registry.py
?? tests/test_postgres_registry.py
```
