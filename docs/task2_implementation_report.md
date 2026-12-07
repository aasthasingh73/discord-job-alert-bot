# Task 2 implementation and validation report

Completed locally on 7 December 2026 (Asia/Kolkata). Stopped after Task 2. No commit, push, merge, PR, deployment, paid service, new source adapter, actual channel configuration or real Discord notification.

## 1. Repository, branch and preservation

Repository: `/Users/aasthasingh/Documents/Codex/DiscordJobAlert`.
Verified origin: `https://github.com/aasthasingh73/discord-job-alert-bot.git`.
Current branch: `feature/personal-sde2-tracker`; reused without creating another branch.

The working tree initially contained the unstaged Task 1 implementation. Its reports, coverage,
source architecture, current diff and tests were inspected before edits. A temporary local snapshot
was retained for comparison; no Git commit or staging was used. All Task 1 changes remain local.
Ten key Task 1 files were checked byte-for-byte against that snapshot: approved and target company
JSON, company_registry.py, store.py, the Task 1 report and coverage/evidence files, and the three
Task 1 registry/allowlist/PostgreSQL test modules. No database tables or runtime dependencies were
added or changed in Task 2.

## 2. Executed baseline

`.venv/bin/python -m pytest -q` before Task 2 source edits: **239 passed, 3 skipped**, one existing
Python 3.12 `audioop` deprecation warning, **1.21 seconds**. The three opt-in PostgreSQL tests skipped
because no explicit test database URL was configured. Task 1's reported total of 242 included those
three live tests; they were executed again during Task 2 against a new dedicated test database.

## 3. Task 2 files

New files:

- `docs/task2_implementation_report.md`
- `docs/task2_mock_results.md`
- `scripts/demo_personal_matching.py`
- `src/jobbot/experience.py`
- `src/jobbot/personal_policy.py`
- `src/jobbot/sources/discovery.py`
- `tests/fixtures/personal_jobs.json`
- `tests/test_personal_integration.py`
- `tests/test_personal_policy.py`

Modified relative to the preserved Task 1 working tree:

- `README.md`
- `src/jobbot/commands.py`
- `src/jobbot/filters.py`
- `src/jobbot/formatting.py`
- `src/jobbot/models.py`
- `src/jobbot/poller.py`
- `src/jobbot/publisher.py`
- `src/jobbot/service.py`
- `src/jobbot/sources/company_boards.py`
- `src/jobbot/sources/instahyre.py`
- `src/jobbot/sources/linkedin.py`
- `src/jobbot/sources/remote_feeds.py`
- `tests/test_filters.py`
- `tests/test_sources.py`

The new policy/extraction/discovery modules extend the existing application. No Task 1 company
registry or store implementation was replaced. The new mock fixture contains synthetic job data
only and no personal contacts or credentials.

## 4. Shared matching architecture

`JobService.assess` composes the mandatory company registry with `personal_policy.evaluate_job`.
`filters.matches` delegates to the same policy. `experience.py` extracts published experience.
Collection, detail enrichment, error fallbacks, cached responses, manual search, hourly polling,
and final Discord output use the shared rules. Cached raw jobs are never treated as previously
authorized output. Detail candidates can remain in collection while unresolved information may
be filled, within the existing enrichment budgets; they cannot bypass the final policy.

The Job model retains constructor compatibility and adds classification/reasons, regions, published
experience bounds/evidence type, transient description/qualifications, structured locations,
eligible/excluded countries, remote eligibility, sponsorship/work authorization, role category,
review flag, seniority label, separate update timestamp and posting-date provenance. No full job
descriptions are written to PostgreSQL.

Task 1's exact company identity and verified-board requirements remain mandatory. Final message
batches recheck registry membership under its mutation lock, then recheck the personal policy.
A removal during an in-flight search cannot produce a later authorized job. Explanatory result
cards show review/region/sponsorship facts; batches respect Discord's total embed text limit.

## 5. Role and experience policy

Supported families cover Software Engineer/Developer/Development Engineer, SDE/SWE variants,
backend language variations, platform/infrastructure software, distributed/systems software,
and MTS/Member of Technical Staff. MTS is distinguished from Staff Software Engineer. Explicit
responsibilities take precedence over a generic title; senior/level III roles are assessed using
published requirements without mapping employer levels into invented years.

