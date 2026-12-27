# Hand-planted mutants on the billing path, 2026-12-27

Runtime under test: a3be530 (runtime-identical to 0597bbf: `git diff --quiet 0597bbf a3be530 -- src/ pyproject.toml collector/`). Run on a Linux host, Python 3.11.2, one fresh copy of the tree per mutant, the default suite per mutant with `-x`: each run stops at its first failing test, so a killed mutant's counts are partial.

## What ran

18 mutants, one exact-string change each ([mutants.py](mutants.py)), plus a control with no change. Results, one line per mutant: [results.txt](results.txt).

- Control: 356 passed, 1 xfailed.
- **13 killed** by the default suite: m01, m05, m06, m07, m08, m10, m11, m12, m13, m14, m15, m17, m18.
- **5 survived:** m02, m03, m04, m09, m16.

## The survivors

- **m02: `mark_attempted` sets `first_attempt` on every POST, not only the first.** The retry window would restart at each retry, so an event whose first POST landed unseen could be retried past Revenium's 24 hours and stored twice. The code is correct; nothing tested it.
- **m04: `prune_outbox` keeps only sent keys in `done`, not dead-lettered ones.** A late duplicate of a dead-lettered event whose POST may have landed would be queued and sent again. The code is correct; nothing tested it.
- m03: a crash-cut POST counted as 0 attempts in its dead-letter row. Bookkeeping only (the count an operator sees), no bill. No test added.
- m09: `Retry-After` without its one-hour cap in the sender. Equivalent end to end: the flush clamps again with the same constant.
- m16: the event body encoded without `sort_keys`. Equivalent in practice: the body is built with keys in a fixed order.

m02, m03 and m04 also survived the property test run alone at 300 examples (the "property test alone" lines of [results.txt](results.txt)).

## Tests added

`tests/test_mutation_rown_1227.py`, four tests: two at the store (the window's start never moves; a pruned dead key isn't queued again) and two end to end against the fake Revenium that forgets a key after 24 hours (a first POST lands unseen, then 503s; the event must not be billed twice).

| | Control | m02 | m04 | 24.5-hour window | m03 |
|---|---|---|---|---|---|
| New tests | 4 passed | 3 failed, one of them `billed == [2]` | 2 failed, one of them `billed == [2]` | 2 failed, one of them `billed == [2]` | 4 passed |

Under each of m02, m04 and a retry window planted at 24.5 hours, an end-to-end test shows the event billed twice. The retry-window test steps the clock a minute at a time, lets Revenium recover just after it forgets the key, and checks the event was dead-lettered as `retry_window_expired` no later than 23 hours after its first POST. The late-duplicate test also checks the duplicate line was read and the key is still in `done`. The whole suite with the new file: 360 passed, 1 xfailed.

Two blind whole-tree reviews of the tree with these tests (e1c6981 and fe5b36b, [reviews-1227](../reviews-1227/)) found no path that bills an event twice. Their findings on the code are in the README, in Known limits (a wrong address answered with another 4xx, a local failure that never clears, a collector killed mid-line, an old state file moved aside, `status` against a busy state file) or where the README describes that behaviour (dropped spans show only in the log; a forward clock step or a long refusal dead-letters events already retrying). One is not in the README: `flush()`'s docstring says it never raises, but a SQLite error does propagate; `tail` catches it, so no bill is affected. Their findings on the new tests were fixed except one: the retry-window test checks the dead-letter time only from above; `test_the_window_runs_from_the_first_post_after_a_refused_key` in `tests/test_double_billing.py` checks an event is still retried 22.5 hours after its first POST.

## Not done

- No test for m03 (bookkeeping, no bill).
- No code removed. A read of `src/` for code that could go found about 3.4% (61 of 1,813 lines) removable without a change in behaviour, mostly one transaction helper for eight hand-written begin/commit/rollback sites. None of it was taken.
