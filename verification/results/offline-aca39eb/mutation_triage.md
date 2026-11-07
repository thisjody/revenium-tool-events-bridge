# Survivors on lines changed eda87ab..aca39eb (src/)
27 survivors on changed lines (bridge.py change is a comment: 0 mutants). The text match also flagged trim_spans_11 and trim_dead_letter_11 ("return 0"), but those are in unchanged functions and are excluded.

## Equivalent: SQL keyword/identifier case (SQLite is case-insensitive), 18
store __init___36,37,50,51,53,54; mark_attempted_6,7; unmark_attempted_6,7; _move_to_dead_letter_9,10,12; requeue_20,21,23,24,71 (+ requeue_68/69 on an adjacent unchanged line)

## Equivalent / cosmetic, 3
- otlp _status_code_2: non-Mapping status `return 0` -> `return 1`. status_code is only compared == STATUS_ERROR (otlp:199, events:143); 0 and 1 both read as not-failed.
- requeue_78: next_attempt `else 1` -> `else 2`. Both mean "attempted, due now".
- requeue_32: `first_attempt > 0` -> `> 1`. first_attempt is 0 or a wall-clock epoch; differs only for 0 < t <= 1.

## Boundary, low value, 1
- requeue_62: `now - started > window_seconds` -> `>=` in `fresh`. Differs only at exact float equality.

## Real gaps a test should catch: 5 mutants, 4 gaps
- requeue_61 (store.py:450): `fresh = not maybe_landed or (force and now - started > window_seconds)` -> `now + started`. With real clocks, every --force requeue becomes "fresh": created=now, next_attempt=0, first_attempt=0, so a maybe-landed event forced INSIDE its window loses its window history. If it fails transiently again, its retry window restarts at the next POST and can run past Revenium's 24 h from the original first POST, so it can bill twice. That contradicts the docstring ("force changes nothing for an event still inside its window"). No test asserts that a forced in-window requeue keeps first_attempt and next_attempt>0.
- requeue_74 (store.py:454): `now if fresh else created` -> always `now`. A maybe-landed in-window requeue gets created=now. Harmless while first_attempt>0, but for a legacy row (first_attempt=0, a state file from before this change) _WINDOW_START falls back to created=now, which extends the window, so it can double-bill. The legacy-row requeue path is untested.
- requeue_73 (store.py:454): `now if fresh else created` -> always `created`. A fresh requeue keeps its old created: it is sent ahead in order, trimmed first under the outbox cap, and its `done` key is pruned 30 days from the ORIGINAL queue time (a shorter late-duplicate guard). Retention and order, not a direct double bill.
- requeue_79 / requeue_81 (store.py:455): fresh rows keep a stale first_attempt (79) or get 1 (81) instead of 0. mark_attempted overwrites it on the first POST, so this matters only if the row is dead-lettered again before any POST (e.g. trimmed): a later requeue then dates its window from the stale value and refuses conservatively (no double bill). The invariant "first_attempt is 0 whenever next_attempt is" (mark_attempted docstring) is not asserted by any test. Counted as one gap.
