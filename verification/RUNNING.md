# Running the live checks

These are the two harnesses behind the live results in [VERIFICATION.md](../VERIFICATION.md): a **chaos soak** and a **load test**. Both run the bridge from a commit of this repo against real Revenium. They generate tool spans with the real OpenTelemetry Python SDK, pass them through a local otelcol-contrib running this repo's recipe, and let the bridge tail the collector's file and POST them. Then they reconcile every span one-for-one against Revenium's line items, using a read key.

```
verification/
  RUNNING.md            this file
  harness/
    prepare.sh          build one instance from a commit: render + git archive of src/ + DEPLOYED_SHA + namespace check
    render.py           write an instance's tools/ with its NAME (tool prefix NAME_) and collector PORT
    pytest.ini          the harness's own tests (not part of the repo's main pytest run)
    tests/              test_harness.py, test_portable.py, test_attribution_*.py (soakfakes.py: offline OTel, collector and bridge fakes)
    tools/
      supervisor.py     the soak: collector, generator, bridge, chaos, reconcile, RESULT.md
      load_supervisor.py  the load test: stepped rates, SIGTERM under backlog, reconcile
      load_analyze.py   RESULT.load.md from a finished load run (no network)
      generator.py      OTel SDK span generator (phases, or --rate for the load test)
      soak_bridge.py    runs the bridge's own CLI and logs each POST's outcome (never the key, headers or body)
      collector.tmpl.yaml  the repo recipe's processors, file exporter only, 1 MB rotation for the soak
```

The harness's own tests need Python, pytest, `bash`, `git`, `tar` and `pgrep`, and they run inside a git checkout of this repo (one test builds an instance from `HEAD` with `prepare.sh`; another compares the generator's span mix with commit `354ec5e`'s and is skipped without that history). They don't touch the network, any key or the OTel SDK: the attribution tests drive the real generator with a fake tracer, pass its spans through the recipe's own keep-lists, run this repo's bridge on them in a subprocess, and reconcile with Revenium's line items faked from the bridge's bodies. One of them plants a defect: the bridge with commit 9a992ca reverted must FAIL the reconcile, and the real bridge must PASS:

```bash
cd verification/harness && python3 -m pytest -q        # 63 tests, under a minute
```

## 1. Prerequisites

Use a Linux x86_64 box. The supervisors read `/proc` for the argv key scan and for the load test's CPU and RSS samples, and they need `bash`, `git`, `tar` and `pgrep` (procps).

**Python** 3.10 or later; the recorded runs used the host's Python 3.11. The bridge is stdlib-only. The generator imports `opentelemetry.trace`, `opentelemetry.context`, `opentelemetry.sdk.trace`, `opentelemetry.sdk.trace.export`, `opentelemetry.sdk.resources` and `opentelemetry.exporter.otlp.proto.http.trace_exporter`. Install exactly the versions the recorded runs used:

```bash
set -euo pipefail
H=$HOME/rteb                     # anywhere; this file uses $H throughout
mkdir -p "$H/bin"
python3.11 -m venv "$H/venv"
"$H/venv/bin/pip" install opentelemetry-api==1.38.0 opentelemetry-sdk==1.38.0 opentelemetry-exporter-otlp-proto-http==1.38.0
```

The exporter version matters for one figure. On a refused connection, 1.38.0 retries once and then drops the batch. That is the "upstream loss" in section 4.

**otelcol-contrib v0.139.0**, the version the recipe was tested with:

```bash
set -euo pipefail
cd "$H/bin" || exit 1
V=0.139.0
curl -fsSLO "https://github.com/open-telemetry/opentelemetry-collector-releases/releases/download/v${V}/otelcol-contrib_${V}_linux_amd64.tar.gz"
curl -fsSLO "https://github.com/open-telemetry/opentelemetry-collector-releases/releases/download/v${V}/opentelemetry-collector-releases_otelcol-contrib_checksums.txt"
grep " otelcol-contrib_${V}_linux_amd64.tar.gz\$" opentelemetry-collector-releases_otelcol-contrib_checksums.txt | sha256sum -c -
tar -xzf "otelcol-contrib_${V}_linux_amd64.tar.gz" otelcol-contrib
./otelcol-contrib --version
```

