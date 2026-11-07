# Revenium tool-events bridge soak soak5c (d9d6beb): PASS

Planned chaos that never ran (fails the verdict): []

**Upstream loss (app export failed, never reached the collector, never seen by the bridge): 0** []

Bridge commit d9d6beb. Window (span end times): 2026-11-07T19:00:24.670Z to 2026-11-07T19:59:21.808Z.

## One-for-one reconciliation (Revenium line items by transactionId)

- Tool spans the generator wrote (ledger): **1259**
- Exported OK to the collector: 1259; export failed: 0
- Found in collector output files: 1259
- **Billed exactly once, right toolId and timestamp: 1259**
- Missing: 0
- Billed twice: 0
- Value mismatches: 0
- Extras (soak5c_ rows in window not in the ledger): 0
- Bridge-side body mismatches vs ledger (toolId/timestamp/durationMs/success): 0
- Dead-letter rows: 0
- POST statuses: {'201': 1259}; transactionIds posted: 1259, posted more than once: 0
- Bridge final counts: {'dead_letter': 0, 'done': 0, 'pending': 0, 'sent': 1259}
- Content canaries in collector output lines: 0

## durationMs

Line items do not return durationMs. It is checked per event against the bridge's outbox body (above) and per tool against analytics tool-latency (average of non-zero durations; Revenium leaves 0 ms out).

## Analytics per tool (comparison only)

startDate 2026-11-07T18:59:24Z endDate 2026-11-07T20:29:21Z

| tool | ledger count | analytics count | ledger success % | analytics success | ledger avg ms (non-zero) | analytics latency |
|---|---|---|---|---|---|---|
| soak5c_compute | 243 | 243 | 92.59 | 92.59 | 94.66 | 94.66477272727273 |
| soak5c_delegate | 25 | 25 | 92.0 | 92 | 634.64 | 634.64 |
| soak5c_fetch | 253 | 253 | 94.07 | 94.07 | 100.22 | 100.22099447513813 |
| soak5c_lookup | 258 | 258 | 94.96 | 94.96 | 73.99 | 73.994708994709 |
| soak5c_search | 228 | 228 | 92.98 | 92.98 | 98.66 | 98.6608187134503 |
| soak5c_write | 252 | 252 | 95.24 | 95.24 | 61.21 | 61.21311475409836 |

## Line-item pulls

- {"after_s": 120, "matched": 1259, "page_size": 100, "pages": 291, "soak_rows": 1259, "soak_rows_in_window": 1259, "total_elements": 28992, "total_pages": 290, "unique_rows": 28992}
- {"after_s": 720, "matched": 1259, "page_size": 100, "pages": 292, "soak_rows": 1259, "soak_rows_in_window": 1259, "total_elements": 29200, "total_pages": 292, "unique_rows": 29200}

## Bridge down intervals (chaos)

- 2026-11-07T19:07:53.991Z to 2026-11-07T19:08:02.001Z
- 2026-11-07T19:14:49.702Z to 2026-11-07T19:14:53.719Z
- 2026-11-07T19:21:14.432Z to 2026-11-07T19:21:19.438Z
- 2026-11-07T19:39:18.025Z to 2026-11-07T19:49:18.276Z
- 2026-11-07T19:49:21.391Z to 2026-11-07T19:49:22.392Z
- 2026-11-07T19:49:34.165Z to 2026-11-07T19:49:49.175Z
- 2026-11-07T19:56:14.002Z to 2026-11-07T19:56:16.004Z

## Rotations and SIGTERMs (soak 4)

- Collector rotated files (1 MB): 1: ['genai-traces-2026-11-07T19-39-17.922.jsonl']
- Bridge log 'input file rotated; following the new file' lines: 0; 'replaced while the bridge was stopped' lines: 1
- Chaos events deferred because the file was near rotation: [{'done': 1794080358.0217648, 'kind': 'outage', 'size': 709397, 't': 1794079674.0613294}]
- SIGTERM: {"backlog": 7, "exit_s": 0.365, "kind": "scheduled_term", "rc": 0}
- SIGTERM: {"backlog": 88, "exit_s": 0.114, "how": "exited on SIGTERM", "outbox_ready": 88, "rc": 0}

## Key hygiene

- {"argv_hits_at_end": 0, "files_scanned": 21, "files_with_key_material": 0, "paths": []}
