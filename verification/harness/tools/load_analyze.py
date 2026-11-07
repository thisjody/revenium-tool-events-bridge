"""load_analyze.py [ROOT]: build ROOT/RESULT.load.md from a finished load run's files (no network, no keys).

ROOT defaults to this instance's directory. Run it after load_supervisor.py has written `== done` to logs/run.log.
"""

import json
import os
import re
import sys
from datetime import datetime, timezone

R = os.path.abspath(os.path.expanduser(sys.argv[1] if len(sys.argv) > 1 else
                                       os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
CLK = os.sysconf("SC_CLK_TCK")


def jl(p):
    out = []
    try:
        for line in open(p):
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    except OSError:
        pass
    return out


def iso(t):
    return datetime.fromtimestamp(t, tz=timezone.utc).strftime("%H:%M:%SZ")


def pct(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p * len(xs)))]


ledger = jl(os.path.join(R, "ledger.jsonl"))
sends = jl(os.path.join(R, "logs", "sends.jsonl"))
samples = jl(os.path.join(R, "logs", "samples.jsonl"))
load = json.load(open(os.path.join(R, "load.json")))
res = json.load(open(os.path.join(R, "result.json")))
hyg = json.load(open(os.path.join(R, "key_hygiene.json"))) if os.path.exists(os.path.join(R, "key_hygiene.json")) else {}
emits = [r for r in ledger if r.get("kind") == "emit"]
if not sends:
    sys.exit(f"load_analyze: no POSTs in {os.path.join(R, 'logs', 'sends.jsonl')}; nothing to analyze")
try:
    SHA = open(os.path.join(R, "DEPLOYED_SHA")).read().strip() or "unknown"
except OSError:
    SHA = "unknown"
NAME = "@SOAK@"
rs = {r["label"]: r["wall"] for r in ledger if r.get("kind") == "rate_start"}
re_ = {r["label"]: r["wall"] for r in ledger if r.get("kind") == "rate_end"}


def window_stats(a, b):
    d = b - a
    em = sum(1 for r in emits if a <= r["t"] <= b)
    sw = [s for s in sends if a <= s["t"] <= b]
    ok = [s for s in sw if 200 <= int(s.get("status") or 0) < 300]
    lat = [s["dt"] for s in sw if s.get("status")]
    # bridge overhead between POSTs (same pid, consecutive)
    gaps = []
    for x, y in zip(sw, sw[1:]):
        if x["pid"] == y["pid"]:
            g = y["t"] - (x["t"] + x["dt"])
            if 0 <= g < 1:
                gaps.append(g)
    smp = [s for s in samples if a <= s["t"] <= b]
    cpu = None
    pts = [s for s in smp if s.get("bridge_ticks") is not None]
    if len(pts) >= 2:
        tot, dur = 0.0, 0.0
        for x, y in zip(pts, pts[1:]):
            if x["bridge_pid"] == y["bridge_pid"]:
                tot += (y["bridge_ticks"] - x["bridge_ticks"]) / CLK
                dur += y["t"] - x["t"]
        cpu = 100 * tot / dur if dur else None
    lags = [s["lag"] for s in smp]
    slope = None
    if len(smp) >= 3:
        ts = [s["t"] for s in smp]
        mt, ml = sum(ts) / len(ts), sum(lags) / len(lags)
        den = sum((t - mt) ** 2 for t in ts)
        slope = sum((t - mt) * (l - ml) for t, l in zip(ts, lags)) / den if den else None
    statuses = {}
    for s in sw:
        statuses[str(s.get("status"))] = statuses.get(str(s.get("status")), 0) + 1
    return dict(dur=d, offered=em / d, delivered=len(ok) / d, posts=len(sw), p50=pct(lat, .5), p95=pct(lat, .95),
                p99=pct(lat, .99), pmax=max(lat) if lat else None, gap_med=pct(gaps, .5), cpu=cpu,
                rss=max((s["bridge_rss_kb"] or 0 for s in smp), default=0) / 1024,
                coll_rss=max((s["coll_rss_kb"] or 0 for s in smp), default=0) / 1024,
                load_max=max((s["load1"] for s in smp), default=None),
                lag0=lags[0] if lags else None, lag1=lags[-1] if lags else None, lagmax=max(lags) if lags else None,
                slope=slope, unread_max=max((s.get("file_unread_bytes") or 0 for s in smp), default=0),
                statuses=statuses, n_lat=len(lat))