**A Revenium account** (the free plan works) with:
- a **metering key** (`rev_mk_...`), which the bridge sends with;
- a **read key** (`rev_rk_...`), which the reconciliation uses for GETs only: line items at `GET /profitstream/v2/api/sources/metrics/tool/events?teamId=...` (header `x-api-key`) and analytics at `GET /api/v2/analytics/{top-tools-by-call-count,tool-success-rate,tool-latency}` (`Authorization: Bearer`);
- the **team id** those keys belong to. It goes in `REVENIUM_TEAM_ID` or `--team-id`. The supervisor exits with code 2 before reading any key if the id is missing, and it accepts only letters, digits, `-` and `_`.

Use a team with no other traffic. The reconciliation pages through every tool-event line item in the team and keeps the ones with this instance's prefix. It asks for 500 a page, but Revenium answered with 100 a page in every recorded run, and it stops after 2,001 pages, so it can read about 200,000 rows. The recorded team held about 36,000 before the 11/8 runs. Other traffic slows that down, and a busy team will hit the limit. Use a fresh team, or watch the `total_elements` in the result's pull lines.

## 2. Configuration

Each setting is taken from the flag, else the env var, else the default:

| flag | env | default | what |
|---|---|---|---|
| `--team-id` | `REVENIUM_TEAM_ID` | none: required | the team the read key can see |
| `--python` | `HARNESS_PYTHON` | the interpreter running the supervisor | runs the generator (needs the OTel SDK) and the bridge |
| `--otelcol` | `OTELCOL_BIN` | `<instance>/bin/otelcol-contrib`, else `otelcol-contrib` on `PATH` | the collector |
| `--bridge-src` | `BRIDGE_SRC` | `<instance>/bridge/src` (prepare.sh puts it there) | the bridge code under test |
| `--root` | | the instance directory | where logs, state and results go |
| `--seed` (soak only) | | the profile's seed | the generator's seed; for `full`, also the kill schedule |
| `--chaos-shift-s` (soak only) | | 0 | adds N seconds to every scheduled chaos time (for `full`, to the schedule built from the seed) |
| `--busy-guard` | | **off** | holds a transient `job-agent` systemd unit (`sudo -n systemd-run`) for the run, so an idle-shutdown script that treats that unit as busy leaves the machine up |
| `--power-off` (soak only) | | **off** | at the end of a `full` or `hour` run, `sudo -n shutdown -h now`, unless another harness supervisor or mutmut is still running |

Nothing calls `sudo` unless you pass `--busy-guard` or `--power-off`. The load supervisor never powers off.

**Keys** are read from **stdin, two lines**: the metering key, then the read key. They are held in memory only. The metering key reaches each bridge start through that child's environment, never argv and never disk. A run checks both prefixes and stops (exit 2) if they're wrong. Feed them with a shell builtin so they never appear in any process's argv. The supervisor scans every `/proc/*/cmdline` on the machine for the keys and for the bare `rev_mk_` / `rev_rk_` prefixes, so a key typed into a command line shows up as a hit:

```bash
read -rs MK; read -rs RK          # paste each key, Enter after each; nothing echoes
printf '%s\n%s\n' "$MK" "$RK" | <supervisor command>
unset MK RK
```

## 3. Run

### Build an instance

```bash
set -euo pipefail
cd /path/to/revenium-tool-events-bridge || exit 1
verification/harness/prepare.sh soak1 14391 "$H/soak1"          # NAME PORT DEST [BRIDGE_REF, default HEAD]
```

`NAME` is 2 to 24 lowercase letters and digits, starting with a letter. It becomes the tool prefix (`soak1_lookup`, `soak1_search`, `soak1_fetch`, `soak1_compute`, `soak1_write`, `soak1_delegate`). The reconciliation counts only rows with that prefix, so pick a name no real tool in the team starts with. `PORT` is the collector's OTLP/HTTP port on 127.0.0.1. `prepare.sh` copies `git archive <ref> src`, so it tests a **commit**: uncommitted changes are not in the instance. It refuses if `DEST` exists. It also checks that the harness's transactionId namespace equals the bridge's `TOOL_EVENT_NAMESPACE`, and the supervisor checks this again at start.

