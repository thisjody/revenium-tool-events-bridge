# Verification

What has been run against this bridge, and what it showed.

## The invariant
Each tool span is billed exactly once: no misses and no doubles, across crashes, restarts, clock steps, collector file rotation, outages and late duplicates past Revenium's 24h idempotency window.

## What ran
- **Unit and regression suite:** 282 tests (286 with the Revenium SDK installed). The fake Revenium models key expiry, replay and the 24h window, so the double-billing tests can fail.
- **Model-based property test** (`tests/test_billed_once_property.py`, Hypothesis stateful): random interleavings of span writes, rotation, truncation, SIGKILL, restart, clock jumps and server faults, checked against a ledger. It found 5 bugs, which are fixed. About 64k runs have been clean since.
- **Mutation testing:** 2,513 mutants. The survivors became the tests in `tests/test_gaps_*.py`.
- **Live soak against real Revenium:** 5 hours, 2,127 tool spans. Chaos included 9 SIGKILLs, a SIGTERM, a 10-minute outage and a collector restart. Every span was reconciled against Revenium line items by transactionId: **2,127 billed exactly once, 0 missing, 0 doubles, 0 dead-letter.** Per-tool analytics (count, success rate, latency) matched the ledger.
- **Security review** of input handling, state files and the collector recipe. Findings are fixed: state DB 0600 + O_NOFOLLOW, line and table caps, strict attribute allow-list.

## Not covered
- Multiple bridge instances sharing one input.
- Revenium rate-limit cooldown under sustained 4xx (handled in code; not exercised live).