Mandatory exclusions cover internships, graduate/fresher/apprentice programs, management,
principal/staff/distinguished and architect titles, frontend/mobile-only work, QA/SDET/test
automation, support, sales/solutions consulting, analysts, unrelated data engineering and pure
research scientist roles. Full-stack requires clear backend engineering responsibilities; missing
backend evidence is excluded with a role review flag. Platform/reliability scope can need review;
explicit manual operations is rejected. Technical leads with explicit management duties are
excluded; uncertain lead scope is marked for review.

Experience is published evidence, never numeric title inference. Recognized forms include ranges,
open-ended minima, "at least", "minimum", "or more", and explicit upper bounds. Local numeric
context excludes technology-specific years, company age and degree duration. Required/preferred
headings and qualification fields are separate. Preferred-only, missing or unresolved conflicting
requirements need review. A mismatch between structured and textual requirements is flagged;
textual mandatory bounds are retained. Any retained explicit minimum above six or maximum below
two rejects the job. Unresolved conflicting text does not fabricate a single experience range.

| Classification | Interpretation |
| --- | --- |
| HIGH_MATCH | Published overall minimum of 3–4 years, including 3–5 ranges |
| GOOD_MATCH | Other reasonable published requirements overlapping 2–6 years |
| STRETCH_MATCH | Published minimum of 5–6 years |
| NEEDS_REVIEW | Missing/preferred-only/conflicting experience or uncertain eligible role scope |
| REJECTED | Mandatory role, experience or geography exclusion; unapproved employer; narrower query mismatch |

Manual/watch year ranges and roles may narrow results but cannot override mandatory exclusions.
Otherwise relevant jobs with unknown experience remain eligible as NEEDS_REVIEW.

## 6. Regions, eligibility, discovery and ranking

INDIA requires Indian city/state/country evidence for onsite, hybrid or unknown workplace mode.
Bengaluru/Bangalore/BLR and Gurgaon/Gurugram are normalized through existing aliases. Structured
foreign country codes, explicit foreign qualifiers and unresolved comma suffixes prevent Indian
city-name assumptions. Unknown workplace mode stays unknown.

LONDON_DUBLIN requires London with UK/England/GB evidence, or Dublin with Ireland/IE evidence.
Bare ambiguous names, London Ontario, Dublin Ohio and other UK/Ireland cities do not pass. Location
is independent of work authorization. Sponsorship is explicitly available, explicitly unavailable,
or unverified, and existing authorization requirements have a separate field. No employer reputation
is used. A remote London-based job may match that location without qualifying for remote India.

REMOTE_INDIA requires fully remote work and explicit India job-location/country eligibility, explicit
India hiring language, or confirmed worldwide eligibility with no India exclusion. Remote/WFH alone,
global teams, APAC, Asia, EMEA and timezone overlap are insufficient. Restrictive or contradictory
geography overrides positive metadata; hybrid is never fully remote. Adapters no longer replace
missing locations with Worldwide/Anywhere. Empty Himalayas restrictions stay unknown. Structured
location restrictions, descriptions and available detail evidence are preserved transiently.

Greenhouse update times are retained separately and never used as original posting times. Unknown
posting dates remain unknown. Jobicy/Himalayas seniority remains a label and cannot fill year bounds.

The old input list slices no longer silently discard roles or locations. Public search plans remain
bounded and rotate deferred slices on later uncached fetches: LinkedIn 4 requests, Instahyre 6,
Himalayas 6. The existing result caches, source/feed caches, concurrency limits and HTTP delays remain.
There is no Cartesian product with 95 companies. Large role/location plans may take multiple polling
cycles to visit all slices; an INFO log reports deferral. The scheduler remains configurable at 60
minutes; no new provider or paid search API was implemented.

Ranking is lexicographic and deterministic: confirmed role scope before uncertain scope; experience
classification (high, good, stretch, review); company priority (Tier 1, Tier 2, Watch, Opportunistic,
Secondary, unknown); Bengaluru first within comparable Indian results; known posting date newest
first; stable normalized company/title/location/source/job-ID ties. Exclusions are applied before
ranking, so company priority cannot override them.

## 7–8. Executed 40-job workflow

Executed `PYTHONPATH=src .venv/bin/python scripts/demo_personal_matching.py` with a fixed mock clock
and saved [all 40 listing decisions](task2_mock_results.md), including company, title, published
experience, location, classification, regions, acceptance and reasons.

| Result | Count |
| --- | ---: |
| Total synthetic listings | 40 |
| Accepted | 18 |
| Rejected | 22 |
| HIGH_MATCH | 12 |
| GOOD_MATCH | 1 |
| STRETCH_MATCH | 2 |
| NEEDS_REVIEW | 3 |
| Manual eligible | 18 |
| Hourly eligible | 18 |
| Hourly shown under existing per-watch cap | 15 |
| Additional eligible jobs reported by the poller | 3 |
| Actual Discord messages sent | 0 |

