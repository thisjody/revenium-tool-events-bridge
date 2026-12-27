# Blind whole-tree review: revenium-tool-events-bridge @ e1c6981

I read exactly e1c6981 (`git archive` into scratchpad), covering src/, pyproject.toml, collector/ and tests/, with the newest test file, tests/test_mutation_rown_1227.py, read in full. I did not read any prior review. Nothing was executed: no pytest, no network.

## Bottom line

**I found no path that bills an event twice** beyond the ones the README already lists under Known limits:
- lost-state replay after 24 hours;
- a clock stepped back by more than an hour;
- a dropped connection followed by a refusal lasting more than a day;
- a duplicate span arriving more than about 30 days after it was queued;
- MCP plus framework double instrumentation.

I traced each of these and they hold as described:
- **Crash consistency.** Each line and its offset commit in one transaction. `mark_attempted` commits before the POST. `mark_sent` runs after it.
- **Retry window.** It is anchored at `first_attempt` and checked again before every POST (`expire_one`).
- **Dedup after the prune.** The `done` table covers both sent and dead keys.
- **409 mismatch is treated as sent.**
- **HALT un-marking.**

The runtime has not changed since the commit the docs cite: `git diff 0597bbf e1c6981 -- src pyproject.toml collector` is empty, so VERIFICATION.md's "runtime is 0597bbf's" is true.

The findings below are about silent loss, error classification, and whether the new test pins what its docstring says.

---

## Findings (confidence ≥ 50)

### 1. The m02 test does not pin the "23 hours" its docstring claims. It would pass with a window past Revenium's 24 hours. Confidence 75

**Where:** tests/test_mutation_rown_1227.py:87-97, with `_run_for` at :70-74.

**What the docstring says:** "The event is dead-lettered 23 hours after that first POST, and nothing is sent once Revenium has forgotten the key."

**What the test asserts:** only `Counter(billed) == [1]`, `_stored_at` unchanged, and `dead_letter == 1`. It does not check the reason or the `dead_at` time.

**Why that isn't enough:** the fake answers 503 until hour 25, and the clock steps 600 s at a time. Any retry window up to about 25h10m therefore dead-letters the event before the first POST that could succeed.

**Failure scenario:**
1. Plant the mutant `RETRY_WINDOW_SECONDS = 24.5 * 3600`.
2. The event is still in the outbox at hour 25 + 600 s.
3. `tick()` expires it before the flush, so no resend is made and the test passes.
4. In production, a Revenium that recovers between hour 24 and hour 24.5 gets a resend after it has forgotten the key, and the event is billed twice.

The test does kill the mutant it targets: a window restarted on every retry never expires, and the POST at about hour 25 re-stores the event, so the test fails as intended.

It would also pass if the event were dead-lettered for the wrong reason, for example a classification mutant that sends 503 to REJECTED, because the reason is never checked.

**Mitigation:** the 1-hour margin is probably exercised elsewhere. The property test has `jump` of 23.9 h / 24.01 h and `clock_back` of up to 3600 s (tests/test_billed_once_property.py:568-582). I did not run it, so I can't confirm that it kills a 24.5-hour window.

**Fix:**
- Lift `fail_keys` at about hour 24, with steps of 60 s or less.
- Assert `dead_letters()[0]["reason"] == "retry_window_expired"`.
- Assert `deadAt <= first_post + 23h + step`.

### 2. The m04 integration test has no positive control showing the duplicate reached `enqueue`. Confidence 55

**Where:** tests/test_mutation_rown_1227.py:111-124.

After the duplicate line is appended, the test asserts only that `billed` is still `[1]`. Suppose the second `process_file` silently didn't ingest the line, for example because a future offset or rotation change skipped it. The test would still pass, and the `done` guard would never have been exercised.

By my trace the test does fail under the m04 mutant today:
1. The duplicate is re-ingested and re-added to `pending`.
2. It is released and `enqueue`d.
3. It is sent at about hour 26.
4. The fake has forgotten the key, so the event is billed twice.

So this is a robustness gap, not a false pass today.

