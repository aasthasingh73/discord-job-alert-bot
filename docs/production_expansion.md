Latest production audit (10 December 2026): [106 employers, 35 verified direct mappings, portal status and Workday findings](career_portal_coverage.md). Historical report follows.

# Production registry expansion

Prepared clean-install catalog: **106 companies, 34 verified official integrations**. Production PostgreSQL is authoritative: migration reports actual before/after counts and preserves legitimate unrelated changes. [Current names and coverage](current_company_coverage.json).

**Permanent removals:** Spreetail, Barracuda Networks, YipitData. Database exclusion records and company/alias triggers prevent automatic re-addition, including through older import code. The current application also rejects their identities in discovery, direct ATS enumeration, Gmail, additions and imports. Old seed files are filtered. Historical jobs, notification records, watch configurations and audit history are retained. Other companies remain manageable through Discord.

**New approvals:** Adyen (Tier 1; company-level compensation evidence available), plus BitGo, Binance, Datadog, PostHog, Elastic, Temporal, Fireblocks, Plaid, Robinhood, Figma, Render, Railway and WorkOS (Opportunistic; compensation verification pending). All fourteen participate in existing general discovery immediately after the runtime registry refresh; unknown salary does not block company admission.

## Verified ATS coverage

The previously deployed IMC Trading, Airbnb and DoorDash India mappings remain. Eight further mappings passed official ownership checks, complete public feed validation and the actual runtime parsers with strict company filtering:

| ATS | Newly verified mappings | Listed postings observed |
|---|---|---|
| Ashby | Plaid `plaid`, Render `render`, Temporal `temporal`, WorkOS `workos` | 141, 40, 98, 26 |
| Greenhouse | Figma `figma`, Fireblocks `fireblocks`, Robinhood `robinhood` | 133, 36, 177 |
| Lever | Zeta `zeta` | 37 |

Plaid's supplied Greenhouse lead was superseded by the officially linked Ashby board. Existing verified mappings were reused, not duplicated. [All 35 supplied leads](expanded_ats_leads.json), [verification evidence and blockers](expanded_ats_verification.json), [runtime adapter results](expanded_ats_runtime_validation.json). Employer-owned published references and exact posting identities were checked; name similarity alone did not establish ownership. Public APIs follow [Ashby](https://developers.ashbyhq.com/docs/public-job-posting-api), [Greenhouse](https://docs.greenhouse.io/job-board.html) and [Lever](https://github.com/lever/postings-api) documentation. An unrelated API-host robots.txt authentication response is not used to bypass authentication on an API: requests use the documented public interface without credentials, and an endpoint denial stops retrieval.

The remaining **72 companies** retain general discovery. Among the supplied leads, access restrictions/unavailable official routes, unresolved current ownership, incorrect leads or catalogues too large for the free-host budget prevent additional enablement. No unsupported board is described as operational. Adyen and the other new approvals remain eligible for general discovery regardless of pending direct coverage. Names of all 34 verified and 72 pending employers are in the current coverage JSON.

## Matching and resources

Existing IC software/backend/platform/infrastructure/MTS roles, 2–6 YOE (3–5 preferred), Bengaluru/other India locations including Pune and Hyderabad, London, Dublin and explicitly India-eligible remote rules remain.

Annual INR fixed/total pay is extracted only when its type and annual units are published. Ranking targets ₹50L+ fixed, prioritizes ₹40L+ fixed, and considers ₹35–39L fixed with at least ₹50L published total compensation. Unknown pay continues through technical matching. Preferences rank jobs rather than inventing a salary floor. Messages distinguish source-published compensation from unknown INR fixed pay; no independent verification or currency conversion is invented. Numbers and compact evidence persist with the normalized job, without retaining an email body.

The main scheduler remains hourly; additional verified boards use 180-minute cadence. Additional-board responses are capped at 4 MB and catalogues at 450 postings; exhausted budgets fail closed with unhealthy source status instead of partial automatic alerts. Requests remain bounded, rate-limited and sequential per board source. Existing working boards retain their settings. Unapproved broad-source jobs are removed before caching, policy evidence uses bounded caches cleared per cycle, and a background task renews the durable polling lease during long fetches. Existing cooperative heartbeat yields remain. The existing asyncpg pool is reused; no added cloud instance, database or paid allocation.

