# Task 3 implementation and validation report

Completed locally on 7 December 2026 (Asia/Kolkata). Stopped after Task 3. No commit, push, merge,
PR, deployment, paid service, live channel configuration, real Discord notification or live command
synchronization occurred.

## 1–2. Repository, branch and baseline

- Path: `/Users/aasthasingh/Documents/Codex/DiscordJobAlert`.
- Verified origin: `https://github.com/aasthasingh73/discord-job-alert-bot.git`.
- Branch: `feature/personal-sde2-tracker`; reused without creating another branch.
- Existing unstaged Task 1/2 changes, reports, mock results, source and tests were inspected and
  preserved. A temporary local pre-Task-3 snapshot was used for comparison, without Git staging.
- Executed baseline: **468 passed, 3 skipped**, one existing audioop deprecation warning, **1.53 s**.
  The three PostgreSQL tests skipped because no explicit test URL was configured at baseline;
  Tasks 1/2's 471 total included those tests. They were all executed again in final validation.

## 3. Files added and modified in Task 3

New:

- `docs/discord_command_reference.md`
- `docs/discord_setup.md`
- `docs/task3_implementation_report.md`
- `docs/task3_mock_discord.json`
- `scripts/demo_discord_interface.py`
- `src/jobbot/company_commands.py`
- `src/jobbot/discord_safety.py`
- `src/jobbot/routing.py`
- `src/jobbot/status.py`
- `tests/test_discord_interface.py`
- `tests/test_postgres_interface.py`

Modified relative to the initial Task 1/2 working tree:

- `scripts/build_company_registry.py`
- `scripts/demo_company_registry.py`
- `src/jobbot/company_registry.py`
- `target_companies.json`
- `tests/test_company_registry.py`
- `tests/test_postgres_registry.py`
- `.env.example`
- `README.md`
- `src/jobbot/bot.py`
- `src/jobbot/commands.py`
- `src/jobbot/config.py`
- `src/jobbot/formatting.py`
- `src/jobbot/main.py`
- `src/jobbot/models.py`
- `src/jobbot/poller.py`
- `src/jobbot/publisher.py`
- `src/jobbot/sources/company_boards.py`
- `src/jobbot/store.py`
- `tests/test_bot.py`

The 95 canonical identities, original company priorities, aliases and board mappings in the seed
remain unchanged. Four existing custom/unsupported employers gained runtime-readable coverage
metadata; no company membership was added to the seed. Eleven key policy/data/report/test files
were also checked byte-for-byte against the pre-Task-3 snapshot, including both prior implementation
reports, Task 1 coverage/evidence, Task 2 policy/extraction/filter code and its tests, the approved
company input and the shared allowlist tests. Original priority update assertions were strengthened
where Task 3 intentionally separates original and current values.

## 4. Commands implemented

The existing registration flow now registers four top-level commands/groups: `/watch`, `/jobs`,
`/botstatus`, and `/companies`. Local registration creates no Discord API request. The existing
`SYNC_COMMANDS` flow remains opt-in, with DEV_GUILD_ID compatibility and no synchronization on an
ordinary restart.

All ten requested company commands are implemented through the existing registry:

| Subcommand | Result |
| --- | --- |
| list | Bounded ten-row pages with priority/enabled filters and coverage |
| add | Persistent approval, pending submitted URL, immediate allowlist eligibility |
| remove | Explicit permanent-removal confirmation; audit/seen history retained |
| pause/resume | Retain aliases, boards and priorities while disabling/restoring eligibility |
| priority | Update current value/ranking separately from original imported value |
| status | Bounded canonical identity, priorities, enabled state, verified aliases/URL/boards, submitted URL, coverage/date/limitations |
| coverage | Runtime counts and known failures; verified mappings distinguished from board health |
| import | Strict bounded attachment validation, complete merge dry run and explicit confirmation |
| export | Ephemeral sanitized JSON attachment with supported round-trip validation |

