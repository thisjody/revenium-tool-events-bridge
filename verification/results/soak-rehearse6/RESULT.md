# Revenium tool-events bridge soak rehearse6 (ce66356): PASS

Planned chaos that never ran (fails the verdict): []

**Upstream loss (app export failed, never reached the collector, never seen by the bridge): 9** [('rehearse6_compute', '2026-11-08T00:44:05.758Z'), ('rehearse6_lookup', '2026-11-08T00:44:06.521Z'), ('rehearse6_lookup', '2026-11-08T00:44:09.072Z'), ('rehearse6_fetch', '2026-11-08T00:44:09.838Z'), ('rehearse6_lookup', '2026-11-08T00:44:10.464Z'), ('rehearse6_lookup', '2026-11-08T00:44:09.087Z'), ('rehearse6_write', '2026-11-08T00:44:09.392Z'), ('rehearse6_lookup', '2026-11-08T00:44:10.148Z'), ('rehearse6_search', '2026-11-08T00:44:10.541Z')]

Bridge commit ce66356. Window (span end times): 2026-11-08T00:39:46.865Z to 2026-11-08T00:46:47.167Z.

## One-for-one reconciliation (Revenium line items by transactionId)

- Tool spans the generator wrote (ledger): **481**
- Exported OK to the collector: 472; export failed: 9
- Found in collector output files: 472
- **Billed exactly once, right toolId and timestamp: 472**
- Missing: 9
- Billed twice: 0
- Value mismatches: 0
- Extras (rehearse6_ rows in window not in the ledger): 0
- Bridge-side body mismatches vs ledger (toolId/timestamp/durationMs/success/agent/agenticJobId/organizationName/productName): 0
- Outbox bodies checked against the ledger: 472 of 481
- Attribution differences on spans the bridge logged as sent after their wait ran out (listed, not in the verdict): 1
- Revenium line-item product (information only, not in the verdict): 472 of 472 rows billed once carry one; 0 equal the productName sent
- Dead-letter rows: 0
- POST statuses: {'201': 472}; transactionIds posted: 472, posted more than once: 0
- Bridge final counts: {'dead_letter': 0, 'done': 0, 'pending': 0, 'sent': 472}
- Content canaries in collector output lines: 0

### Missing

- a5514eeb-62fc-507c-87eb-42a2fa7a2899 rehearse6_compute end 2026-11-08T00:44:05.758Z: bridge=absent sends=[] exported_ok=False in_file=None  
- d6a43de8-4112-50ee-9c5f-96cf07156007 rehearse6_lookup end 2026-11-08T00:44:06.521Z: bridge=absent sends=[] exported_ok=False in_file=None  
- 55d4a94f-2dcc-503a-b716-082260d8af1a rehearse6_lookup end 2026-11-08T00:44:09.072Z: bridge=absent sends=[] exported_ok=False in_file=None  
- f629f496-b4bd-513e-b881-abced79b26fe rehearse6_fetch end 2026-11-08T00:44:09.838Z: bridge=absent sends=[] exported_ok=False in_file=None  
- 0f5c0be3-c832-5ead-9e43-71f2967ec1dc rehearse6_lookup end 2026-11-08T00:44:10.464Z: bridge=absent sends=[] exported_ok=False in_file=None  
- 5c9835b8-444d-5000-b9f6-980c26c13e93 rehearse6_lookup end 2026-11-08T00:44:09.087Z: bridge=absent sends=[] exported_ok=False in_file=None  
- 90041366-4b16-554e-ac92-38e403c99307 rehearse6_write end 2026-11-08T00:44:09.392Z: bridge=absent sends=[] exported_ok=False in_file=None  
- 4acd60cb-e672-5243-b369-370839f07556 rehearse6_lookup end 2026-11-08T00:44:10.148Z: bridge=absent sends=[] exported_ok=False in_file=None  
- 995d373d-5c12-50b3-ae39-2f75bbe5398e rehearse6_search end 2026-11-08T00:44:10.541Z: bridge=absent sends=[] exported_ok=False in_file=None  

### Attribution after an expired wait (not in the verdict)

- {"attribution": {"agent": [null, "rehearse6_planner"], "agenticJobId": [null, "rehearse6-job-030"], "organizationName": [null, "rehearse6 Org Beta"], "productName": [null, "rehearse6 Product One"]}, "fields": ["agent", "agenticJobId", "organizationName", "productName"], "span_id": "f406c5a872ac38f4", "tid": "1c13a7da-667b-5a7e-a882-3404fa26887e"}

## durationMs

Line items do not return durationMs. It is checked per event against the bridge's outbox body (above) and per tool against analytics tool-latency (average of non-zero durations; Revenium leaves 0 ms out).

## Attribution

Line items return no agent, agenticJobId or organizationName, so attribution is checked per event against the bridge's outbox body: agent, agenticJobId, organizationName and productName must equal what the generator's ledger says the README's rule gives (a field absent from the ledger must be absent from the body). Revenium's own product per row is recorded in result.json (live_product), information only.

## Analytics per tool (comparison only)

startDate 2026-11-08T00:38:46Z endDate 2026-11-08T01:16:47Z

| tool | ledger count | analytics count | ledger success % | analytics success | ledger avg ms (non-zero) | analytics latency |
|---|---|---|---|---|---|---|
| rehearse6_compute | 84 | 83 | 91.67 | 91.57 | 79.46 | 80.63333333333334 |
| rehearse6_delegate | 14 | 14 | 100.0 | 100 | 728.57 | 728.5714285714286 |
| rehearse6_fetch | 93 | 92 | 91.4 | 91.3 | 58.72 | 58.72222222222222 |
| rehearse6_lookup | 105 | 100 | 90.48 | 91 | 76.57 | 77.17808219178082 |
| rehearse6_search | 107 | 106 | 97.2 | 97.17 | 81.85 | 78.10843373493977 |
| rehearse6_write | 78 | 77 | 89.74 | 89.61 | 55.38 | 55.6271186440678 |

## Line-item pulls

- {"after_s": 60, "matched": 472, "page_size": 100, "pages": 312, "soak_rows": 472, "soak_rows_in_window": 472, "total_elements": 31133, "total_pages": 312, "unique_rows": 31133}
- {"after_s": 150, "matched": 472, "page_size": 100, "pages": 312, "soak_rows": 472, "soak_rows_in_window": 472, "total_elements": 31133, "total_pages": 312, "unique_rows": 31133}

## Bridge down intervals (chaos)

- 2026-11-08T00:40:28.516Z to 2026-11-08T00:40:31.519Z
- 2026-11-08T00:41:12.416Z to 2026-11-08T00:41:14.418Z
- 2026-11-08T00:41:49.107Z to 2026-11-08T00:41:51.111Z
- 2026-11-08T00:42:28.640Z to 2026-11-08T00:43:13.673Z
- 2026-11-08T00:43:16.706Z to 2026-11-08T00:43:17.707Z
- 2026-11-08T00:44:48.536Z to 2026-11-08T00:44:50.542Z

## Rotations and SIGTERMs

- Collector rotated files (1 MB): 0: []
- Bridge log 'input file rotated; following the new file' lines: 0; 'replaced while the bridge was stopped' lines: 0
- Chaos events deferred because the file was near rotation: []
- SIGTERM: {"backlog": 3, "exit_s": 0.415, "kind": "scheduled_term", "rc": 0}
- SIGTERM: {"backlog": 12, "exit_s": 0.032, "how": "exited on SIGTERM", "outbox_ready": 8, "rc": 0}

## Key hygiene

- {"argv_hits_at_end": 0, "files_scanned": 36, "files_with_key_material": 0, "paths": []}