## Registry migration

The reviewed [mapping manifest](registry_expansion_mappings.json) and application policy are applied atomically under the existing registry revision lock. The migration adds only missing approved companies, permanently excludes the three requested identities, preserves unrelated IDs/priorities/pauses/aliases/mappings, and merges verified integrations. Explicit removals are not resurrected on a later rerun. An unverified bootstrap candidate can be enabled only with explicit review and audit proof that its mapping was untouched; administrator board disables/removals/import choices remain protected.

```sh
PYTHONPATH=src .venv/bin/python scripts/migrate_registry_expansion.py
PYTHONPATH=src .venv/bin/python scripts/migrate_registry_expansion.py \
  --apply --expected-revision REVIEWED_REVISION --confirm-sha256 REVIEWED_CONTENT_HASH
# Repeat dry run/apply: no registry or audit changes.
```

Production rollout stops the old instance before replacement, applies the approved migration with history/watch/baseline preservation checks, selects the exact successful main build, then resumes one instance. Runtime credentials, routing variables and free-tier allocation remain unchanged. Rollback must retain all database records and permanent exclusion guards. Only newly introduced companies/boards receive necessary discovery baselines; existing baselines are not reset.

## Gmail and one unavoidable setup checklist

Naukri/Cutshort share the official Gmail read-only API connector, labels **JobAlerts/Naukri** / **JobAlerts/Cutshort**, incremental checkpoints, stable portal IDs/URLs and conservative cross-source duplicate holds. Official ATS identity is not required for an unopposed validated portal alert. Ambiguous records/links do not notify. Gmail remains disabled until actual authorization and genuine templates pass validation.

1. Use a dedicated Gmail account, activate personal Naukri/Cutshort alerts, and manually create/filter the two labels. Read-only access cannot create labels.
2. With that same account, create a **Personal-mode Desktop OAuth client**, enable Gmail API and download the client JSON. Do not enable billing. [Official Google setup](https://support.google.com/cloud/answer/15544987).
3. Run the single local setup utility and complete browser consent:

   ```sh
   PYTHONPATH=src .venv/bin/python scripts/setup_gmail.py \
     --client-file PATH_TO_DOWNLOADED_CLIENT_JSON \
     --expected-account YOUR_DEDICATED_ALERT_ACCOUNT@gmail.com
   ```

The utility verifies the mailbox/labels and unattended refresh, saves mode-0600 credentials/private configuration, and retrieves at most three authenticated genuine alerts per provider. Matching HTML/plain-text public facts are required to produce a validated parser manifest. Diagnostics contain counts, never bodies/tokens. If real templates cannot be validated, provide sanitized samples for both providers together once. [Detailed authorization and parser behavior](phase2_official_gmail.md). Keep Gmail disabled until those gates pass; its prerequisites do not block the official integrations.

Final local validation before production memory correction: **732 tests passed**, including all **18 PostgreSQL integration tests** in disposable schemas in a disposable local database. The runtime adapters also validated all eight newly enabled feeds against captured public responses (688 postings). Production migration preview reports 94 → 106 companies, fourteen additions, two remaining removals (YipitData was already removed), and eight enabled mappings. Actual post-deployment checks and resource measurements are reported in the consolidated completion response.

Production memory correction: read-only profiling reduced history snapshot traced peak from 64.85 MB to 38.39 MB by sharing a bounded vocabulary of field names and reading 200 rows per batch. Writes use the same bounded batch size within the existing atomic transaction. At most two source fetches run concurrently, and description-based policy caches retain at most 256 entries each. Database records and payload semantics are unchanged.

Correction validation: **734 tests passed**, including 18 PostgreSQL integration tests; four persistence checks additionally passed with a forced one-row batch to exercise pagination and atomic write boundaries. Corrected Docker build and isolated import/private-file smoke check passed.

Final cache-retention correction: expired service results and their scan payloads are evicted before each new fetch, rather than waiting for 400 cache entries. A reference-count check verifies old descriptions are released. Final regression: **735 passed**, including 18 PostgreSQL checks.
