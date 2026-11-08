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

## Whole-tree blind review of f7da8b6 (11/8)

A fresh reviewer, given the code, the invariant and the attack list, and none of our conclusions, read the whole tree at f7da8b6. The runtime (`src/`, `pyproject.toml`, `collector/`) is byte-identical to 0597bbf. Verdict: no path bills an event twice. Findings, and what we did with each:

1. **An outage longer than 23 hours loses events** (80). A refused or unresolved connect counts as a first POST attempt and starts the 23-hour retry window. Confirmed by reading `bridge.py` (`mark_attempted` before the send) and `sender.py` (a connect error returns RETRY). Now a Known limit. README lines that said the window starts at a POST "that could have reached Revenium" and that "no queued event is dropped" in an outage are corrected.
2. **`{"stringValue": null}` is read as the text `None`** (70). Known limit, under inputs the collector doesn't write.
3. **The committed VERIFICATION.md described older code** (90). It was the 0.1.x file, still committed at f7da8b6. It's replaced by the rewrite in this commit.
4. **A migrated 0.1.x state file could open as current** (55). Doesn't hold: every 0.1.x `dead_letter` table has `body` and `first_attempt` columns, and 0.2.0's has neither, so `_check_layout` refuses it.
5. **One malformed attribute drops its whole export line** (60). Known limit, under inputs the collector doesn't write.
6. **Unpadded or URL-safe base64 ids are skipped** (55). Known limit. The collector writes hex.
7. **A free-text `gen_ai.tool.name` falls back to the span name** (50). Confirmed. The README now says so.
8. **SIGTERM isn't seen during a long input read** (55). No bill is lost or doubled. The README now says so.

Six findings under 50 were dropped by the reviewer: missing input counts as caught up; an invalid job id on a nearer span hides a valid one; an unreadable 409 body is treated as rejected; a byte-dripping server can outlast the 10-second bound; a forward clock step of more than 30 days erases the duplicate guard; two bridges on one state file. The last one was already listed as not covered.
