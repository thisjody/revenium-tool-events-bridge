# Verification

What was run against this bridge, on which commit, what it showed, and what it doesn't cover. It's written so you (or your agents) can check every claim and rerun every live check yourselves: the harnesses and instructions are in [`verification/`](verification/RUNNING.md), the raw results in [`verification/results/`](verification/results/).

## The promise

Each tool span that reaches the collector is billed exactly once, with the right `toolId`, `timestamp`, `durationMs` and `success`. That has to hold across crashes, SIGTERM, restarts, collector restarts and file rotation, outages, retries, clock steps, old state files, and late duplicates past Revenium's 24-hour idempotency window. Losing a bill is bad. Billing twice is worse.

## This commit

Every check below ran on this commit's runtime code. The commits after the last change to `src/` (d9d6beb) touch only tests, docs and `verification/`: `git diff --quiet d9d6beb HEAD -- src/ pyproject.toml` exits 0.

| Check | Commit | Result | Evidence |
|---|---|---|---|
| Unit and regression suite, Linux, Python 3.10 / 3.11 / 3.12 / 3.13 | db25a5e | 356 passed, 1 skipped, 1 xfailed on each; with the SDK-parity overlay, 360 passed, 1 xfailed on each | [matrix](verification/results/matrix-db25a5e/RESULT.md) |
| Stateful property test (Hypothesis) of billed-exactly-once | aca39eb | 2,000 runs × 60 steps, 0 failures | [offline summary](verification/results/offline-aca39eb/SUMMARY.md) |
| Mutation testing (mutmut 3.8.1) | aca39eb, then db25a5e | 2,985 mutants, 78.0% killed. Every survivor on the lines changed by the fix was triaged; the 5 that were real test gaps got tests in db25a5e and are killed there | [triage](verification/results/offline-aca39eb/mutation_triage.md) |
| Claude Security plugin scan, medium, of `src/`, `collector/otel-collector.yaml`, `fixtures/generate/make_collector_config.py` | eda87ab and d9d6beb | 0 findings on either. Candidates the panel rejected are listed in each report | [eda87ab](verification/results/security-eda87ab/CLAUDE-SECURITY-RESULTS.md), [d9d6beb](verification/results/security-d9d6beb/CLAUDE-SECURITY-RESULTS.md) |
| Blind code review | eda87ab, the fix diff, the test diff | eda87ab: the two defects below. The fix diff and the test diff: nothing that double-bills or loses a bill | this file |
| 3-hour chaos soak against real Revenium (`full`) | d9d6beb | **2,644 / 2,644 billed exactly once.** 0 missing, 0 twice, 0 wrong values, 0 extras, 0 dead-letter, no planned chaos skipped | [soak5a](verification/results/soak-soak5a/RESULT.md) |
| Two 1-hour chaos soaks, different seeds and schedules, run alongside (`hour`) | d9d6beb | 1,259 / 1,259; and 1,033 / 1,036, where the other 3 were upstream loss (below) | [soak5b](verification/results/soak-soak5b/RESULT.md), [soak5c](verification/results/soak-soak5c/RESULT.md) |
| Load to saturation against real Revenium, run alongside the soaks | d9d6beb | **4,654 / 4,654 billed exactly once**, steps of 5, 10 and 20 events/s. Saturated at 20/s: one bridge sustained a median of 14.2/s (max 15.0); POST p50 63 ms, p99 120 ms, max 293 ms; 0 POSTs over 2.9 s; 0 429s. SIGTERM with a 286-event backlog exited in 0.06 s | [throughput](verification/results/load-load5/RESULT.load.md), [reconcile](verification/results/load-load5/RESULT.md) |
| `verification/RUNNING.md` followed as written, from a fresh clone | the commit that added it | its own tests pass, and its 7-minute rehearsal billed 474 / 481 exactly once, with 7 upstream loss | [clean1](verification/results/soak-clean1/RESULT.md) |

### How the soaks work

A real OpenTelemetry Python SDK app emits tool spans to a local `otelcol-contrib`, which writes them to files the bridge reads. The bridge posts to `api.revenium.ai` with a real metering key. A supervisor runs a chaos schedule against it and then reconciles one-for-one: every tool span the app emitted, matched by `transactionId` against Revenium's own line items (read key, GETs only), then compared per tool against Revenium's analytics. `durationMs` and `success` aren't in the line items, so they're checked per event against what the bridge sent.

The chaos in each run:
- SIGKILL, including mid-POST;
- SIGTERM, including under a backlog of up to 168 events (exit in 0.06 to 0.67 s);
- a 10-minute outage: the bridge is SIGKILLed and kept down for 10 minutes while spans keep arriving, then restarted and SIGTERMed under the backlog;
- collector restarts;
- file rotation (3 rotations in the 3-hour run, each followed);
- a 25-minute idle gap, then traffic again (the 3-hour run);
- chaos deferred while a file is near rotation, then fired back to back.

A run FAILs if any span that reached the collector isn't billed exactly once, if any value is wrong, if there's an extra row, or if any planned chaos event didn't run. The 3-hour soak had 10 bridge-down intervals. The load test's key-hygiene stage flagged 3 files, which were the old load harness's own search strings. A check of every file from the load and soak runs against the real keys found no key anywhere, and the packaged scanner ignores its own search strings. The two 1-hour soaks and the load test ran at the same time, under separate tool prefixes and collector ports.