`/jobs` retains all existing arguments and adds region, approved-company autocomplete (25 results
maximum), match classification and current company-priority filters. Validation rejects paused and
unapproved employers before searching. New filters are reapplied at final output and do not bypass
the allowlist or Task 2 policy. Source failures distinguish incomplete/unavailable results from no
returned matches. Missing verified boards get a separate unverified-coverage note. Existing search
semaphores, source/query caches and HTTP limits are reused; there is no per-company query loop.

`/botstatus` now reports the interval, last poll, configured/missing channels, registry readiness and
company counts, source successes/failure counts, database mode/operations and official coverage.
It uses cached state, makes no per-company SQL calls, and omits raw connection strings/errors.
Its existing Manage Server command permission is retained.

## 5. Central authorization and confirmation policy

All company administration is bound to DISCORD_GUILD_ID. With explicit DISCORD_ADMIN_USER_IDS,
only listed users may mutate/import/export/confirm, including an owner/Administrator who would
otherwise qualify. Without that allowlist, the configured guild's owner or a member with
Administrator permission may administer; Manage Server alone is insufficient. Missing secure guild
configuration denies mutations/exports. With a control-channel ID, administrative requests must
also come from that channel. Read-only company commands are available to the configured guild's
members. Administrative responses and attachments are ephemeral.

Delete/import confirmations bind the exact initiating user, guild, channel, operation and registry
revision. They expire in 120 seconds, are single-use, recheck authorization, and reject stale
revisions under the registry mutation lock. Cancel makes no changes. At most 32 pending views are
retained. A failed/expired/stale action needs a fresh command; views do not survive restart.

No credentials, environment dumps, database URLs or recruiter contacts are displayed or exported.
External text is escaped and unintended mentions are disabled; explicitly configured legacy watch
role pings remain intentionally supported.

## 6. Regional routing and managed watches

Added configuration for the guild, three regional destinations, optional control/status destinations,
and administrator IDs. Production validates missing required IDs and invalid duplicate/operational
overlap rather than choosing a destination. Local explicit memory mode tolerates missing routes;
administration still fails closed without the guild. Runtime publisher also checks that a fetched
channel belongs to the configured guild.

Startup reconciles one managed watch per configured guild/region. A nullable `managed_region`
column and unique partial guild/region index are additive migrations on the existing watch table.
Creation uses batched PostgreSQL upsert, is idempotent, preserves enabled/pause state and watch ID,
and leaves user-created watches intact. `/watch list` labels managed rows; pause/resume persists,
while removal explains that configuration owns them. Changing configured IDs at restart updates
the same managed row; missing/stale destinations do not send.

INDIA watches search India onsite/hybrid with Task 2's unknown-mode allowance. London/Dublin watches
require the existing city/country policy. Remote India watches require confirmed fully remote India
eligibility. Poller and publisher both enforce destination-region membership. User watches in a
regional destination also pass its guard. Legacy explicit user destinations in the configured guild
are preserved; foreign-guild watches are not polled. Multi-region jobs can reach both eligible
channels using the existing channel-specific seen records. Bengaluru ranking is retained.

Operational notices go to the configured status channel if present; otherwise existing watch-channel
fallback notices remain. Raw error details are not posted. No channels were created or contacted.

## 7. Registry persistence and compatibility

All mutations use CompanyRegistry and its existing MemoryBackend/asyncpg backends, audit transaction,
revision check and cache update after persistence. No independent approval list, ORM or database
server was introduced. Removed/paused companies remain excluded after in-flight searches; bootstrap
JSON does not overwrite an initialized runtime registry.

Current priority and pending careers/coverage metadata use the existing company JSONB metadata.
`original_priority` remains the imported value; `current_priority` drives the effective priority and
category. Historical Task 1/2 rows that changed the old original field are read compatibly using the
initial bootstrap audit as evidence, not the seed file. The next successful audited mutation
persists the split. Where historical audit evidence is absent, no original value is fabricated.
No new persistent tables were required for Task 3.

