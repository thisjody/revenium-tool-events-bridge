# Revenium tool-events bridge load test load6 (578a981): correctness PASS

Bridge commit 578a981, `tail` mode, defaults (sends paced at 100/s, sequential), `--max-wait-seconds 120`, collector rotation 100 MB (the repo recipe), against https://api.revenium.ai. Window (span end times): 2026-11-08T00:58:00.487Z to 2026-11-08T01:07:06.770Z. Tool prefix `load6_`.

## 1. Throughput by step

Offered = tool spans the generator emitted per second during the step; delivered = 2xx per second in the same window. Latency is per POST as seen by the bridge (HttpSender.send, includes a fresh TCP+TLS connection only when the kept-alive one is gone). Backlog = emitted minus 2xx'd, sampled every 2 s. Overhead = bridge time between one POST returning and the next starting (median).

| step | secs | offered/s | delivered/s | POST p50 / p95 / p99 / max (ms) | overhead ms | backlog start / end / max | backlog slope /s | drain after (s) | bridge CPU % | bridge RSS MB | load1 max |
|---|---|---|---|---|---|---|---|---|---|---|---|
| s01_5eps | 120 | 5.01 | 4.82 | 68 / 113 / 146 / 229 | 2.4 | 10 / 25 / 29 | 0.10 | 0 | 0.8 | 26 | 0.39 |
| s02_10eps | 120 | 10.02 | 9.63 | 67 / 104 / 119 / 192 | 2.4 | 6 / 46 / 59 | 0.15 | 1 | 1.4 | 27 | 0.45 |
| s03_20eps | 120 | 20.01 | 13.34 | 66 / 107 / 127 / 222 | 2.4 | 23 / 799 / 799 | 6.30 | 38 | 2.1 | 28 | 0.38 |

Whole run: 4654 POSTs, latency p50 66 ms, p95 108 ms, p99 127 ms, max 287 ms; median bridge overhead between POSTs 2.4 ms; collector RSS max 176 MB.

**Ceiling.** In every 10-second interval where the backlog stayed above 50 (the bridge never idle; 20 intervals), delivery was median 13.80/s, p10 12.70/s, p90 14.10/s, max 14.10/s. That is 1 / (POST latency + overhead): sends are sequential, so one bridge instance cannot get near Revenium's 100 requests/s per key.

## 2. SIGTERM under backlog

- 5 events/s for 90 s; bridge stopped 10 s in (idle stop exited in 0.57 s), restarted at 70 s; SIGTERM 4 s after the restart with a backlog of 291: **exited on SIGTERM after 0.06 s** (exit code 0).
- Bridge restarted at once; backlog drained 0 s later.

## 3. Rate limit

- 429 responses in the run: 0. Statuses: {'201': 4654}.
- The steps stop at 20/s and the run is capped at 5900 tool spans, well under Revenium's 100 requests/s per key; the over-limit case is not run.

## 4. Stalls

- POSTs over 2.9 s: 0; over 5 s: 0; over 9 s: 0 of 4654. Time in POSTs over 2.9 s: 0.0% of send time. Mean POST 70 ms.
- Slowest 10 POSTs (s): [0.19, 0.19, 0.2, 0.21, 0.21, 0.22, 0.23, 0.23, 0.28, 0.29]

Planned chaos that never ran (fails the verdict): []

**Upstream loss (app export failed, never reached the collector, never seen by the bridge): 0** []

Bridge commit 578a981. Window (span end times): 2026-11-08T00:58:00.487Z to 2026-11-08T01:07:06.770Z.

## 5. Correctness: one-for-one reconciliation (Revenium line items by transactionId)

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

## 6. Key hygiene

- Supervisor scan of /home/jodyNew/scratch/load6 (full keys everywhere; bare prefixes outside tools/, venv/, bin/, bridge/): {"argv_hits_at_end": 0, "files_scanned": 41, "files_with_key_material": 0, "paths": []}
