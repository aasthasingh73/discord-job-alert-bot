# Task 4 deterministic mock workflow

Executed by `PYTHONPATH=src .venv/bin/python scripts/demo_reliable_polling.py`. Uses actual JobService, Poller, HistoryStore and DiscordPublisher with three managed regional watches, 95 approved companies, synthetic sources and a mocked Discord transport. No network requests. State survives new registry/store/service/poller instances sharing the isolated backend. SQL durability is separately exercised in live PostgreSQL tests.

| Cycle | Source observations | Canonical vacancies | Baseline suppressed | New deliveries | Pending | Retryable | Unknown | Duplicates | DB operations |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 120 | 120 | 120 | 0 | 0 | 0 | 0 | 0 | 6 |
| 2 | 125 | 124 | 120 | 3 | 0 | 0 | 0 | 0 | 17 |
| 3 | 127 | 126 | 120 | 2 | 0 | 0 | 0 | 0 | 9 |
| 4 | 128 | 127 | 120 | 0 | 0 | 1 | 0 | 0 | 9 |
| 5 | 128 | 127 | 120 | 1 | 0 | 0 | 0 | 0 | 10 |
| 6 | 129 | 128 | 120 | 0 | 0 | 0 | 0 | 0 | 7 |
| 7 | 129 | 128 | 120 | 0 | 0 | 0 | 0 | 0 | 5 |
| 8 | 129 | 128 | 120 | 0 | 0 | 0 | 0 | 0 | 0 |
| partial and ambiguous | 151 | 150 | 120 | 10 | 7 | 0 | 5 | 0 | 12 |
| overflow after restart | 151 | 150 | 120 | 7 | 0 | 0 | 5 | 0 | 10 |

Cycle 1 baselines 120 existing vacancies with zero alerts. Cycle 2 delivers India, Dublin and India-remote discoveries; the verified official URL merges the aggregator copy. Unapproved and irrelevant candidates are rejected. Cycle 3 fails one whole source and one ATS board while a healthy source and board each deliver a discovery. Cycle 4 records a mocked Discord 429 as retryable. Cycle 5 reconstructs application objects and delivers only the retry. Cycle 6 preparation durably queues an Amazon alert; pausing Amazon suppresses it before dispatch. Cycle 7 advances 20 days without replay. Cycle 8 manually searches existing listings without changing history or baselines.

The extra 22-job scenario sends one successful group, quarantines the group whose mocked transport accepted the message but lost its acknowledgment, and keeps seven overflow notifications pending. The next cycle delivers the seven. Unknown outcomes are never automatically replayed. Mock accepted cards can therefore exceed acknowledged DELIVERED rows; this is intentional.

Counts are cumulative except new deliveries, per-cycle policy rejections and DB operations. Source observations count retained approved source listings, including irrelevant roles; canonical vacancies count merged roots. Baseline suppression counts destination-specific notification tombstones. Each cycle’s detailed rejected counts, attempts, state totals and discovery counts are in `task4_mock_results.json`. Rejections include repeated candidates and region mismatches across the three watch scans. Memory operations are not SQL statements; PostgreSQL measurements are in `task4_database_benchmarks.json`.