**Fix:** after `process_file`, assert:
- `store.offset() == src.stat().st_size`;
- `store.counts()["pending"] == 0`;
- the `done` row for `tid` exists.

**Flakiness:** none found. The bridge clock and the fake's TTL both use the injected `now`. `pace_clock` is real but `max_rps=0`, and each pass handles one event, so the 5-second `flush_seconds` budget never cuts a pass short. An HTTP timeout under load gives the same RETRY outcome as the scripted 503. Every unit test in the file is deterministic.

### 3. Endpoint-wide 4xx statuses other than 401/403/404 are classified per event, so a misrouted endpoint drains the outbox into the dead-letter table. Confidence 55

**Where:** src/revenium_tool_events/sender.py:118-131 (`classify`) and src/revenium_tool_events/bridge.py:384-394.

405, 407, 410, 415 and 421 all fall to `REJECTED`. These are statuses a wrong base URL, a gateway or a TLS-terminating middlebox returns for every request, not for one event.

**Failure scenario:**
1. `REVENIUM_METERING_BASE_URL` points at a host whose path answers `405 Method Not Allowed` to POST, or a CDN answers 410/421.
2. Each pass dead-letters 5 events, then pauses.
3. The backoff doubles to 300 s, so the loss continues at about 5 events every 5 minutes, indefinitely.
4. Dead letters can't be requeued (README:159), and their outbox bodies are pruned 24 hours after they were queued (store.py:361-367).
5. Every one of those tool runs is permanently unbilled.

The losses are visible in `status`, so they are not silent, but they are not recoverable. The README table (README:134) states this behaviour ("other 4xx"), so this is a classification choice rather than a contradiction. Treating unknown 4xx as HALT for the first event of a pass, or HALTing after N identical non-event-specific statuses, would hold the outbox instead.

### 4. Persistent local or configuration failures are classified as transient, so the whole outbox expires after 23 hours. Confidence 50

**Where:** src/revenium_tool_events/sender.py:189-199 and src/revenium_tool_events/bridge.py:372-374.

Every exception from `request()` / `getresponse()` becomes `RETRY`, and the in-sender path does the same. That includes:
- `ssl.SSLCertVerificationError` (a missing CA bundle, or a TLS-intercepting middlebox);
- `ValueError("Invalid header value…")` from an API key with an embedded control character. `.strip()` only removes characters at the ends of the key.

Each of these fails deterministically on every POST. `mark_attempted` starts every event's window. After 23 hours every queued event is dead-lettered with `retry_window_expired`.

The proxy case and the "outage longer than 23 hours" case are documented (README:190, :192). A certificate-verification failure and a malformed key are not named, and both are configuration errors, not outages. HALT, which keeps the outbox and doesn't start the window, would be the right class.

The key never leaks here: only `type(e).__name__` is logged.

### 5. A collector killed mid-write merges its partial last line with the next export, and the bridge drops both. Confidence 55

**Where:** src/revenium_tool_events/bridge.py:228-231 and :439-443, with collector/otel-collector.yaml:67-73.

The file exporter writes through a buffered writer with `flush_interval`. A line larger than the buffer is written in several `write()` calls.

**Failure scenario:**
1. The collector is killed with SIGKILL or by the OOM killer between two of those writes.
2. The file ends in a partial line with no `\n`. The bridge correctly waits on it (`not line.endswith(b"\n")`).
3. The collector restarts and appends to the same file. Lumberjack opens an existing file for append.
4. The bridge now reads `<partial>{next export}\n` as one line.
5. `json.loads` fails, the line is logged as "not JSON", and it is skipped.

Every tool span in the first post-restart export is lost. Nothing in `status` records it; there is one WARNING log line.

The soaks restarted the collector, apparently gracefully, so this path was likely never hit. A cheap recovery: when a line fails to parse, retry on the suffix starting at its last `{"resourceSpans"`. The README's "lines that aren't JSON are skipped and logged" doesn't tell an operator that a collector crash causes it.

### 6. Refused state files: the documented upgrade procedure loses queued events with no record. Confidence 60

**Where:** src/revenium_tool_events/store.py:114-121 (the error message) and README:180.

