# Job alert Discord bot

**MVP deployment:** 95 approved companies, 25 verified official integrations, three regional channels and hourly polling. Follow the [manual deployment and controlled test checklist](docs/MVP_DEPLOYMENT.md). Remaining official coverage is pending; it is not a deployment prerequisite.

A Discord bot that watches public job listings and posts new matches into the channels you
configure. It needs **no API keys** for job sites: it reads public, logged-out pages and keyless
feeds.

- Hourly alerts: new jobs from the last hour, per channel.
- `/jobs since:6h` to catch up on anything you missed while away.
- Per-channel setup with a role, a years-of-experience range, and a location.

```
/watch add role:software engineer yoe_min:3 yoe_max:10 location:India or remote
```

## Where jobs come from

| Source | How it is read | Has post time |
| --- | --- | --- |
| LinkedIn | Public guest search (`f_TPR` = "posted within" window) | yes (approximate, "20 minutes ago") |
| Instahyre | The public search the site itself uses, plus one detail request per new job for its experience range | **no** |
| Remote OK | Public JSON feed | yes |
| Himalayas | Public search API (role, country, seniority, newest first) | yes |
| Jobicy | Public JSON feed (last 7 days) | yes |
| We Work Remotely | Public RSS | yes |
| Ashby, Greenhouse, Lever | Verified company career boards in the runtime PostgreSQL registry | when supplied; updates remain separate |
| SmartRecruiters | Documented PUBLIC Posting API for verified approved-company boards | release timestamp when supplied |

Ashby, Greenhouse and Lever are not search engines: each employer publishes its own board.
The runtime registry enables only approved employers with verified official board mappings.
`companies.json` is historical candidate input, not an allowlist. See the coverage report below.

Good to know:

- **Instahyre shows no posting dates.** The first hourly run for a watch only records what is
  already listed (so your channel is not flooded). After that, jobs it has not seen before are
  posted. `/jobs` labels these results as "posting date not shown by site".
- **LinkedIn does not filter experience or remote reliably.** The bot filters on the job title
  (`Senior`, `SDE II`, ...) and on text it can read; remote-only watches only get LinkedIn jobs that
  say "remote". Other sources have real experience ranges or "N years" text.
- Sites sometimes block cloud/datacenter IPs (HTTP 403/429). A blocked source is skipped, retried
  later, and the channel gets **one** short notice after 3 failed hourly runs. The other sources
  keep working. Running from a home or residential connection is the most reliable.
- The bot is polite on purpose: one request at a time per site, at least 2 seconds apart, no
  cookies, no proxies, no captcha solving, shared caches so several channels do not multiply
  requests.

## Commands

| Command | Who | What it does |
| --- | --- | --- |
| `/watch add` | Manage Channels | Save an hourly alert for this channel |
| `/watch list` | anyone | Show this channel's alerts |
| `/watch pause`, `/watch resume`, `/watch remove` | Manage Channels | Manage an alert by its number |
| `/jobs` | anyone | Search now. `since` is `30m`..`7d`. With no `role`, uses this channel's watches |
| `/botstatus` | Manage Server | Source health and database statements used |

`/watch add` options:

- `role`: one or more titles, comma separated (`software engineer, backend developer`).
- `yoe_min`, `yoe_max`: years of experience (a job matches if its range overlaps yours; for
  3-10, a 2-5 or 8-12 year job matches, 0-1 or 12-15 does not).
- `location`: `India`, `Bangalore, Hyderabad`, or `India or remote`. Typing `remote` on its own
  means remote jobs open to India.
- `workplace`: a dropdown. `any` (default) means onsite, hybrid **or** remote. The others are
  `onsite`, `hybrid`, `remote`, `onsite+hybrid`, `hybrid+remote` and `onsite+remote`. Putting
  `remote` in the location (`India or remote`) always adds remote jobs. A job whose work type the
  site does not state still shows up for onsite and hybrid searches.
- `notify_role`: a Discord role to ping with each hourly post (the role must be mentionable, or
  the bot needs **Mention Everyone**).

Limits: 10 watches per channel, 50 per server, at most 15 jobs per watch per hour (the rest are
queued for later delivery; `/jobs` can inspect them immediately).

