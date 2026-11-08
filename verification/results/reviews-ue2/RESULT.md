# Blind reviews, 11/7-11/8 (the five whole-tree findings on 41627b4, then two fix rounds)

Each reviewer was a fresh agent. It got the code and the invariant (every tool call billed exactly once, with the right values) and no earlier conclusions. VERIFICATION.md and verification/ were removed from its copy. Findings scored below 60 were dropped.

## Round 2: the fixes for the whole-tree findings on 41627b4, reviewed at 354ec5e
- **Fix diff 41627b4..354ec5e:** all six fixes closed, and each test fails on revert. New: A (70), the job, org and product lost at a gap for a span that doesn't name its agent; B (70), requeue over-refusing older dead letters; plus three low findings.
- **Whole tree, 354ec5e:** F1 (75), the attribution wait ending during catch-up after a restart; F2 (70), a rejection streak or a 429 shedding a healthy backlog; F3 (65), a migration dropping the requeue refusal; F4 (65), job ids over 128 characters dropped; F5 (80, low impact), unreadable ids skipped silently.

## Round 3: the bridge cut to the core promise, then the kept fixes (0597bbf, reviewed at 92f5425)
**Cut**, with the defects that went with them:
- state-file migrations (B, F3);
- copytruncate and the content fingerprint;
- requeue;
- `once`;
- the outbox cap (F2);
- several flags;
- proxy support;
- the SDK-parity overlay.

**Fixed, test first:** A, F1 (no wait ends while input is unread), F4, F5, status names in any case, version 0.2.0.

- **Fix diff 354ec5e..92f5425:** all six kept fixes closed. No cut left a dangling path. Low findings: the 10 s connect, the ignored proxy, stale text, downtime past 3 rotations. All are in the README's Known limits.
- **Whole tree, 92f5425:** five findings at 60-65, none in the send, retry or catch-up core path. By decision they are stated in the README's Known limits, not fixed:
  - a clock stepped back more than an hour (65);
  - a clock stepped forward during an attribution wait (65);
  - nested `execute_tool` layers such as MCP billed once per layer (60), verified in `tests/test_mcp_nested.py` against the OTel MCP conventions;
  - a dropped connection followed by an endpoint-wide refusal lasting more than a day (60);
  - a state file that isn't SQLite giving a traceback (80, crash only).
