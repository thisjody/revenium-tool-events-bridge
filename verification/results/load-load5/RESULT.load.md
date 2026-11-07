# Revenium tool-events bridge load test (d9d6beb, load5_, concurrent with soak5a-c): correctness PASS

Bridge commit d9d6beb (main), Python 3.11, `tail` mode, defaults (`--max-rps 100`, sequential sends), `--max-wait-seconds 120`, collector rotation 100 MB (the repo recipe). Box specter-lid (8 vCPU, 30 GB, us-central1-a) against https://api.revenium.ai. Window (span end times): 2026-11-07T19:06:04.929Z to 2026-11-07T19:15:04.585Z. Tool prefix `load5_`.

## 1. Throughput by step

Offered = tool spans the generator emitted per second during the step; delivered = 2xx per second in the same window. Latency is per POST as seen by the bridge (HttpSender.send, includes a fresh TCP+TLS connection only when the kept-alive one is gone). Backlog = emitted minus 2xx'd, sampled every 2 s. Overhead = bridge time between one POST returning and the next starting (median).

| step | secs | offered/s | delivered/s | POST p50 / p95 / p99 / max (ms) | overhead ms | backlog start / end / max | backlog slope /s | drain after (s) | bridge CPU % | bridge RSS MB | load1 max |
|---|---|---|---|---|---|---|---|---|---|---|---|
| s01_5eps | 120 | 5.01 | 4.82 | 64 / 105 / 122 / 249 | 2.4 | 10 / 23 / 30 | 0.11 | 0 | 1.0 | 26 | 4.28 |
| s02_10eps | 120 | 10.02 | 9.63 | 63 / 108 / 122 / 268 | 2.5 | 6 / 42 / 56 | 0.10 | 1 | 1.9 | 28 | 4.88 |
| s03_20eps | 120 | 20.01 | 13.70 | 63 / 106 / 123 / 210 | 2.7 | 25 / 755 / 755 | 5.97 | 31 | 3.1 | 28 | 6.02 |

Whole run: 4654 POSTs, latency p50 63 ms, p95 106 ms, p99 120 ms, max 293 ms; median bridge overhead between POSTs 2.7 ms; collector RSS max 179 MB.

**Ceiling.** In every 10-second interval where the backlog stayed above 50 (the bridge never idle; 19 intervals), delivery was median 14.20/s, p10 11.80/s, p90 15.00/s, max 15.00/s. That is 1 / (POST latency + overhead): sends are sequential, so one bridge instance cannot get near Revenium's 100 requests/s per key.

## 2. SIGTERM under backlog

- 5 events/s for 90 s; bridge stopped 10 s in (idle stop exited in 0.72 s), restarted at 70 s; SIGTERM 4 s after the restart with a backlog of 286: **exited on SIGTERM after 0.06 s** (exit code 0).
- Bridge restarted at once; backlog drained 1 s later.

## 3. Rate limit

- 429 responses in the run: 0. Statuses: {'201': 4654}.
- The over-limit step was not run: the cap for this re-test is 6,000 events and the steps stop at 20/s, well under Revenium's 100 requests/s per key.

## 4. Stalls

- POSTs over 2.9 s: 0; over 5 s: 0; over 9 s: 0 of 4654. Time in POSTs over 2.9 s: 0.0% of send time. Mean POST 67 ms. (c0529a1: 123 of 4113 over 5 s, 61% of send time, mean 463 ms; pre-review fix tree: 0 of 5015, mean 65 ms.)
- Slowest 10 POSTs (s): [0.21, 0.21, 0.23, 0.25, 0.25, 0.25, 0.25, 0.26, 0.27, 0.29]

Bridge commit d9d6beb. Window (span end times): 2026-11-07T19:06:04.929Z to 2026-11-07T19:15:04.585Z.

## 5. Correctness: one-for-one reconciliation (Revenium line items by transactionId)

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

## 6. Key hygiene

- Supervisor scan of ~/load5 (venv/bin/bridge excluded): {"argv_hits_at_end": 0, "files_scanned": 26, "files_with_key_material": 3, "paths": ["~/load5/tools/__pycache__/recon.cpython-311.pyc", "~/load5/tools/load_supervisor.py", "~/load5/tools/recon.py"]}
- Final grep (`grep -rlE "rev_[mr]k_[A-Za-z0-9]{20,}" ~/load ~/load2 ~/load3 ~/load5 ~/soak ~/soak3 ~/soak4 --exclude-dir=venv --exclude-dir=bin --exclude-dir=bridge | wc -l`): @KEYGREP@