## Database and durable polling

PostgreSQL stores the dynamic registry, watches, source health, compact canonical vacancy
history, baselines and a notification outbox. Production requires `DATABASE_URL`. Disposable
local development can explicitly opt into memory with `ALLOW_MEMORY_BACKEND=1`.

The first complete requested view of each source/company/board/watch is a baseline: existing
vacancies remain searchable through `/jobs`, with zero automatic catalogue flooding. Later
new eligible discoveries are queued before Discord delivery. Overflow stays pending. Delivered
identity history survives restart and the legacy 14-day seen-row cleanup. Cross-source merges
require verified requisition/application URL evidence; similar titles alone stay separate.

Polling uses a process lock, a PostgreSQL cycle lease and short fenced outbox transactions.
HTTP and Discord calls run outside transactions. Known delivery failures retry with limits;
ambiguous acceptance is quarantined for review, so exactly-once Discord delivery is not promised.
Keep one primary bot instance for routine operation; leases/claim fencing also protect competing
scheduled workers. Registry/watch configuration refreshes during PostgreSQL cycles and delivery.

The Task 4 PostgreSQL benchmark measured **40 submitted SQL statements for a quiet cycle**,
including pool reset commands: 28,800 across 720 hourly cycles. Ten new jobs used 81 statements;
fifty new jobs used 112, with 35 overflow notifications retained. Startup/migrations and admin
writes cost extra. These are measured submitted SQL counts, not a claim about provider billing
or its current free allowance. The bot introduces no new paid service or infrastructure.
`/health` and `/botstatus` use cached state; status reports history, health and operation counts.

See [polling and delivery](docs/polling_and_deduplication.md),
[database schema](docs/database_schema.md), [Task 4 mock workflow](docs/task4_mock_workflow.md),
[SQL measurements](docs/task4_database_benchmarks.json) and the
[Task 4 implementation report](docs/task4_implementation_report.md).

## Create the Discord bot

1. <https://discord.com/developers/applications> -> **New Application** -> **Bot** -> **Reset
   Token** and copy it into `DISCORD_TOKEN`.
2. No privileged intents are needed.
3. **OAuth2 -> URL Generator**: scopes `bot` and `applications.commands`; bot permissions **View
   Channels**, **Send Messages**, **Embed Links**. Open the URL to invite the bot.
4. In your server, give the bot access to the channel you want alerts in.

## Run it

```bash
cp .env.example .env        # fill DISCORD_TOKEN and DATABASE_URL
```

With Docker:

```bash
docker compose up -d --build
docker compose logs -f
```

Without Docker (Python 3.11+):

```bash
python -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
PYTHONPATH=src python -m jobbot                   # Windows PowerShell: $env:PYTHONPATH="src"; python -m jobbot
```

**Slash commands:** the first time (and whenever commands change) start once with
`SYNC_COMMANDS=1`, then remove it. Global commands can take up to an hour to show up. To see them
instantly while testing, also set `DEV_GUILD_ID=<your server id>` for that start.

## Hosting for free

The bot keeps a Discord connection open, so it must run as an always-on process (not a function
that sleeps). Because state lives in Postgres, the host's disk does not need to persist.

- **Oracle Cloud Always Free VM** is the best fit: it runs 24/7. Install Docker and use the
  compose file. (Oracle may reclaim VMs that sit idle for 7 days, keep an eye on it.)
- Free web services on Render/Koyeb go to sleep without traffic, which disconnects the bot. They
  only work if something pings `/health` often enough to keep them awake.
- Your own always-on PC or Raspberry Pi also works well, and a home IP is the least likely to be
  blocked by job sites.

`GET /health` (port `PORT`, default 8080) returns 200 when the bot is connected.

## Configuration

See [`.env.example`](.env.example). Notable settings: `POLL_INTERVAL_MINUTES` (default 60),
`ENABLED_SOURCES` (remove a name to turn a source off), `HTTP_MIN_DELAY_SECONDS`.

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

Tests use saved fixtures and an in-memory store, so they need no network or database.

## Personal company registry

