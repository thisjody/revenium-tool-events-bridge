# Blind whole-tree review: revenium-tool-events-bridge @ fe5b36b

Scope: `src/`, `pyproject.toml`, `collector/` and `tests/`, read from `git archive fe5b36b` (untracked files ignored). I did not read `verification/results/reviews*/`, `docs/evals/` or any earlier review. I ran nothing: this is a read-only review (Read, Grep, git show/diff only).

Runtime check: `git diff --stat 0597bbf fe5b36b -- src/ pyproject.toml collector/` is empty, so VERIFICATION.md's claim that the runtime is 0597bbf's holds.

## Bottom line

**I found no new path that bills an event twice.** The one in-code double-billing path I traced, an in-send reconnect resend answered by 3xx/401/403/404 and then `unmark_attempted` (bridge.py:395-403, sender.py:189-197, store.py:270-274), is already documented at README.md:189. The other double-billing exposures (clock stepped back by more than an hour, duplicates after 30 days, a fresh state file over old input, MCP double layers) are also documented.

I found two NEW loss-or-claim issues. Neither loses a bill silently: both events end up dead-lettered, logged and visible in `status`. Both are places where the README says or implies something the code doesn't do. I also found one test-strength gap in the 12/27 test file.

## Findings

### 1. A forward clock step of 23 hours or more dead-letters every event that is retrying, but the README says a forward step loses nothing. NEW. Confidence 60.

- Code: store.py:314-319 (`expire_retries`), called from bridge.py:265 (tick) and bridge.py:328 (flush start). Both compare `first_attempt` with `clock() - 23h` on the wall clock.
- README.md:188 (the "A host clock stepped forward while tools wait for their agent" limit) ends with "Nothing is billed twice or lost; those line items just lack attribution."
- Scenario:
  1. Event E gets a 503 at wall time T, so `first_attempt` is T.
  2. The host clock then steps forward 23 hours or more. Example: a host with no RTC boots with a stale clock and NTP steps it forward, or a clock is corrected forward.
  3. The next `tick()` dead-letters E with reason `retry_window_expired`, although almost no real time has passed and Revenium may never have stored E.
  4. E is never billed. Dead letters can't be requeued (README.md:159).
- The double-billing guard is correct here. The bill is lost, and the README states the opposite. The "Not covered" list in VERIFICATION.md only mentions forward steps longer than the attribution wait.
- Fix: in the doc, add this to the clock-step limit. In the code (optional), use a monotonic clock for the window within one process lifetime.

### 2. An endpoint-wide refusal (3xx/401/403/404) doesn't hold the retry window for events that are already retrying, so a long refusal dead-letters them. NEW, as a doc gap. Confidence 55.

- Code:
  - bridge.py:395-403: HALT un-marks only an event whose first attempt this was (`marked`).
  - store.py:236-242: `ready()` orders `next_attempt=0` events first, so with a backlog the HALT almost always lands on a never-tried event.
  - store.py:314-319: `expire_retries` keeps running through the pause.
- Scenario:
  1. Event E gets a 503 at T0, so its window starts.
  2. Minutes later the key is revoked or rotated wrongly, and every POST gets 401. The outbox is "kept" (README.md:138) and "nothing is sent until it is fixed" (README.md:25).
  3. If the refusal lasts more than 23 hours from T0, E is dead-lettered as `retry_window_expired` and never billed.
- README.md:149 says an event that "waited a day behind a refused key ... still gets its full 23 hours". That is true only for events not yet tried. README.md:189 ("Fix a wrong key or address within a day") covers the double-count direction, not this loss.
- It isn't silent (log.error plus status). It is the same mechanism as the documented ">23h outage" limit (README.md:190), but that limit is worded as "Revenium stays unreachable", not as a refused key.
- Fix: one sentence in README.md:190 or README.md:191.

### 3. `test_an_event_retried_all_day_is_not_billed_twice` bounds the window only from above, but its docstring and commit (f0a3093, "the retry window is pinned at 23 hours") say it pins the window. NEW, test strength. Confidence 60.

- tests/test_mutation_rown_1227.py:99: `assert dead["deadAt"] <= first_post + 23 * HOUR + 60`. There is no lower bound.
- Any mutant that expires early passes every assertion in this test (billed once, reason `retry_window_expired`, deadAt under the bound). Examples:
  - `RETRY_WINDOW_SECONDS = 3600` or `0`;
  - the window measured from `created` rather than `first_attempt`. Here `created == first_attempt == 1000`, so this mutant is indistinguishable in this test.
