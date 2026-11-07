# Revenium tool-events bridge soak soak5r3 (eda87ab): FAIL

Planned chaos that never ran (fails the verdict): []

Bridge commit eda87ab. Window (span end times): 2026-11-07T18:43:13.452Z to 2026-11-07T18:50:13.751Z.

## One-for-one reconciliation (Revenium line items by transactionId)

- Tool spans the generator wrote (ledger): **481**
- Exported OK to the collector: 474; export failed: 7
- Found in collector output files: 474
- **Billed exactly once, right toolId and timestamp: 474**
- Missing: 7
- Billed twice: 0
- Value mismatches: 0
- Extras (soak5r3_ rows in window not in the ledger): 0
- Bridge-side body mismatches vs ledger (toolId/timestamp/durationMs/success): 0
- Dead-letter rows: 0
- POST statuses: {'201': 474}; transactionIds posted: 474, posted more than once: 0
- Bridge final counts: {'dead_letter': 0, 'done': 0, 'pending': 0, 'sent': 474}
- Content canaries in collector output lines: 0

### Missing

- 93a98e32-fae3-5da6-8bf6-dcc9380c1421 soak5r3_lookup end 2026-11-07T18:47:35.625Z: bridge=absent sends=[] exported_ok=False in_file=None  
- 58e1ec9d-3cbb-55a4-8d1c-bddf3d598fba soak5r3_fetch end 2026-11-07T18:47:36.391Z: bridge=absent sends=[] exported_ok=False in_file=None  
- a714685e-9a38-5b4b-acf3-d341d3773410 soak5r3_lookup end 2026-11-07T18:47:37.017Z: bridge=absent sends=[] exported_ok=False in_file=None  
- edf31986-0f00-5ba5-afa4-d1a6357caa56 soak5r3_lookup end 2026-11-07T18:47:35.641Z: bridge=absent sends=[] exported_ok=False in_file=None  
- 20a0c920-a8c6-5b46-82f2-3b6cf666ba7b soak5r3_write end 2026-11-07T18:47:35.945Z: bridge=absent sends=[] exported_ok=False in_file=None  
- 004a8c5b-e4c9-549d-81e5-d66630124dd8 soak5r3_lookup end 2026-11-07T18:47:36.701Z: bridge=absent sends=[] exported_ok=False in_file=None  
- 6b137aa4-abdb-5c99-9092-0b8c0b321d5e soak5r3_search end 2026-11-07T18:47:37.095Z: bridge=absent sends=[] exported_ok=False in_file=None  

## durationMs

Line items do not return durationMs. It is checked per event against the bridge's outbox body (above) and per tool against analytics tool-latency (average of non-zero durations; Revenium leaves 0 ms out).

## Analytics per tool (comparison only)

startDate 2026-11-07T18:42:13Z endDate 2026-11-07T19:20:13Z

| tool | ledger count | analytics count | ledger success % | analytics success | ledger avg ms (non-zero) | analytics latency |
|---|---|---|---|---|---|---|
| soak5r3_compute | 84 | 84 | 91.67 | 91.67 | 79.46 | 79.45901639344262 |
| soak5r3_delegate | 14 | 14 | 100.0 | 100 | 728.57 | 728.5714285714286 |
| soak5r3_fetch | 93 | 92 | 91.4 | 91.3 | 58.72 | 58.72222222222222 |
| soak5r3_lookup | 105 | 101 | 90.48 | 91.09 | 76.57 | 77.95945945945945 |
| soak5r3_search | 107 | 106 | 97.2 | 97.17 | 81.85 | 78.10843373493977 |
| soak5r3_write | 78 | 77 | 89.74 | 89.61 | 55.38 | 55.6271186440678 |

## Line-item pulls

- {"after_s": 60, "matched": 474, "page_size": 100, "pages": 206, "soak_rows": 474, "soak_rows_in_window": 474, "total_elements": 20597, "total_pages": 206, "unique_rows": 20597}
- {"after_s": 150, "matched": 474, "page_size": 100, "pages": 206, "soak_rows": 474, "soak_rows_in_window": 474, "total_elements": 20597, "total_pages": 206, "unique_rows": 20597}

## Bridge down intervals (chaos)

- 2026-11-07T18:43:56.104Z to 2026-11-07T18:43:59.107Z
- 2026-11-07T18:44:38.851Z to 2026-11-07T18:44:40.853Z
- 2026-11-07T18:45:17.294Z to 2026-11-07T18:45:19.298Z
- 2026-11-07T18:45:56.327Z to 2026-11-07T18:46:41.360Z
- 2026-11-07T18:46:44.425Z to 2026-11-07T18:46:45.426Z
- 2026-11-07T18:48:16.261Z to 2026-11-07T18:48:18.267Z

## Rotations and SIGTERMs (soak 4)

- Collector rotated files (1 MB): 0: []
- Bridge log 'input file rotated; following the new file' lines: 0; 'replaced while the bridge was stopped' lines: 0
- Chaos events deferred because the file was near rotation: []
- SIGTERM: {"backlog": 2, "exit_s": 1.167, "kind": "scheduled_term", "rc": 0}
- SIGTERM: {"backlog": 17, "exit_s": 0.064, "how": "exited on SIGTERM", "outbox_ready": 13, "rc": 0}

## Key hygiene

- {"argv_hits_at_end": 0, "files_scanned": 20, "files_with_key_material": 0, "paths": []}