The actual JobService search/assessment path and Poller were used, with a mock source/publisher.
Assertions compare manual eligible IDs with policy decisions and hourly eligibility/counts. The
existing hourly display cap is preserved. Data includes approved and unapproved employers, strong
SDE II matches, stretch seniors, missing/preferred/conflicting experience, excluded roles, Indian
aliases, London/Dublin, confirmed India/worldwide remote, unknown/APAC, US-only/Europe-only remote,
India exclusions and hybrid work. The workflow is also an automated regression test.

## 9–11. Executed automated validation

- New focused Task 2 tests: **229 passed**, one existing audioop warning, **0.49 seconds**.
- Final full suite with explicit isolated PostgreSQL URL: **471 passed, 0 failed, 0 skipped**,
  one existing audioop warning, **2.54 seconds**. Includes the original 242 cases (with the specified
  superseded expectations updated) and 229 new cases.
- PostgreSQL regression subset: **3 passed**, one existing warning, **1.02 seconds**.
- Python compile checks passed for `src`, `tests` and `scripts`.

New tests cover every supported role family, mandatory exclusions, descriptions, MTS/staff,
full-stack/backend scope, platform software/operations, experience formats and boundaries,
preferred/conflicting/numerical context, aliases and foreign locations, sponsorship negation,
structured geography, remote exclusions/metadata conflicts, deterministic ranking, all nine source
types, actual mocked /jobs callback, post-detail recalculation, cached fallback paths, in-flight
removal, source defaults/update times, bounded discovery rotation, embed limits and the 40-job
manual/hourly comparison. The existing real-HTTP/Discord blocking fixture remains active.

A new PostgreSQL 16 container was created solely for Task 2 with a dedicated test database ending
`_test`, localhost-only port binding and per-test isolated schemas. The unchanged Task 1 tests
proved initialization, registry persistence/audits, rollback, stale-writer rejection, additive
migration, and preserved watches/seen/baselines. No existing development, production or unrelated
database was accessed. No database URL or credentials were saved to tracked files. Test schemas
were cleaned by their fixtures; the disposable container is removed after validation.

### Deliberately superseded regression expectations

No meaningful test was removed to obtain a passing suite. The following expectations now assert
Task 2's intended behavior, with the reason documented inline and here:

- Five experience examples previously treated Python/Go/React/Kotlin-specific or preferred years
  as mandatory overall experience. They now assert unknown instead of invented overall years.
- Six title-seniority cases previously fabricated numeric ranges. The compatibility helper now
  returns None; classification tests separately prove supported senior titles remain eligible
  with suitable explicit experience and NEEDS_REVIEW without it.
- Remote and Anywhere-only location cases now assert rejection without India/worldwide evidence.
- Jobicy Senior no longer fabricates 5+ years; the Senior label is explicitly retained and asserted.
- Missing Himalayas restrictions no longer become Worldwide or 2–5 years; empty location, unknown
  numeric experience and retained Mid-level label are explicitly asserted.
- The first-requirement/bonus test was renamed to make preferred separation explicit; its original
  expected 3–5-year mandatory range is retained. New conflicting-mandatory tests assert review.

All Task 1 registry, allowlist and PostgreSQL test files themselves are unchanged.

## 12. Docker

Built `jobbot-task2-local` successfully using the existing Dockerfile (no packaging/dependency
changes required; COPY src includes the new modules). A network-disabled container imported
jobbot.main, validated all 95 bootstrap companies, confirmed a 3–5-year SDE II as HIGH_MATCH,
rejected remote without India evidence, confirmed UID 10001 and verified `.env` is absent.
The Discord bot was never started and no image was deployed.

## 13. Remaining limitations and blockers

No failing tests or implementation blockers remain. Natural-language extraction is deterministic
and English-focused, not a complete semantic parser. Unfamiliar responsibility/qualification headings,
alternative degree/experience combinations, location aliases, country codes and indirect eligibility
negations can require review or conservative exclusion. Generic full-stack roles without explicit
backend evidence and mixed architect titles may exclude potentially relevant work. Unknown platform
software scope is reviewable; clearly manual operations is rejected. Structured/textual contradictions
are visible rather than silently normalized into a guessed requirement.

