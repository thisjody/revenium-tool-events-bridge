"""Load supervisor for instance @SOAK@ (tool prefix @SOAK@_, collector port @PORT@), rendered by render.py.

Reads TWO lines from stdin: the metering key, then the read key. Memory only.
The metering key reaches the bridge through its environment; the read key is
used only for GETs in the reconciliation. Nothing key-bearing is logged or written.

Plan: stepped constant-rate generation (5, 10, 20 tool spans/s for 120 s each; drain between steps; stop after two
saturated steps or at the span budget), then a SIGTERM under backlog (a 60 s bridge outage while generating at
5/s, SIGTERM 4 s after the restart), then reconcile every @SOAK@_ span one-for-one with supervisor.py's
reconcile(). tools/load_analyze.py then writes RESULT.load.md (throughput, latency, ceiling, stalls).

  python -I tools/load_supervisor.py --team-id ID [--root DIR] [--python ..] [--otelcol ..] [--bridge-src ..]

Paths and the team id work exactly as in supervisor.py (flag, else env var, else default). --busy-guard is opt-in.
This supervisor never powers the machine off. See verification/RUNNING.md.
"""

from __future__ import annotations

import argparse
import fcntl
import importlib.util
import json
import os
import signal
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("harness_supervisor_@SOAK@", os.path.join(HERE, "supervisor.py"))
S = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(S)

BUDGET = 5900          # hard cap on tool spans across the whole test (about 4,650 are used)
DRAIN_RESERVE = 500    # kept back for the outage/drain stage
STEPS = [("s01_5eps", 5, 120), ("s02_10eps", 10, 120), ("s03_20eps", 20, 120)]
CLK = os.sysconf("SC_CLK_TCK")


class Procs(S.Procs):
    def start_bridge(self):
        env = self.base_env()
        env["REVENIUM_METERING_API_KEY"] = self._mk
        env["SOAK_SENDS"] = self.sends
        out = open(os.path.join(self.root, "logs", "bridge.log"), "ab")
        # bridge: sends paced at 100/s (fixed; Revenium's per-key limit); agent wait 120 s
        argv = [S.VENV_PY, "-I", os.path.join(S.TOOLS_DIR, "soak_bridge.py"), S.BRIDGE_SRC, "tail",
                "--input", self.input, "--state", self.state, "--max-wait-seconds", "120"]
        self.bridge = S.spawn(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                       env=env, start_new_session=True)
        if self.bridge_down_since is not None:
            self.down_intervals.append([self.bridge_down_since, time.time()])
            self.bridge_down_since = None
        self.log.event("bridge_up", pid=self.bridge.pid)


def proc_stat(pid):
    try:
        with open(f"/proc/{pid}/stat") as f:
            parts = f.read().rsplit(")", 1)[1].split()
        ticks = int(parts[11]) + int(parts[12])
        rss = 0
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    rss = int(line.split()[1])
        return ticks, rss
    except (OSError, IndexError, ValueError):
        return None, None


class Tracker:
    """Incremental view of the ledger (emitted tool spans) and sends.jsonl (POSTs)."""

    def __init__(self, root):
        self.ledger = os.path.join(root, "ledger.jsonl")
        self.sends_path = os.path.join(root, "logs", "sends.jsonl")
        self.lo = self.so = 0
        self.emitted = set()
        self.ok = set()
        self.n_sends = 0
        self.lock = threading.Lock()

    def _read(self, path, off):
        try:
            with open(path, "rb") as f:
                f.seek(off)
                data = f.read()
        except OSError:
            return off, []
        cut = data.rfind(b"\n") + 1
        return off + cut, data[:cut].splitlines()

    def update(self):
        with self.lock:
            self.lo, lines = self._read(self.ledger, self.lo)
            for raw in lines:
                if b'"kind": "emit"' in raw:
                    try:
                        self.emitted.add(json.loads(raw)["span_id"])
                    except (ValueError, KeyError):
                        pass
            self.so, lines = self._read(self.sends_path, self.so)
            for raw in lines:
                try:
                    r = json.loads(raw)
                except ValueError:
                    continue
                self.n_sends += 1
                if 200 <= int(r.get("status") or 0) < 300:
                    self.ok.add(r["tid"])

    def lag(self):
        with self.lock:
            return len(self.emitted) - len(self.ok)


