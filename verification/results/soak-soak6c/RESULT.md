# Revenium tool-events bridge soak soak6c (578a981): PASS

Planned chaos that never ran (fails the verdict): []

**Upstream loss (app export failed, never reached the collector, never seen by the bridge): 0** []

Bridge commit 578a981. Window (span end times): 2026-11-08T00:58:00.265Z to 2026-11-08T01:57:55.817Z.

## One-for-one reconciliation (Revenium line items by transactionId)

- Tool spans the generator wrote (ledger): **978**
- Exported OK to the collector: 978; export failed: 0
- Found in collector output files: 978
- **Billed exactly once, right toolId and timestamp: 978**
- Missing: 0
- Billed twice: 0
- Value mismatches: 0
- Extras (soak6c_ rows in window not in the ledger): 0
- Bridge-side body mismatches vs ledger (toolId/timestamp/durationMs/success/agent/agenticJobId/organizationName/productName): 0
- Outbox bodies checked against the ledger: 978 of 978
- Attribution differences on spans the bridge logged as sent after their wait ran out (listed, not in the verdict): 0
- Revenium line-item product (information only, not in the verdict): 978 of 978 rows billed once carry one; 0 equal the productName sent
- Dead-letter rows: 0
- POST statuses: {'201': 978}; transactionIds posted: 978, posted more than once: 0
- Bridge final counts: {'dead_letter': 0, 'done': 0, 'pending': 0, 'sent': 978}
- Content canaries in collector output lines: 0

## durationMs

Line items do not return durationMs. It is checked per event against the bridge's outbox body (above) and per tool against analytics tool-latency (average of non-zero durations; Revenium leaves 0 ms out).

## Attribution

Line items return no agent, agenticJobId or organizationName, so attribution is checked per event against the bridge's outbox body: agent, agenticJobId, organizationName and productName must equal what the generator's ledger says the README's rule gives (a field absent from the ledger must be absent from the body). Revenium's own product per row is recorded in result.json (live_product), information only.

## Analytics per tool (comparison only)

startDate 2026-11-08T00:57:00Z endDate 2026-11-08T02:27:55Z

| tool | ledger count | analytics count | ledger success % | analytics success | ledger avg ms (non-zero) | analytics latency |
|---|---|---|---|---|---|---|
| soak6c_compute | 191 | 191 | 94.24 | 94.24 | 84.36 | 84.36423841059603 |
| soak6c_delegate | 30 | 30 | 83.33 | 83.33 | 721.53 | 721.5333333333333 |
| soak6c_fetch | 211 | 211 | 92.89 | 92.89 | 73.45 | 73.45283018867924 |
| soak6c_lookup | 183 | 183 | 90.16 | 90.16 | 126.71 | 126.70503597122303 |
| soak6c_search | 178 | 178 | 92.7 | 92.7 | 101.66 | 101.65734265734265 |
| soak6c_write | 185 | 185 | 94.05 | 94.05 | 80.0 | 80 |

## Line-item pulls

- {"after_s": 120, "matched": 978, "page_size": 100, "pages": 394, "soak_rows": 978, "soak_rows_in_window": 978, "total_elements": 39182, "total_pages": 392, "unique_rows": 39182}
- {"after_s": 720, "matched": 978, "page_size": 100, "pages": 394, "soak_rows": 978, "soak_rows_in_window": 978, "total_elements": 39398, "total_pages": 394, "unique_rows": 39398}

## Bridge down intervals (chaos)

- 2026-11-08T01:05:29.607Z to 2026-11-08T01:05:37.618Z
- 2026-11-08T01:13:52.693Z to 2026-11-08T01:13:56.700Z
- 2026-11-08T01:18:50.489Z to 2026-11-08T01:18:55.497Z
- 2026-11-08T01:45:30.116Z to 2026-11-08T01:55:30.127Z
- 2026-11-08T01:55:33.243Z to 2026-11-08T01:55:34.244Z
- 2026-11-08T01:55:38.257Z to 2026-11-08T01:55:53.268Z
- 2026-11-08T01:55:53.522Z to 2026-11-08T01:55:55.530Z

## Rotations and SIGTERMs

- Collector rotated files (1 MB): 1: ['genai-traces-2026-11-08T01-45-29.897.jsonl']
- Bridge log 'input file rotated; following the new file' lines: 1; 'replaced while the bridge was stopped' lines: 0
- Chaos events deferred because the file was near rotation: [{'done': 1794102330.113343, 'kind': 'outage', 'size': 632428, 't': 1794101129.7790496}]
- SIGTERM: {"backlog": 0, "exit_s": 0.816, "kind": "scheduled_term", "rc": 0}
- SIGTERM: {"backlog": 143, "exit_s": 0.114, "how": "exited on SIGTERM", "outbox_ready": 140, "rc": 0}

## Key hygiene

- {"argv_hits_at_end": 0, "files_scanned": 37, "files_with_key_material": 0, "paths": []}