Bare London/Dublin names and unresolved location suffixes are deliberately excluded. Sponsorship
metadata is evidence, not a promise of legal eligibility. Source-level worldwide claims must actually
be provided by the listing/metadata; no empty-location defaults establish it. Search budgets and public
provider limitations mean discovery is not exhaustive. Larger query plans rotate across cycles. No
live-source parsing refresh or actual Discord delivery test was performed during Task 2; Task 1's
point-in-time official board coverage remains unchanged.

The existing single-instance registry/cache requirement remains. No three-channel setup, company
administration slash commands, new ATS/provider adapter or Task 3 work was performed.

## 14–15. Git status, diff and whitespace

All Task 1 and Task 2 work remains local, unstaged/untracked on the same feature branch. Nothing
was committed, pushed, merged or deployed. `git diff --check` completed successfully with no output.

Task 2 delta against the preserved initial working tree (new report self-size excluded):

| Path | Change | Removed lines | Added lines |
| --- | --- | ---: | ---: |
| docs/task2_mock_results.md | Added | 0 | 48 |
| scripts/demo_personal_matching.py | Added | 0 | 86 |
| src/jobbot/experience.py | Added | 0 | 80 |
| src/jobbot/personal_policy.py | Added | 0 | 265 |
| src/jobbot/sources/discovery.py | Added | 0 | 24 |
| tests/fixtures/personal_jobs.json | Added | 0 | 322 |
| tests/test_personal_integration.py | Added | 0 | 210 |
| tests/test_personal_policy.py | Added | 0 | 227 |
| README.md | Modified | 0 | 101 |
| src/jobbot/commands.py | Modified | 9 | 11 |
| src/jobbot/filters.py | Modified | 134 | 22 |
| src/jobbot/formatting.py | Modified | 10 | 25 |
| src/jobbot/models.py | Modified | 0 | 46 |
| src/jobbot/poller.py | Modified | 1 | 1 |
| src/jobbot/publisher.py | Modified | 7 | 12 |
| src/jobbot/service.py | Modified | 10 | 34 |
| src/jobbot/sources/company_boards.py | Modified | 6 | 15 |
| src/jobbot/sources/instahyre.py | Modified | 24 | 21 |
| src/jobbot/sources/linkedin.py | Modified | 6 | 10 |
| src/jobbot/sources/remote_feeds.py | Modified | 37 | 25 |
| tests/test_filters.py | Modified | 14 | 14 |
| tests/test_sources.py | Modified | 3 | 5 |

Combined tracked Git diff, including pre-existing Task 1 changes (Git omits untracked new files from this stat):

```text
.dockerignore                        |   9 ++
 .env.example                         |  11 +-
 .gitignore                           |   9 ++
 Dockerfile                           |   5 +-
 README.md                            | 230 +++++++++++++++++++++++++++++++++--
 docker-compose.yml                   |   6 +-
 src/jobbot/bot.py                    |   2 +-
 src/jobbot/commands.py               |  23 ++--
 src/jobbot/config.py                 |   4 +
 src/jobbot/filters.py                | 154 ++++-------------------
 src/jobbot/formatting.py             |  35 ++++--
 src/jobbot/main.py                   |  17 ++-
 src/jobbot/models.py                 |  52 ++++++++
 src/jobbot/poller.py                 |   2 +-
 src/jobbot/publisher.py              |  32 +++--
 src/jobbot/service.py                |  67 +++++++---
 src/jobbot/sources/__init__.py       |  14 +--
 src/jobbot/sources/base.py           |   1 +
 src/jobbot/sources/company_boards.py |  65 ++++++++--
 src/jobbot/sources/instahyre.py      |  45 ++++---
 src/jobbot/sources/linkedin.py       |  16 ++-
 src/jobbot/sources/remote_feeds.py   |  62 ++++------
 src/jobbot/store.py                  | 180 ++++++++++++++++++++++++++-
 tests/conftest.py                    |  29 +++++
 tests/test_bot.py                    |   8 +-
 tests/test_filters.py                |  28 ++---
 tests/test_poller.py                 |   8 +-
 tests/test_service.py                |   8 +-
 tests/test_sources.py                |   8 +-
 29 files changed, 813 insertions(+), 317 deletions(-)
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
?? src/jobbot/company_registry.py
?? src/jobbot/experience.py
?? src/jobbot/personal_policy.py
?? src/jobbot/sources/discovery.py
?? target_companies.json
?? tests/fixtures/personal_jobs.json
?? tests/test_allowlist.py
?? tests/test_company_registry.py
?? tests/test_personal_integration.py
?? tests/test_personal_policy.py
?? tests/test_postgres_registry.py
```