def sampler(root, procs, tracker, stop, log):
    out = open(os.path.join(root, "logs", "samples.jsonl"), "a", buffering=1)
    while not stop.is_set():
        tracker.update()
        b = procs.bridge
        bpid = b.pid if (b and b.poll() is None) else None
        ticks, rss = proc_stat(bpid) if bpid else (None, None)
        cticks, crss = proc_stat(procs.collector.pid) if procs.collector and procs.collector.poll() is None else (None, None)
        counts = S.bridge_counts(procs.state)
        try:
            db = S.db_ro(procs.state)
            row = db.execute("SELECT value FROM meta WHERE key='offset'").fetchone()
            db.close()
            off = int(row[0]) if row else 0
        except Exception:
            off = None
        try:
            size = os.path.getsize(procs.input)
        except OSError:
            size = None
        with open("/proc/loadavg") as f:
            load1 = float(f.read().split()[0])
        rec = dict(t=time.time(), emitted=len(tracker.emitted), ok=len(tracker.ok), posts=tracker.n_sends,
                   lag=tracker.lag(), outbox_ready=counts.get("ready"), outbox_sent=counts.get("sent"),
                   pending=counts.get("pending"), dead_letter=counts.get("dead_letter"),
                   file_unread_bytes=(size - off) if (size is not None and off is not None) else None,
                   bridge_pid=bpid, bridge_ticks=ticks, bridge_rss_kb=rss, coll_ticks=cticks, coll_rss_kb=crss,
                   load1=load1)
        out.write(json.dumps(rec, sort_keys=True) + "\n")
        stop.wait(2.0)


def run_generator(root, label, rate, secs, seed, max_tools, log, procs, during=None):
    gen_out = open(os.path.join(root, "logs", "generator.log"), "ab")
    argv = [S.VENV_PY, os.path.join(S.TOOLS_DIR, "generator.py"), "--ledger", os.path.join(root, "ledger.jsonl"),
            "--duration-s", str(secs), "--seed", str(seed), "--max-tools", str(max_tools), "--late-max-s", "20",
            "--rate", str(rate), "--label", label, "--export-batch-size", "512",
            "--endpoint", f"http://127.0.0.1:{S.PORT}/v1/traces"]
    g = S.spawn(argv, stdin=subprocess.DEVNULL, stdout=gen_out, stderr=subprocess.STDOUT,
                         env=procs.base_env(), start_new_session=True)
    t0 = time.time()
    log.event("generator_up", label=label, rate=rate, secs=secs, pid=g.pid)
    while g.poll() is None:
        if during:
            during(time.time() - t0)
        if procs.bridge is not None and procs.bridge.poll() is not None and not getattr(procs, "planned_down", False):
            procs.bridge_gone("unexpected_exit")
            procs.start_bridge()
        time.sleep(0.25)
    log.event("generator_done", label=label, rc=g.returncode)
    return g.returncode


def wait_drained(tracker, procs, log, cap_s):
    t0 = time.time()
    while time.time() - t0 < cap_s:
        tracker.update()
        c = S.bridge_counts(procs.state)
        if tracker.lag() == 0 and not c.get("ready") and not c.get("pending"):
            return time.time() - t0
        if procs.bridge.poll() is not None and not getattr(procs, "planned_down", False):
            procs.bridge_gone("unexpected_exit")
            procs.start_bridge()
        time.sleep(1.0)
    return None