New career URL submissions remain pending; import cannot enable new unverifiable boards or inject
new unverified aliases. Existing verified metadata and source adapters remain intact. Coverage is
read from runtime records and evidence, separate from source-level health. Pausing a company does
not erase its verified mapping count. Fresh seed metadata reports 95 total, 95 active, 4 verified,
87 pending and 4 custom-required, with zero unsupported general-source coverage claims. An older
initialized runtime without the new coverage metadata may conservatively show more pending records;
startup deliberately does not replace its contents from JSON.

## 8. Import and export validation

Imports support strict simple company rows and full sanitized registry exports, at most **256 KiB
and 500 records**. Malformed UTF-8/JSON, duplicate object keys and identities, name/alias/board
collisions, invalid types, unrecognized priorities, unsafe/credential-bearing URLs and unexpected
private/credential fields (including nested ones) are rejected. New alias claims require independent
verification; new or changed board claims are downgraded to pending/disabled. A submitted verified
URL/coverage claim cannot replace trusted existing verification. Existing original priority cannot
be rewritten by a full import.

The entire merged namespace is validated before a dry-run summary. No database/cache changes occur
before confirmation; absent companies are never removed. Empty arrays are safe no-op merges and
round-trip intentionally empty exports. Replacement mode is unsupported. A stale confirmation or
failed transaction leaves the prior acknowledged cache intact. Exports contain company data only,
no settings, audit histories, contacts or secrets. Oversized runtime exports refuse rather than
producing a file outside supported import limits. An unavailable registry refuses stale exports.

## 9–10. Actual-handler mock demonstration and alerts

Executed `PYTHONPATH=src .venv/bin/python scripts/demo_discord_interface.py` successfully and saved
[representative sanitized command results and alert embeds](task3_mock_discord.json).

The deterministic offline run exercised all 15 requested scenarios, represented by **16 recorded
steps** including the separate import confirmation. Actual commands list/add/pause/resume/priority,
import/export, filtered /jobs, unauthorized administration and /botstatus were invoked. A new
employer became eligible without restart; pausing suppressed output; resuming restored eligibility;
priority changed ordering; dry run made no changes until confirmation; the sanitized **97-record**
export round-tripped. The actual Poller and DiscordPublisher routed a London job to the mock
London/Dublin channel and a confirmed India-remote job to the mock remote channel; a US-only role
was excluded. There were **3 mock channel message payloads, 0 real messages, 0 real command syncs**.
All IDs and job URLs in the examples are synthetic.

Alert cards contain canonical employer/title/location, classification and color, published experience
or the explicit missing-experience review label, current priority, published ID, source, posting date,
safe link and relevant sponsorship/remote evidence. Verified official application metadata wins over
aggregator links; otherwise the URL is accurately labeled a listing link. Verified ATS mapping
outputs receive official-link metadata only for known ATS hosts. URLs, IDs and dates are not invented;
legacy URL-fallback internal IDs are displayed as not published. Rejected jobs cannot be published.
Text/fields/title and aggregate embed limits are enforced and long results are chunked. Match colors:
high green, good blue, stretch orange, review yellow.

The Task 1 and Task 2 offline demonstrations were also rerun successfully. The 40-job policy dataset
remains **18 accepted / 22 rejected**, with identical manual/hourly eligibility and the original
15-per-watch display cap retained.

## 11–13. Executed automated and PostgreSQL results

- New Task 3 cases: **86 passed** in the final full run: **83 interface/config/routing/formatting cases**
  plus **3 new live PostgreSQL cases**.
- Final complete suite: **557 passed, 0 failed, 0 skipped**, one existing audioop deprecation warning,
  **4.12 seconds**. All prior Task 1/2 cases remain included.
