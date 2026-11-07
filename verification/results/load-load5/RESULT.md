# Revenium tool-events bridge load test: PASS

Bridge commit d9d6beb. Window (span end times): 2026-11-07T19:06:04.929Z to 2026-11-07T19:15:04.585Z.

## One-for-one reconciliation (Revenium line items by transactionId)

- Tool spans the generator wrote (ledger): **4654**
- Exported OK to the collector: 4654; export failed: 0
- Found in collector output files: 4654
- **Billed exactly once, right toolId and timestamp: 4654**
- Missing: 0
- Billed twice: 0
- Value mismatches: 0
- Extras (load5_ rows in window not in the ledger): 0
- Bridge-side body mismatches vs ledger (toolId/timestamp/durationMs/success): 0
- Dead-letter rows: 0
- POST statuses: {'201': 4654}; transactionIds posted: 4654, posted more than once: 0
- Bridge final counts: {'sent': 4654, 'pending': 0, 'dead_letter': 0, 'done': 0}
- Content canaries in collector output lines: 0

## durationMs

Line items do not return durationMs. It is checked per event against the bridge's outbox body (above) and per tool against analytics tool-latency (average of non-zero durations; Revenium leaves 0 ms out).

## Analytics per tool (comparison only)

startDate 2026-11-07T19:05:04Z endDate 2026-11-07T19:45:04Z

| tool | ledger count | analytics count | ledger success % | analytics success | ledger avg ms (non-zero) | analytics latency |
|---|---|---|---|---|---|---|
| load5_compute | 914 | 914 | 91.79 | 91.79 | 91.66 | 91.6573116691285 |
| load5_delegate | 109 | 109 | 91.74 | 91.74 | 733.97 | 733.9724770642201 |
| load5_fetch | 907 | 907 | 91.29 | 91.29 | 83.03 | 83.02978723404256 |
| load5_lookup | 930 | 930 | 93.44 | 93.44 | 85.91 | 85.90707350901526 |
| load5_search | 908 | 908 | 92.62 | 92.62 | 84.27 | 84.26656848306332 |
| load5_write | 886 | 886 | 92.44 | 92.44 | 88.0 | 87.99850968703427 |

## Line-item pulls

- {"after_s": 120, "load_rows": 4654, "load_rows_in_window": 4654, "matched": 4654, "page_size": 100, "pages": 266, "total_elements": 26305, "total_pages": 264, "unique_rows": 26305}
- {"after_s": 720, "load_rows": 4654, "load_rows_in_window": 4654, "matched": 4654, "page_size": 100, "pages": 271, "total_elements": 27037, "total_pages": 271, "unique_rows": 27037}

## Bridge down intervals (chaos)

- 2026-11-07T19:13:45.884Z to 2026-11-07T19:14:45.184Z
- 2026-11-07T19:14:49.252Z to 2026-11-07T19:14:49.252Z
