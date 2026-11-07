# Revenium tool-events bridge soak soak5a (d9d6beb): PASS

Planned chaos that never ran (fails the verdict): []

**Upstream loss (app export failed, never reached the collector, never seen by the bridge): 0** []

Bridge commit d9d6beb. Window (span end times): 2026-11-07T19:00:18.295Z to 2026-11-07T21:57:28.581Z.

## One-for-one reconciliation (Revenium line items by transactionId)

- Tool spans the generator wrote (ledger): **2644**
- Exported OK to the collector: 2644; export failed: 0
- Found in collector output files: 2644
- **Billed exactly once, right toolId and timestamp: 2644**
- Missing: 0
- Billed twice: 0
- Value mismatches: 0
- Extras (soak5a_ rows in window not in the ledger): 0
- Bridge-side body mismatches vs ledger (toolId/timestamp/durationMs/success): 0
- Dead-letter rows: 0
- POST statuses: {'201': 2644}; transactionIds posted: 2644, posted more than once: 0
- Bridge final counts: {'dead_letter': 0, 'done': 0, 'pending': 0, 'sent': 2644}
- Content canaries in collector output lines: 0

## durationMs

Line items do not return durationMs. It is checked per event against the bridge's outbox body (above) and per tool against analytics tool-latency (average of non-zero durations; Revenium leaves 0 ms out).

## Analytics per tool (comparison only)

startDate 2026-11-07T18:59:18Z endDate 2026-11-07T22:27:28Z

| tool | ledger count | analytics count | ledger success % | analytics success | ledger avg ms (non-zero) | analytics latency |
|---|---|---|---|---|---|---|
| soak5a_compute | 544 | 544 | 91.91 | 91.91 | 94.5 | 94.4987714987715 |
| soak5a_delegate | 68 | 68 | 94.12 | 94.12 | 689.03 | 689.0294117647059 |
| soak5a_fetch | 540 | 540 | 92.22 | 92.22 | 86.78 | 86.77937649880096 |
| soak5a_lookup | 489 | 489 | 94.07 | 94.07 | 137.49 | 137.48655913978496 |
| soak5a_search | 520 | 520 | 91.35 | 91.35 | 84.2 | 84.20448877805487 |
| soak5a_write | 483 | 483 | 92.75 | 92.75 | 77.5 | 77.5042492917847 |

## Line-item pulls

- {"after_s": 120, "matched": 2644, "page_size": 100, "pages": 307, "soak_rows": 2644, "soak_rows_in_window": 2644, "total_elements": 30661, "total_pages": 307, "unique_rows": 30661}
- {"after_s": 720, "matched": 2644, "page_size": 100, "pages": 307, "soak_rows": 2644, "soak_rows_in_window": 2644, "total_elements": 30661, "total_pages": 307, "unique_rows": 30661}

## Bridge down intervals (chaos)

- 2026-11-07T19:08:38.725Z to 2026-11-07T19:08:48.482Z
- 2026-11-07T19:22:40.625Z to 2026-11-07T19:23:01.642Z
- 2026-11-07T19:40:18.447Z to 2026-11-07T19:40:22.455Z
- 2026-11-07T19:49:16.057Z to 2026-11-07T19:49:35.821Z
- 2026-11-07T19:58:59.212Z to 2026-11-07T19:59:05.968Z
- 2026-11-07T20:06:58.698Z to 2026-11-07T20:07:03.704Z
- 2026-11-07T20:26:21.797Z to 2026-11-07T20:26:26.803Z
- 2026-11-07T20:44:18.841Z to 2026-11-07T20:54:19.006Z
- 2026-11-07T20:54:22.073Z to 2026-11-07T20:54:23.074Z
- 2026-11-07T21:25:05.388Z to 2026-11-07T21:25:25.152Z

## Rotations and SIGTERMs (soak 4)

- Collector rotated files (1 MB): 3: ['genai-traces-2026-11-07T19-43-30.450.jsonl', 'genai-traces-2026-11-07T20-44-18.787.jsonl', 'genai-traces-2026-11-07T21-54-01.310.jsonl']
- Bridge log 'input file rotated; following the new file' lines: 2; 'replaced while the bridge was stopped' lines: 1
- Chaos events deferred because the file was near rotation: [{'done': 1794084258.8381197, 'kind': 'outage', 'size': 1046235, 't': 1794084018.1320062}]
- SIGTERM: {"backlog": 6, "exit_s": 0.666, "kind": "scheduled_term", "rc": 0}
- SIGTERM: {"backlog": 168, "exit_s": 0.064, "how": "exited on SIGTERM", "outbox_ready": 160, "rc": 0}

## Key hygiene

- {"argv_hits_at_end": 0, "files_scanned": 23, "files_with_key_material": 0, "paths": []}