- Live PostgreSQL: **6 passed as part of the full suite** (3 prior regressions + 3 new cases).
- Python compile checks passed for `src`, `tests` and `scripts`.

Tests cover unauthorized/cross-guild/control-channel access, fallback owner/admin rules, confirmation
binding/expiry/replay/stale revisions, transactional import and rollback, empty merge/export,
malformed/oversized/private-field data, original/current priority, cache failure behavior, all routing
regions and mismatches, multi-region deduplication, idempotent managed watches/pause preservation,
manual filters, autocomplete bounds, partial failures, status privacy, safe URLs/mentions/colors,
message size limits, in-flight registry changes and the actual-handler demonstration. Real HTTP and
Discord requests remain blocked by the inherited autouse fixture; attachments, clients, channels
and interactions are mocked. Nothing registers commands against a server.

A new dedicated local PostgreSQL 16 container used a separate database ending `_test`, bound only to
localhost. Each test created and cleaned a unique schema. Live tests proved existing watch/seen and
baseline preservation, additive migration, idempotent managed rows and pause persistence, command
CRUD/confirmed removal and import, current/original priority reload, audit persistence, injected final
statement rollback, and historical priority compatibility. No existing production/development or
unrelated application database was accessed. The disposable container is removed after validation.

Intentional regression updates: the exact top-level command set now includes `/companies`; priority
reload assertions now check effective/current priority **and** assert the imported value remains
unchanged. These strengthen the requested Task 3 semantics, not remove functionality. The old
bootstrap demonstration checks current priority accordingly. Other meaningful policy/allowlist tests
were preserved.

## 14. Docker validation

Built `jobbot-task3-local` successfully with the existing Dockerfile. Its existing env_file/source/data
configuration already supports these additions; no extra services/dependencies were needed.
A network-disabled container validated all 95 companies, three managed watches, four local top-level
commands with ten company subcommands, non-root UID 10001 and no `.env` in the image. It did not start
the Discord client, sync commands, contact a server or deploy an image.

## 15. Remaining limitations and blockers

No failing tests or implementation blockers remain. Live Discord channel ownership, permissions,
bot invitation, real interactions and command propagation have deliberately not been tested. IDs and
credentials are not configured by this task. Pending confirmation views are process-local and expire;
restarts require fresh actions. The existing single-instance runtime registry/cache requirement and
uncertain-write acknowledgement/reload caveat remain.

Company verification is point-in-time, not per-board health; no new continuous coverage observation
store was added. Already-initialized runtime coverage can differ from the fresh seed when evidence
metadata is absent. Legacy explicit user-watch destinations in the configured guild are preserved.
The existing channel-specific seen records and Instahyre baseline remain; there is no durable delivery
queue, cross-source persistent deduplication redesign, repost detection, new adapter or Task 4 work.
A removal waits for an already protected send to finish; previously delivered messages are not recalled.
Natural-language matching limitations from Task 2 remain unchanged.

## 16–17. Git state, diff and configuration required

All changes remain local, unstaged/untracked on `feature/personal-sde2-tracker`; no commits, pushes,
merges, PRs or deployments. `git diff --check` completed successfully with no output.

For later approved live setup, supply the existing bot token and dedicated PostgreSQL URL in ignored
`.env`, DISCORD_GUILD_ID and the three required regional IDs, preferably an explicit administrator
user-ID allowlist, and optionally control/status channel IDs. Configure bot View Channel/Send Messages/
Embed Links/Attach Files permissions. Keep SYNC_COMMANDS=0 until a live synchronization is explicitly
approved; DEV_GUILD_ID remains compatible for guild-only development sync. No .env was populated or
live channel verified in this task. See [setup](discord_setup.md) and the
[command reference](discord_command_reference.md) for complete instructions and sources.

Task 3 delta against the preserved initial working tree (report self-size excluded):

