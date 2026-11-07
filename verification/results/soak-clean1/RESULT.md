# Revenium tool-events bridge soak clean1 (a90348d): PASS

Planned chaos that never ran (fails the verdict): []

**Upstream loss (app export failed, never reached the collector, never seen by the bridge): 7** [('clean1_lookup', '2026-11-07T22:13:46.076Z'), ('clean1_fetch', '2026-11-07T22:13:46.842Z'), ('clean1_lookup', '2026-11-07T22:13:47.468Z'), ('clean1_lookup', '2026-11-07T22:13:46.091Z'), ('clean1_write', '2026-11-07T22:13:46.396Z'), ('clean1_lookup', '2026-11-07T22:13:47.152Z'), ('clean1_search', '2026-11-07T22:13:47.545Z')]

Bridge commit a90348d. Window (span end times): 2026-11-07T22:09:23.900Z to 2026-11-07T22:16:24.199Z.

## One-for-one reconciliation (Revenium line items by transactionId)

- Tool spans the generator wrote (ledger): **481**
- Exported OK to the collector: 474; export failed: 7
- Found in collector output files: 474
- **Billed exactly once, right toolId and timestamp: 474**
- Missing: 7
- Billed twice: 0
- Value mismatches: 0
- Extras (clean1_ rows in window not in the ledger): 0
- Bridge-side body mismatches vs ledger (toolId/timestamp/durationMs/success): 0
- Dead-letter rows: 0
- POST statuses: {'201': 474}; transactionIds posted: 474, posted more than once: 0
- Bridge final counts: {'dead_letter': 0, 'done': 0, 'pending': 0, 'sent': 474}
- Content canaries in collector output lines: 0

### Missing

- acb7a91f-24e6-5f86-96fd-3e81ad8937cb clean1_lookup end 2026-11-07T22:13:46.076Z: bridge=absent sends=[] exported_ok=False in_file=None  
- fc2b1b41-e237-56bf-9c0a-afb175fc88fa clean1_fetch end 2026-11-07T22:13:46.842Z: bridge=absent sends=[] exported_ok=False in_file=None  
- af0308d8-20e5-5906-aa7b-c49e6df0e025 clean1_lookup end 2026-11-07T22:13:47.468Z: bridge=absent sends=[] exported_ok=False in_file=None  
- d1311738-3967-591c-9440-f117558b9179 clean1_lookup end 2026-11-07T22:13:46.091Z: bridge=absent sends=[] exported_ok=False in_file=None  
- 67119725-ce48-50ce-8f7e-c83960519415 clean1_write end 2026-11-07T22:13:46.396Z: bridge=absent sends=[] exported_ok=False in_file=None  
- 0db06312-8256-5ae5-8c0b-f8db14f30fd1 clean1_lookup end 2026-11-07T22:13:47.152Z: bridge=absent sends=[] exported_ok=False in_file=None  
- a6743183-b611-5604-83a8-a3af33e8e225 clean1_search end 2026-11-07T22:13:47.545Z: bridge=absent sends=[] exported_ok=False in_file=None  

## durationMs

Line items do not return durationMs. It is checked per event against the bridge's outbox body (above) and per tool against analytics tool-latency (average of non-zero durations; Revenium leaves 0 ms out).

## Analytics per tool (comparison only)

startDate 2026-11-07T22:08:23Z endDate 2026-11-07T22:46:24Z

| tool | ledger count | analytics count | ledger success % | analytics success | ledger avg ms (non-zero) | analytics latency |
|---|---|---|---|---|---|---|
| clean1_compute | 84 | 84 | 91.67 | 91.67 | 79.46 | 79.45901639344262 |
| clean1_delegate | 14 | 14 | 100.0 | 100 | 728.57 | 728.5714285714286 |
| clean1_fetch | 93 | 92 | 91.4 | 91.3 | 58.72 | 58.72222222222222 |
| clean1_lookup | 105 | 101 | 90.48 | 91.09 | 76.57 | 77.95945945945945 |
| clean1_search | 107 | 106 | 97.2 | 97.17 | 81.85 | 78.10843373493977 |
| clean1_write | 78 | 77 | 89.74 | 89.61 | 55.38 | 55.6271186440678 |

## Line-item pulls

- {"after_s": 60, "matched": 474, "page_size": 100, "pages": 307, "soak_rows": 474, "soak_rows_in_window": 474, "total_elements": 30661, "total_pages": 307, "unique_rows": 30661}
- {"after_s": 150, "matched": 474, "page_size": 100, "pages": 307, "soak_rows": 474, "soak_rows_in_window": 474, "total_elements": 30661, "total_pages": 307, "unique_rows": 30661}

## Bridge down intervals (chaos)

- 2026-11-07T22:10:06.531Z to 2026-11-07T22:10:09.534Z
- 2026-11-07T22:10:49.611Z to 2026-11-07T22:10:51.613Z
- 2026-11-07T22:11:27.556Z to 2026-11-07T22:11:29.560Z
- 2026-11-07T22:12:06.592Z to 2026-11-07T22:12:51.628Z
- 2026-11-07T22:12:54.743Z to 2026-11-07T22:12:55.744Z
- 2026-11-07T22:14:26.584Z to 2026-11-07T22:14:28.590Z

## Rotations and SIGTERMs

- Collector rotated files (1 MB): 0: []
- Bridge log 'input file rotated; following the new file' lines: 0; 'replaced while the bridge was stopped' lines: 0
- Chaos events deferred because the file was near rotation: []
- SIGTERM: {"backlog": 2, "exit_s": 0.917, "kind": "scheduled_term", "rc": 0}
- SIGTERM: {"backlog": 19, "exit_s": 0.114, "how": "exited on SIGTERM", "outbox_ready": 12, "rc": 0}

## Key hygiene

- {"argv_hits_at_end": 0, "files_scanned": 36, "files_with_key_material": 0, "paths": []}
