# Independent check of the 7 missing spans in soak5r3 (eda87ab), 2026-11-07

The reviewer was asked only where each missing span was lost, and was given the raw files: the generator ledger, run.log, collector.log and output files, the bridge state DB, and the bridge's per-POST log. It was not given anyone's explanation.

- **Where the 7 went:** all 7 were in two OTLP export batches that failed with `ConnectionError`, at 18:47:36.541 and 18:47:37.544 UTC.
- **The collector's down window:** collector.log shows shutdown complete at 18:47:36.213 and ready again at 18:47:38.860. The exports either side succeeded (18:47:35.538 before, 18:47:39.547 after).
- **Nothing downstream:** none of the 7 span ids or transaction ids is in any collector output file, in any bridge table, or in the bridge's POST log.
- **The match:** the failed-export set equals the missing set, 7 = 7. No span had more than one export attempt; a failed export was final.
- **Confidence:** over 95%.
- **The root cause:** the exporter, `opentelemetry-exporter-otlp-proto-http` 1.38.0 with defaults, retries a `ConnectionError` once, at once, then drops the batch. Backoff applies only to 429/502/503/504. That's from its source (`trace_exporter/__init__.py`, `_export` and `export`).
- **Raw run:** ../soak-soak5r3/ (RESULT.md and run.log). The run used the harness as it was then, which counted these as bridge misses and so FAILED it.
