# Revenium tool-events bridge soak soak6a (578a981): FAIL

Planned chaos that never ran (fails the verdict): []

**Upstream loss (app export failed, never reached the collector, never seen by the bridge): 0** []

Bridge commit 578a981. Window (span end times): 2026-11-08T00:57:51.691Z to 2026-11-08T03:57:41.788Z.

## One-for-one reconciliation (Revenium line items by transactionId)

- Tool spans the generator wrote (ledger): **2671**
- Exported OK to the collector: 2671; export failed: 0
- Found in collector output files: 2671
- **Billed exactly once, right toolId and timestamp: 2670**
- Missing: 1
- Billed twice: 0
- Value mismatches: 0
- Extras (soak6a_ rows in window not in the ledger): 0
- Bridge-side body mismatches vs ledger (toolId/timestamp/durationMs/success/agent/agenticJobId/organizationName/productName): 0
- Outbox bodies checked against the ledger: 2671 of 2671
- Attribution differences on spans the bridge logged as sent after their wait ran out (listed, not in the verdict): 2
- Revenium line-item product (information only, not in the verdict): 2670 of 2670 rows billed once carry one; 0 equal the productName sent
- Dead-letter rows: 0
- POST statuses: {'201': 2671}; transactionIds posted: 2671, posted more than once: 0
- Bridge final counts: {'dead_letter': 0, 'done': 0, 'pending': 0, 'sent': 2671}
- Content canaries in collector output lines: 0

### Missing

- ea72491f-735b-5e13-a63f-bc19c5d1105d soak6a_lookup end 2026-11-08T00:58:05.270Z: bridge=sent sends=[201] exported_ok=True in_file=['genai-traces-2026-11-08T01-48-21.898.jsonl']  

### Attribution after an expired wait (not in the verdict)

- {"attribution": {"agenticJobId": [null, "soak6a-job-035"], "organizationName": [null, "soak6a Org Beta"], "productName": [null, "soak6a_product_two"]}, "fields": ["agenticJobId", "organizationName", "productName"], "span_id": "908ba13638f24c6c", "tid": "251d6985-53c3-56f6-830f-a5264b363144"}
- {"attribution": {"agent": [null, "soak6a_researcher"], "agenticJobId": [null, "soak6a-job-035"], "organizationName": [null, "soak6a Org Beta"], "productName": [null, "soak6a_product_two"]}, "fields": ["agent", "agenticJobId", "organizationName", "productName"], "span_id": "1217cb3a16cb6db6", "tid": "57e286ad-f88e-516b-b167-40493ac46ac4"}

## durationMs

Line items do not return durationMs. It is checked per event against the bridge's outbox body (above) and per tool against analytics tool-latency (average of non-zero durations; Revenium leaves 0 ms out).

## Attribution

Line items return no agent, agenticJobId or organizationName, so attribution is checked per event against the bridge's outbox body: agent, agenticJobId, organizationName and productName must equal what the generator's ledger says the README's rule gives (a field absent from the ledger must be absent from the body). Revenium's own product per row is recorded in result.json (live_product), information only.

## Analytics per tool (comparison only)

startDate 2026-11-08T00:56:51Z endDate 2026-11-08T04:27:41Z

| tool | ledger count | analytics count | ledger success % | analytics success | ledger avg ms (non-zero) | analytics latency |
|---|---|---|---|---|---|---|
| soak6a_compute | 512 | 512 | 91.99 | 91.99 | 79.85 | 79.8544474393531 |
| soak6a_delegate | 62 | 62 | 90.32 | 90.32 | 773.18 | 773.1774193548387 |
| soak6a_fetch | 533 | 533 | 93.81 | 93.81 | 80.82 | 80.82057416267942 |
| soak6a_lookup | 496 | 496 | 92.94 | 92.94 | 103.42 | 103.41909814323607 |
| soak6a_search | 530 | 530 | 91.51 | 91.51 | 82.86 | 82.85714285714286 |
| soak6a_write | 538 | 538 | 92.01 | 92.01 | 95.61 | 95.6077922077922 |

## Line-item pulls

- {"after_s": 120, "matched": 2670, "page_size": 100, "pages": 405, "soak_rows": 2670, "soak_rows_in_window": 2670, "total_elements": 40405, "total_pages": 405, "unique_rows": 40405}
- {"after_s": 720, "matched": 2670, "page_size": 100, "pages": 405, "soak_rows": 2670, "soak_rows_in_window": 2670, "total_elements": 40405, "total_pages": 405, "unique_rows": 40405}

## Bridge down intervals (chaos)

- 2026-11-08T01:09:40.367Z to 2026-11-08T01:10:03.384Z
- 2026-11-08T01:40:32.150Z to 2026-11-08T01:40:36.158Z
- 2026-11-08T01:44:20.059Z to 2026-11-08T01:44:49.077Z
- 2026-11-08T01:56:55.323Z to 2026-11-08T01:57:14.087Z
- 2026-11-08T02:04:34.644Z to 2026-11-08T02:04:39.650Z
- 2026-11-08T02:32:00.291Z to 2026-11-08T02:32:22.807Z
- 2026-11-08T02:37:53.788Z to 2026-11-08T02:47:53.952Z
- 2026-11-08T02:47:57.069Z to 2026-11-08T02:47:58.070Z
- 2026-11-08T03:23:02.333Z to 2026-11-08T03:23:12.341Z
- 2026-11-08T03:47:27.123Z to 2026-11-08T03:47:47.887Z

## Rotations and SIGTERMs

- Collector rotated files (1 MB): 3: ['genai-traces-2026-11-08T01-48-21.898.jsonl', 'genai-traces-2026-11-08T02-25-48.921.jsonl', 'genai-traces-2026-11-08T03-35-13.378.jsonl']
- Bridge log 'input file rotated; following the new file' lines: 3; 'replaced while the bridge was stopped' lines: 0
- Chaos events deferred because the file was near rotation: []
- SIGTERM: {"backlog": 2, "exit_s": 0.766, "kind": "scheduled_term", "rc": 0}
- SIGTERM: {"backlog": 245, "exit_s": 0.114, "how": "exited on SIGTERM", "outbox_ready": 245, "rc": 0}

## Key hygiene

- {"argv_hits_at_end": 0, "files_scanned": 39, "files_with_key_material": 0, "paths": []}