## Upstream loss: a finding about the OTel exporter, not the bridge

When the collector restarts, the app's exporter can drop spans before the collector ever sees them. With `opentelemetry-exporter-otlp-proto-http` 1.38.0 and SDK defaults, a refused connection is retried once, at once (backoff applies only to 429/502/503/504), and then the batch is dropped. Those tool calls are never billed by anything.

Measured here:
- **7 of 481** tool spans in a 3-second collector restart, twice, in two runs with the same seed;
- **3 of 1,036** in a 4-second restart in one of the 1-hour soaks;
- **0** in the 3-hour soak and the other 1-hour soak.

An independent check of the first 7, done from the raw data by someone who hadn't seen our explanation, found them in two failed export batches inside the collector's down window. None of them was in any collector file, in the bridge's state, or at Revenium.

The soaks report these separately ("upstream loss") and don't count them against the bridge. We changed that rule after a run failed under the old one, and we're saying so here: the rule was changed after seeing a result, and the check above is what we based it on.

## What was found and fixed

In the order it happened. Every fix has a test that fails without it.

- **11/4–11/6, the first rounds:** double-billing paths after crashes, clock steps, and late duplicates past 24 hours (c42a708, 41e314d). Then, under load: a reading stall, a rotation that lost data under backlog, SIGTERM ignored under backlog, and a throughput ceiling of 2.2/s caused by one slow address (61c21bf, d01cdfc). The first published commit (9e5eaf6) had these. Don't run anything before 41e314d.
- **11/7, from a blind review of eda87ab:**
  1. **A failed tool could be billed as a success.** A span status written as an enum name (`"STATUS_CODE_ERROR"`, as protobuf→JSON converters write it) was read as 0. The shipped collector recipe writes integers, so the recipe was safe; other converters weren't. Fixed in 999fca3, test b275d8b.
  2. **The retry window ran from when an event was queued, not from its first POST.** An event held more than 23 hours before it was first sent (a day of 401s, or an old backlog) was dead-lettered after one transient failure, and requeue refused it. That's lost revenue, never a double bill. Fixed in 8216668, test 082ace6. State files from before the fix keep the old, conservative rule.
- **11/7, from mutation testing:** four untested paths in `requeue`. Two of them could double-bill if the code ever regressed: a `--force` inside the window losing its first-attempt time, and a legacy row having its window re-dated. Tests in db25a5e, each checked against its mutant.

## Mistakes in our own testing, and what they changed

- **A rehearsal passed while skipping half its chaos.** A cap on tool spans ended traffic early, and the harness dropped the rest of the schedule with one log line. Now any dropped chaos fails the run, and the caps cover the whole schedule. The runs above all ran on the fixed harness.
- **The verdict didn't fail on a wrong `durationMs` or `success` in what the bridge sent.** It only reported it. Now it fails. None of the runs above had one.
- **A key-scan false positive.** The old load harness flagged its own search strings as keys. A check of every file with the real keys found none. The packaged scanner ignores its own needles and still finds a full key anywhere.
- **A harness test that wasn't hermetic.** It failed when a real soak was running on the same machine. Fixed.

## Not covered

- **Spans lost before the collector** (above). The bridge bills what the collector writes.
- **Whether Revenium starts its 24-hour idempotency window on a refused request** (3xx, 401, 403, 404). The bridge assumes it doesn't, so a refused POST doesn't start the bridge's own 23-hour window. Not verified against Revenium. It's the bridge's one open assumption about the server.
- **An event held more than about 29 days before its first send.** Its 30-day duplicate guard is dated from when it was queued.
- **Downgrade.** A state file opened by this version can't be opened by an older one.
- **Throughput beyond one sender.** Sends are sequential, so one bridge tops out near 15 events/s (load test on d9d6beb: median 14.2/s at saturation, p50 63 ms per POST). 429 and `Retry-After` are tested only against the fake.
- **Two collector rotations between two reads of the input** would skip the middle file. A strict xfail marks it; the recipe rotates every 100 MB.
- **A stop during one in-flight POST** waits for that POST, up to its timeouts.
- **Multiple bridge instances sharing one input.**
- **One timing-sensitive test** (`test_an_interim_1xx_answer_does_not_desync_the_connection`) has failed once under load, on old and new code alike, and passed on its own.
- **Where it ran.** The suite under 3.10–3.12, the soaks and the load test ran on a plain Linux host. The 3.13 suite, the property test and the mutation run ran in isolated sandboxes with network egress denied. Live checks need a key and network access, so they can't run in those sandboxes yet. Every live run used one free Revenium account.
- **macOS.** The README was followed from a clean clone on macOS on eda87ab. It hasn't been repeated on this commit.

## Where we'd look next

The places we trust least:
- **Fakes vs the real Revenium:** retry, 429, and the refused-request question above. A real 429 and a real `Retry-After` have never been seen.
- **Rotation edge cases:** `copytruncate` (not the shipped recipe) and two rotations inside one long read.
- **Clock correction after a first attempt is stamped:** a large forward jump, then a correction, could stretch the window. The 1-hour margin covers small steps only.
- **Very large outages:** past the outbox cap, the oldest dead-letter rows are trimmed (documented), and those events are gone.
