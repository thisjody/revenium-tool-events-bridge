# Mutation survivors on lines changed 41627b4..92f5425 (src/)

Run rteb-mut-92f5425 (specter-lid, Discobox, mutmut 3.8.1, 3 shards): 2,474 mutants, 1,921 killed, 546 survived, 6 timeouts, 1 no tests.

Each non-killed mutant was mapped to its line in 92f5425 by matching its `mutmut show` hunk against the file (the hunk alone, or the removed lines inside the mutated function when a re-indented docstring breaks the match). All 553 non-killed mutants mapped to exactly one place. A mutant counts as changed-line when any line it alters is on the + side of `git diff -U0 41627b4 92f5425 -- src/`.

On changed lines: **154 survivors and 6 timeouts.** The other 392 survivors and the 1 no-tests mutant are on unchanged lines (last section).

| class | count |
|---|---|
| equivalent | 19 |
| boundary-only | 2 |
| real gap, could change billing (test added) | 15 |
| real gap, wrong value or API-only, no billing change (test added, each one is cheap) | 18 |
| real gap, text only: log lines, help, error messages, User-Agent, status-line key order (no test) | 100 |
| timeout (the test hangs instead of returning: detected) | 6 |

## Equivalent, 19
- SQL keyword or identifier case, 10 (SQLite is case-insensitive; the string literals `'sent'`, `'dead'`, `'table'` are untouched): store `_layout_5`, `_move_to_dead_letter_9,10,12,13`, `expire_retries_12,13`, `expire_one_12,13`, `prune_outbox_3`.
- None for False, 2: bridge `_resolve_2` (`waited=None`), `process_file_1` (`_caught_up = None`). Both are only read for truth.
- otlp `_attrs_29`: a free-text error.type kept as None, not "". `build_event` tests `"error.type" in attrs` (failed either way) and `_ident(None)` and `_ident("")` both give "error"; the pending table round-trips None through JSON.
- otlp `_status_code_24,26,36`: the fallback default `""` becomes None or `"XXXX"`; none is a key of `_STATUS_NAMES`, so every lookup still gives None.
- cli `_tail_62,63`: the signal handler appends None or False instead of True; `bool(stopping)` tests the list, which is non-empty either way.
- cli `_tail_68`: `bridge.run(path)` without POLL_SECONDS; `run`'s default is 1.0, the same value.

## Boundary-only, 2
- bridge `_release_pending_26` (bridge.py:201): `now - first_seen < limit` becomes `now + first_seen < limit`. In the expired-only branch the candidates already satisfy `first_seen <= now - limit` (store.py:217), so the original guard is true only where float rounding splits the two forms. The mutant differs from it only there (or for negative clocks).
- sender `__init___1`: default timeout 10 s becomes 11 s. Differs only for an answer that takes between 10 and 11 s.

## Real gaps that could change billing: 15 mutants, 4 gaps, all with tests
1. **otlp `_status_code_22,23,25,27,28,29,30,31,32`** (otlp.py:188): the new decimal-string fallback. Each mutant turns status code "0" or "1" (a string) into None, which `iter_spans` reads as ERROR. A successful tool run is billed `success: false` with errorMessage "error". The suite covered "2" only, which comes out as ERROR either way. Tests: `test_a_status_code_written_as_a_decimal_string_is_that_code`, `test_a_tool_run_with_status_code_string_1_is_billed_as_a_success`.
2. **otlp `_status_code_37`** (otlp.py:189): `isinstance(code, bool) or ...` becomes `and`. A JSON `true` status code is then compared numerically and read as OK (1), and `false` as UNSET. Both are billed as successes where the code says an unreadable status is never a success. Test: `test_a_boolean_status_code_is_unreadable_and_billed_as_a_failure`.
3. **otlp `_attrs_25`** (otlp.py:109): `key == "error.type" and scalar.strip()` becomes `or`. A whitespace-only error.type, `"   "`, then sets error.type to "", and a successful run is billed as a failure. Free-text values of other keys are kept as "", which is harmless. Test: `test_a_whitespace_only_error_type_is_not_an_error`.
4. **bridge `_release_pending_24`** (bridge.py:201): `not expired_only or ...` becomes `and`, so a scan triggered by new input in a trace ends a wait once it is older than the limit. After a long stop, a tool span read again goes out without the agent, job, org or product that the backlog holds a few lines later. That is wrong attribution: it contradicts the `process_file` docstring ("a backlog is read before any wait can run out"). Test: `test_new_input_in_a_trace_never_ends_a_wait_even_after_a_long_stop`.
5. **cli `_tail_46,52,53`** (cli.py:76): `tail` builds the bridge with no sender, with no key, or with no URL. With no sender, `flush` returns at once and nothing is ever billed. With no key, every POST fails. With no URL, the sender can't be built. No test ran `tail` through to a real POST: `_capture_cli` replaces `run`. Test: `test_tail_sends_to_the_configured_address_with_the_key` runs `main(["tail", ...])` and has its `run` read and flush once against FakeRevenium. It asserts one stored event, the path, and the x-api-key.