The Excel Career workbook is the initial personal master list. Its sanitized export,
[`approved_companies.json`](approved_companies.json), contains exactly 95 company names and
full original priorities, with no recruiter contacts. [`target_companies.json`](target_companies.json)
is the validated bootstrap registry: deterministic canonical IDs, normalized names, priorities,
verified aliases, careers URLs, and board mappings. Generate or validate it locally with:

```bash
PYTHONPATH=src python scripts/build_company_registry.py
```

This command only writes the bootstrap file. PostgreSQL becomes the runtime authority after the
first successful import. Future Discord registry updates will **not** automatically synchronize
back to Excel or rewrite the bootstrap file.

Registry initialization is transactional and marked separately from its contents. Later starts
load PostgreSQL without reading the seed. An empty registry stays empty, paused companies stay
paused, removed companies are not restored, and changed priorities and additions survive restart.
The additive migration preserves watches, seen jobs, baselines and source health.

The registry uses five new tables: `jobbot_target_companies`, `jobbot_company_aliases`,
`jobbot_company_boards`, `jobbot_registry_state`, and `jobbot_registry_audit`. Canonical names and
verified aliases share a unique namespace. The singleton revision is locked during writes; stale
writers fail with `RegistryConflict`, requiring reload and retry. Management writes validate and
persist an entire sanitized snapshot and audit before replacing the cache. These infrequent writes
use more statements than normal polling; the measured Task 4 budget above applies to
polling. No extra ORM, database service or runtime dependency is needed.

`CompanyRegistry` provides `list_companies`, `lookup`, `add`, `remove`, `pause`, `resume`,
`update_priority`, `add_alias`, `remove_alias`, `set_board`, `remove_board`, `import_data`,
`export_data`, `coverage`, and `reload`. Imports merge by canonical ID; they validate all records
and reject ambiguous names, aliases and boards. Deletion is explicit through `remove`.
Use the running bot's shared registry service for management. Discord administrator commands for
these operations are deferred to Task 3. No company-management commands are added in Task 1.

Run **one bot instance**, as with the existing watch cache. Runtime changes made through its shared
registry apply immediately. Direct SQL or another process requires an explicit `reload`; revision
checks prevent lost writes but are not a distributed cache invalidation protocol. Cache snapshots
are immutable; reads never query PostgreSQL. Failed mutations retain the previous cache; failed
reloads disable matching until a successful reload. After a connection error with uncertain commit
acknowledgement, reload before attempting further management operations.

## Strict company filtering and coverage

`JobService` requires a registry. Collection, enrichment, error fallbacks, cached results, and manual
searches all enforce exact normalized employer identity. Normalization uses NFKC Unicode, case
folding and whitespace normalization; punctuation remains significant. Only explicitly verified
aliases are accepted. Substrings, fuzzy matching, descriptions, staffing substitutes and assumed
parent/subsidiary relationships cannot grant membership.

Accepted jobs carry canonical ID, display name, original priority and category. The original
identity is retained so removal of an alias also invalidates cached jobs. Discord command output
and each hourly message batch recheck membership under the same lock used for registry writes.
A removal cannot commit during a protected send; a message already sent before removal cannot be
recalled. Pending searches and later batches are rechecked.

Historical `companies.json` grants no approval. ATS adapters use only enabled verified runtime
board mappings, refresh their feed cache after registry revisions, and reject/log explicit employer
identity conflicts. Legacy parser display fallbacks are never identity authority at runtime.
New approved employers without boards remain eligible through general sources. Future adapters
inherit shared `JobService` enforcement and may set `min_poll_interval_seconds` independently to
extend their query result cache lifetime; existing feed adapters also have independent feed TTLs.
The main scheduler remains `POLL_INTERVAL_MINUTES=60` by default.

See [`docs/company_coverage.md`](docs/company_coverage.md) for **every approved company** and
[`docs/board_verification.json`](docs/board_verification.json) for public ownership/endpoint checks.
Task 1 verified four Ashby integrations. The current MVP enables 25 verified official integrations; unverified candidates remain disabled.
No verified general-source coverage is claimed merely because a source exists. Microsoft, Google,
Amazon and Meta have no supported official integration in this task. Unsupported ATS/custom
portals, SDE II filtering, location routing and delivery tracking remain future work. Board checks
are point-in-time evidence, not continuous per-board health monitoring.

