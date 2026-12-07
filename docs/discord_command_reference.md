# Discord command reference

All results use the current company registry and mandatory Task 2 matching policy. No manual filter
approves an employer or overrides a role, experience or regional exclusion. Optional command choices
appear as Discord dropdowns. Company inputs accept an exact canonical name, verified alias or
canonical ID; `/jobs` offers up to 25 approved-company autocomplete suggestions.

## Company commands

All company commands are guild-only in the configured server. Read-only list/status/coverage are
available to its members. Mutations, imports/exports and confirmation buttons use the centralized
administrator policy and optional control-channel restriction in [setup](discord_setup.md).
Responses are ephemeral, with external text escaped and mentions disabled.

| Command | Arguments | Behavior |
| --- | --- | --- |
| `/companies list` | priority?, enabled?, page=1 | Ten companies per page; name, current category, active/paused and official coverage |
| `/companies add` | name, priority, careers_url? | Persist approval and pending submitted URL; no unverified board enabled |
| `/companies remove` | company | Present permanent-removal confirmation; no deletion before authorized click |
| `/companies pause` | company | Disable monitoring while retaining record, priority, aliases and boards |
| `/companies resume` | company | Resume an existing company and retain verified metadata |
| `/companies priority` | company, priority | Update current priority/ranking; retain original imported priority |
| `/companies status` | company | Bounded canonical identity, current/original priority, enabled state, verified aliases/URL/boards, pending URL, coverage, date and limitations |
| `/companies coverage` | none | Cache-based total/active/paused, verified, general-only where evidenced, pending, custom-required and recorded source failures |
| `/companies import` | JSON attachment | Validate whole merge, report additions/updates/zero removals, and require confirmation |
| `/companies export` | none | Ephemeral sanitized JSON attachment, suitable for supported merge import |

Allowed current priority categories are Tier 1, Tier 2, Watch, Opportunistic and Secondary. Initial
full workbook priority strings remain intact in `original_priority`; user changes are stored in
`current_priority`. Ranking and job cards use the effective current value. For historical Task 1/2
rows where updates used the old mutable original field, the loader recovers the imported value
from the existing bootstrap audit, never from a restart seed file. The next successful audited
mutation persists both values. If historical audit evidence is absent, no original value is invented.

Removals retain audit/seen-job history. Confirmation buttons expire after 120 seconds, bind the
initiating authorized user/guild/channel and exact operation, reject replay and stale revisions,
and recheck authorization on click. A failed confirmation cannot be reused. At most 32 pending
confirmations are retained per bot process. Pending confirmations are not durable across restarts;
run the command again after a restart or expiry. Removed/paused companies are rechecked before
in-flight output is sent.

Coverage uses runtime evidence, not the Markdown inventory. Initial bootstrap metadata identifies
four custom/unsupported employers from Task 1; older already-initialized runtime databases without
that metadata may show them as pending until evidence is explicitly updated. Unknown discovery is
not claimed as general-source coverage. Verified mappings can remain counted for paused companies,
but those companies are not eligible for output. Source health is independent; detailed board health
and continuously persisted company coverage observations are not implemented in Task 3.

## Import and export formats

Attachments must be UTF-8 JSON arrays, at most **256 KiB and 500 records**. Duplicate keys/IDs/names,
normalized name/alias collisions, ambiguous boards, unknown fields and nested private/credential
fields are rejected. Original/current priorities must be recognized categories (qualifiers in a
sanitized imported priority are preserved). Unsafe/credential-bearing URLs are rejected. The entire
merged namespace is checked before the dry run. No rows are removed because they are absent.
An empty array is a safe no-op merge, including an intentionally empty registry's exported array.

Simple input:

```json
[
  {"name": "Example Employer", "priority": "Watch", "enabled": true,
   "careers_url": "https://example.test/careers"}
]
```

Simple rows accept only `name`, `priority`, optional `enabled` and optional `careers_url`. On an existing
company they change current priority while retaining original history; omitted enabled status keeps
its current value. The URL is a pending user submission and is never automatically verified.

