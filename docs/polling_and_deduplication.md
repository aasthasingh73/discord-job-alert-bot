# Polling, canonical history and delivery

Task 4 keeps the hourly scheduler (`POLL_INTERVAL_MINUTES=60`), the existing async HTTP client, company registry, personal policy, regional watches and Discord SDK. It adds compact PostgreSQL history and an outbox. No extra service or runtime dependency is required.

A cycle acquires a process lock and a persisted, owner-token lease on `jobbot_poll_state`. Competing instances skip while the 20-minute lease is live. It refreshes PostgreSQL registry/watch configuration, loads changed history in pages of at most 2,000 records, and selects due sources and boards. The normal warm snapshot stays in memory. Discovery calls and Discord requests happen outside database transactions. A lease expiry stops the old worker at its next fenced persistence/dispatch boundary; HTTP already in progress can finish, but cannot authorize an unfenced send.

Existing HTTP host locks, request deadlines, delays, size caps and retry limits bound source traffic. Sources run concurrently across a fixed configured set; requests within each source and watch are bounded/sequential, and detail enrichment has a shared budget of 25 per cycle. A slow catalogue can exceed the cycle lease; that cycle defers rather than sending discoveries it could not persist. This implementation targets a personal tracker, not unlimited catalogue throughput.

Each fetched approved observation is retained independently of its matching result or posting date. The shared role/experience/location policy determines notification eligibility. Completed source slices establish baselines. Jobs, observations, baselines, per-scope health and pending/suppressed outbox rows commit together in one short revision-fenced transaction. Only then are pending notifications claimed and sent. Source summaries are saved in a batch. The legacy 14-day cleanup never deletes the new identity or outbox tables.

## Identity rules

Canonical vacancies use internal UUIDs. Their strong keys are:

- Stable source namespace plus source job ID, with the ATS board included in the namespace. A URL used as an ID is conservatively normalized.
- Explicit, verified employer requisition ID within the same canonical company.
- Verified official application URL within that company, after conservative normalization.

Titles, company/title/location similarity and unrelated numeric IDs never establish cross-source identity. Tracking-only changes preserve identity. URL normalization removes `utm_*`, `fbclid`, `gclid`, `msclkid`, `gh_src`, `lever-source`, `trackingid`, `refid`, `trk` and `trkinfo`; it preserves vacancy parameters such as `id`, `gh_jid`, `source` and `ref`. Scheme/host/default ports and query ordering are normalized; path case, trailing slashes, unknown parameters and the http/https distinction remain significant. Fragments are removed. Unsafe URLs cannot establish a URL key.

Only the verified board adapter treats an explicitly supplied requisition field as verified; an ATS object ID is not invented as an employer requisition. A verified requisition qualifies its source key, while unqualified source and verified official URL aliases can bridge observations lacking a requisition. Conflicting verified requisitions override reused aliases, so distinct requisitions stay separate even if a portal reuses a source ID or URL. If an unqualified alias maps to multiple distinct verified requisitions, it cannot choose either vacancy; an uncertain observation remains separate or is withheld from automatic identity resolution. This conservative uncertainty can cause separate cards for an apparent match; it avoids asserting a false merge. Official observations win descriptive conflicts over aggregator observations.

When late evidence bridges previously separate records, redirects retain the old identity/history. Pending duplicates are suppressed if a merged lineage already has delivered or ambiguous history in the destination. Two alerts already sent before the evidence existed cannot be recalled. Manual results use the same strong-evidence rules without writing history.

## Baselines and dates

Baseline identity includes guild, managed region (or user watch ID), normalized query, source, request slice/board and company. Every active company gets its own scope for broad searches, even if the first response contains no vacancies for that company. A new company therefore baselines its first sufficiently complete scan without resetting other companies. New boards and newly rotated public-search slices establish their own baselines. Query changes start new scopes; history of delivered notifications remains keyed to canonical vacancy/channel and survives those changes.

All sources, dated and undated, baseline their first successful requested view. A failed/incomplete unit does not complete a baseline. Any jobs visible only in that initial partial view are conservatively suppressed; recovery completes the baseline without a flood. A healthy board can baseline and later discover jobs while another board remains unavailable. A vacancy seen through an established scope can be eligible even if another source is still initializing.

The public adapters retain their bounded first-page/feed discovery behavior. A complete unit means the requested public page/feed parsed successfully, not proof that every vacancy in a portal has been enumerated. Rotating requested role/location slices have separate baseline identities. There is no inferred closure from a missing listing, failed request or partial page. No new pagination scraper or access bypass was added.

Destination changes preserve a managed region's baseline scope. Delivery history remains specific to each destination: a new destination can receive a vacancy it has not received before. Query changes baseline the new requested view. An old pending notification can be delivered only through a currently enabled, applicable watch in its original destination; stale destinations and disabled watches suppress it. Manual `/jobs` can inspect existing baseline listings and neither initializes baselines nor consumes/suppresses outbox rows.