### Rehearse first (7 minutes of spans, about 15 to 20 minutes in all)

```bash
set -euo pipefail
export REVENIUM_TEAM_ID=YOUR_TEAM_ID OTELCOL_BIN=$H/bin/otelcol-contrib
read -rs MK; read -rs RK
printf '%s\n%s\n' "$MK" "$RK" | "$H/venv/bin/python" -I "$H/soak1/tools/supervisor.py" --profile rehearse
unset MK RK
tail -f "$H/soak1/logs/run.log"            # stages print as "== <stage>" / "== <stage> exit N"; the run ends at "== done"
```

The supervisor detaches: double fork and `setsid`, `SIGHUP` ignored. It prints `supervisor detached, pid N` and keeps running if your ssh session ends. `rehearse` runs every chaos kind in 420 s of spans, then settles, stops and reconciles. Read `$H/soak1/RESULT.md` before you start anything longer. Each run needs a fresh instance, so prepare a new `DEST` for every profile. A reused root appends to the old ledger.

### Then `hour`, then `full`

Read the keys again (`read -rs MK; read -rs RK`) before each command that pipes them, and `unset MK RK` after.

```bash
verification/harness/prepare.sh soak2 14392 "$H/soak2"
printf '%s\n%s\n' "$MK" "$RK" | "$H/venv/bin/python" -I "$H/soak2/tools/supervisor.py" --profile hour --seed 2
verification/harness/prepare.sh soak3 14393 "$H/soak3"
printf '%s\n%s\n' "$MK" "$RK" | "$H/venv/bin/python" -I "$H/soak3/tools/supervisor.py" --profile full --seed 61107
```

| profile | spans for | then | wall time, about | chaos |
|---|---|---|---|---|
| `smoke` | 180 s | settle 60 s, pulls at +60 s and +150 s | 7 min | one SIGKILL |
| `rehearse` | 420 s | settle 90 s, pulls at +60 s and +150 s | 15 to 20 min | kill, kill_mid_send, term, outage (45 s), collector_restart, kill; forced quiet 60 s at t+330 s |
| `hour` | 3,600 s | settle 1,200 s, pulls at +120 s and +720 s | 1 h 45 min | kill, kill_mid_send, term, outage (600 s), collector_restart, kill, kill |
| `full` | 10,800 s | settle 1,200 s, pulls at +120 s and +720 s | 3 h 40 min | kill_mid_send, term, outage (600 s), collector_restart, 6 kills at seeded times (0.5 to 30 s down); forced quiet 25 min at t+6,800 s |

Before it exits, the generator waits up to `late_max_s + 5` seconds so its late parent spans are exported; the supervisor's settle starts after that.

To re-check a finished run later (one pull, no wait): `printf ... | "$H/venv/bin/python" -I "$H/soak1/tools/supervisor.py" --reconcile-only`. That writes `RESULT.recheck.md` and `result.recheck.json`. The recheck carries the run's dropped chaos from `result.json`, so it can't turn that FAIL into a PASS. If `result.json` is missing, unreadable or not the expected shape, it logs `recheck_without_prior_result` and can't know about dropped chaos. It doesn't carry the bridge down intervals, the rotation and SIGTERM data or the key hygiene, so those sections are empty in the recheck: read them in the original `RESULT.md`.

### The load test

```bash
verification/harness/prepare.sh load1 14396 "$H/load1"
printf '%s\n%s\n' "$MK" "$RK" | "$H/venv/bin/python" -I "$H/load1/tools/load_supervisor.py"
# after "== done" in $H/load1/logs/run.log:
"$H/venv/bin/python" -I "$H/load1/tools/load_analyze.py"          # writes $H/load1/RESULT.load.md
```