## Local development and isolated tests

Use Python 3.11+ and an isolated virtual environment. Production requires `DATABASE_URL` and never
falls back to memory. Put actual secrets in ignored `.env`; do not reuse another application's
credentials or database. Use a dedicated `jobbot` development database. Test databases must be
separate from development and production and must have names ending in `_test`.

For explicit disposable local development only, set `ALLOW_MEMORY_BACKEND=1`; state will be lost
when the process exits. The same strict bootstrap validation and allowlist still apply.
`TARGET_COMPANIES_FILE=target_companies.json` controls the initial seed and is copied into the
Docker image. Changing runtime companies needs no Python edit, commit, image rebuild or restart.

```bash
python -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.txt
python -m pytest -q
PYTHONPATH=src python scripts/demo_company_registry.py
```

Network and Discord interactions are mocked in automated tests. The offline demonstration covers
approval/rejection, dynamic add/pause/remove, cache revalidation, reload persistence within the
same MemoryBackend, and general-source eligibility without a board. Live persistence is tested
separately with PostgreSQL.

For optional live PostgreSQL tests, supply a dedicated disposable test database through
`JOBBOT_TEST_DATABASE_URL` (never an existing production URL):

```bash
python -m pytest -q tests/test_postgres_registry.py
```

Each test creates a unique schema, sets that pool's search path to it, and removes the schema in
`finally`. Tests cover additive migration, 95-company initialization, restart persistence,
empty-state persistence, original watch/seen/baseline preservation, audits, stale-writer rejection,
and an injected final-statement failure that proves transaction rollback. Without the explicit
test URL, these three integration tests skip. No tests log database URLs or start the Discord bot.

## Personal SDE matching policy (Task 2)

The mandatory personal policy targets individual contributor backend, platform, infrastructure,
distributed systems and general software engineering roles for approximately 3–4 years of
experience. Software Engineer/Developer/Development Engineer, SDE/SWE abbreviations and levels,
backend language variations, Systems Software Engineer and Member of Technical Staff/MTS are
supported. MTS is distinguished from Staff Software Engineer. Senior and level III titles do not
establish employer-independent experience requirements. Python, Java, Go and C++ backend work is
eligible; no programming language alone overrides the actual role responsibilities.

`JobService.assess` combines Task 1 company approval with the deterministic policy in
`personal_policy.py`; `filters.matches` uses that same policy. Hourly polling, manual `/jobs`,
existing watches and future source adapters share it. Query parameters can narrow results but
cannot override exclusions. Collection rejects known exclusions before detail requests; candidates
whose missing details could resolve uncertainty may use the existing bounded enrichment budget.
Every candidate is reassessed after enrichment and on cache reuse. Missing details and enrichment
errors never establish remote India eligibility. Task 1's per-message registry lock and final
allowlist checks remain in place; personal decisions are also checked before output.

Internships, graduate/fresher/apprentice programs, management, principal/staff/distinguished and
architect titles, QA/SDET/test automation, support, sales/solutions consulting, analysts, unrelated
data engineering and pure research scientist roles are excluded. Descriptions establishing frontend,
mobile, support or manual operations as primary work override a generic software title. Full-stack
roles require clear backend implementation responsibilities; otherwise they are excluded with
`role_needs_review=True`. Platform/reliability roles without enough software scope evidence are
marked for review; explicit manual operations roles are rejected. Mixed architect titles and
unresolved full-stack scope are deliberately handled conservatively.

`experience.py` separates published overall experience from technology-specific years, degree
length, company age and preferred qualifications. Structured source years and explicit textual
requirements are retained as evidence; source seniority labels and title levels never create
numeric years. Required/preferred headings, including inline headings, are recognized where
available. Conflicting overall requirements need review. If structured and explicit textual bounds
disagree, the textual mandatory bounds are retained and the mismatch is flagged; an explicit
minimum above six or maximum below two still rejects the role. Otherwise unresolved conflicting
text does not invent a single range. Unknown experience is allowed for relevant roles and locations,
but is visibly marked for review.