`posted_at`, `updated_at`, canonical `first_seen_at` and `last_seen_at` stay separate. Greenhouse `updated_at` is not a posting date. Discovery never fabricates a publication timestamp. A description edit, source recovery, new tracking parameter or new aggregator observation cannot replay delivered/unknown history. A previously observed, old-dated vacancy that gains confirmed regional eligibility can become pending for a destination with no prior notification. Cards say “Newly eligible or discovered vacancy; not a claim of a new posting date.” Distinct verified requisitions classify separate vacancies. Reopening a previously delivered identical requisition does not automatically re-alert; ambiguous reopening evidence requires human review.

## Notification state machine

`PENDING -> PROCESSING -> DELIVERED | RETRYABLE | DELIVERY_UNKNOWN | SUPPRESSED | PERMANENT_FAILURE`

Notifications are unique by canonical vacancy and destination channel. Claim transactions use `FOR UPDATE SKIP LOCKED`, a unique claim token and a five-minute lease. The claim is persisted before work begins. A second short write persists `dispatch_started=true` before calling Discord. One message contains at most ten embeds and 6,000 embed characters. Each message group is acknowledged separately with its Discord message ID; successful earlier groups remain delivered if a later group fails. Up to 15 cards per destination are attempted per cycle; overflow remains pending for subsequent cycles.

Expired claims with no dispatch intent can be reclaimed without consuming a delivery attempt. Expired dispatched claims become `DELIVERY_UNKNOWN`. Token checks reject stale acknowledgments. Normal retry delays are 60, 120, 240 and 480 seconds, bounded by 3,600 seconds; Discord `Retry-After` may extend to 24 hours. Five known failed attempts become permanent failures. Retryable work is considered on the next eligible hourly cycle, not a busy retry loop. Registry-unavailable deferrals do not exhaust delivery attempts.

Immediately before sending, current company approval, enabled status, watch query/channel, guild, regional route and personal policy are rechecked. PostgreSQL-backed delivery refreshes registry and watches per message group, without per-company reads. Registry failure defers delivery. The local registry output lock protects against concurrent local administrative mutations during the final send boundary. Independent external administrative changes can still race a snapshot and Discord dispatch; database and Discord do not offer a shared transaction or cross-system revocation lock.

A positive Discord acknowledgment followed by a committed outbox acknowledgment is `DELIVERED`. Missing channels and permission errors are permanent failures. Explicit 429 responses and connection-establishment failures are retryable. Timeouts, connection resets, other uncertain transport outcomes and server 5xx responses are ambiguous. Cancellation after dispatch intent quarantines the group; cancellation before dispatch safely leaves an unstarted claim recoverable. Shutdown waits for polling cancellation before closing HTTP/database resources.

There is **no guaranteed exactly-once external delivery**. If Discord accepts a message but the acknowledgment or database write is lost, the dispatched claim eventually becomes unknown and is not retried automatically. This minimizes duplicates at the cost of potentially missing a card that was never accepted. Unknown records and their message IDs, when known, remain available for human investigation. No automatic or user-facing resend command was added. Known failures alone are retried. Full PostgreSQL outages can also delay discovery; a later sufficiently complete source response can recover observations still visible to the bounded source view.

## Health and scheduling

Per-watch/source/request-slice and per-board records retain last attempt, last success, last complete, last failure, consecutive failures, rate-limit flag, next eligibility, fetched/accepted counts and complete/partial/failed status. Failed polls do not advance success/completion. Successful sibling boards continue; partial sources do not claim aggregate full health. Cached results can support a baseline but do not invent new successful HTTP polls.

`SOURCE_POLL_INTERVAL_MINUTES=remoteok:120,jobicy:180` extends individual provider cadence while the main loop remains hourly. Adapter minimum intervals and persisted exponential failure cooldowns also apply. HTTP Retry-After seconds or dates are honored and bounded to 24 hours. Access restrictions fail the scan; authentication and CAPTCHA are not bypassed. Repeated source-outage notices go to the status channel when configured and are sent once per outage after three attempted failures. Health is capped at 2,000 current/recent scope records; discarded health may be polled again but durable baselines/delivery history remain intact.

`/botstatus` uses the cached state and stays below Discord limits. It reports completed/next polls, source/board health, registry/configuration, new discoveries/deliveries, pending/retryable/unknown/suppressed/permanent counts, baseline scopes and DB counters. A persisted last-completed timestamp is restored on the first scheduled cycle after restart. Status is a snapshot; it does not query every company or refresh immediately after an independent external writer.

See [schema](database_schema.md), [mock workflow](task4_mock_workflow.md), [SQL measurements](task4_database_benchmarks.json) and [implementation report](task4_implementation_report.md).
