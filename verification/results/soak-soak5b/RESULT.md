# Revenium tool-events bridge soak soak5b (d9d6beb): PASS

Planned chaos that never ran (fails the verdict): []

**Upstream loss (app export failed, never reached the collector, never seen by the bridge): 3** [('soak5b_write', '2026-11-07T19:54:40.921Z'), ('soak5b_lookup', '2026-11-07T19:54:41.108Z'), ('soak5b_search', '2026-11-07T19:54:41.314Z')]

Bridge commit d9d6beb. Window (span end times): 2026-11-07T19:00:20.610Z to 2026-11-07T20:00:16.584Z.

## One-for-one reconciliation (Revenium line items by transactionId)

- Tool spans the generator wrote (ledger): **1036**
- Exported OK to the collector: 1033; export failed: 3
- Found in collector output files: 1033
- **Billed exactly once, right toolId and timestamp: 1033**
- Missing: 3
- Billed twice: 0
- Value mismatches: 0
- Extras (soak5b_ rows in window not in the ledger): 0
- Bridge-side body mismatches vs ledger (toolId/timestamp/durationMs/success): 0
- Dead-letter rows: 0
- POST statuses: {'201': 1033}; transactionIds posted: 1033, posted more than once: 0
- Bridge final counts: {'dead_letter': 0, 'done': 0, 'pending': 0, 'sent': 1033}
- Content canaries in collector output lines: 0

### Missing

- bc055455-53fd-59c6-973f-33ca7021745c soak5b_write end 2026-11-07T19:54:40.921Z: bridge=absent sends=[] exported_ok=False in_file=None  
- 7fe74a26-7abf-55c6-95ae-518612544c50 soak5b_lookup end 2026-11-07T19:54:41.108Z: bridge=absent sends=[] exported_ok=False in_file=None  
- 4ef0ade9-0cb5-5d5c-a80b-444ff41b1172 soak5b_search end 2026-11-07T19:54:41.314Z: bridge=absent sends=[] exported_ok=False in_file=None  

## durationMs

Line items do not return durationMs. It is checked per event against the bridge's outbox body (above) and per tool against analytics tool-latency (average of non-zero durations; Revenium leaves 0 ms out).

## Analytics per tool (comparison only)

startDate 2026-11-07T18:59:20Z endDate 2026-11-07T20:30:16Z

| tool | ledger count | analytics count | ledger success % | analytics success | ledger avg ms (non-zero) | analytics latency |
|---|---|---|---|---|---|---|
| soak5b_compute | 211 | 211 | 89.57 | 89.57 | 114.57 | 114.5679012345679 |
| soak5b_delegate | 28 | 28 | 89.29 | 89.29 | 844.21 | 844.2142857142857 |
| soak5b_fetch | 199 | 199 | 93.47 | 93.47 | 83.64 | 83.64137931034483 |
| soak5b_lookup | 203 | 202 | 94.09 | 94.06 | 76.66 | 75.98125 |
| soak5b_search | 178 | 177 | 94.94 | 94.92 | 74.02 | 74.2442748091603 |
| soak5b_write | 217 | 216 | 91.71 | 91.67 | 88.08 | 88.31515151515151 |

## Line-item pulls

- {"after_s": 120, "matched": 1033, "page_size": 100, "pages": 291, "soak_rows": 1033, "soak_rows_in_window": 1033, "total_elements": 28982, "total_pages": 290, "unique_rows": 28982}
- {"after_s": 720, "matched": 1033, "page_size": 100, "pages": 292, "soak_rows": 1033, "soak_rows_in_window": 1033, "total_elements": 29200, "total_pages": 292, "unique_rows": 29200}

## Bridge down intervals (chaos)

- 2026-11-07T19:05:21.089Z to 2026-11-07T19:05:29.097Z
- 2026-11-07T19:18:17.830Z to 2026-11-07T19:18:21.839Z
- 2026-11-07T19:18:41.216Z to 2026-11-07T19:18:46.222Z
- 2026-11-07T19:44:35.473Z to 2026-11-07T19:54:35.510Z
- 2026-11-07T19:54:38.626Z to 2026-11-07T19:54:39.627Z
- 2026-11-07T19:54:43.639Z to 2026-11-07T19:54:58.655Z
- 2026-11-07T19:54:58.909Z to 2026-11-07T19:55:00.911Z

## Rotations and SIGTERMs (soak 4)

- Collector rotated files (1 MB): 1: ['genai-traces-2026-11-07T19-44-35.362.jsonl']
- Bridge log 'input file rotated; following the new file' lines: 1; 'replaced while the bridge was stopped' lines: 0
- Chaos events deferred because the file was near rotation: [{'done': 1794080675.4706128, 'kind': 'outage', 'size': 562224, 't': 1794079521.080778}]
- SIGTERM: {"backlog": 4, "exit_s": 0.114, "kind": "scheduled_term", "rc": 0}
- SIGTERM: {"backlog": 21, "exit_s": 0.114, "how": "exited on SIGTERM", "outbox_ready": 21, "rc": 0}

## Key hygiene

- {"argv_hits_at_end": 0, "files_scanned": 21, "files_with_key_material": 0, "paths": []}
