# Revenium tool-events bridge soak load6 (578a981): PASS

Planned chaos that never ran (fails the verdict): []

**Upstream loss (app export failed, never reached the collector, never seen by the bridge): 0** []

Bridge commit 578a981. Window (span end times): 2026-11-08T00:58:00.487Z to 2026-11-08T01:07:06.770Z.

## One-for-one reconciliation (Revenium line items by transactionId)

- Tool spans the generator wrote (ledger): **4654**
- Exported OK to the collector: 4654; export failed: 0
- Found in collector output files: 4654
- **Billed exactly once, right toolId and timestamp: 4654**
- Missing: 0
- Billed twice: 0
- Value mismatches: 0
- Extras (load6_ rows in window not in the ledger): 0
- Bridge-side body mismatches vs ledger (toolId/timestamp/durationMs/success/agent/agenticJobId/organizationName/productName): 0
- Outbox bodies checked against the ledger: 4654 of 4654
- Attribution differences on spans the bridge logged as sent after their wait ran out (listed, not in the verdict): 0
- Revenium line-item product (information only, not in the verdict): 4654 of 4654 rows billed once carry one; 0 equal the productName sent
- Dead-letter rows: 0
- POST statuses: {'201': 4654}; transactionIds posted: 4654, posted more than once: 0
- Bridge final counts: {'sent': 4654, 'pending': 0, 'dead_letter': 0, 'done': 0}
- Content canaries in collector output lines: 0

## durationMs

Line items do not return durationMs. It is checked per event against the bridge's outbox body (above) and per tool against analytics tool-latency (average of non-zero durations; Revenium leaves 0 ms out).

## Attribution

Line items return no agent, agenticJobId or organizationName, so attribution is checked per event against the bridge's outbox body: agent, agenticJobId, organizationName and productName must equal what the generator's ledger says the README's rule gives (a field absent from the ledger must be absent from the body). Revenium's own product per row is recorded in result.json (live_product), information only.

## Analytics per tool (comparison only)

startDate 2026-11-08T00:57:00Z endDate 2026-11-08T01:37:06Z

| tool | ledger count | analytics count | ledger success % | analytics success | ledger avg ms (non-zero) | analytics latency |
|---|---|---|---|---|---|---|
| load6_compute | 914 | 914 | 91.79 | 91.79 | 91.66 | 91.6573116691285 |
| load6_delegate | 109 | 109 | 91.74 | 91.74 | 733.97 | 733.9724770642201 |
| load6_fetch | 907 | 907 | 91.29 | 91.29 | 83.03 | 83.02978723404256 |
| load6_lookup | 930 | 930 | 93.44 | 93.44 | 85.91 | 85.90707350901526 |
| load6_search | 908 | 908 | 92.62 | 92.62 | 84.27 | 84.26656848306332 |
| load6_write | 886 | 886 | 92.44 | 92.44 | 88.0 | 87.99850968703427 |

## Line-item pulls

- {"after_s": 120, "matched": 4654, "page_size": 100, "pages": 368, "soak_rows": 4654, "soak_rows_in_window": 4654, "total_elements": 36592, "total_pages": 366, "unique_rows": 36592}
- {"after_s": 720, "matched": 4654, "page_size": 100, "pages": 372, "soak_rows": 4654, "soak_rows_in_window": 4654, "total_elements": 36958, "total_pages": 370, "unique_rows": 36958}

## Bridge down intervals (chaos)

- 2026-11-08T01:05:48.049Z to 2026-11-08T01:06:47.589Z
- 2026-11-08T01:06:51.656Z to 2026-11-08T01:06:51.657Z
