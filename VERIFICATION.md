# Verification

What was run against this bridge, on which commit, what it showed, and what it doesn't cover. It's written so you (or your agents) can check every claim and rerun every live check yourselves: the harnesses and instructions are in [`verification/`](verification/RUNNING.md), the raw results in [`verification/results/`](verification/results/).

## The promise

Each tool span that reaches the collector is billed exactly once, with the right `toolId`, `timestamp`, `durationMs` and `success`. That has to hold across crashes, SIGTERM, restarts, collector restarts and file rotation, outages, retries, clock steps, old state files, and late duplicates past Revenium's 24-hour idempotency window. Losing a bill is bad. Billing twice is worse.

## This commit

**Not re-verified yet:** branch `fix/review2` adds five fixes from a second blind review (agent attribution, the 0.1.0 migration, requeue after a 4xx, the truncation check, free-text `error.type`). They change `src/`, so the `git diff` claim below doesn't hold there, and of the checks in this table only the unit suite has run on that code.

The runtime code under test is d9d6beb's. The commits after it touch only tests, docs and `verification/`: `git diff --quiet d9d6beb HEAD -- src/ pyproject.toml` exits 0. Rows marked eda87ab ran on the code before the two fixes below. They're kept for the record. The scan was repeated on d9d6beb. The blind review was followed by reviews of the fix diff and the test diff, not by a whole-tree review of d9d6beb (see Not covered).

| Check | Commit | Result | Evidence |
|---|---|---|---|
| Unit and regression suite, Linux, Python 3.10 / 3.11 / 3.12 / 3.13 | db25a5e | 356 passed, 1 skipped, 1 xfailed on each; with the SDK-parity overlay, 360 passed, 1 xfailed on each | [matrix](verification/results/matrix-db25a5e/RESULT.md) |
| Stateful property test (Hypothesis) of billed-exactly-once | aca39eb | 2,000 runs of up to 60 steps, 0 failures | [offline summary](verification/results/offline-aca39eb/SUMMARY.md) |
| Mutation testing (mutmut 3.8.1) | aca39eb, then db25a5e | 2,985 mutants, 78.0% killed. Every survivor on the lines changed by the fix was triaged: 5 mutants (4 gaps) were real test gaps. Tests added in db25a5e kill all 5 there | [triage](verification/results/offline-aca39eb/mutation_triage.md), [kill check](verification/results/mutation-kill-db25a5e/RESULT.md) |
| Claude Security plugin scan, medium, of `src/`, `collector/otel-collector.yaml`, `fixtures/generate/make_collector_config.py` | eda87ab and d9d6beb | 0 findings on either. Candidates the panel rejected are listed in each report. Each scan ran on a wrapper commit holding `git archive` of the sha, so the reports name the wrapper's revision (c3bd98d for eda87ab, 59cbe13 for d9d6beb). The wrapper commits aren't in this repo; the mapping comes from our job records | [eda87ab](verification/results/security-eda87ab/CLAUDE-SECURITY-RESULTS.md), [d9d6beb](verification/results/security-d9d6beb/CLAUDE-SECURITY-RESULTS.md) |
| Blind code review | eda87ab, the fix diff, the test diff | eda87ab: the two defects below. The fix diff and the test diff: nothing that double-bills or loses a bill | [reviews](verification/results/reviews/RESULT.md) |
| 3-hour chaos soak against real Revenium (`full`) | d9d6beb | **2,644 / 2,644 billed exactly once.** 0 missing, 0 twice, 0 wrong values, 0 extras, 0 dead-letter, no planned chaos skipped | [soak5a](verification/results/soak-soak5a/RESULT.md) |
| Two 1-hour chaos soaks, chaos schedules 150 s apart, run alongside (`hour`) | d9d6beb | soak5b: 1,033 / 1,036, where the other 3 were upstream loss (below). soak5c: 1,259 / 1,259 | [soak5b](verification/results/soak-soak5b/RESULT.md), [soak5c](verification/results/soak-soak5c/RESULT.md) |
| Load to saturation against real Revenium, run alongside the soaks | d9d6beb | **4,654 / 4,654 billed exactly once**, steps of 5, 10 and 20 events/s. Saturated at 20/s: one bridge sustained a median of 14.2/s (max 15.0); POST p50 63 ms, p99 120 ms, max 293 ms; 0 POSTs over 2.9 s; 0 429s. SIGTERM with a 286-event backlog exited in 0.06 s | [throughput](verification/results/load-load5/RESULT.load.md), [reconcile](verification/results/load-load5/RESULT.md) |
| `verification/RUNNING.md` (as of a90348d) followed as written, from a fresh clone | a90348d. The harness code is unchanged since; RUNNING.md was corrected after | the harness's own tests pass (47), and its 7-minute rehearsal billed 474 / 481 exactly once, with 7 upstream loss | [walkthrough](verification/results/runningmd-a90348d/RESULT.md), [clean1](verification/results/soak-clean1/RESULT.md) |