def run(root, mk, rk, log):
    procs = Procs(root, log, mk, dict(max_mb=100))  # the repo recipe's rotation size
    procs.planned_down = False
    tracker = Tracker(root)
    stop = threading.Event()
    load = {"steps": [], "drain": None, "sigterm_under_backlog": None, "skipped": [], "budget": BUDGET}

    log.stage("collector_start")
    ok = procs.start_collector()
    log.stage_exit("collector_start", 0 if ok else 1)
    if not ok:
        return 1, load
    log.stage("bridge_start")
    procs.start_bridge()
    time.sleep(2)
    log.stage_exit("bridge_start", 0 if procs.bridge.poll() is None else 1)
    log.event("argv_scan", hits=S.scan_argv(mk, rk))
    th = threading.Thread(target=sampler, args=(root, procs, tracker, stop, log), daemon=True)
    th.start()

    # ---- stepped rates
    log.stage("steps")
    saturated = 0
    seed = 7000
    last_saturated_label = None
    for label, rate, secs in STEPS:
        tracker.update()
        used = len(tracker.emitted)
        if saturated >= 2:
            load["skipped"].append({"label": label, "why": "two saturated steps already"})
            continue
        if used + rate * secs > BUDGET - DRAIN_RESERVE:
            load["skipped"].append({"label": label, "why": f"budget ({used} used)"})
            continue
        seed += 1
        t_a = time.time()
        run_generator(root, label, rate, secs, seed, int(rate * secs * 1.05) + 10, log, procs)
        t_b = time.time()
        tracker.update()
        lag_end = tracker.lag()
        st = {"label": label, "offered_target_eps": rate, "secs": secs, "gen_start": t_a, "gen_end": t_b,
              "lag_at_gen_end": lag_end}
        # saturation: backlog left at the end of the step well beyond what normal in-flight holds
        if lag_end > max(30, 0.15 * rate * secs):
            saturated += 1
            st["saturated"] = True
            last_saturated_label = label
        drained = wait_drained(tracker, procs, log, 1800)
        st["drain_after_s"] = drained
        st["drain_end"] = time.time()
        load["steps"].append(st)
        log.event("step_done", **{k: v for k, v in st.items() if k not in ("gen_start", "gen_end", "drain_end")})
        if drained is None:
            log.line("backlog did not drain within 30 min; stopping the steps")
            break
    log.stage_exit("steps", 0)

    # ---- SIGTERM while a backlog is being flushed: build it with a 60 s outage, then TERM during the drain
    log.stage("sigterm_under_backlog")
    seed += 1
    info = {}

    def during(t):
        if t >= 10 and "down_at" not in info:
            procs.planned_down = True
            b = procs.bridge
            info["down_at"] = time.time()
            b.send_signal(signal.SIGTERM)
            try:
                b.wait(60)
                info["idle_stop_exit_s"] = round(time.time() - info["down_at"], 2)
            except subprocess.TimeoutExpired:
                b.kill(); b.wait()
                info["idle_stop_exit_s"] = "sigkill after 60 s"
            procs.bridge_gone("outage_start")
        if t >= 70 and "up_at" not in info:
            info["up_at"] = time.time()
            procs.start_bridge()
        if "up_at" in info and t >= 70 + 4 and "sent_at" not in info:
            tracker.update()
            info["lag_at_term"] = tracker.lag()
            info["sent_at"] = time.time()
            b = procs.bridge
            b.send_signal(signal.SIGTERM)
            try:
                b.wait(60)
                info["exit_s"] = round(time.time() - info["sent_at"], 2)
                info["how"] = "exited on SIGTERM"
            except subprocess.TimeoutExpired:
                b.kill(); b.wait()
                info["exit_s"] = None
                info["how"] = "still running 60 s after SIGTERM; SIGKILLed"
            info["exit_rc"] = b.returncode
            procs.bridge_gone("sigterm_under_backlog")
            procs.start_bridge()
            procs.planned_down = False

    t_a = time.time()
    run_generator(root, "t01_outage_then_term_5eps", 5, 90, seed, 5 * 90 + 10, log, procs, during=during)
    info["drain_after_s"] = wait_drained(tracker, procs, log, 1800)
    info["window"] = [t_a, time.time()]
    load["sigterm_under_backlog"] = info
    log.event("sigterm_done", **{k: v for k, v in info.items() if k != "window"})
    log.stage_exit("sigterm_under_backlog", 0)

    log.stage("settle")
    time.sleep(60)
    log.stage_exit("settle", 0)
    log.stage("stop")
    procs.stop_collector()
    time.sleep(15)
    procs.kill_bridge(signal.SIGTERM, "final_sigterm")
    stop.set()
    th.join(10)
    final_counts = S.bridge_counts(procs.state)
    log.line(f"bridge final counts {final_counts} sends={S.sends_summary(procs.sends)}")
    log.stage_exit("stop", 0)

    with open(os.path.join(root, "load.json"), "w") as f:
        json.dump(load, f, indent=2, sort_keys=True)
    log.stage("reconcile")
    rc = S.reconcile(root, rk, log, [120, 720], procs.down_intervals, final_counts, suffix="")
    log.stage_exit("reconcile", rc)
    return rc, load


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="Load supervisor for instance @SOAK@ (see verification/RUNNING.md)")
    S.add_common_args(ap)
    return ap.parse_args(argv)


def main(argv=None):
    a = parse_args(argv)
    err = S.configure(a)
    if err:
        print(f"load_supervisor: {err}", file=sys.stderr, flush=True)
        return 2
    mk, rk = S.read_keys(sys.stdin)
    if mk is None:
        return 2
    root = os.path.abspath(a.root)
    os.makedirs(os.path.join(root, "logs"), exist_ok=True)
    os.umask(0o077)
    S.daemonize(root)
    log = S.Log(root)
    log.stage("setup")
    lockpath = os.path.join(root, "run.lock")
    lockfd = os.open(lockpath, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(lockfd, fcntl.LOCK_EX)
    S.take_busy_guard(a.busy_guard, lockpath, log)
    log.event("supervisor", pid=os.getpid(), profile="load", busy_guard=a.busy_guard, otelcol=S.OTELCOL,
              python=S.VENV_PY, bridge_src=S.BRIDGE_SRC)
    log.stage_exit("setup", 0)
    try:
        rc, _ = run(root, mk, rk, log)
    except Exception as e:
        import traceback
        log.line("supervisor error: " + "".join(traceback.format_exception_only(type(e), e)).strip())
        log.run.write(traceback.format_exc())
        rc = 1
    finally:
        S.cleanup_children(log)
    log.stage("key_scan")
    hyg = S.scan_files(root, mk, rk)
    hyg["argv_hits_at_end"] = S.scan_argv(mk, rk)
    with open(os.path.join(root, "key_hygiene.json"), "w") as f:
        json.dump(hyg, f, sort_keys=True)
    log.line(f"key hygiene {json.dumps(hyg, sort_keys=True)}")
    log.stage_exit("key_scan", 0 if not hyg["files_with_key_material"] and not hyg["argv_hits_at_end"] else 1)
    log.run.write("== done\n")
    log.line(f"supervisor finished rc={rc}")
    os.close(lockfd)  # releases the job-agent guard, if one was taken
    del mk, rk
    return rc


if __name__ == "__main__":
    sys.exit(main())