| Classification | Policy |
| --- | --- |
| HIGH_MATCH | Published overall minimum of 3–4 years, including appropriate 3–5 ranges |
| GOOD_MATCH | Other reasonable requirements overlapping 2–6 years |
| STRETCH_MATCH | Published minimum of 5–6 years |
| NEEDS_REVIEW | Missing, preferred-only or conflicting experience; uncertain eligible role scope |
| REJECTED | Mandatory exclusion, minimum above 6, maximum below 2, unsupported region, or narrower query mismatch |

Three independent region labels prepare jobs for later routing; Task 2 does not configure channels:

- `INDIA`: explicit Indian cities, states or country for onsite/hybrid/unknown workplace mode.
  Bengaluru/Bangalore/BLR, Gurgaon/Gurugram and other existing Indian city aliases are supported.
  Foreign country evidence and unresolved comma suffixes prevent same-named locations from
  inheriting India. Structured country codes take precedence over conflicting city-country text.
- `LONDON_DUBLIN`: London with UK/England/GB evidence, or Dublin with Ireland/IE evidence.
  Bare ambiguous city names, London Ontario, Dublin Ohio, and other UK/Irish cities are excluded.
  Location matching does not establish work authorization. Even a London-based remote role may
  have this region without qualifying for `REMOTE_INDIA`.
- `REMOTE_INDIA`: fully remote with India in the actual job location/structured eligible countries,
  explicit India hiring language, or explicit worldwide eligibility without an India exclusion.
  Remote/WFH alone, global teams, APAC, Asia, EMEA and timezone overlap are insufficient. Explicit
  country restrictions override positive metadata; hybrid never qualifies as fully remote.

Sponsorship is recorded independently as explicitly available, explicitly unavailable, or unverified.
Existing work authorization requirements have a separate field. No company reputation establishes
sponsorship. Review classification, regions and London/Dublin sponsorship facts appear in result
cards; ambiguous matches are not represented as confirmed eligibility. Embed batches also respect
Discord's aggregate text limit when explanatory metadata increases their size.

Adapters preserve transient descriptions and available structured locations/restrictions. Missing
Remote OK/Jobicy/WWR/Himalayas locations stay empty; absent Himalayas restrictions do not imply
worldwide eligibility. Jobicy/Himalayas seniority labels remain labels rather than published years.
Greenhouse `updated_at` is retained separately and never substituted for an original posting date.
LinkedIn relative dates remain marked as relative. Descriptions are not persisted and no new database
tables or runtime dependencies were introduced.

Roles and locations are no longer silently truncated by the old `MAX_ROLES`/`MAX_LOCATIONS` slices.
Broad `software engineer` matching includes the supported personal families after mandatory role
validation. Public search request caps remain: LinkedIn 4, Instahyre 6, Himalayas 6 per uncached
fetch. Larger plans rotate their deferred slices across subsequent uncached fetches, with a log
message. Caching, per-host delays, concurrency and the configurable 60-minute scheduler remain.
No company-by-role-by-location Cartesian product is created. These public search plans are not a
guarantee of exhaustive discovery, and a large plan can take multiple cycles to visit every slice.

Ranking is deterministic and lexicographic: confirmed role scope before uncertain scope; experience
classification (high, good, stretch, review); company priority (Tier 1, Tier 2, Watch, Opportunistic,
Secondary, unknown); Bengaluru first within comparable Indian results; known posting date newest
first; then normalized company/title/location, source and job ID. Company priority cannot override
an exclusion. Unknown dates remain unknown, and provider updates are not confirmed posting dates.

```bash
python -m pytest -q
PYTHONPATH=src python scripts/demo_personal_matching.py
```

The reproducible [40-job mock workflow](docs/task2_mock_results.md) reports every decision through
the actual shared service and compares manual eligibility with Poller eligibility. It sends no real
messages. See [Task 2 implementation report](docs/task2_implementation_report.md) for executed
validation and deliberately superseded regression cases. The parser is an English deterministic
rule set: unfamiliar qualification headings, degree-equivalent alternative requirements, countries,
responsibility phrasing or eligibility negations can require review or conservative exclusion.
No live source exhaustiveness, legal work eligibility or sponsorship outcome is guaranteed.

## Discord interface and regional channels (Task 3)