### Which harness ran which run

soak5a, soak5b and soak5c ran the soak harness as it stood before it was packaged into `verification/`, with the dropped-chaos and upstream-loss rules already in place. load5 ran the older load harness, whose reconcile has neither rule. It had 0 missing, and its only chaos was a fixed stop and a SIGTERM under backlog, which ran, so neither rule could have changed its result. Two things came after those runs. A wrong `durationMs` or `success` now fails the verdict; all four runs had 0. And the packaged load budget is 5,900 events; load5 ran with a 6,000 cap. clean1 ran the packaged harness as committed.

### How the soaks work

A real OpenTelemetry Python SDK app emits tool spans to a local `otelcol-contrib`, which writes them to files the bridge reads. The bridge posts to `api.revenium.ai` with a real metering key. A supervisor runs a chaos schedule against it and then reconciles one-for-one: every tool span the app emitted, matched by `transactionId` against Revenium's own line items (read key, GETs only), then compared per tool against Revenium's analytics. `durationMs` and `success` aren't in the line items, so they're checked per event against what the bridge sent.

The chaos in soak5a, soak5b and soak5c (the rehearsals compress it: a 45-second outage, no rotation):
- SIGKILL, including one aimed at the moment a POST returns, before it's marked sent;
- SIGTERM, including under a backlog of up to 168 events (exit in 0.06 to 0.67 s);
- a 10-minute outage: the bridge is SIGKILLed and kept down for 10 minutes while spans keep arriving, then restarted and SIGTERMed under the backlog;
- collector restarts;
- file rotation: in the 3-hour run, 3 rotations, 2 followed live and 1 picked up after a restart;
- chaos deferred while a file is near rotation. In soak5b the deferred outage was followed within 25 s by a SIGTERM under backlog, a collector restart and two kills (its run.log).

A run FAILs if any span that reached the collector isn't billed exactly once, if any value is wrong, if there's an extra row, or if any planned chaos event didn't run. The 3-hour soak had 10 bridge-down intervals. The load test's key-hygiene stage flagged 3 files, which were the old load harness's own search strings. Every file from the load and soak runs was checked against the real keys, and no key was found anywhere ([key check](verification/results/reviews/KEY_CHECK.md)). The packaged scanner ignores its own search strings. The two 1-hour soaks and the load test ran at the same time, under separate tool prefixes and collector ports.

## Upstream loss: a finding about the OTel exporter, not the bridge

When the collector restarts, the app's exporter can drop spans before the collector ever sees them. With `opentelemetry-exporter-otlp-proto-http` 1.38.0 and SDK defaults, a refused connection is retried once, at once (backoff applies only to 429/502/503/504), and then the batch is dropped. Those tool calls are never billed by anything.

Measured here:
- **7 of 481** tool spans in a collector restart of about 3 s, twice, in two runs with the same `rehearse` chaos schedule (clean1's run log records seed 7; soak5r3's records none): [soak5r3](verification/results/soak-soak5r3/run.log) on eda87ab (down 18:47:36 to 18:47:39) and [clean1](verification/results/soak-clean1/run.log) on a90348d (down 22:13:46 to 22:13:49);
- **3 of 1,036** in a restart of about 4 s in soak5b;
- **0** in the 3-hour soak and the other 1-hour soak.

