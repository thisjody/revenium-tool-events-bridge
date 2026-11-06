# Verification

What has been run against this bridge, and what it showed.

## The invariant
Each tool span is billed exactly once: no misses and no doubles, across crashes, restarts, clock steps, collector file rotation, outages and late duplicates past Revenium's 24h idempotency window.

## What ran
- **Unit and regression suite:** 292 tests, plus one marking the documented rotation limit (one more runs with the Revenium SDK installed). The fake Revenium models key expiry, replay and the 24h window, so the double-billing tests can fail.
- **Model-based property test** (`tests/test_billed_once_property.py`, Hypothesis stateful): random interleavings of span writes, rotation, truncation, SIGKILL, restart, clock jumps and server faults, checked against a ledger. It found 5 bugs, which are fixed. About 64k runs have been clean since.
- **Mutation testing:** 2,513 mutants. The survivors became the tests in `tests/test_gaps_*.py`.
- **Live soak against real Revenium:** 5 hours, 2,127 tool spans. Chaos included 9 SIGKILLs, a SIGTERM, a 10-minute outage and a collector restart. Every span was reconciled against Revenium line items by transactionId: **2,127 billed exactly once, 0 missing, 0 doubles, 0 dead-letter.** Per-tool analytics (count, success rate, latency) matched the ledger.
- **Live load test against real Revenium** (2026-11-06). Rates were stepped up until the bridge fell behind; it also drained a backlog after an outage and was stopped mid-backlog. Every span was reconciled one-for-one by transactionId.
  - **First run** (c0529a1, 4,113 spans): every span billed exactly once, but one bridge sustained only about 2.2 events/s. About 3% of POSTs stalled near 10 s: one address behind `api.revenium.ai` intermittently refused connects, and the bridge opened a new connection for every POST. Load also exposed two bugs. A long backlog stopped the input from being read, so two collector rotations in that time would skip the middle file. SIGTERM was ignored until the backlog was flushed.
  - **The fixes:** one kept-alive connection with a 3 s per-address connect timeout; a sending pass that hands back every 5 s so the input is read and a stop is noticed; failure streaks and backoff that carry across those slices. Two regressions in the first version of the fixes were found in blind review and fixed. Each fix has a test that fails without it (`tests/test_gaps_load.py`).
  - **Second run** (fixed code, 5,015 spans): every span billed exactly once. About 15 events/s sustained, and 10/s with no backlog. POST p50 60 ms, p99 144 ms, max 393 ms. SIGTERM with a 283-event backlog exited in 0.11 s. Bridge CPU about 2% of a core, 30 MB RSS. The blind-review fixes landed after this run. They change only failure paths (pause, backoff, 1xx, error answers), which this run didn't hit; the full suite and 2,000 property-test runs pass on the final code.
- **Security review** of input handling, state files and the collector recipe. Findings are fixed: state DB 0600 + O_NOFOLLOW, line and table caps, strict attribute allow-list.

## Not covered
- **Throughput beyond one sender.** Sends are sequential, so one bridge tops out near 15 events/s and Revenium's 100 requests/s per key can't be reached from one instance. 429 and Retry-After handling is tested only against the fake Revenium.
- **Two collector rotations inside a single POST** would skip the middle file. A test marks this as a known limit; the shipped recipe rotates every 100 MB.
- **A stop during one in-flight POST** waits for that POST, up to its timeouts.
- Multiple bridge instances sharing one input.