The refusal tells the operator to:
1. move the old state file aside;
2. start a new one;
3. move the input aside too, so old lines aren't re-billed.

Following those steps abandons everything the old file held:
- outbox rows in `ready` or retrying state, for example during an outage;
- tool spans in `pending`.

None of these is ever billed, and the new state file has no dead-letter row for them, so `status` shows nothing.

If the operator keeps the input instead, the events are re-queued, but anything older than 24 hours that was already sent is billed twice. The README and the message state that second side; the loss side is unstated.

No tool exists to drain or export the old outbox. Every 0.1.x to 0.2.0 upgrade with a non-empty outbox loses those events silently. Either say so beside the refusal, or ship a read-only `export-outbox` that lists the unsent keys.

### 7. Spans dropped at build time or selection never show in `status`. Confidence 50

**Where:** src/revenium_tool_events/bridge.py:206-210 and :242-243, with events.py:141-142.

A tool span whose start or end time is missing, reversed or out of range, or whose `build_event` raises, is dropped with a WARNING. An `execute_tool` span with no identifier-shaped tool name (for example CrewAI-style names with spaces and no span-name fallback) is dropped with an INFO line. Neither gets a dead-letter row.

The README documents both ("dropped and logged"). But the README also presents `status` as the read-back ("sent, waiting and dead-lettered counts"), and these losses are invisible there.

Under a promise of "never lost silently", a log line alone is weak. Setting these aside into `dead_letter` with reasons `invalid_span` / `no_tool_name` would make them countable.

### 8. `flush()` says "Never raises" but can raise, and `status` takes a write lock on the live state file. Confidence 60 that the docstring is wrong; low impact

**Where:** bridge.py:306, store.py:106, and cli.py:29.

**`flush()` can raise.** `flush` calls `store.ready`, `mark_attempted`, `mark_sent`, `schedule_retry` and `dead_letter` outside any try block. Any `sqlite3.OperationalError` propagates: "database is locked" after the default 5-second busy wait, or a full disk. `run()` catches it, so it does no billing harm. If it happens after a successful POST, the event stays `ready` with `next_attempt > 0` and is resent under the same key inside the window, where it is deduped. The docstring is still false.

**`status` contends with `tail` for the write lock.** `status` builds a full `Store`, which runs `BEGIN IMMEDIATE` and `CREATE … IF NOT EXISTS`. It takes the write lock on the file `tail` is using:
- if `tail` is mid-transaction, `status` blocks up to 5 seconds and then exits with a traceback;
- if `tail` writes while `status` holds the lock, its ingest rolls back and retries.

A read-only open for `status` (`mode=ro` URI, layout check only) would avoid both.

---

## Checked and not a finding

- **transactionId.** It is `uuid5(trace:span)`, and ids are normalised by lowercasing hex or decoding base64 (otlp.py:141-152). Hex and base64 exports of the same span map to the same key.
- **Body determinism.** `encode` produces canonical JSON. A body that resolves differently gets a 409 mismatch, which counts as sent, so there is no second store.
- **Retry window anchoring.** `first_attempt` is set once, using `now` from the start of the pass, which is conservative. The window is re-checked with a fresh clock before each POST. The in-sender reconnect retry and timeouts of up to about 40 seconds stay well inside the 1-hour margin.
- **HALT un-mark.** It applies only when this call set the mark. The one exposure, a reconnect resend that lands and is then refused, is already a Known limit.
- **Prune and dedup.** `prune_outbox` moves sent and dead rows into `done`. `enqueue` checks `done`. The 30-day period counts from when the event was queued, as VERIFICATION.md's Not covered section says.
- **Poison lines.** Every value stored or encoded is ASCII-filtered, and `pending` uses `json.dumps` with `ensure_ascii`, so a surrogate or odd type can't make `ingest_line` raise on every retry and wedge the offset.
- **Secrets.** The key appears only in headers. Sender exceptions log only the exception's type name, `__repr__` hides the key, and error codes are regex-filtered.
- **Two `tail` processes on one state file.** Unsupported and documented. By trace, keys stay deduped within 24 hours, and an offset regression only re-reads lines whose keys are already in the outbox or `done`.