Configure `DISCORD_GUILD_ID`, `DISCORD_INDIA_CHANNEL_ID`, `DISCORD_LONDON_DUBLIN_CHANNEL_ID` and
`DISCORD_REMOTE_CHANNEL_ID` in ignored `.env`. Production reports missing configuration and refuses
arbitrary routing; duplicate regional destinations are rejected. Optional `DISCORD_CONTROL_CHANNEL_ID`
and `DISCORD_STATUS_CHANNEL_ID` separate administration and operational notices from alerts.
`DISCORD_ADMIN_USER_IDS` is an explicit company-administrator allowlist. Without it, only the
configured server owner or members with Administrator permission may administer companies.
Cross-guild mutations/exports are denied; no configured guild means no secure authorization.

Startup creates/reconciles three managed regional watches idempotently using the existing watch
store, Poller and publisher. Existing user watches survive. Managed rows retain pause state and
channel-specific seen history across restart; `/watch list` labels them. Use pause/resume rather
than deleting managed rows. Both the poller and final publisher enforce qualified target regions;
US-only/unknown remote geography never reaches the remote India channel. Multi-region jobs may
reach each eligible channel without a cross-source delivery redesign.

`/companies` provides list/add/remove/pause/resume/priority/status/coverage/import/export. Destructive
removals and attachment imports require explicit, single-use, user/guild/channel-bound confirmation
within 120 seconds. Dry runs validate the complete sanitized merge and perform no writes. Imports
are limited to 256 KiB/500 records, reject private/credential fields and ambiguous mappings, and never
remove missing companies. New verification claims remain pending; user-submitted career URLs never
enable boards. Current user-managed priority is stored separately from original imported priority.
All successful mutations reuse the transactional registry and audit and refresh its cache. They
require no Docker rebuild, GitHub push or restart, and do not sync back to Excel.

`/jobs` adds region, approved-company autocomplete, classification and priority filters while keeping
existing arguments and mandatory matching. `/botstatus` adds cached routing, registry, coverage,
polling and database-mode information. Verified integration and source health remain distinct.
Alerts show published evidence and safe links; no missing experience/date/ID/application URL is
invented. Review/high/good/stretch colors are consistent and unintended mentions are suppressed.

Read [Discord setup](docs/discord_setup.md) and the [command reference](docs/discord_command_reference.md)
for channel creation, copying IDs, minimum permissions, authorization and the explicitly approved
one-time `SYNC_COMMANDS` flow. No live synchronization or Discord configuration occurred in Task 3.
Docker's existing `env_file` and source/data copies already carry the new configuration and modules;
no new services or runtime dependencies are needed.

```bash
python -m pytest -q
PYTHONPATH=src python scripts/demo_discord_interface.py
```

The offline demonstration runs actual handlers and publisher with mocks and saves
[sanitized representative payloads](docs/task3_mock_discord.json). See the
[Task 3 implementation report](docs/task3_implementation_report.md) for executed validation and
the historical Task 3 validation. Task 4 delivery behavior is documented below.

## Task 4: reliable hourly discovery and delivery

Keep `POLL_INTERVAL_MINUTES=60`. Optional independent cadence can be set with
`SOURCE_POLL_INTERVAL_MINUTES=remoteok:120,jobicy:180`; failure cooldowns and Retry-After
also apply. No new job source, cloud service or command synchronization was added.

```bash
python -m pytest -q
PYTHONPATH=src python scripts/demo_reliable_polling.py
# Dedicated disposable DB only; the database name must end in _test.
JOBBOT_TEST_DATABASE_URL=postgresql://localhost/jobbot_task4_test python -m pytest tests/test_postgres_polling.py -q
JOBBOT_TEST_DATABASE_URL=postgresql://localhost/jobbot_task4_test PYTHONPATH=src python scripts/benchmark_reliable_polling.py
```

The multi-cycle demo uses actual application policy, persistence and Discord publishing with
mock transports. It covers 120 baseline vacancies, cross-source identity, regional routes,
partial board/source failure, retry after restart, pause suppression, 20-day deduplication,
manual-search isolation, partial message delivery, overflow and ambiguous acknowledgment.
Prior Task 1–3 reports remain historical records; first-run dated scans, overflow handling,
strong-evidence deduplication and board-health status are intentionally superseded by Task 4.
