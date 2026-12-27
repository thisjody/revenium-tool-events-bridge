# Verification

This file records what was run against this bridge, on which commit, what it showed, and what it doesn't cover. It's written so you, or your agents, can check every claim and rerun every live check yourselves. The harnesses and instructions are in [`verification/`](verification/RUNNING.md), and the raw results are in [`verification/results/`](verification/results/).

## The promise

Each tool span that reaches the collector is billed exactly once, with the right `toolId`, `timestamp`, `durationMs`, `success`, agent, `agenticJobId`, organization and product. That has to hold across crashes, SIGTERM, restarts, collector restarts, rename rotation, outages, retries and late duplicates. Losing a bill is bad; billing twice is worse. The README's [Known limits](README.md#known-limits) say where it doesn't hold.

## This commit

This is version 0.2.0. The runtime code under test is 0597bbf's. Every commit after it touches only tests, `verification/` and docs: `git diff --quiet 0597bbf HEAD -- src/ pyproject.toml collector/` exits 0. Version 0.2.0 was cut down to the core promise (see [What was found and fixed](#what-was-found-and-fixed)), so no result from 0.1.x carries over. Everything in this table ran on the 0.2.0 runtime, except the first fix-diff and whole-tree reviews in the blind-review row, which were on 354ec5e (0.1.x) and are listed for their history.