- The suite as a whole is covered: test_double_billing.py:247-255 (22.5h after the first POST is not expired) and test_double_billing.py:240-245 (first POST a day after queueing) catch those mutants. So this is a gap in what the file claims, not in the suite.
- Fix: add a check, for example `assert dead["deadAt"] >= first_post + 23 * HOUR`. With step=60 it is exact, `first_post + 82860`, so it can be pinned with `==`.

## The two tests asked about

**tests/test_mutation_rown_1227.py**
- `test_a_retry_does_not_move_the_start_of_the_retry_window`: pins m02 at the store level. It checks that `mark_attempted` returns True then False, and that `first_attempt` stays 100 across `schedule_retry`. That catches both "mark_attempted without `AND next_attempt=0`" and "schedule_retry rewrites first_attempt". It is deterministic.
- `test_an_event_retried_all_day_is_not_billed_twice`: under m02 the window never closes. At 24h+60 the fake has forgotten the key (strict `>` TTL, stored at 1000), the 503s stop, and the next retry, within 300 s, is stored again, so billed shows `[2]`. It can't pass for the wrong reason with respect to m02. Weakness: see finding 3.
- `test_a_pruned_dead_key_is_not_queued_again`: pins m04 at the store level. It is deterministic.
- `test_a_late_duplicate_of_a_dead_lettered_event_is_not_billed_again`: dead at about 23h10m, outbox pruned on the first 600 s step after 24h. Under m04 the re-read span would be enqueued and sent after the fake forgot the key, so billed `[2]`. The offset, pending and done asserts rule out "the line was never read" as a false pass.
- Timing: these tests use the controlled `clock`. `pace_clock` is real, but with `max_rps=0` and one event per flush, the 5 s budget never binds. HTTP to the loopback fake has a 5 s timeout. A slow host turning a request into a timeout gives RETRY, which these tests already treat like a 503. So they are not timing-dependent.

**tests/test_hardening.py::test_the_ancestor_walk_is_capped (lines 24-40)**
- What it pins. With a cap of 64, tools 1..64 reach `root_agent` and tools 65..300 don't. That gives `{"root_agent": 64, None: 236}`.
  - An off-by-one (`<=`, which allows 65) or a removed cap changes the Counter, and the test fails.
  - The lookup count is about 17,184, under the bound of 19,200. Uncapped it would be 45,150, as the comment says.
  - It pins what it claims.
- Not timing-dependent after the fix. `flush_all` drains every slice, and RecordingSender never pauses.
  - It still sleeps for real, about 3 s, because it uses the default `max_rps=100` with `time.sleep`.
  - Passing `Config(max_rps=0)` would remove that sleep, and the assertions would still use `Config().max_ancestors`.
- Below threshold, noted only: the expected values read `Config().max_ancestors`. A mutant that changes the default itself (for example 64 to 1) passes, because the expected Counter follows it. The test pins that the walk obeys the cap, not that the cap is 64.

## Areas checked with nothing to report

- **Crash consistency around the POST:**
  - `mark_attempted` is autocommitted (isolation_level=None, WAL, synchronous=FULL) before the POST.
  - `_no_open_transaction` guards flush and tick.
  - `mark_sent`, `schedule_retry` and dead-letter writes happen after the answer.
  - A crash in between resends the same key and body inside the window, and the window is dated from before the POST, which is the conservative direction.
- **Ingest atomicity:** spans, pending rows, enqueue, set_aside and the offset are in one transaction. The rollback re-raises, and the loop re-seeks to the stored offset.
- **Dedupe:** `INSERT OR IGNORE` on pending and outbox, plus the `done` guard on enqueue. A 409 mismatch counts as SENT. A re-attributed replay can't add a second key.
- **Error classification:** matches the README table (sender.py:118-131).
  - The 1xx path drops the connection.
  - The reconnect resend happens only on a reused connection, for pre-answer errors.
  - Retry-After is capped and NaN-safe.
- **Secrets:**
  - The API key appears only in a header.
  - `__repr__` hides it, and logs carry only the event key, status, sanitized code and exception class names.
  - Bodies are allow-listed at build time and checked again before send (`invalid` and `off_allow_list`).
- **State file:** created with O_NOFOLLOW and mode 0600. Any foreign layout is refused before WAL or table creation, and table creation is a single transaction.
- **Rotation and truncation:** the behaviour matches README.md:90 and README.md:197, including the inode-reuse and stopped-bridge cases.