Full exports use the sanitized `Company` fields, including canonical ID, normalized name,
original/current priority, category, enabled status, aliases, boards and evidence. Full re-import
preserves known independently verified metadata; new alias claims are rejected for independent
verification, and new/changed board claims are downgraded to pending/disabled. A user-supplied
verified URL or coverage claim cannot replace existing verified evidence. Full imports cannot
rewrite an existing imported priority. Replacement mode is deliberately unsupported.

Import confirmation is transactional and updates cache only after persistence. Exports contain
company data only, no settings, database URL, tokens, audit histories or recruiter data. If the
registry exceeds round-trip limits, Discord export refuses rather than emitting a file it cannot
re-import; the backend's controlled local export may be partitioned into supported merge files.
An unavailable registry refuses stale export. Failed/uncertain writes require status/reload and a
fresh command before retry; the single-instance runtime cache model remains unchanged.

## Manual searches

`/jobs` keeps `since`, `role`, `yoe_min`, `yoe_max`, `location`, `workplace`, `private` and
`include_undated`. Omitted location still defaults to India for a role-only legacy search; supplying
location always narrows the discovery query. New options:

| Option | Choices / meaning |
| --- | --- |
| region | India, London/Dublin, Remote India, All |
| company | Approved canonical ID/name/verified alias; paused and unapproved companies get explicit responses |
| classification | HIGH_MATCH, GOOD_MATCH, STRETCH_MATCH, NEEDS_REVIEW |
| priority | Tier 1, Tier 2, Watch, Opportunistic, Secondary |

A region/company filter can create a broad software-engineer search without requiring a channel
watch. Other filters share the existing query cache and two-search semaphore; they do not issue one
request per company. With no role/new filter, the existing channel-watch behavior remains. Region,
company, classification and priority filters are reapplied at final output after current registry
and policy validation. A priority change or pause during a search cannot retain stale eligibility.

Examples:

```text
/jobs region:India since:24h
/jobs region:London/Dublin classification:HIGH_MATCH
/jobs region:Remote India priority:Tier 1
/jobs company:Microsoft region:All
/jobs role:backend engineer location:Bangalore yoe_min:3 yoe_max:5
```

No-results responses distinguish no returned matches from an unavailable/incomplete search. Source
failures produce partial/unavailable warnings and never claim that no openings exist. Companies
without verified official boards get an explicit unverified-coverage note. Unknown posting dates
remain unknown; update timestamps are not original posting dates.

## Watches, alerts and status

`/watch add/list/pause/resume/remove` remain. Managed regional watches are labeled; pause/resume
persists across restart, while removal explains that configuration owns the row. User watches are
preserved. User watches in regional destinations also pass their channel's region guard. Legacy
explicit destinations inside the configured guild retain existing behavior; watches in foreign
guilds are not polled.

Alert cards include canonical company, title, location/mode, classification/color, published
experience or `Experience: Not published — review required`, current priority, source/job ID,
posting date, safe listing/application link, and remote/sponsorship evidence where relevant.
Verified official application URLs take precedence; aggregator-only URLs are labeled listing links.
Missing IDs, dates or URLs are not fabricated. Legacy URL-based internal identifiers are displayed
as not published, not as invented job IDs. Rejected jobs cannot be published. Explicit watch-role
pings remain opt-in; other mentions are suppressed. Embeds and batches respect Discord limits.

`/botstatus` retains its existing Manage Server command permission and shows polling interval/time,
regional IDs/missing configuration, cache readiness and company counts, coverage, watch count,
source success/failure counts and database mode/statement count. It reads cached state, not one
query per company, and omits raw errors and connection strings. Optional status-channel routing
keeps operational notices out of the job channels. No per-board healthy claim is made.

Persistent cross-source delivery, durable queues, repost detection and detailed per-board health
remain future work; existing channel-specific seen-job handling and Instahyre's first-run baseline
remain in effect.