| Path | Change | Removed lines | Added lines |
| --- | --- | ---: | ---: |
| docs/discord_command_reference.md | Added | 0 | 143 |
| docs/discord_setup.md | Added | 0 | 127 |
| docs/task3_mock_discord.json | Added | 0 | 518 |
| scripts/build_company_registry.py | Modified | 1 | 1 |
| scripts/demo_company_registry.py | Modified | 1 | 2 |
| scripts/demo_discord_interface.py | Added | 0 | 130 |
| src/jobbot/company_commands.py | Added | 0 | 274 |
| src/jobbot/company_registry.py | Modified | 18 | 49 |
| src/jobbot/discord_safety.py | Added | 0 | 51 |
| src/jobbot/routing.py | Added | 0 | 29 |
| src/jobbot/status.py | Added | 0 | 22 |
| target_companies.json | Modified | 4 | 12 |
| tests/test_company_registry.py | Modified | 2 | 4 |
| tests/test_discord_interface.py | Added | 0 | 418 |
| tests/test_postgres_interface.py | Added | 0 | 78 |
| tests/test_postgres_registry.py | Modified | 1 | 2 |
| .env.example | Modified | 0 | 12 |
| README.md | Modified | 0 | 48 |
| src/jobbot/bot.py | Modified | 1 | 1 |
| src/jobbot/commands.py | Modified | 26 | 62 |
| src/jobbot/config.py | Modified | 1 | 53 |
| src/jobbot/formatting.py | Modified | 28 | 35 |
| src/jobbot/main.py | Modified | 0 | 2 |
| src/jobbot/models.py | Modified | 0 | 3 |
| src/jobbot/poller.py | Modified | 5 | 12 |
| src/jobbot/publisher.py | Modified | 6 | 11 |
| src/jobbot/sources/company_boards.py | Modified | 0 | 5 |
| src/jobbot/store.py | Modified | 3 | 73 |
| tests/test_bot.py | Modified | 1 | 1 |

Combined tracked Git diff including prior Task 1/2 work (untracked files are listed above, not counted by Git stat):

```text
.dockerignore                        |   9 ++
 .env.example                         |  23 ++-
 .gitignore                           |   9 ++
 Dockerfile                           |   5 +-
 README.md                            | 278 +++++++++++++++++++++++++++++++++--
 docker-compose.yml                   |   6 +-
 src/jobbot/bot.py                    |   2 +-
 src/jobbot/commands.py               | 105 +++++++++----
 src/jobbot/config.py                 |  58 +++++++-
 src/jobbot/filters.py                | 154 +++----------------
 src/jobbot/formatting.py             |  86 +++++++----
 src/jobbot/main.py                   |  19 ++-
 src/jobbot/models.py                 |  55 +++++++
 src/jobbot/poller.py                 |  17 ++-
 src/jobbot/publisher.py              |  41 ++++--
 src/jobbot/service.py                |  67 +++++++--
 src/jobbot/sources/__init__.py       |  14 +-
 src/jobbot/sources/base.py           |   1 +
 src/jobbot/sources/company_boards.py |  70 +++++++--
 src/jobbot/sources/instahyre.py      |  45 +++---
 src/jobbot/sources/linkedin.py       |  16 +-
 src/jobbot/sources/remote_feeds.py   |  62 ++++----
 src/jobbot/store.py                  | 250 ++++++++++++++++++++++++++++++-
 tests/conftest.py                    |  29 ++++
 tests/test_bot.py                    |  10 +-
 tests/test_filters.py                |  28 ++--
 tests/test_poller.py                 |   8 +-
 tests/test_service.py                |   8 +-
 tests/test_sources.py                |   8 +-
 29 files changed, 1113 insertions(+), 370 deletions(-)
```

Current branch and status:

```text
## feature/personal-sde2-tracker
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
?? src/jobbot/discord_safety.py
?? src/jobbot/experience.py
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
?? tests/test_postgres_registry.py
```