f2 = lambda x, n=2: "-" if x is None else f"{x:.{n}f}"
L = []
v = res["verdict"]
L.append(f"# Revenium tool-events bridge load test {NAME} ({SHA}): correctness {v}\n")
L.append(f"Bridge commit {SHA}, `tail` mode, defaults (`--max-rps 100`, sequential sends), "
         f"`--max-wait-seconds 120`, collector rotation 100 MB (the repo recipe), against https://api.revenium.ai. "
         f"Window (span end times): {res['window']['first_end']} to {res['window']['last_end']}. Tool prefix `{NAME}_`.\n")
L.append("## 1. Throughput by step\n")
L.append("Offered = tool spans the generator emitted per second during the step; delivered = 2xx per second in the "
         "same window. Latency is per POST as seen by the bridge (HttpSender.send, includes a fresh TCP+TLS "
         "connection only when the kept-alive one is gone). Backlog = emitted minus 2xx'd, sampled every 2 s. Overhead = bridge time between "
         "one POST returning and the next starting (median).\n")
L.append("| step | secs | offered/s | delivered/s | POST p50 / p95 / p99 / max (ms) | overhead ms | backlog start / end / max | backlog slope /s | drain after (s) | bridge CPU % | bridge RSS MB | load1 max |")
L.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
sat_rates = []
for st in load["steps"]:
    lab = st["label"]
    a, b = rs.get(lab, st["gen_start"]), re_.get(lab, st["gen_end"])
    w = window_stats(a, b)
    if st.get("saturated"):
        sat_rates.append(w["delivered"])
    L.append(f"| {lab} | {w['dur']:.0f} | {w['offered']:.2f} | {w['delivered']:.2f} | "
             f"{f2(w['p50'] and w['p50']*1000,0)} / {f2(w['p95'] and w['p95']*1000,0)} / {f2(w['p99'] and w['p99']*1000,0)} / {f2(w['pmax'] and w['pmax']*1000,0)} | "
             f"{f2(w['gap_med'] and w['gap_med']*1000,1)} | {w['lag0']} / {w['lag1']} / {w['lagmax']} | {f2(w['slope'])} | "
             f"{f2(st.get('drain_after_s'),0)} | {f2(w['cpu'],1)} | {w['rss']:.0f} | {w['load_max']} |")
for s in load.get("skipped", []):
    L.append(f"\nSkipped: {s['label']} ({s['why']}).")
# whole-run latency + saturated delivery
allw = window_stats(min(s["t"] for s in sends), max(s["t"] for s in sends))
L.append(f"\nWhole run: {allw['posts']} POSTs, latency p50 {allw['p50']*1000:.0f} ms, p95 {allw['p95']*1000:.0f} ms, "
         f"p99 {allw['p99']*1000:.0f} ms, max {allw['pmax']*1000:.0f} ms; median bridge overhead between POSTs "
         f"{allw['gap_med']*1000:.1f} ms; collector RSS max {allw['coll_rss']:.0f} MB.")
