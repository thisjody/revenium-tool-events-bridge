# Verification

What has been run against this bridge, and what it showed.

## The invariant
Each tool span is billed exactly once: no misses and no doubles, across crashes, restarts, clock steps, collector file rotation, outages and late duplicates past Revenium's 24h idempotency window.

## Status of this commit

Each check names the commit it ran on. **This commit changes `src/` relative to d01cdfc**, so the runtime checks on d01cdfc below do not carry over to it until they are rerun:
- `otlp.py` reads a span status written as an enum name (`STATUS_CODE_ERROR`, as protobuf->JSON converters write it), so a failed tool span is no longer billed as `success: true`;
- `store.py` dates the retry window, and requeue's refusal, from an event's first POST that could have reached Revenium, not from when it was queued, so an event that waited behind a refused key or a backlog is no longer dead-lettered after one transient failure. The state file gains a `first_attempt` column in `outbox` and `dead_letter`; rows written before it fall back to `created`.

- **On this commit:** the suite (see the count under What ran), the property test for 200 runs of 60 steps (clean), and the docs check.
- **On d01cdfc (earlier runtime code; rerun pending on this commit):**
  - the property test (2,000 runs × 60 steps, clean);
  - a live load run: 4,654 tool spans, every one billed exactly once;
  - mutation testing: 2,964 mutants in 6 parallel sandboxes, 77.4% killed, no bugs. The meaningful survivors became tests in this commit (the proxy path's results, the backoff reset, SIGTERM stopping `once`, two sender edge cases), each checked against the mutant it targets.
  - blind code review: 7 rounds on the fixes; the last found nothing at confidence ≥80 that loses or double-bills.
- **Pending:**
  - **A 3-hour chaos soak with file rotation.** The first run on d01cdfc stopped at 1 h 40 m when the soak harness itself crashed; the bridge did not fail. Before that it covered 7 of 10 chaos events (5 SIGKILLs, a SIGKILL mid-send, a SIGTERM) and 2 rotations: 2,769 tool spans, each sent once and accepted (201), none sent twice. Not yet run on this code: the 10-minute outage, the collector restart and the reconcile against Revenium line items. A rerun is in progress.
  - **A Claude Security plugin scan.**

## History of the exactly-once guarantee
The first published version (9e5eaf6, 11/4) had double-billing paths: restarts after a crash, clock steps, and late duplicates past the 24h idempotency window. They were found by the property test and review on 11/5–11/6 and closed in c42a708 and 41e314d. The 11/6 load work then fixed a reading stall and a slow stop under backlog (61c21bf, d01cdfc). Every fix has a test that fails without it. Run a commit before 41e314d only to see what changed.

## What ran
- **Unit and regression suite:** 352 tests, plus one marking the documented rotation limit (4 more run with the Revenium SDK: `uv run --extra test --with revenium-python-sdk --with respx python -m pytest -q`, 356 pass. Run as plain `pytest`, the SDK overlay is not visible and they skip). The fake Revenium models key expiry, replay and the 24h window, so the double-billing tests can fail.
- **The README from a clean clone** (macOS, Python 3.11, 2026-11-07): `pip install .`, `once --dry-run` on the ADK fixture (7 events printed), `status`, the missing-key error (exit 2), and both test commands (330 pass; 334 with the SDK), on eda87ab. Linux and Python 3.10, 3.12 and 3.13: pending.
- **Model-based property test** (`tests/test_billed_once_property.py`, Hypothesis stateful): random interleavings of span writes, rotation, truncation, SIGKILL, restart, clock jumps and server faults, checked against a ledger. It found 5 bugs, which are fixed. On this commit: 200 runs of 60 steps each, clean. On d01cdfc (earlier runtime code): 2,000 runs of 60 steps each, clean (about 64k runs were clean on earlier commits).
- **Mutation testing:** 2,513 mutants on an earlier commit (41e314d), then 2,855 on 61c21bf (76.2% killed; sender.py 58% because no test ran the HTTPS or proxy path). The survivors became the tests in `tests/test_gaps_*.py`, including HTTPS with a real TLS handshake, the proxy fallback and the per-address connect timeout.
- **Live soak against real Revenium** (41e314d): 5 hours, 2,127 tool spans. Chaos included 9 SIGKILLs, a SIGTERM, a 10-minute outage and a collector restart. Every span was reconciled against Revenium line items by transactionId: **2,127 billed exactly once, 0 missing, 0 doubles, 0 dead-letter.** Per-tool analytics (count, success rate, latency) matched the ledger.
- **Live load test against real Revenium** (2026-11-06). Rates were stepped up until the bridge fell behind; it also drained a backlog after an outage and was stopped mid-backlog. Every span was reconciled one-for-one by transactionId.
  - **First run** (c0529a1, 4,113 spans): every span billed exactly once, but one bridge sustained only about 2.2 events/s. About 3% of POSTs stalled near 10 s: one address behind `api.revenium.ai` intermittently refused connects, and the bridge opened a new connection for every POST. Load also exposed two bugs. A long backlog stopped the input from being read, so two collector rotations in that time would skip the middle file. SIGTERM was ignored until the backlog was flushed.
  - **Blind review of the fixes** (7 rounds) then found and closed: a failed reopen after rotation stalling reading; an interim 1xx desyncing the kept-alive connection; a transaction left open by a failed write while sending continued (a restart would have resent past 24 h); backoff and the outage pause reset by slicing; `once` exiting 0 with events unsent; the outbox cap dropping a healthy backlog, and its absence while sending was degraded (now a hard ceiling at 10× `--max-outbox`). Each has a test that fails without the fix.
  - **The fixes:** one kept-alive connection with a 3 s per-address connect timeout; a sending pass that hands back every 5 s so the input is read and a stop is noticed; failure streaks and backoff that carry across those slices. Two regressions in the first version of the fixes were found in blind review and fixed. Each fix has a test that fails without it (`tests/test_gaps_load.py`).
  - **Second run** (fixed code, 5,015 spans): every span billed exactly once. About 15 events/s sustained, and 10/s with no backlog. POST p50 60 ms, p99 144 ms, max 393 ms. SIGTERM with a 283-event backlog exited in 0.11 s. Bridge CPU about 2% of a core, 30 MB RSS. The blind-review fixes landed after this run. They change only failure paths (pause, backoff, 1xx, error answers), which this run didn't hit; the full suite and 2,000 property-test runs passed on that code.
- **Security review** (ad-hoc reviewers, on an earlier commit, 9e5eaf6) of input handling, state files and the collector recipe. Its findings are fixed: state DB 0600 + O_NOFOLLOW, line and table caps, strict attribute allow-list. A scan of the current code with the Claude Security plugin is listed under Not covered until it has run.

## Not covered
- **Spans lost before the collector.** The bridge bills what the collector writes. In a soak on eda87ab, a 3-second collector restart lost 7 of 481 tool spans in the app's own OTLP/HTTP exporter (`opentelemetry-exporter-otlp-proto-http` 1.38.0 retries a refused connection once, at once). Those were never billed. The soaks count such spans separately, as upstream loss, and not as bridge misses.
- **Whether Revenium starts its 24-hour idempotency window on a refused request** (3xx, 401, 403, 404). The bridge assumes it doesn't, and starts its own window at the first POST that wasn't refused that way. This is not verified against Revenium.
- **An event held more than about 29 days before its first send.** Its key's 30-day duplicate guard is dated from when it was queued, so a late duplicate could be sent again.
- **Downgrade.** A state file opened by this version can't be opened by an older one.
- **One timing-sensitive test** (`test_an_interim_1xx_answer_does_not_desync_the_connection`) has failed once in a full run under load, on this code and on the code before it, and passed on its own.
- **A scan with the Claude Security plugin** of the current code (pending).
- **Throughput beyond one sender.** Sends are sequential, so one bridge tops out near 15 events/s and Revenium's 100 requests/s per key can't be reached from one instance. 429 and Retry-After handling is tested only against the fake Revenium.
- **Two collector rotations between two reads of the input** (inside one POST, or during one long read of a very large file) would skip the middle file. A test marks this as a known limit; the shipped recipe rotates every 100 MB.
- **A stop during one in-flight POST** waits for that POST, up to its timeouts.
- Multiple bridge instances sharing one input.
