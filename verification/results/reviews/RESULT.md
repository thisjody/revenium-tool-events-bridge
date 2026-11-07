# Blind code reviews, 2026-11-07

Each reviewer was a fresh agent. It was given the code and the promise (billed exactly once, the right values, Revenium's 24-hour window) but not the authors' conclusions. Confidence is 0-100; anything under 60 was dropped.

## eda87ab, the whole bridge
- **Two findings, both reproduced.** They are the two fixes in VERIFICATION.md:
  - `otlp.py:178` read a status enum name as 0 (confidence 65);
  - `store.py:321` dated the retry window from queueing (confidence 80).
- **Also reported, documented, not changed:**
  - dead-letter rows past 100k are trimmed after a very long outage (85);
  - detecting truncation by the last 64 bytes can be fooled under `copytruncate`, which the recipe doesn't use (60).
- **Checked and found correct:** one stable key per span; crash-safe ingest; the attempt marked before the POST; late duplicates; endpoint-wide refusals; the window checked twice; requeue; 409 mismatch; resend on a dropped connection; tool names; timestamps; no content or key leak on the paths read; SIGTERM and `once` exit codes.

## The fix diff, eda87ab..d9d6beb
- **Nothing that double-bills or loses a bill while the new code runs.**
- **Two notes, now in VERIFICATION.md as not covered:**
  - a rollback to the old code fails to start on a migrated state file (95, reproduced);
  - the window reset after a refused request assumes Revenium doesn't start its clock on those (60, not reproducible offline).
- **Reverting each fix hunk turned its tests red:** 4 status tests and 6 window tests.

## The test diff, aca39eb..db25a5e
- Each new test exercises the real `Store.requeue` and reads the real row.
- Each kills its target mutant(s); see ../mutation-kill-db25a5e/.
- No brittleness and no wrong rule at confidence 60 or above.

## The fix author's own notes, not reproduced since
- `test_an_interim_1xx_answer_does_not_desync_the_connection` failed once in a full run under load and passed when re-run on its own (5 times on each). The fix author saw this on both the old and the new code. Listed as not covered.