(Items 1 and 2 are the same gap class, a status read wrongly as success or failure, so they count as 4 gaps across 5 items.)

## Real gaps with a wrong value or API-only effect, no billing change: 18 mutants, tests added
- otlp `_status_code_33,34,35`: "2" (a string) maps to None instead of 2. The caller reads None as ERROR, so the billed status is the same; the only difference is an extra warning. The direct `_status_code("2") == 2` case kills them.
- otlp `_clean_7` (otlp.py:53): every non-name key gets the 255-character job-id pattern instead of the 128-character one. `events._ident` re-filters tool names and ids at 128, so the only reachable effect is on errorMessage. A 129–255-character error.type stays truthy, so the exception event's class is not read and errorMessage becomes "error" instead of the class. Test: `test_only_a_job_id_may_run_past_128_characters`.
- otlp `iter_spans_118,119,120` (otlp.py:224): error.type is looked up under the wrong key, so an exception event's class overwrites an error.type the span set itself. The billed errorMessage carries the wrong class; success is unchanged. Test: `test_an_error_type_on_the_span_wins_over_an_exception_event`.
- bridge `__init___11,12` (bridge.py:136): a new bridge starts `_caught_up` false, so until its first `process_file`, waits last 10 × max_wait_seconds. `tail` always calls `process_file` before `tick`, so there is no effect through the CLI. A driver that uses `ingest_line` and `tick` sends unattributed spans 10× later. Test: `test_a_new_bridge_ends_waits_at_max_wait_seconds`.
- bridge `_expire_waits_2,4,5` (bridge.py:525): `expired_only` is dropped, so `process_file` ends no wait. In `run`, `tick()` runs the same expiry straight after, so there is no effect through `tail`; a direct `process_file` caller never sends an unattributed span. Test: `test_process_file_ends_waits_that_are_over_without_housekeeping`.
- cli `main_23,26,30` (`--input`) and `main_35,38,42` (`--state`): `required` is dropped. Without `--input`, `tail` runs forever logging a TypeError each poll and ingests nothing. Without `--state`, it crashes in `Store(None)`. Test: `test_tail_refuses_to_start_without_input_or_state`.

## Real gaps, text only, 100 (no test)
None of these mutants can change what is sent, to whom or how often.
- **bridge, 9:** the log lines at bridge.py:203 and :547.
- **sender, 5:** the User-Agent header name or value (`_headers_16..20`).
- **store, 3:** the `_check_layout` refusal message.
- **otlp, 23:** the iter_spans warnings at otlp.py:214–216 and :221, and their arguments.
- **cli, 60:**
  - help, metavar and subcommand texts;
  - the missing-key message, the bad-URL message, and the "sending tool events to" log line and logger name;
  - `_status_12,14,15`: `status` prints its counts object without sorting the keys. The JSON content is the same; only the key order changes.

## Timeouts, 6 (detected)
- cli `_tail_8,9`: an unset key is treated as set.
- cli `_tail_18,19,21,22`: the base URL is ignored, so the default https URL is used.

In each case `test_tail_without_a_key_exits_2_and_sends_nothing` or `test_tail_with_a_plain_http_remote_url_exits_2` enters the real `run` loop and never returns. A hang is a failing test, so these mutants are detected.

## Proof
Kill job rteb-mutk-92a on specter-lid runs the 33 tested mutants above, and only those. See RESULT.md.

## Unchanged-line survivors (392 + 1 no tests): a read, no tests required
By module, with the share that is string case, an `XX` literal or log/print text in brackets:

| module | survivors | text-type | other |
|---|---|---|---|
| bridge | 156 | 101 | 55 |
| store | 82 | 74 | 8 |
| sender | 65 | 34 | 31 |
| events | 46 | 30 | 16 |
| otlp | 21 survived + 1 no tests | 7 | 15 |
| cli | 22 | 11 | 11 |

The logic survivors are mostly these:
- slice-budget accounting in `flush` (`handled` counters; `continue` becoming `break` after a set-aside, which delays the rest of the slice to the next flush);
- rotation bookkeeping whose only output is the returned line count or a warning;
- `_retry_delay` and `_pace` boundaries;
- `encode` options (the body is encoded once and stored, so a resend reuses the same bytes);
- `duration_ms` `/` for `//` (truncated by `int()`);
- sender read caps and `>`/`>=` at 65536;
- the `200 <= status < 300` edges (both branches call `classify`).

Nothing on these lines can bill an event twice. Three things are worth knowing:
1. The **HTTPS connection setup** in `HttpSender._new_conn` is never run offline (the fakes are plain http on loopback). `timeout=None` survives, which would let a hung TLS peer stall the bridge with no timeout. Live acceptance runs this path but does not test a hang.
2. Several **otlp robustness guards** are untested: a non-Mapping resource, scope or exception value, a non-string id, `base64` without `validate`. Each mutant turns a per-span skip into an exception that `ingest_line` catches, so the whole line is skipped. Other spans on that line are lost (a lost bill), but only for malformed exports. `_hex_id_17/18` (no `validate`) could also let two junk-padded ids collapse to one transactionId.
3. `spans_from_requests` has no tests at all. It is a helper outside the send path.
