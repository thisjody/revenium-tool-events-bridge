# Revenium tool-events bridge soak soak6b (578a981): PASS

Planned chaos that never ran (fails the verdict): []

**Upstream loss (app export failed, never reached the collector, never seen by the bridge): 0** []

Bridge commit 578a981. Window (span end times): 2026-11-08T00:57:55.419Z to 2026-11-08T01:57:44.441Z.

## One-for-one reconciliation (Revenium line items by transactionId)

- Tool spans the generator wrote (ledger): **970**
- Exported OK to the collector: 970; export failed: 0
- Found in collector output files: 970
- **Billed exactly once, right toolId and timestamp: 970**
- Missing: 0
- Billed twice: 0
- Value mismatches: 0
- Extras (soak6b_ rows in window not in the ledger): 0
- Bridge-side body mismatches vs ledger (toolId/timestamp/durationMs/success/agent/agenticJobId/organizationName/productName): 0
- Outbox bodies checked against the ledger: 970 of 970
- Attribution differences on spans the bridge logged as sent after their wait ran out (listed, not in the verdict): 0
- Revenium line-item product (information only, not in the verdict): 970 of 970 rows billed once carry one; 0 equal the productName sent
- Dead-letter rows: 0
- POST statuses: {'201': 970}; transactionIds posted: 970, posted more than once: 0
- Bridge final counts: {'dead_letter': 0, 'done': 0, 'pending': 0, 'sent': 970}
- Content canaries in collector output lines: 0

## durationMs

Line items do not return durationMs. It is checked per event against the bridge's outbox body (above) and per tool against analytics tool-latency (average of non-zero durations; Revenium leaves 0 ms out).

## Attribution

Line items return no agent, agenticJobId or organizationName, so attribution is checked per event against the bridge's outbox body: agent, agenticJobId, organizationName and productName must equal what the generator's ledger says the README's rule gives (a field absent from the ledger must be absent from the body). Revenium's own product per row is recorded in result.json (live_product), information only.

## Analytics per tool (comparison only)

startDate 2026-11-08T00:56:55Z endDate 2026-11-08T02:27:44Z

| tool | ledger count | analytics count | ledger success % | analytics success | ledger avg ms (non-zero) | analytics latency |
|---|---|---|---|---|---|---|
| soak6b_compute | 186 | 186 | 94.09 | 94.09 | 71.19 | 71.19285714285714 |
| soak6b_delegate | 23 | 23 | 91.3 | 91.3 | 620.87 | 620.8695652173913 |
| soak6b_fetch | 177 | 177 | 92.66 | 92.66 | 91.99 | 91.99305555555556 |
| soak6b_lookup | 204 | 204 | 89.71 | 89.71 | 99.83 | 99.825 |
| soak6b_search | 175 | 175 | 90.86 | 90.86 | 126.71 | 126.71223021582733 |
| soak6b_write | 205 | 205 | 93.17 | 93.17 | 76.86 | 76.85802469135803 |

## Line-item pulls

- {"after_s": 120, "matched": 970, "page_size": 100, "pages": 394, "soak_rows": 970, "soak_rows_in_window": 970, "total_elements": 39146, "total_pages": 392, "unique_rows": 39146}
- {"after_s": 720, "matched": 970, "page_size": 100, "pages": 394, "soak_rows": 970, "soak_rows_in_window": 970, "total_elements": 39398, "total_pages": 394, "unique_rows": 39398}

## Bridge down intervals (chaos)

- 2026-11-08T01:02:57.297Z to 2026-11-08T01:03:05.305Z
- 2026-11-08T01:10:08.980Z to 2026-11-08T01:10:12.986Z
- 2026-11-08T01:16:17.472Z to 2026-11-08T01:16:22.478Z
- 2026-11-08T01:48:12.671Z to 2026-11-08T01:58:12.903Z
- 2026-11-08T01:58:16.019Z to 2026-11-08T01:58:17.020Z
- 2026-11-08T01:58:21.033Z to 2026-11-08T01:58:36.043Z
- 2026-11-08T01:58:36.296Z to 2026-11-08T01:58:38.298Z

## Rotations and SIGTERMs

- Collector rotated files (1 MB): 1: ['genai-traces-2026-11-08T01-48-12.455.jsonl']
- Bridge log 'input file rotated; following the new file' lines: 0; 'replaced while the bridge was stopped' lines: 1
- Chaos events deferred because the file was near rotation: [{'done': 1794102492.6679657, 'kind': 'outage', 'size': 564390, 't': 1794100977.2772965}]
- SIGTERM: {"backlog": 0, "exit_s": 0.215, "kind": "scheduled_term", "rc": 0}
- SIGTERM: {"backlog": 171, "exit_s": 0.114, "how": "exited on SIGTERM", "outbox_ready": 167, "rc": 0}

## Key hygiene

- {"argv_hits_at_end": 0, "files_scanned": 37, "files_with_key_material": 0, "paths": []}
