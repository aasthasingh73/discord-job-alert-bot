Current scope: [106-company production expansion](production_expansion.md). The following records the preceding Phase 2 implementation and authorization workflow.

# Phase 2 operation and Gmail setup

The 95-company allowlist, ten original adapters, personalized role/experience/geographical rules, regional routing, persistence and hourly scheduler are retained. New Greenhouse mappings: IMC Trading (`imc`), Airbnb (`airbnb`) and DoorDash India (`doordashindia`), each polled every 180 minutes. [All 70 research results and remaining 67 blockers](phase2_official_coverage.md). No further portal research was performed in this iteration.

## Gmail behavior

Shared read-only intake supports Naukri and Cutshort at 60-minute intervals. It remains disabled until mailbox authorization and genuine-template validation pass. Exact verified sender addresses, aligned Gmail DKIM/DMARC and distinct configured provider labels are required. OAuth grants mailbox-wide read access; labels are application filters, so use a dedicated account. No Gmail write scopes, attachment downloads, application submissions, personalized-link requests, raw body persistence or correspondence tracking.

A validated public portal job ID and stable HTTPS posting URL suffice; an official company posting ID is not required. Tracking queries/fragments are removed. Existing company approval, role, 2–6 YOE and regional policy still apply; salary is optional. Missing experience or remote eligibility remains uncertain. No compensation threshold is invented.

Strong canonical identities retain precedence. Normalized company/title/location fingerprints identify *possible* duplicates for 30 days, including Bengaluru/Bangalore normalization; they never merge distinct vacancies. Ambiguous email candidates are held. A later official candidate is held if a possibly equivalent email already has a durable notification claim. Distinct verified requisitions disambiguate candidates. Unopposed validated portal jobs may notify, and durable source IDs/outbox claims prevent restart repeats. Holds favor missing a possible duplicate over sending speculative duplicates.

Cursor and compact job staging commit atomically in the existing database; acknowledgments follow canonical history persistence. First authorization or an expired history cursor establishes a fresh baseline without replaying old alerts. Batches cap at two history pages, 20 messages, 100 parsed jobs, 512 KB/API response, 256 KB decoded MIME and 90 seconds total intake. Only compact intake staging expires after 30 days; canonical production history is preserved. Token refresh runs off the event loop. The existing asyncpg pool is reused.

## Single checklist: unavoidable account setup

1. Create/use a **dedicated Gmail account**, activate personal candidate alerts on Naukri and Cutshort, and create Gmail labels **JobAlerts/Naukri** and **JobAlerts/Cutshort**. Apply them only to genuine provider job alerts. Read-only authorization cannot create labels for you.
2. Sign into that same account and open [Google Personal onboarding](https://console.cloud.google.com/auth/overview/personal). Create a new Personal project, choose **Desktop app**, enable **Gmail API**, and download the OAuth client JSON. No billing is needed. Personal mode is creator-only and avoids seven-day Testing refresh-token expiry; existing External projects cannot be converted. [Official setup documentation](https://support.google.com/cloud/answer/15544987).
3. Save the download as `.secrets/client_secret_gmail.json`, then run **one utility** from this repository:

   ```sh
   mkdir -p .secrets
   chmod 700 .secrets
   chmod 600 .secrets/client_secret_gmail.json
   PYTHONPATH=src .venv/bin/python scripts/setup_gmail.py \
     --client-file .secrets/client_secret_gmail.json \
     --expected-account YOUR_DEDICATED_ACCOUNT@gmail.com
   ```

   Authorize the same account in the browser. The utility requests only `gmail.readonly`, verifies profile/labels, checks unattended refresh and saves the token with mode 0600. It retrieves at most three genuine alerts per provider, checking metadata/authentication before bodies. HTML and plain-text alternatives must independently agree on nonempty normalized public job facts, with published experience, before a real-template manifest is produced. Output contains counts/readiness only, plus non-secret label IDs; no raw message, token or personalized link is printed or retained. It writes private `.secrets/gmail_runtime.env` and diagnostic counts, keeping `GMAIL_ENABLED=0`.
4. If real templates do not validate, supply sanitized Naukri and Cutshort HTML/plain-text samples **together once**. Remove recipient details, correspondence and authentication/unsubscribe tokens, retaining layout, sender domain and public posting links. The manual review fallback is `scripts/validate_alert_templates.py --cases .secrets/alert_cases.json --attest-real-sanitized`; never attest synthetic fixtures as real. Expectations contain only public job facts (`job_id`, `company`, `title`, `location`, `yoe_min`, `yoe_max`, `salary_text`, `url`).

After successful setup, runtime configuration can be transferred to the existing host's private variables: expected account, label IDs, reviewed manifest and authorized-user JSON as `GMAIL_OAUTH_TOKEN_JSON` (or a mounted token file). Never commit/download-copy the token into Docker. Enable only after both authorization and genuine-template checks succeed. Parser edits invalidate the manifest. Baseline once, then verify a naturally arriving new alert; never manufacture a vacancy or reset history. [Gmail read-only scope](https://developers.google.com/workspace/gmail/api/auth/scopes).

## Safe mapping migration

`target_companies.json` is only a seed; PostgreSQL is authoritative. `scripts/migrate_verified_mappings.py` is read-only by default. Apply requires the reviewed revision and manifest SHA-256, locks the registry row, appends/updates only reviewed board mappings and independently verified employer aliases and audits before/after. It preserves company IDs, priorities, pauses, removals, watches, baselines and notification history, and is idempotent.

An explicitly reviewed manifest flag can activate Airbnb's **untouched revision-one pending bootstrap candidate** after verification. This is not an administrative disable. Once any registry administration occurs, existing disabled candidates remain disabled. Verified disabled mappings are always preserved. Audit-recorded removed mappings/companies are never resurrected. New company cadence metadata is added only when absent.

```sh
PYTHONPATH=src .venv/bin/python scripts/migrate_verified_mappings.py
PYTHONPATH=src .venv/bin/python scripts/migrate_verified_mappings.py \
  --apply --expected-revision REVIEWED_REVISION \
  --confirm-manifest-sha256 REVIEWED_SHA256
# Repeat dry run: no remaining changes.
```

The prior image can run with these additive board mappings and tables; it ignores new cadence metadata until the new image is deployed. Rollback must preserve all database records. Production deployment and migration are authorized by the user's completion request. Detailed live results belong in the consolidated completion report.

## Resource safeguards

Three verified feeds totaled about 3.9 MB / 345 postings. Their requests remain sequential inside the existing Greenhouse adapter; no per-listing requests. The Gmail engine shares one cache across sources/watches. History planning copies table indexes and replaces changed records instead of deep-copying every payload; email fingerprint indexing is lazy. Cooperative heartbeat yields and between-watch lease renewal are preserved. No additional cloud instance/database or paid plan is required.

Final validation before release: **685 tests passed**, including all 16 disposable-local PostgreSQL checks. The initial release exposed two explicit provider-name aliases missing from runtime mapping; these were corrected and all three feeds passed actual adapter validation. A necessary corrective Linux/amd64 Docker build and network-disabled 256 MB smoke check passed. Secret scans and `git diff --check` passed. Genuine Gmail authorization/samples are still absent, so production Gmail must remain disabled.

The alias correction adds only `IMC` → IMC Trading and `DoorDash India` → DoorDash. The same revision-locked migration appends these evidence-backed aliases, preserves existing namespace ownership and removed-alias tombstones, and is idempotent. No broader company filtering exception is introduced.