| Check | Commit | Result | Evidence |
|---|---|---|---|
| Unit and regression suite, Linux, Python 3.10 / 3.11 / 3.12 / 3.13 | f7da8b6 | 356 passed, 1 xfailed on each | [offline](verification/results/offline-92f5425/RESULT.md) |
| The same suite in an isolated sandbox (Python 3.13, network egress denied) | ba4febc | 356 passed, 1 xfailed | [offline](verification/results/offline-92f5425/RESULT.md) |
| Stateful property test (Hypothesis) of billed-exactly-once | 92f5425 | 2,000 runs of up to 60 steps (4 shards × 500), 0 failures | [offline](verification/results/offline-92f5425/RESULT.md) |
| Mutation testing (mutmut 3.8.1) | 92f5425 | 2,474 mutants, 77.6% killed. Every survivor on a line changed since 0.1.x was triaged. The 15 that could change a bill or its attribution (4 gaps) and 18 cheaper wrong-value gaps got tests, and a kill check killed all 33 | [triage](verification/results/mutation-92f5425/TRIAGE.md), [offline](verification/results/offline-92f5425/RESULT.md) |
| 18 hand-planted mutants on the billing path (12/27) | a3be530 (runtime 0597bbf); the new tests as of f0a3093 | 13 killed by the suite. Two survivors could bill an event twice if the code regressed: the retry window restarting on every POST, and a dead-lettered key forgotten after the outbox prune. Tests now kill both, and each shows the event billed twice under its mutant; the suite with them is 360 passed, 1 xfailed. Of the other three, one is bookkeeping (no test) and two are equivalent end to end | [mutants-1227](verification/results/mutants-1227/RESULT.md) |
| Claude Security plugin scan, medium effort, of `src/`, `pyproject.toml`, `collector/`, the collector-config generator and `verification/harness/` | f7da8b6 | No findings survived verification. One LOW candidate (the collector's loopback OTLP receivers take spans without authentication) was rejected by the panel 2–1: only a process on the same host can reach them | [scan](verification/results/security-f7da8b6/CLAUDE-SECURITY-RESULTS.md) |
| Blind code review: two fix diffs and five whole trees | 354ec5e, 92f5425, f7da8b6, e1c6981, fe5b36b | The two 12/27 whole-tree reviews (same runtime, with the new tests) found no path that bills an event twice. Their findings on the code are in the README, in Known limits or where the README describes that behaviour; their findings on the new tests were fixed except one (the retry-window test checks the dead-letter time only from above; `test_the_window_runs_from_the_first_post_after_a_refused_key` in `tests/test_double_billing.py` checks an event is still retried 22.5 hours after its first POST) ([reviews-1227](verification/results/reviews-1227/)). The whole-tree review before them, on f7da8b6, found no path that bills an event twice. It found one way to lose bills, an outage longer than 23 hours (confidence 80), inputs the collector doesn't write that can lose or mislabel a span (55–70), and a free-text tool name billed under the span name (50). Each is now in the README, in Known limits or where the README describes that behaviour, and the README sentences it showed overstated are corrected. One finding (an old state file read as current) was checked against the code and doesn't hold. The review before it, on 92f5425, found five limits (four at 60–65, and a crash-only one at 80), also in Known limits. The last fix-diff review found every fix closed | [reviews](verification/results/reviews-ue2/RESULT.md) |
| 3-hour chaos soak against real Revenium (`full`) | 578a981 | **2,671 sent once, each answered 201; 2,670 have a line item.** 0 twice, 0 wrong values (attribution included), 0 extras, 0 dead-letter, 0 upstream loss, no planned chaos skipped. The one without a line item is the first event of a tool name new to Revenium, sent 14 seconds into the soak with the right body; Revenium counts it in analytics ([note below](#a-note-on-revenium-line-items)) | [soak6a](verification/results/soak-soak6a/RESULT.md), [recheck](verification/results/soak-soak6a/RESULT.recheck.md) |
| Two 1-hour chaos soaks, chaos schedules 150 s apart, run alongside the 3-hour soak (`hour`) | 578a981 | **soak6b: 970 / 970 billed exactly once. soak6c: 978 / 978.** 0 missing, 0 twice, 0 wrong values (attribution included), 0 extras, 0 dead-letter, no planned chaos skipped | [soak6b](verification/results/soak-soak6b/RESULT.md), [soak6c](verification/results/soak-soak6c/RESULT.md) |
| Load to saturation against real Revenium, alongside the soaks | 578a981 | **4,654 / 4,654 billed exactly once**, in steps of 5, 10 and 20 events/s. Saturated at 20/s: one bridge sustained a median of 13.8/s (max 14.1). POST p50 66 ms, p99 127 ms, max 287 ms; 0 429s. A SIGTERM with a 291-event backlog exited in 0.06 s | [throughput](verification/results/load-load6/RESULT.load.md), [reconcile](verification/results/load-load6/RESULT.md) |
| 7-minute rehearsal soak (`rehearse`) | ce66356 (runtime 0597bbf) | 472 / 472 of the spans that reached the collector billed exactly once; 9 upstream loss (below) | [rehearse6](verification/results/soak-rehearse6/RESULT.md) |
| Clean-clone walkthrough of the README, macOS 26 (arm64, Python 3.11) | 82109ba | Every README command did what it says; suite 356 passed, 1 xfailed. The long property run was stopped by our time limit before it finished; the collector wasn't run | [macOS](verification/results/cleanclone-macos-82109ba/RESULT.md) |
| The harness's own tests, including a planted attribution defect that must fail the reconcile | f6e752b (cherry-pick of 5747145, same patch) | 63 passed. The planted defect fails on agenticJobId, organizationName and productName | [offline](verification/results/offline-92f5425/RESULT.md) |

The xfail is the documented limit for two rotations inside one POST (below).

### How the soaks work

A real OpenTelemetry Python SDK app emits tool spans to a local `otelcol-contrib`, which writes them to files the bridge reads. The bridge posts to `api.revenium.ai` with a real metering key. A supervisor runs a chaos schedule against it, then reconciles one-for-one:
- every tool span the app emitted is matched by `transactionId` against Revenium's own line items (read key, GETs only);
- the line items are compared per tool against Revenium's analytics;
- line items don't return `durationMs`, `success`, agent, `agenticJobId` or organization, so those are checked per event against what the bridge sent.

The generator sets a job, organization and product on agent spans. About 30% of its tool spans name their own agent, including some whose agent span ends late or is exported after the tool. So attribution through a gap and through a late parent is checked on every soak event.

The chaos:
- SIGKILL, including one aimed at the moment a POST returns, before the event is marked sent;
- SIGTERM, including one under a backlog;
- a 10-minute outage: the bridge is SIGKILLed and kept down while spans keep arriving, then restarted and SIGTERMed under the backlog;
- collector restarts;
- rename rotation: the 3-hour soak rotated 3 times, each followed live; soak6b rotated once, picked up after a restart; soak6c rotated once, followed live.

A run FAILs if:
- any span that reached the collector isn't billed exactly once;
- any value is wrong, attribution included;
- there's an extra row;
- any planned chaos event didn't run.

The two 1-hour soaks, the 3-hour soak and the load test ran at the same time, under separate tool prefixes and collector ports, sharing one key.

## A note on Revenium line items

The event without a line item (`ea72491f-735b-5e13-a63f-bc19c5d1105d`) is a `soak6a_lookup` event sent 14 seconds into the soak, when the soak's tool names were new to Revenium. What we can see:
- the bridge's outbox body matches the generator's ledger on every field;
- it was posted once and Revenium answered 201;
- Revenium's analytics counts all 496 `soak6a_lookup` events, this one included;
- the line-item pull was complete (every row the team holds, checked against the row count), and the event was still missing on a separate recheck pull ([recheck](verification/results/soak-soak6a/RESULT.recheck.md)).

Our live acceptance run on 11/4 (its record is outside this repo; see the README's [Verified live](README.md#verified-live)) saw the same thing: the first events a new tenant received were accepted and counted in analytics, with no line items. Our reading is that a line item can be lost when Revenium first sees a new tool name, close in time to another new one. We haven't proven that from Revenium's side; the bridge has no way to see it. It is listed in the README's [Known limits](README.md#known-limits). Every other event in this soak, the two 1-hour soaks and the load test, and every rehearsal span that reached the collector, was billed exactly once.

The same soak also listed 2 spans whose attribution wait ran out before their agent span arrived; they were billed without the job, organization and product, and one also without its agent. That is the wait doing what the README says.

## Upstream loss: a finding about the OTel exporter, not the bridge

When the collector restarts, the app's exporter can drop spans before the collector ever sees them. With `opentelemetry-exporter-otlp-proto-http` 1.38.0 and SDK defaults, a refused connection is retried once, at once (backoff applies only to 429/502/503/504), and then the batch is dropped. Those tool calls are never billed by anything.

Measured:
- **9 of 481** in rehearse6's collector restart;
- **0** in soak6b and soak6c.

On 0.1.x the rehearsal lost 7 of 481 twice, and a 1-hour soak lost 3 of 1,036 ([soak5r3](verification/results/soak-soak5r3/run.log), [clean1](verification/results/soak-clean1/run.log), [soak5b](verification/results/soak-soak5b/RESULT.md)). An [independent check](verification/results/reviews/UPSTREAM_LOSS_CHECK.md) of the first 7 was done from the raw data by a reviewer who wasn't given our explanation. It found them in two failed export batches inside the collector's down window, and in no collector file, bridge state or Revenium row.

The soaks report these separately as "upstream loss" and don't count them against the bridge. We changed that rule after a run failed under the old one, and we're saying so here: the rule was changed after seeing a result, and the check above is what we based it on.

## What was found and fixed

In the order it happened. Every fix has a test that fails without it.

- **11/4–11/6.**
  - Double-billing paths after crashes, clock steps, and late duplicates past 24 hours.
  - Under load: input reading stopped during a long backlog, and SIGTERM was ignored under backlog.
- **11/7, two blind reviews of 0.1.x.**
  - A failed tool could be billed as a success, when its span status was written as an enum name.
  - The retry window ran from when an event was queued, not from its first POST.
  - Their other findings were fixed or, in the cut below, removed: a tool span that named its own agent lost its `invoke_agent` span's job, organization and product when that span came later; a state-file upgrade and a requeue after a 4xx could each double-bill; a free-text `error.type` with UNSET status billed as success. Those findings' records are outside this repo; the first and last have tests in `tests/test_review2.py`, and the soaks now check attribution on every event.
- **11/7–11/8, the cut.** The next reviews kept finding defects, and the two worst were in upgrade paths that no user had ever run. So 0.2.0 removes everything the core promise doesn't need:
  - state-file migrations (an older state file is refused);
  - `copytruncate` support;
  - requeue;
  - the `once` mode;
  - the outbox cap;
  - proxy support;
  - several flags;
  - the SDK-parity overlay.

  Then, test first:
  - a waited tool keeps the job, organization and product found below a missing ancestor, whether or not it names its agent;
  - no attribution wait ends while unread input remains, so a backlog after a restart is read before any tool is sent without its agent;
  - job ids up to Revenium's 255 characters;
  - unreadable span ids are logged;
  - status codes are read in any form, and an unreadable one never bills as a success.
- **11/8, from mutation testing.** Four test gaps that could change a bill if the code regressed: status codes as decimal strings and booleans, a whitespace `error.type`, waits ended by a trace scan, and `tail` never driven to a real send. Tests now kill each mutant.

## Mistakes in our own testing, and what they changed

- **The soaks never checked attribution until 11/8.** The generator set no job, organization or product, and no tool named its own agent, so the attribution defect a review found on 11/7 could have passed every soak. Now every soak checks all four on every event. A planted copy of that defect makes the reconcile fail.
- **The reconcile read at most about 40,000 line items.** The test team held about 31,000 rows when the 11/8 runs began and about 36,600 by the load test, so a later run would have silently undercounted. The limit is now about 200,000, and each result prints the team's row count.
- **A rehearsal passed while skipping half its chaos (11/7).** Any dropped chaos now fails the run.
- **The verdict didn't fail on a wrong `durationMs` or `success` in what the bridge sent (11/7).** Now it fails.

- **A suite test depended on the host's speed (12/27).** `test_the_ancestor_walk_is_capped` sent its 300 events with one `flush()`, which hands back after 5 seconds, so on a busy host it could fail with events still due. It now drains with the suite's `flush_all`. With the flush budget cut to 0.05 s the old test fails and the new one passes.

## Not covered

- **The Known limits** in the README: two instrumentation layers on one call (MCP), clock steps of more than an hour back or more than the wait forward, a dropped connection followed by a day-long refusal, an outage longer than 23 hours, proxies, the 10-second connect timeout, a stop longer than 3 rotations, inputs the collector doesn't write, a state file that isn't SQLite, a wrong address answered with another 4xx, a collector killed mid-line, an old state file moved aside, and `status` against a busy state file.
- **Spans lost before the collector** (above). The bridge bills what the collector writes.
- **Live network faults.** No hang, reset or added latency was injected between the bridge and Revenium. The soaks cover a bridge killed mid-send, an outage, SIGTERM under backlog and collector restarts. A response lost after the event landed, followed by a resend under the same key, is covered by the fakes and the property test. Revenium deduplicating such a resend was seen live on 11/4: a replay got back the original `id`.
- **Whether Revenium starts its 24-hour idempotency window on a refused request** (3xx, 401, 403, 404). The bridge assumes it doesn't. This hasn't been verified against Revenium.
- **An event held more than about 29 days before its first send.** Its 30-day duplicate guard is dated from when it was queued.
- **Throughput beyond one sender.** Sends are sequential, so one bridge tops out near 14 events/s. 429 and `Retry-After` are tested only against the fake: no run here got a 429.
- **Two collector rotations inside one POST** skip the middle file. A strict xfail marks this; the recipe rotates every 100 MB.
- **Multiple bridge instances sharing one input or one state file.**
- **`verification/RUNNING.md` followed from a fresh clone.** That was last done on 0.1.x (a90348d). The harness has gained the attribution checks since, and its own tests pass.
- **macOS, in part.** A clean-clone walkthrough of the README ran on macOS: install, CLI, `status`, `tail` against a dead address and SIGTERM, and the suite (356 passed, 1 xfailed). The long property run didn't finish inside our time limit, and the collector wasn't run there ([macOS](verification/results/cleanclone-macos-82109ba/RESULT.md)).
- **Where it ran.** The live runs and the four-Python suite ran on a plain Linux host. The property test, the mutation runs and two suite runs ran in sandboxes with network egress denied.

## Where we'd look next

- **The real Revenium against our fakes:** 429, `Retry-After`, and the refused-request question above.
- **Clock discipline:** the two clock-step limits are what a VM restore or a bad NTP step would hit.
- **Other frameworks' span shapes:** the fixtures are ADK and Strands. OpenAI Agents SDK and MCP traces haven't been captured from real runs.