An [independent check](verification/results/reviews/UPSTREAM_LOSS_CHECK.md) of the first 7, done from the raw data by a reviewer who wasn't given our explanation, found them in two failed export batches inside the collector's down window. None of them was in any collector file, in the bridge's state, or at Revenium.

The soaks report these separately ("upstream loss") and don't count them against the bridge. We changed that rule after a run failed under the old one, and we're saying so here: the rule was changed after seeing a result, and the check above is what we based it on.

## What was found and fixed

In the order it happened. Every fix has a test that fails without it.

- **11/4–11/6, the first rounds:** double-billing paths after crashes, clock steps, and late duplicates past 24 hours (c42a708, 41e314d). Then, under load: input reading stopped during a long backlog, so two rotations in that time lost the middle file (now read during sends; two rotations inside a single POST remain a known limit, below); SIGTERM ignored under backlog; and a throughput ceiling of 2.2/s caused by one slow address (61c21bf, d01cdfc; the cause is in 61c21bf's commit message). Earlier commits have these bugs. Run nothing before d9d6beb.
- **11/7, from a blind review of eda87ab:**
  1. **A failed tool could be billed as a success.** A span status written as an enum name (`"STATUS_CODE_ERROR"`, as protobuf→JSON converters write it) was read as 0. The shipped collector recipe writes integers, so the recipe was safe; other converters weren't. Fixed in 999fca3, test b275d8b.
  2. **The retry window ran from when an event was queued, not from its first POST.** An event held more than 23 hours before it was first sent (a day of 401s, or an old backlog) was dead-lettered after one transient failure, and requeue refused it. That's lost revenue, never a double bill. Fixed in 8216668, test 082ace6. State files from before the fix keep the old, conservative rule.
- **11/7, from mutation testing:** four untested paths in `requeue`. Two of them could double-bill if the code ever regressed: a `--force` inside the window losing its first-attempt time, and a legacy row having its window re-dated. Tests in db25a5e, each checked against its mutant.

## Mistakes in our own testing, and what they changed

- **A rehearsal passed while skipping half its chaos.** A cap on tool spans ended traffic early, and the harness dropped the rest of the schedule with one log line. Now any dropped chaos fails the run, and the caps cover the whole schedule. Every soak above ran with the dropped-chaos rule. load5 ran the older load harness (see "Which harness ran which run").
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
- **A whole-tree blind review of d9d6beb.** The tree was reviewed blind at eda87ab, and the fix and test diffs on top of it were reviewed blind. The full d9d6beb tree hasn't had its own review.
- **One timing-sensitive test** (`test_an_interim_1xx_answer_does_not_desync_the_connection`) failed once in a full run under load and passed when re-run on its own. The fix author saw this on both the old and the new code ([reviews](verification/results/reviews/RESULT.md)). It hasn't failed in any run recorded here.
- **Where it ran.** The suite under 3.10–3.13 (db25a5e), the soaks and the load test ran on a plain Linux host. The property test, the mutation runs and a 3.13 suite on aca39eb (352 passed, before the 4 requeue tests) ran in isolated sandboxes with network egress denied. Live checks need a key and network access, so they can't run in those sandboxes yet.
- **macOS.** The README hasn't been followed on macOS from a clean clone of this commit.

## Where we'd look next

The places we trust least:
- **Fakes vs the real Revenium:** retry, 429, and the refused-request question above. A real 429 and a real `Retry-After` have never been seen.
- **Rotation edge cases:** `copytruncate` (not the shipped recipe) and two rotations inside one long read.
- **Clock correction after a first attempt is stamped:** a large forward jump, then a correction, could stretch the window. The 1-hour margin covers small steps only.
- **Very large outages:** past the outbox cap, the oldest dead-letter rows are trimmed (documented), and those events are gone.