The load test has two stages:
- **Stepped constant rates:** 5, 10 and 20 tool spans/s for 120 s each, with sends paced at 100/s (fixed in the bridge) and a drain between steps. A step counts as saturated when its backlog at the end exceeds max(30, 15% of the step's spans). The steps stop after two saturated steps, or before a step that would take the run past 5,400 spans (a 5,900 budget less 500 kept for the next stage). With these three steps that budget never binds.
- **SIGTERM under backlog:** 5/s for 90 s. The bridge is stopped at 10 s and restarted at 70 s, then sent SIGTERM 4 s after the restart. The result records the backlog at that moment, how long the bridge took to exit, and how long the backlog took to drain.

It then reconciles exactly like the soak (`RESULT.md`, `result.json`). `RESULT.load.md` adds, per step: offered and delivered rate, POST latency p50/p95/p99/max, bridge overhead between POSTs, backlog start/end/max and slope, drain time, bridge CPU and RSS. It also gives the delivered ceiling while the bridge was never idle, 429s, and slow POSTs (over 2.9 s, 5 s, 9 s). Its key scan goes to `key_hygiene.json`.

### Several instances at once

Give each instance a distinct **NAME** (prefix), **PORT** and **seed**. Instances can share one team and one pair of keys, because each one counts only rows with its own prefix:

```bash
for i in 1 2 3; do verification/harness/prepare.sh "soakp$i" "1440$i" "$H/soakp$i"; done
for i in 1 2 3; do
  printf '%s\n%s\n' "$MK" "$RK" | "$H/venv/bin/python" -I "$H/soakp$i/tools/supervisor.py" --profile hour --seed "$i" --chaos-shift-s $((150 * (i - 1)))
done
```

`--chaos-shift-s` staggers the fixed schedules so the instances aren't all killed at the same second. Don't shift a schedule past its profile's duration: chaos that never runs fails the verdict. Every bridge paces its sends at 100/s, Revenium's per-key limit, so instances sharing a key can together go over it while they drain a backlog. Revenium then answers 429, and the bridge waits and resends under the same key; nothing is shed. A load run can share the box with soaks. Its prefix keeps its rows apart.

## 4. Reading RESULT.md

The first line is `# Revenium tool-events bridge soak <NAME> (<sha>): PASS|FAIL`. `<sha>` comes from `DEPLOYED_SHA`. `result.json` holds every field below plus the raw data.

**Verdict rule** (`verdict()` in `supervisor.py`). PASS if and only if all of these hold:
- **billed exactly once** = **ledger tool spans** − **upstream loss**;
- **billed twice** = 0;
- **value mismatches** = 0;
- **extras** = 0;
- **planned chaos that never ran** is empty.

Otherwise the run FAILs. A dead-lettered span is not billed, so it fails the first check. A bridge-side body mismatch (a wrong `toolId`, `timestamp`, `durationMs`, `success`, `agent`, `agenticJobId`, `organizationName` or `productName` in what the bridge sent) also FAILs the run. Some lines are reported but **not** part of the verdict: the dead-letter count, the POST status histogram, the content canaries, the analytics table, Revenium's line-item `product`, attribution after an expired wait and the key hygiene. Read them, but the verdict doesn't check them for you. A key-hygiene hit makes the `key_scan` stage exit 1 in `logs/run.log`.

| line | meaning |
|---|---|
| Planned chaos that never ran | scheduled chaos still queued when the generator finished. Any entry fails the verdict |
| **Upstream loss** | spans the app could not get to the collector. The generator's OTLP export failed and never succeeded, the span is in no collector file, the bridge has no record of it, and nothing was POSTed for it (`is_upstream_lost()`). These are spans the bridge never saw, so they are reported and taken out of what it owes. In the recorded rehearsal, 7 spans that ended during the collector restart were lost this way, because the exporter drops a batch after one retry on a refused connection. A real app on that exporter loses spans the same way. Any other missing span still fails the run |
| Window | first and last span end time in the ledger |
| Tool spans the generator wrote (ledger) | every `execute_tool` span the generator ended: what should be billed |
| Exported OK / export failed | ledger spans in an export the collector accepted / in exports that only failed |
| Found in collector output files | ledger spans present in the current or a rotated collector file |
| **Billed exactly once** | spans with exactly one line item for their transactionId (UUIDv5 of `trace_id:span_id` in the bridge namespace), with the right `toolId` and a `timestamp` equal to the span's end, to the millisecond |
| Missing | spans with no line item. Each is listed with the bridge's state for it (`absent`, `done`, `dead_letter`, or the outbox state such as `ready`, `sent` or `dead`), its POST statuses, export status, which collector files hold it, and whether its file rotated while the bridge was down |
| Billed twice | transactionIds with more than one line item |
| Value mismatches | one line item, but the wrong `toolId` or `timestamp` |
| Extras | rows with this prefix, inside the window (first end − 2 min to last end + 60 min), that are not in the ledger |
| Bridge-side body mismatches | the bridge's outbox body against the ledger: `toolId`, `timestamp`, `durationMs`, `success`, and the attribution: `agent`, `agenticJobId`, `organizationName`, `productName`. A field the ledger leaves empty must be absent from the body. This is how those fields are checked per event, because line items return none of them but `product`. Each entry lists the fields; attribution fields also show `[sent, expected]`. `Outbox bodies checked` says how many ledger spans still had a body to check. A ledger from before attribution (a recheck of an older run) is checked on the first four fields only |
| Attribution after an expired wait | spans the bridge's log says it sent after their wait ran out (`an ancestor span never arrived`). A kill or outage can run a late agent's wait out while the bridge is down, and the bridge then sends what it knows, so their attribution differences are listed with `[sent, expected]` and not part of the verdict. Their other fields still are. Expect none in a run whose chaos kept every wait short |
| Revenium line-item product | information only, not part of the verdict. `result.json` `live_product` holds, per row billed once, the line item's `product` beside the `productName` the bridge sent; `RESULT.md` gives the counts |
| Dead-letter rows | rows in the bridge's `dead_letter` table |
| POST statuses / transactionIds posted / posted more than once | from `logs/sends.jsonl`, one line per POST attempt. Posting a transactionId more than once is expected after a kill: the resend uses the same Idempotency-Key |
| Bridge final counts | the outbox by state, plus `pending`, `dead_letter` and `done`, read from the state file after the final SIGTERM |
| Content canaries | lines in the collector's output containing `CANARY`. The generator plants canaries in tool arguments, exception messages, status messages and a resource attribute, and the recipe should strip them all. Expect 0 |
| Analytics per tool | per tool, the ledger's count, success % and mean non-zero duration against the analytics endpoints. Comparison only: Revenium leaves 0 ms durations out of latency |
| Line-item pulls | per pull: delay, total and unique rows, pages, prefix rows, prefix rows in the window, matched. If the unique count is short of the total, the pull is retried sorted by `created` |
| Bridge down intervals | wall-clock spans when the bridge was not running |
| Rotations and SIGTERMs | rotated collector files; the bridge's "input file rotated" and "replaced while the bridge was stopped" log lines; chaos deferred near a rotation; each SIGTERM's backlog, exit time and exit code |
| Key hygiene | the end-of-run scan. A full metering or read key anywhere under the root counts as a hit, including `tools/`, `venv/`, `bin/` and `bridge/`. A bare `rev_mk_` / `rev_rk_` prefix counts too, except in those four directories, where harness and third-party code mention the prefixes. `argv_hits_at_end` counts processes whose cmdline holds a key or a prefix. Expect `files_with_key_material: 0` and `argv_hits_at_end: 0` |

The files under the root:
- `ledger.jsonl`: the generator's emit and export records. Each emit carries the `agent`, `job_id`, `organization` and `product` the bridge should send for that span (empty = not sent), `own_agent`, and `agent_ends` (`normal`, `late`, `after_flush`, or empty for an orphan);
- `logs/sends.jsonl`: POST outcomes;
- `logs/events.jsonl` and `logs/run.log`: what the supervisor did and when;
- `logs/{collector,bridge,generator}.log`;
- `state/state.db`: the bridge's state;
- `otel/`: the collector's output.

Files are written with umask 077.

## 5. The chaos kinds

Times count from generator start. `hold` is the number after the kind in the schedule.

- **kill:** SIGKILL the bridge, restart it `hold` seconds later.
- **kill_mid_send:** wait, up to 900 s, for `sends.jsonl` to grow, then SIGKILL at once. A line there is written the moment a POST returns, so the kill lands just after a response, before or around the bridge recording the event as sent. The restarted bridge must not bill it a second time. If nothing is sent in 900 s, the kill happens anyway and is logged as `sigkill_mid_send_timeout`. Restart after `hold`.
- **term:** SIGTERM the bridge. Records the exit time, exit code and the backlog. Restart after `hold`.
- **outage:** SIGKILL the bridge and keep generating for `hold` seconds, which builds a backlog in the collector file, possibly across a rotation. Then restart it. 3 s after the restart, SIGTERM it while it drains the backlog, which measures stop time under load. Restart again 1 s later.
- **collector_restart:** SIGTERM the collector, wait `hold` seconds, start it again. Spans the app exports in that gap can be refused, and they show up as upstream loss.
- **Rotation deferral:** the collector rotates its file at 1 MB in the soak and keeps up to 200 backups. While the current file is within 60 KB of the 1 MB rotation (within 750 KB of it for an outage), any chaos except collector_restart waits. Each deferral is logged as `chaos_deferred_near_rotation` and listed under Rotations. It stops the harness from stacking the known rotation-while-down limit on top of a crash. The README documents that limit.
- **Forced quiet:** the generator emits nothing at all, no new traces and no late parent ends, for the window given. That's 25 min in `full`, so the bridge's kept-alive connection sits idle long enough to be closed at the far end, and the bridge must recover from that.
- **Unplanned exits:** if the bridge exits on its own, it is logged as `unexpected_exit` and restarted 2 s later. If the collector exits on its own, it is logged and restarted.

The generator itself varies the traces:
- steady, burst and quiet phases;
- agent → LLM call → tool chains;
- nested agents inside a `_delegate` tool;
- orphan tools with no agent;
- parent agent spans that end up to `late_max_s` after their tools;
- tools exported before their agent span exists;
- attribution (README, "What an event carries"): every top-level agent span carries `revenium.job.id`, `revenium.organization.name` and `revenium.product.name`, some names with a space, all under the instance prefix; a nested sub-agent carries none of them (40%), all of its own (30%) or some of its own (30%); about 30% of tool spans name their own agent in `gen_ai.agent.name`, as ADK does, late and flushed-early tools included. The expected values follow the bridge's rule: walk up to and including the nearest agent span, taking the first job, organization and product found; the agent is the tool's own name, else that agent span's; the resource is the fallback (the generator's resource carries none). These choices use their own random stream, so a seed gives the same traces, durations and outcomes as before they were added;
- 0 ms and sub-millisecond durations;
- an 8% failure rate.

## 6. What a run costs

Every generated tool span becomes one tool event sent to Revenium with the metering key. Retries and post-crash resends carry the same Idempotency-Key and are not stored twice. Auto-registered tools are created with no pricing. Most events also carry an `agenticJobId` (`NAME-job-NNN`, `NAME.sub-job-NN`) for a job nobody created, and `organizationName` / `productName` values under the instance prefix. The README's live run saw a tool event naming an unseen job accepted with no job created; whether Revenium creates an organization or product for a name it hasn't seen has not been checked, so use a team where that wouldn't matter. Line-item pulls and analytics calls are reads.

| profile | tool events sent (cap) | measured |
|---|---|---|
| `smoke` | up to 250 | tens |
| `rehearse` | up to 600 | 481 |
| `hour` | up to 2,600 | 1,036 and 1,259 (two instances, schedules 150 s apart) |
| `full` | up to 8,000 | 2,644 (run before the harness was packaged, same profile) |
| load test | about 4,900 at most (the generators' caps) | 4,654 |

Reads per run: two line-item pulls, each `ceil(team rows / 100)` GETs at the page size Revenium returned, plus a re-sorted retry if a pull came back short, and three analytics GETs. Check your plan's event allowance before you run `full` or several instances at once.