# ceiling: delivered rate in every 10s bucket while backlog > 50
buckets = {}
for s in sends:
    if 200 <= int(s.get("status") or 0) < 300:
        buckets[int(s["t"] // 10)] = buckets.get(int(s["t"] // 10), 0) + 1
bl = {}
for s in samples:
    bl.setdefault(int(s["t"] // 10), []).append(s["lag"])
busy = [buckets.get(k, 0) / 10 for k, lags in bl.items() if min(lags) > 50 and k in buckets]
if busy:
    L.append(f"\n**Ceiling.** In every 10-second interval where the backlog stayed above 50 (the bridge never idle; "
             f"{len(busy)} intervals), delivery was median {pct(busy,.5):.2f}/s, p10 {pct(busy,.1):.2f}/s, p90 "
             f"{pct(busy,.9):.2f}/s, max {max(busy):.2f}/s. That is 1 / (POST latency + overhead): sends are "
             f"sequential, so one bridge instance cannot get near Revenium's 100 requests/s per key.")

L.append("\n## 2. SIGTERM under backlog\n")
t = load.get("sigterm_under_backlog")
if t:
    ex = "" if t.get("exit_s") is None else f" after {t['exit_s']} s"
    L.append(f"- 5 events/s for 90 s; bridge stopped 10 s in (idle stop exited in {t.get('idle_stop_exit_s')} s), restarted at 70 s; "
             f"SIGTERM 4 s after the restart with a backlog of {t.get('lag_at_term')}: **{t.get('how')}{ex}** (exit code {t.get('exit_rc')}).")
    L.append(f"- Bridge restarted at once; backlog drained {f2(t.get('drain_after_s'),0)} s later.")
d = load.get("drain")
if d:
    L.append("\n## Outage and drain\n")
if d:
    dr = d.get("drain_s_from_restart")
    L.append(f"- Generated {d['rate']}/s for {d['gen_secs']} s. Bridge stopped (SIGTERM, exited in {d.get('stop_exit_s')} s) "
             f"30 s in, restarted 600 s later.")
    L.append(f"- Backlog at restart: **{d.get('lag_at_restart')}** tool events (all of it unread collector output; the "
             f"outbox only fills as the bridge reads).")
    if dr:
        a, b = d["up_at"], d["up_at"] + dr
        w = window_stats(a, b)
        L.append(f"- Drained to zero **{dr:.0f} s** after restart: {d['lag_at_restart'] / dr:.2f} events/s net "
                 f"(delivered {w['delivered']:.2f}/s while the generator's last seconds still added). POST p50 "
                 f"{w['p50']*1000:.0f} ms, p95 {w['p95']*1000:.0f} ms. Statuses during the drain: {w['statuses']}.")
    else:
        L.append("- Did not drain within the 40-minute cap.")
    L.append(f"- Doubles across the whole run, this stage included: {len(res['billed_twice'])} (see section 5).")

L.append("\n## 3. Rate limit\n")
n429 = sum(1 for s in sends if s.get("status") == 429)
L.append(f"- 429 responses in the run: {n429}. Statuses: {res['post_status_histogram']}.")
L.append(f"- The steps stop at 20/s and the run is capped at {load.get('budget')} tool spans, "
         "well under Revenium's 100 requests/s per key; the over-limit case is not run.")
dts = [x["dt"] for x in sends]
L.append("\n## 4. Stalls\n")
L.append(f"- POSTs over 2.9 s: {sum(d > 2.9 for d in dts)}; over 5 s: {sum(d > 5 for d in dts)}; over 9 s: {sum(d > 9 for d in dts)} "
         f"of {len(dts)}. Time in POSTs over 2.9 s: {100*sum(d for d in dts if d > 2.9)/max(sum(dts),1e-9):.1f}% of send time. "
         f"Mean POST {1000*sum(dts)/len(dts):.0f} ms.")
L.append(f"- Slowest 10 POSTs (s): {[round(d, 2) for d in sorted(dts)[-10:]]}")
# reconciliation part from the soak-format RESULT.md
rec = open(os.path.join(R, "RESULT.md")).read() if os.path.exists(os.path.join(R, "RESULT.md")) else ""
rec = re.sub(r"^# .*\n", "", rec)
rec = rec.replace("## One-for-one reconciliation", "## 5. Correctness: one-for-one reconciliation", 1)
L.append("\n" + rec.strip())
L.append("\n## 6. Key hygiene\n")
L.append(f"- Supervisor scan of {R} (full keys everywhere; bare prefixes outside tools/, venv/, bin/, bridge/): "
         f"{json.dumps(hyg, sort_keys=True)}")
open(os.path.join(R, "RESULT.load.md"), "w").write("\n".join(L) + "\n")
print("\n".join(L))
