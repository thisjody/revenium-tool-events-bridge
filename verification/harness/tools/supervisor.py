"""Soak supervisor for instance @SOAK@ (tool prefix @SOAK@_, collector port @PORT@), rendered by render.py.

Reads TWO lines from stdin at start: the metering key, then the read key.
Holds them in memory only. The metering key goes to each bridge start through
the child's environment (never argv, never disk); the read key is used only for
GET requests in the final reconciliation. No key is ever logged or written.

Then detaches (double fork + setsid) so it survives the terminal, and runs:
collector -> generator -> bridge tail (with scheduled chaos) -> settle -> drain
-> reconcile against Revenium (GET only) -> RESULT.md / result.json -> done.

  python -I tools/supervisor.py --team-id ID --profile smoke|rehearse|hour|full [--root DIR] [options]
  python -I tools/supervisor.py --team-id ID --reconcile-only [--root DIR]   # re-check a finished run

Paths (flag, else env var, else default):
  --python      HARNESS_PYTHON   interpreter for the generator and the bridge (needs the OTel SDK); default: this one
  --otelcol     OTELCOL_BIN      otelcol-contrib binary; default: <instance>/bin/otelcol-contrib, else on PATH
  --bridge-src  BRIDGE_SRC       the bridge's src/ dir; default: <instance>/bridge/src (prepare.sh puts it there)
  --team-id     REVENIUM_TEAM_ID the Revenium team the read key can see; required
Opt-in, off by default:
  --busy-guard  hold a `job-agent` systemd unit (sudo -n systemd-run) for the run, for an idle-shutdown script
  --power-off   `sudo -n shutdown -h now` at the end, for the full/hour profiles, if no other harness is running
See verification/RUNNING.md.
"""

from __future__ import annotations

import argparse
import calendar
import fcntl
import json
import os
import random
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone

HOME = os.path.expanduser("~")
TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
SOAK = os.path.dirname(TOOLS_DIR)  # the instance directory render.py wrote
VENV_PY = os.environ.get("HARNESS_PYTHON") or sys.executable
OTELCOL = os.environ.get("OTELCOL_BIN") or (
    os.path.join(SOAK, "bin", "otelcol-contrib") if os.path.exists(os.path.join(SOAK, "bin", "otelcol-contrib"))
    else (shutil.which("otelcol-contrib") or os.path.join(SOAK, "bin", "otelcol-contrib")))
BRIDGE_SRC = os.environ.get("BRIDGE_SRC") or os.path.join(SOAK, "bridge", "src")
TEAM = os.environ.get("REVENIUM_TEAM_ID", "")
TEAM_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
P = "https://api.revenium.ai/profitstream"
A = "https://app.revenium.ai"
NS = uuid.UUID("6f1f3c0e-5b7a-4d1e-9a52-3e0b8c6d2a41")  # must equal the bridge's events.TOOL_EVENT_NAMESPACE (checked at start)
PORT = @PORT@

# shutdown / guard say whether a profile is ELIGIBLE for --power-off / --busy-guard. Neither happens
# unless its flag is passed: both are off by default.
PROFILES = {
    "smoke": dict(
        duration_s=180, max_tools=250, seed=20261106, late_max_s=20,
        gen_args=["--steady-gap-s", "6", "--burst-traces", "3,5", "--quiet-min-s", "20", "--quiet-max-s", "40",
                  "--steady-min-s", "40", "--steady-max-s", "60"],
        max_wait_s=30, max_mb=1, settle_s=60, pulls=[60, 150],
        chaos=[(90, "kill", 3.0)],
        shutdown=False, guard=True,
    ),
    "full": dict(
        duration_s=10800, max_tools=8000, seed=61107, late_max_s=300,
        gen_args=["--steady-gap-s", "6"],
        max_wait_s=900, max_mb=1, settle_s=1200, pulls=[120, 720],
        chaos=None,  # built below from the seed
        forced_quiet=(6800, 1500),  # 25 min with no spans: the kept-alive connection sits idle, then must recover
        shutdown=True, guard=True,
    ),
    # One hour, every chaos kind, its own schedule per seed; reconciled like full.
    "hour": dict(
        duration_s=3600, max_tools=2600, seed=0, late_max_s=300,
        gen_args=["--steady-gap-s", "6"],
        max_wait_s=900, max_mb=1, settle_s=1200, pulls=[120, 720],
        chaos=[(300, "kill", 8.0), (700, "kill_mid_send", 4.0), (1100, "term", 5.0), (1500, "outage", 600.0),
               (2400, "collector_restart", 3.0), (2800, "kill", 15.0), (3200, "kill", 2.0)],
        shutdown=True, guard=True,
    ),
    # Ten minutes, every chaos kind compressed: the harness rehearsal before any long run.
    "rehearse": dict(
        duration_s=420, max_tools=600, seed=7, late_max_s=30,
        gen_args=["--steady-gap-s", "2", "--burst-traces", "5,10", "--quiet-min-s", "10", "--quiet-max-s", "20",
                  "--steady-min-s", "40", "--steady-max-s", "60"],
        max_wait_s=60, max_mb=1, settle_s=90, pulls=[60, 150],
        chaos=[(40, "kill", 3.0), (80, "kill_mid_send", 2.0), (120, "term", 2.0), (160, "outage", 45.0),
               (260, "collector_restart", 2.0), (300, "kill", 2.0)],
        forced_quiet=(330, 60),
        shutdown=False, guard=True,
    ),
}


def full_chaos(seed: int):
    rng = random.Random(seed)
    fixed = [(2400, "kill_mid_send", 4.0), (4000, "term", 5.0), (6000, "outage", 600.0), (8400, "collector_restart", 3.0)]
    blocked = [(2280, 2520), (3880, 4120), (5880, 6720), (6700, 8350), (8280, 8520)]  # 6700-8350: the forced quiet gap
    kills = []
    while len(kills) < 6:
        t = rng.uniform(300, 10500)
        if any(a <= t <= b for a, b in blocked) or any(abs(t - k) < 300 for k, _, _ in kills):
            continue
        kills.append((round(t, 1), "kill", round(rng.uniform(0.5, 30.0), 1)))
    return sorted(fixed + kills)


# ---------------------------------------------------------------- children
CHILDREN = []


def spawn(argv, **kw):
    """Popen that registers the child, so cleanup_children() can kill it on any exit path."""
    p = subprocess.Popen(argv, **kw)
    CHILDREN.append(p)
    return p


def cleanup_children(log, grace_s=30):
    """SIGTERM every child still running (its whole session), wait, then SIGKILL. Safe to call twice."""
    live = [p for p in CHILDREN if p.poll() is None]
    for p in live:
        try:
            os.killpg(p.pid, signal.SIGTERM)
        except OSError:
            p.terminate()
    end = time.time() + grace_s
    for p in live:
        try:
            p.wait(max(0.1, end - time.time()))
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                p.kill()
            p.wait()
    if live:
        log.event("children_cleaned", n=len(live), pids=[p.pid for p in live])


SUPERVISOR_PATTERN = "tools/(load_)?supervisor[.]py"


def other_soaks_running(pattern=SUPERVISOR_PATTERN):
    """True while another harness supervisor (soak or load, any instance) is alive on this host.
    `pattern` (a pgrep -f regex) exists so tests can look for their own fake process only: a real soak on the same
    machine must not make a test fail."""
    r = subprocess.run(["pgrep", "-f", pattern], capture_output=True, text=True)
    pids = {int(x) for x in r.stdout.split()} - {os.getpid()}
    return bool(pids)


# ---------------------------------------------------------------- logging
class Log:
    def __init__(self, root):
        os.makedirs(os.path.join(root, "logs"), exist_ok=True)
        self.run = open(os.path.join(root, "logs", "run.log"), "a", buffering=1)
        self.events = open(os.path.join(root, "logs", "events.jsonl"), "a", buffering=1)

    def line(self, msg):
        self.run.write(f"{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')} {msg}\n")

    def stage(self, name):
        self.run.write(f"== {name}\n")
        self.line(f"stage {name} begins")

    def stage_exit(self, name, rc):
        self.run.write(f"== {name} exit {rc}\n")

    def event(self, kind, **kw):
        kw.update(t=time.time(), event=kind)
        self.events.write(json.dumps(kw, sort_keys=True) + "\n")
        self.line(f"event {kind} {json.dumps({k: v for k, v in kw.items() if k not in ('t', 'event')}, sort_keys=True)}")


# ---------------------------------------------------------------- processes
class Procs:
    def __init__(self, root, log, mk, prof):
        self.root, self.log, self.prof = root, log, prof
        self._mk = mk
        self.bridge = None
        self.collector = None
        self.bridge_down_since = None
        self.down_intervals = []  # [start, end] wall times the bridge was not running
        self.otel_dir = os.path.join(root, "otel")
        os.makedirs(self.otel_dir, exist_ok=True)
        os.makedirs(os.path.join(root, "state"), exist_ok=True)
        self.input = os.path.join(self.otel_dir, "genai-traces.jsonl")
        self.state = os.path.join(root, "state", "state.db")
        self.sends = os.path.join(root, "logs", "sends.jsonl")
        cfg = open(os.path.join(TOOLS_DIR, "collector.tmpl.yaml")).read()
        cfg = cfg.replace("@FILE@", self.input).replace("@MAXMB@", str(prof["max_mb"]))
        self.cfg = os.path.join(root, "collector.yaml")
        with open(self.cfg, "w") as f:
            f.write(cfg)

    @staticmethod
    def base_env():
        return {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": HOME, "LANG": "C.UTF-8"}

    def start_collector(self):
        out = open(os.path.join(self.root, "logs", "collector.log"), "ab")
        self.collector = spawn([OTELCOL, "--config", self.cfg], stdin=subprocess.DEVNULL, stdout=out,
                                          stderr=subprocess.STDOUT, env=self.base_env(), start_new_session=True)
        for _ in range(120):
            try:
                socket.create_connection(("127.0.0.1", PORT), timeout=1).close()
                self.log.event("collector_up", pid=self.collector.pid)
                return True
            except OSError:
                if self.collector.poll() is not None:
                    break
                time.sleep(0.5)
        self.log.event("collector_failed_to_start", rc=self.collector.poll())
        return False

    def stop_collector(self):
        c = self.collector
        if c and c.poll() is None:
            c.send_signal(signal.SIGTERM)
            try:
                c.wait(30)
            except subprocess.TimeoutExpired:
                c.kill()
                c.wait()
                self.log.event("collector_sigkill_after_term_timeout")
        self.log.event("collector_stopped", rc=c.returncode if c else None)

    def start_bridge(self):
        env = self.base_env()
        env["REVENIUM_METERING_API_KEY"] = self._mk  # env only: never argv, never disk
        env["SOAK_SENDS"] = self.sends
        out = open(os.path.join(self.root, "logs", "bridge.log"), "ab")
        argv = [VENV_PY, "-I", os.path.join(TOOLS_DIR, "soak_bridge.py"), BRIDGE_SRC, "tail",
                "--input", self.input, "--state", self.state, "--max-rps", "20",
                "--max-wait-seconds", str(self.prof["max_wait_s"])]
        self.bridge = spawn(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                       env=env, start_new_session=True)
        if self.bridge_down_since is not None:
            self.down_intervals.append([self.bridge_down_since, time.time()])
            self.bridge_down_since = None
        self.log.event("bridge_up", pid=self.bridge.pid)

    def bridge_gone(self, how):
        self.bridge_down_since = time.time()
        self.log.event("bridge_down", how=how, rc=self.bridge.returncode)

    def kill_bridge(self, sig, how):
        b = self.bridge
        if b and b.poll() is None:
            b.send_signal(sig)
            try:
                b.wait(60)
            except subprocess.TimeoutExpired:
                b.kill()
                b.wait()
                how += "+sigkill_after_timeout"
        self.bridge_gone(how)


# ---------------------------------------------------------------- state readers (read-only)
def db_ro(path):
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)


def bridge_counts(state):
    try:
        db = db_ro(state)
        out = {s: n for s, n in db.execute("SELECT state, COUNT(*) FROM outbox GROUP BY state")}
        out["pending"] = db.execute("SELECT COUNT(*) FROM pending").fetchone()[0]
        out["dead_letter"] = db.execute("SELECT COUNT(*) FROM dead_letter").fetchone()[0]
        out["done"] = db.execute("SELECT COUNT(*) FROM done").fetchone()[0]
        db.close()
        return out
    except Exception as e:
        return {"error": type(e).__name__}


def ledger_tools(path):
    n = 0
    try:
        with open(path) as f:
            for line in f:
                if '"kind": "emit"' in line:
                    n += 1
    except OSError:
        pass
    return n


def sends_summary(path):
    by = {}
    try:
        with open(path) as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                by[str(r.get("status"))] = by.get(str(r.get("status")), 0) + 1
    except OSError:
        pass
    return by


# ---------------------------------------------------------------- the run
def run(root, prof, mk, rk, log):
    procs = Procs(root, log, mk, prof)
    ledger_path = os.path.join(root, "ledger.jsonl")
    chaos = prof["chaos"] if prof["chaos"] is not None else full_chaos(prof["seed"])
    log.event("plan", profile=prof["name"], duration_s=prof["duration_s"], max_tools=prof["max_tools"],
              chaos=chaos, max_wait_s=prof["max_wait_s"], rotation_mb=prof["max_mb"])

    log.stage("collector_start")
    ok = procs.start_collector()
    log.stage_exit("collector_start", 0 if ok else 1)
    if not ok:
        return 1

    log.stage("bridge_start")
    procs.start_bridge()
    time.sleep(2)
    log.stage_exit("bridge_start", 0 if procs.bridge.poll() is None else 1)
    argv_hits = scan_argv(mk, rk)
    log.event("argv_scan", hits=argv_hits)

    log.stage("generate")
    gen_out = open(os.path.join(root, "logs", "generator.log"), "ab")
    gen = spawn([VENV_PY, os.path.join(TOOLS_DIR, "generator.py"), "--ledger", ledger_path,
                            "--duration-s", str(prof["duration_s"]), "--seed", str(prof["seed"]),
                            "--max-tools", str(prof["max_tools"]), "--late-max-s", str(prof["late_max_s"]),
                            "--endpoint", f"http://127.0.0.1:{PORT}/v1/traces"] + prof["gen_args"]
                          + (["--forced-quiet", "%d,%d" % prof["forced_quiet"]] if prof.get("forced_quiet") else []),
                           stdin=subprocess.DEVNULL, stdout=gen_out, stderr=subprocess.STDOUT,
                           env=procs.base_env(), start_new_session=True)
    t0 = time.monotonic()
    log.event("generator_up", pid=gen.pid)
    queue = list(chaos)
    term_after_restart = False
    term_results = []
    restart_at = None
    planned_down = False
    last_progress = time.monotonic()
    while True:
        now = time.monotonic() - t0
        # scheduled chaos
        if queue and now >= queue[0][0] and restart_at is None and near_rotation(procs, queue[0], log):
            pass
        elif queue and now >= queue[0][0] and restart_at is None:
            at, kind, hold = queue.pop(0)
            if kind == "kill_mid_send":
                size0 = os.path.getsize(procs.sends) if os.path.exists(procs.sends) else 0
                deadline = time.monotonic() + 900
                hit = False
                while time.monotonic() < deadline:
                    s = os.path.getsize(procs.sends) if os.path.exists(procs.sends) else 0
                    if s != size0:
                        hit = True
                        break
                    time.sleep(0.02)
                procs.kill_bridge(signal.SIGKILL, "sigkill_mid_send" if hit else "sigkill_mid_send_timeout")
            elif kind == "outage":
                procs.kill_bridge(signal.SIGKILL, "sigkill_outage_start")
                term_after_restart = True
            elif kind == "kill":
                procs.kill_bridge(signal.SIGKILL, "sigkill")
            elif kind == "term":
                t_term = time.time()
                procs.kill_bridge(signal.SIGTERM, "sigterm")
                term_results.append(dict(kind="scheduled_term", exit_s=round(time.time() - t_term, 3),
                                         rc=procs.bridge.returncode, backlog=ledger_tools(ledger_path) - bridge_counts(procs.state).get("sent", 0)))
            elif kind == "collector_restart":
                procs.stop_collector()
                time.sleep(hold)
                procs.start_collector()
                hold = None
            if hold is not None:
                restart_at = time.monotonic() + hold
                planned_down = True
        if restart_at is not None and time.monotonic() >= restart_at:
            procs.start_bridge()
            restart_at, planned_down = None, False
            if term_after_restart:
                term_after_restart = False
                time.sleep(3.0)
                c0 = bridge_counts(procs.state)
                backlog = ledger_tools(ledger_path) - c0.get("sent", 0)
                t_term = time.time()
                b = procs.bridge
                b.send_signal(signal.SIGTERM)
                try:
                    b.wait(60)
                    how, exit_s = "exited on SIGTERM", round(time.time() - t_term, 3)
                except subprocess.TimeoutExpired:
                    b.kill(); b.wait()
                    how, exit_s = "SIGKILL after 60 s", None
                procs.bridge_gone("sigterm_under_backlog")
                log.event("sigterm_under_backlog", backlog=backlog, outbox=c0, exit_s=exit_s, how=how, rc=b.returncode)
                term_results.append(dict(backlog=backlog, outbox_ready=c0.get("ready"), exit_s=exit_s, how=how, rc=b.returncode))
                time.sleep(1.0)
                procs.start_bridge()
        # unexpected exits
        if procs.bridge.poll() is not None and not planned_down and restart_at is None:
            procs.bridge_gone("unexpected_exit")
            time.sleep(2)
            procs.start_bridge()
        if procs.collector.poll() is not None:
            log.event("collector_unexpected_exit", rc=procs.collector.returncode)
            procs.start_collector()
        if time.monotonic() - last_progress >= (600 if prof["name"] == "full" else 30):
            last_progress = time.monotonic()
            log.line(f"progress t+{int(now)}s ledger_tools={ledger_tools(ledger_path)} sends={sends_summary(procs.sends)} "
                     f"bridge={bridge_counts(procs.state)} otel_files={len(os.listdir(procs.otel_dir))}")
        if gen.poll() is not None and restart_at is None and not queue:
            break
        if gen.poll() is not None and queue:
            # The generator ended before the schedule: that chaos never ran, so the verdict must fail (verdict()).
            DROPPED.extend([list(c) for c in queue])
            queue = []
            log.event("chaos_dropped_generator_finished", dropped=DROPPED)
        time.sleep(0.25)
    log.stage_exit("generate", gen.returncode)
    log.event("generator_done", rc=gen.returncode, ledger_tools=ledger_tools(ledger_path))

    log.stage("settle")
    end = time.monotonic() + prof["settle_s"]
    while time.monotonic() < end:
        if procs.bridge.poll() is not None:
            procs.bridge_gone("unexpected_exit")
            procs.start_bridge()
        time.sleep(1)
    log.stage_exit("settle", 0)

    log.stage("stop")
    procs.stop_collector()
    time.sleep(15)  # bridge reads the collector's final flush
    procs.kill_bridge(signal.SIGTERM, "final_sigterm")
    final_counts = bridge_counts(procs.state)
    log.line(f"bridge final counts {final_counts} sends={sends_summary(procs.sends)}")
    log.stage_exit("stop", 0)

    rot = sorted(fn for fn in os.listdir(procs.otel_dir) if fn != "genai-traces.jsonl")
    try:
        followed = sum(1 for line in open(os.path.join(root, "logs", "bridge.log")) if "input file rotated" in line)
        replaced = sum(1 for line in open(os.path.join(root, "logs", "bridge.log")) if "replaced while the bridge was stopped" in line)
    except OSError:
        followed = replaced = None
    global EXTRA
    EXTRA = {"rotated_files": rot, "bridge_followed_rotation_log_lines": followed,
             "bridge_file_replaced_while_stopped_lines": replaced, "rotations_deferred_chaos": DEFERRED,
             "sigterms": term_results}
    log.event("rotation_summary", **EXTRA)
    log.stage("reconcile")
    rc = reconcile(root, rk, log, prof["pulls"], procs.down_intervals, final_counts, suffix="")
    log.stage_exit("reconcile", rc)
    return rc


EXTRA = {}
DEFERRED = []
DROPPED = []  # planned chaos that never ran


def verdict(once, expected, twice, mismatch, extras, dropped, upstream_lost=0, body_mismatch=()):
    """PASS only if every span that reached the collector billed exactly once, no stray or wrong rows, and every
    planned chaos event ran. upstream_lost = spans the app failed to export that the collector never wrote and the
    bridge never saw (is_upstream_lost); they are reported in RESULT.md and excluded from what the bridge owes.
    body_mismatch = events whose outbox body disagrees with the ledger on toolId/timestamp/durationMs/success or on
    attribution (agent/agenticJobId/organizationName/productName), the only per-event check of those fields (line
    items return none of them but product); any one fails the run."""
    return "PASS" if (once == expected - upstream_lost and not twice and not mismatch and not extras and not dropped
                      and not body_mismatch) else "FAIL"


# Outbox-body attribution field -> the ledger emit key holding what the documented rule gives (generator.py
# expected_attribution); None = absent from the body. A ledger from before attribution (its emits have no
# "own_agent") never recorded what the bridge should send, so its runs are checked on the first four fields only.
ATTRIBUTION_FIELDS = (("agent", "agent"), ("agenticJobId", "job_id"), ("organizationName", "organization"),
                      ("productName", "product"))


def body_mismatch_fields(b, e):
    """The fields where the bridge's outbox body b disagrees with ledger emit e."""
    bad = []
    if b.get("toolId") != e["tool"]:
        bad.append("toolId")
    if b.get("timestamp") != iso(e["end_ns"] // 1_000_000):
        bad.append("timestamp")
    if b.get("durationMs") != e["duration_ms"]:
        bad.append("durationMs")
    if b.get("success") != e["success"]:
        bad.append("success")
    if "own_agent" in e:
        for field, key in ATTRIBUTION_FIELDS:
            if b.get(field) != e.get(key):
                bad.append(field)
    return bad


# The bridge's log line for a tool span sent after its wait ran out (README: sent with what is known); older bridges
# said "agent span never arrived; sending unattributed".
_WAIT_EXPIRED = re.compile(r"tool span ([0-9a-f]{16}): (?:an ancestor|agent) span never arrived")


def wait_expired_span_ids(bridge_log):
    try:
        with open(bridge_log, errors="replace") as f:
            return {m.group(1) for line in f for m in [_WAIT_EXPIRED.search(line)] if m}
    except OSError:
        return set()


def is_upstream_lost(why):
    """A missing span the bridge could never have billed: export failed, never exported OK, absent from every
    collector file, unknown to the bridge, never POSTed."""
    return (why.get("export_failed") is True and not why.get("exported_ok") and not why.get("in_collector_file")
            and why.get("bridge") == "absent" and not why.get("sends"))


def deployed_sha():
    """The bridge commit this instance runs, written to <instance>/DEPLOYED_SHA by the deploy step."""
    try:
        return open(os.path.join(SOAK, "DEPLOYED_SHA")).read().strip() or "unknown"
    except OSError:
        return "unknown"


def near_rotation(procs, ev, log):
    """True (defer the chaos event) while the current file is within the margin of the 1 MB rotation."""
    _, kind, hold = ev
    if kind == "collector_restart":
        return False
    margin = 750_000 if kind == "outage" else 60_000
    try:
        size = os.path.getsize(procs.input)
    except OSError:
        return False
    if size >= 1_048_576 - margin:
        if not DEFERRED or DEFERRED[-1].get("kind") != kind or DEFERRED[-1].get("done"):
            DEFERRED.append({"kind": kind, "size": size, "t": time.time()})
            log.event("chaos_deferred_near_rotation", chaos=kind, size=size)
        return True
    if DEFERRED and not DEFERRED[-1].get("done") and DEFERRED[-1]["kind"] == kind:
        DEFERRED[-1]["done"] = time.time()
    return False


# ---------------------------------------------------------------- key hygiene
def scan_argv(mk, rk):
    hits = 0
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                c = f.read()
        except OSError:
            continue
        if mk.encode() in c or rk.encode() in c or b"rev_mk_" in c or b"rev_rk_" in c:
            hits += 1
    return hits


def scan_files(root, mk, rk, skip=()):
    """Every file under root. A full key counts anywhere. A bare prefix (rev_mk_ / rev_rk_) counts everywhere except
    our own tools/ (which carry the prefixes as search strings) and the top-level venv/, bin/ and bridge/ dirs
    (third-party code and the bridge's own docs and tests mention the prefixes)."""
    hits = {}
    full = [mk.encode(), rk.encode()]
    prefixes = [b"rev_mk_", b"rev_rk_"]
    root = os.path.abspath(root)
    quiet = [os.path.join(root, x) + os.sep for x in ("tools", "venv", "bin", "bridge")]
    n = 0
    for d, dirs, files in os.walk(root):
        for fn in files:
            p = os.path.join(d, fn)
            if p in skip:
                continue
            try:
                with open(p, "rb") as f:
                    data = f.read()
            except OSError:
                continue
            n += 1
            own = any(os.path.abspath(p).startswith(q) for q in quiet)
            for nd in (full if own else full + prefixes):
                if nd in data:
                    hits[p] = hits.get(p, 0) + 1
    return {"files_scanned": n, "files_with_key_material": len(hits), "paths": sorted(hits)}


# ---------------------------------------------------------------- reconciliation
def http_get(url, rk, bearer=False):
    h = {"Accept": "application/json"}
    if bearer:
        h["Authorization"] = "Bearer " + rk
    else:
        h["x-api-key"] = rk
    for attempt in range(6):
        req = urllib.request.Request(url, headers=h, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                b = r.read().decode()
                return r.status, (json.loads(b) if b.strip() else None)
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < 5:
                time.sleep(2 ** attempt * 2)
                continue
            b = e.read().decode("utf-8", "replace")
            try:
                return e.code, json.loads(b)
            except ValueError:
                return e.code, b[:300]
        except Exception as e:
            if attempt < 5:
                time.sleep(2 ** attempt * 2)
                continue
            return 0, type(e).__name__


def _rows(d):
    if isinstance(d, dict):
        e = d.get("_embedded")
        if isinstance(e, dict):
            return [x for v in e.values() if isinstance(v, list) for x in v]
        if isinstance(d.get("content"), list):
            return d["content"]
    if isinstance(d, list):
        return d
    return []


def pull_line_items(rk, sort=None):
    rows, page, meta = {}, 0, {}
    size = 500
    while True:
        url = f"{P}/v2/api/sources/metrics/tool/events?teamId={urllib.parse.quote(TEAM, safe='')}&page={page}&size={size}"
        if sort:
            url += f"&sort={sort}"
        st, d = http_get(url, rk)
        if st != 200:
            meta["error"] = [st, str(d)[:200]]
            break
        lst = _rows(d)
        pg = d.get("page", {}) if isinstance(d, dict) else {}
        if page == 0:
            meta.update(total_elements=pg.get("totalElements"), page_size=pg.get("size"), total_pages=pg.get("totalPages"))
        for r in lst:
            rid = r.get("id") or json.dumps(r, sort_keys=True)
            rows[rid] = r
        page += 1
        if not lst or page >= (pg.get("totalPages") or 1) or page > 400:
            break
        time.sleep(0.2)
    meta["unique_rows"] = len(rows)
    meta["pages"] = page
    return list(rows.values()), meta


def ts_ms(s):
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt = dt.astimezone(timezone.utc)
    return calendar.timegm(dt.timetuple()) * 1000 + dt.microsecond // 1000


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{ms % 1000:03d}Z"


def collector_span_ids(otel_dir):
    """execute_tool span ids found in every collector output file (current + rotated), and where."""
    where, canary = {}, 0
    for fn in sorted(os.listdir(otel_dir)):
        p = os.path.join(otel_dir, fn)
        try:
            f = open(p, "rb")
        except OSError:
            continue
        with f:
            for raw in f:
                if b"CANARY" in raw:
                    canary += 1
                try:
                    d = json.loads(raw)
                except ValueError:
                    continue
                for rs in d.get("resourceSpans", []):
                    for ss in rs.get("scopeSpans", []):
                        for sp in ss.get("spans", []):
                            attrs = {a.get("key"): a.get("value", {}) for a in sp.get("attributes", [])}
                            op = attrs.get("gen_ai.operation.name", {}).get("stringValue")
                            if op == "execute_tool":
                                where.setdefault(sp.get("spanId"), []).append(fn)
    return where, canary


def reconcile(root, rk, log, pulls, down_intervals, final_counts, suffix):
    ledger_path = os.path.join(root, "ledger.jsonl")
    emits, exports_ok, exports_fail, gen_counts = {}, set(), set(), None
    with open(ledger_path) as f:
        for line in f:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r["kind"] == "emit":
                emits[r["span_id"]] = r
            elif r["kind"] == "export":
                (exports_ok if r["ok"] else exports_fail).update(r["tool_span_ids"])
            elif r["kind"] == "end":
                gen_counts = r["counts"]
    expected = {}
    for sid, r in emits.items():
        tid = str(uuid.uuid5(NS, f"{r['trace_id']}:{sid}"))
        expected[tid] = r
    if not expected:
        log.line("reconcile: ledger empty")
        return 1
    gmin = min(r["end_ns"] for r in emits.values()) // 1_000_000
    gmax = max(r["end_ns"] for r in emits.values()) // 1_000_000
    win_lo, win_hi = gmin - 2 * 60_000, gmax + 60 * 60_000

    in_file, canary_lines = collector_span_ids(os.path.join(root, "otel"))

    # bridge state, read-only
    state = os.path.join(root, "state", "state.db")
    outbox, done, dead = {}, set(), {}
    try:
        db = db_ro(state)
        for tid, body, st in db.execute("SELECT transaction_id, body, state FROM outbox"):
            outbox[tid] = (json.loads(body), st)
        done = {t for (t,) in db.execute("SELECT transaction_id FROM done")}
        for tid, status, code, reason, attempts in db.execute(
                "SELECT transaction_id, status, code, reason, attempts FROM dead_letter"):
            dead[tid] = dict(status=status, code=code, reason=reason, attempts=attempts)
        db.close()
    except Exception as e:
        log.line(f"reconcile: state read failed {type(e).__name__}")

    sends = {}
    try:
        with open(os.path.join(root, "logs", "sends.jsonl")) as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue  # a line torn by a SIGKILL
                sends.setdefault(r["tid"], []).append(r["status"])
    except OSError:
        pass

    pulls_out = []
    rows = []
    t_prev = 0
    for wait in pulls:
        time.sleep(max(0, wait - t_prev))
        t_prev = wait
        rows, meta = pull_line_items(rk)
        if meta.get("total_elements") is not None and meta["unique_rows"] != meta["total_elements"]:
            rows2, meta2 = pull_line_items(rk, sort="created,asc")
            meta["resort"] = meta2
            if len(rows2) > len(rows):
                rows = rows2
        soak = [r for r in rows if str(r.get("toolId", "")).startswith("@SOAK@_")]
        inwin = [r for r in soak if (ts_ms(r.get("timestamp")) or 0) >= win_lo and (ts_ms(r.get("timestamp")) or 0) <= win_hi]
        hit = sum(1 for r in inwin if r.get("transactionId") in expected)
        meta.update(after_s=wait, soak_rows=len(soak), soak_rows_in_window=len(inwin), matched=hit)
        pulls_out.append(meta)
        log.line(f"reconcile pull +{wait}s {meta}")

    soak_rows = [r for r in rows if str(r.get("toolId", "")).startswith("@SOAK@_")]
    by_tid = {}
    for r in soak_rows:
        by_tid.setdefault(r.get("transactionId"), []).append(r)

    once, missing, twice, mismatch, body_mismatch, live_product, wait_expired = [], [], [], [], [], [], []
    expired_sids = wait_expired_span_ids(os.path.join(root, "logs", "bridge.log"))
    attribution = {f for f, _ in ATTRIBUTION_FIELDS}
    bodies_checked = 0
    for tid, e in expected.items():
        got = by_tid.get(tid, [])
        exp_ms = e["end_ns"] // 1_000_000
        b = outbox.get(tid, (None, None))[0]
        if b is not None:
            bodies_checked += 1
            bad = body_mismatch_fields(b, e)
            if e["span_id"] in expired_sids:
                # Its wait ran out (a kill or outage can do that to a late agent's tools), so the bridge sent what it
                # knew, not the full-chain rule. Listed with sent and expected; its other fields still gate.
                diff = [f for f in bad if f in attribution]
                if diff:
                    wait_expired.append({"tid": tid, "span_id": e["span_id"], "fields": diff,
                                         "attribution": {f: [b.get(f), e.get(k)] for f, k in ATTRIBUTION_FIELDS
                                                         if f in diff}})
                bad = [f for f in bad if f not in attribution]
            if bad:
                body_mismatch.append({"tid": tid, "fields": bad,
                                      "attribution": {f: [b.get(f), e.get(k)] for f, k in ATTRIBUTION_FIELDS if f in bad}})
        if len(got) == 0:
            why = {"tid": tid, "tool": e["tool"], "end": iso(exp_ms), "span_id": e["span_id"]}
            sid = e["span_id"]
            why["exported_ok"] = sid in exports_ok
            why["export_failed"] = sid in exports_fail
            why["in_collector_file"] = in_file.get(sid)
            why["bridge"] = ("dead_letter" if tid in dead else (outbox[tid][1] if tid in outbox else
                             ("done" if tid in done else "absent")))
            if tid in dead:
                why["dead_letter"] = dead[tid]
            why["sends"] = sends.get(tid, [])
            if why["bridge"] == "absent" and in_file.get(sid):
                fns = in_file[sid]
                why["file_rotated_while_bridge_down"] = any(
                    fn != "genai-traces.jsonl" and _rotated_in(fn, down_intervals) for fn in fns)
            missing.append(why)
            continue
        if len(got) > 1:
            twice.append({"tid": tid, "tool": e["tool"], "rows": len(got)})
        r = got[0]
        bad = []
        if r.get("toolId") != e["tool"]:
            bad.append(["toolId", r.get("toolId"), e["tool"]])
        if ts_ms(r.get("timestamp")) != exp_ms:
            bad.append(["timestamp", r.get("timestamp"), iso(exp_ms)])
        if bad:
            mismatch.append({"tid": tid, "diff": bad})
        elif len(got) == 1:
            once.append(tid)
            # information only, never gating: what Revenium recorded as product, beside what the bridge sent
            live_product.append({"tid": tid, "live": r.get("product"), "sent": (b or {}).get("productName")})
    extras = [{"tid": r.get("transactionId"), "toolId": r.get("toolId"), "timestamp": r.get("timestamp")}
              for r in soak_rows if r.get("transactionId") not in expected
              and win_lo <= (ts_ms(r.get("timestamp")) or 0) <= win_hi]

    # analytics, comparison only
    s_iso = datetime.fromtimestamp((gmin - 60_000) / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    e_iso = datetime.fromtimestamp((gmax + 30 * 60_000) / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    analytics = {"startDate": s_iso, "endDate": e_iso}
    for ep in ("top-tools-by-call-count", "tool-success-rate", "tool-latency"):
        st, d = http_get(f"{A}/api/v2/analytics/{ep}?startDate={s_iso}&endDate={e_iso}&size=50", rk, bearer=True)
        vals = {}
        for g in _rows(d):
            name = g.get("groupName")
            if str(name).startswith("@SOAK@_"):
                try:
                    vals[name] = g["metrics"][0]["metricResult"]
                except (KeyError, IndexError, TypeError):
                    vals[name] = None
        analytics[ep] = {"status": st, "soak": vals}
    exp_tools = {}
    for e in expected.values():
        t = exp_tools.setdefault(e["tool"], {"count": 0, "ok": 0, "dur_nonzero": []})
        t["count"] += 1
        t["ok"] += 1 if e["success"] else 0
        if e["duration_ms"] > 0:
            t["dur_nonzero"].append(e["duration_ms"])
    per_tool = {}
    for tool, t in sorted(exp_tools.items()):
        per_tool[tool] = {
            "ledger_count": t["count"],
            "analytics_count": analytics["top-tools-by-call-count"]["soak"].get(tool),
            "ledger_success_pct": round(100.0 * t["ok"] / t["count"], 2),
            "analytics_success": analytics["tool-success-rate"]["soak"].get(tool),
            "ledger_avg_latency_ms_nonzero": round(sum(t["dur_nonzero"]) / len(t["dur_nonzero"]), 2) if t["dur_nonzero"] else None,
            "analytics_latency": analytics["tool-latency"]["soak"].get(tool),
        }

    status_hist = {}
    for v in sends.values():
        for s in v:
            status_hist[str(s)] = status_hist.get(str(s), 0) + 1
    result = {
        "bridge_commit": deployed_sha(),
        "window": {"first_end": iso(gmin), "last_end": iso(gmax)},
        "generator": gen_counts,
        "ledger_tool_spans": len(expected),
        "export_ok_tool_spans": len(set(emits) & exports_ok),
        "export_failed_tool_spans": len(set(emits) & exports_fail - exports_ok),
        "in_collector_file": len(set(emits) & set(in_file)),
        "collector_file_canary_lines": canary_lines,
        "bridge_final_counts": final_counts,
        "bridge_dead_letter": len(dead),
        "post_status_histogram": status_hist,
        "tids_posted": len(sends),
        "tids_posted_more_than_once": sum(1 for v in sends.values() if len(v) > 1),
        "bridge_body_mismatches": body_mismatch,
        "bodies_checked": bodies_checked,
        "attribution_wait_expired": wait_expired,
        "live_product": {
            "note": "information only, not part of the verdict: Revenium's line-item product per row billed once, "
                    "beside the productName the bridge sent",
            "rows_with_product": sum(1 for x in live_product if x["live"] is not None),
            "equal_to_sent": sum(1 for x in live_product if x["live"] == x["sent"]),
            "rows": live_product,
        },
        "billed_exactly_once": len(once),
        "missing": missing,
        "billed_twice": twice,
        "value_mismatches": mismatch,
        "extras": extras,
        "pulls": pulls_out,
        "analytics_per_tool": per_tool,
        "analytics_raw": analytics,
        "bridge_down_intervals": [[iso(int(a * 1000)), iso(int(b * 1000))] for a, b in down_intervals],
        "@SOAK@": EXTRA,
        "chaos_dropped": DROPPED,
        "bridge_sha": deployed_sha(),
        "upstream_lost": [m for m in missing if is_upstream_lost(m)],
        "verdict": verdict(len(once), len(expected), twice, mismatch, extras, DROPPED,
                           upstream_lost=sum(1 for m in missing if is_upstream_lost(m)), body_mismatch=body_mismatch),
    }
    write_result(root, result, suffix)
    log.line(f"reconcile verdict {result['verdict']}: once={len(once)}/{len(expected)} missing={len(missing)} "
             f"twice={len(twice)} mismatch={len(mismatch)} extras={len(extras)} dead_letter={len(dead)}")
    return 0


def _rotated_in(fn, intervals):
    # lumberjack backup name: genai-traces-2026-11-06T06-10-00.000.jsonl (UTC)
    try:
        stamp = fn[len("genai-traces-"):-len(".jsonl")]
        dt = datetime.strptime(stamp, "%Y-%m-%dT%H-%M-%S.%f").replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    t = dt.timestamp()
    return any(a - 2 <= t <= b + 2 for a, b in intervals)


def write_result(root, result, suffix):
    with open(os.path.join(root, f"result{suffix}.json"), "w") as f:
        json.dump(result, f, indent=2, sort_keys=True)
    L = []
    L.append(f"# Revenium tool-events bridge soak @SOAK@ ({result.get('bridge_sha', 'unknown')}): {result['verdict']}\n")
    L.append(f"Planned chaos that never ran (fails the verdict): {result.get('chaos_dropped', [])}\n")
    ul = result.get("upstream_lost", [])
    L.append(f"**Upstream loss (app export failed, never reached the collector, never seen by the bridge): {len(ul)}** "
             f"{[(u['tool'], u['end']) for u in ul]}\n")
    L.append(f"Bridge commit {result.get('bridge_sha', 'unknown')}. Window (span end times): {result['window']['first_end']} to {result['window']['last_end']}.\n")
    L.append("## One-for-one reconciliation (Revenium line items by transactionId)\n")
    L.append(f"- Tool spans the generator wrote (ledger): **{result['ledger_tool_spans']}**")
    L.append(f"- Exported OK to the collector: {result['export_ok_tool_spans']}; export failed: {result['export_failed_tool_spans']}")
    L.append(f"- Found in collector output files: {result['in_collector_file']}")
    L.append(f"- **Billed exactly once, right toolId and timestamp: {result['billed_exactly_once']}**")
    L.append(f"- Missing: {len(result['missing'])}")
    L.append(f"- Billed twice: {len(result['billed_twice'])}")
    L.append(f"- Value mismatches: {len(result['value_mismatches'])}")
    L.append(f"- Extras (@SOAK@_ rows in window not in the ledger): {len(result['extras'])}")
    L.append(f"- Bridge-side body mismatches vs ledger (toolId/timestamp/durationMs/success/"
             f"agent/agenticJobId/organizationName/productName): {len(result['bridge_body_mismatches'])}")
    if "bodies_checked" in result:
        L.append(f"- Outbox bodies checked against the ledger: {result['bodies_checked']} of {result['ledger_tool_spans']}")
    we = result.get("attribution_wait_expired") or []
    L.append(f"- Attribution differences on spans the bridge logged as sent after their wait ran out (listed, not in "
             f"the verdict): {len(we)}")
    lp = result.get("live_product") or {}
    if lp:
        L.append(f"- Revenium line-item product (information only, not in the verdict): {lp['rows_with_product']} of "
                 f"{len(lp['rows'])} rows billed once carry one; {lp['equal_to_sent']} equal the productName sent")
    L.append(f"- Dead-letter rows: {result['bridge_dead_letter']}")
    L.append(f"- POST statuses: {result['post_status_histogram']}; transactionIds posted: {result['tids_posted']}, "
             f"posted more than once: {result['tids_posted_more_than_once']}")
    L.append(f"- Bridge final counts: {result['bridge_final_counts']}")
    L.append(f"- Content canaries in collector output lines: {result['collector_file_canary_lines']}\n")
    if result["missing"]:
        L.append("### Missing\n")
        for m in result["missing"][:200]:
            L.append(f"- {m['tid']} {m['tool']} end {m['end']}: bridge={m['bridge']} sends={m['sends']} "
                     f"exported_ok={m['exported_ok']} in_file={m['in_collector_file']} "
                     f"{('dead_letter=' + json.dumps(m['dead_letter'])) if 'dead_letter' in m else ''} "
                     f"{('rotated_while_down=' + str(m['file_rotated_while_bridge_down'])) if 'file_rotated_while_bridge_down' in m else ''}")
        L.append("")
    for k, title in (("billed_twice", "Billed twice"), ("value_mismatches", "Value mismatches"), ("extras", "Extras"),
                     ("bridge_body_mismatches", "Bridge-side body mismatches"),
                     ("attribution_wait_expired", "Attribution after an expired wait (not in the verdict)")):
        if result.get(k):
            L.append(f"### {title}\n")
            for m in result[k][:200]:
                L.append(f"- {json.dumps(m, sort_keys=True)}")
            L.append("")
    L.append("## durationMs\n")
    L.append("Line items do not return durationMs. It is checked per event against the bridge's outbox body "
             "(above) and per tool against analytics tool-latency (average of non-zero durations; "
             "Revenium leaves 0 ms out).\n")
    L.append("## Attribution\n")
    L.append("Line items return no agent, agenticJobId or organizationName, so attribution is checked per event "
             "against the bridge's outbox body: agent, agenticJobId, organizationName and productName must equal what "
             "the generator's ledger says the README's rule gives (a field absent from the ledger must be absent from "
             "the body). Revenium's own product per row is recorded in result.json (live_product), information only.\n")
    L.append("## Analytics per tool (comparison only)\n")
    L.append(f"startDate {result['analytics_raw']['startDate']} endDate {result['analytics_raw']['endDate']}\n")
    L.append("| tool | ledger count | analytics count | ledger success % | analytics success | ledger avg ms (non-zero) | analytics latency |")
    L.append("|---|---|---|---|---|---|---|")
    for t, v in result["analytics_per_tool"].items():
        L.append(f"| {t} | {v['ledger_count']} | {v['analytics_count']} | {v['ledger_success_pct']} | "
                 f"{v['analytics_success']} | {v['ledger_avg_latency_ms_nonzero']} | {v['analytics_latency']} |")
    L.append("\n## Line-item pulls\n")
    for p in result["pulls"]:
        L.append(f"- {json.dumps(p, sort_keys=True)}")
    L.append("\n## Bridge down intervals (chaos)\n")
    for a, b in result["bridge_down_intervals"]:
        L.append(f"- {a} to {b}")
    if result.get("@SOAK@"):
        x = result["@SOAK@"]
        L.append("\n## Rotations and SIGTERMs\n")
        L.append(f"- Collector rotated files (1 MB): {len(x['rotated_files'])}: {x['rotated_files']}")
        L.append(f"- Bridge log 'input file rotated; following the new file' lines: {x['bridge_followed_rotation_log_lines']}; "
                 f"'replaced while the bridge was stopped' lines: {x['bridge_file_replaced_while_stopped_lines']}")
        L.append(f"- Chaos events deferred because the file was near rotation: {x['rotations_deferred_chaos']}")
        for t in x["sigterms"]:
            L.append(f"- SIGTERM: {json.dumps(t, sort_keys=True)}")
    if "key_hygiene" in result:
        L.append("\n## Key hygiene\n")
        L.append(f"- {json.dumps(result['key_hygiene'], sort_keys=True)}")
    with open(os.path.join(root, f"RESULT{suffix}.md"), "w") as f:
        f.write("\n".join(L) + "\n")


# ---------------------------------------------------------------- entry
def daemonize(root):
    pidfile = os.path.join(root, "supervisor.pid")
    try:
        os.unlink(pidfile)
    except OSError:
        pass
    if os.fork() > 0:
        for _ in range(100):
            if os.path.exists(pidfile):
                print(f"supervisor detached, pid {open(pidfile).read().strip()}", flush=True)
                os._exit(0)
            time.sleep(0.1)
        print("supervisor did not write its pid", flush=True)
        os._exit(1)
    os.setsid()
    if os.fork() > 0:
        os._exit(0)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    devnull = os.open(os.devnull, os.O_RDWR)
    out = os.open(os.path.join(root, "logs", "supervisor.out"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    os.dup2(devnull, 0)
    os.dup2(out, 1)
    os.dup2(out, 2)
    with open(pidfile, "w") as f:
        f.write(str(os.getpid()))


def add_common_args(ap):
    """Flags shared by supervisor.py and load_supervisor.py. Each path flag falls back to its env var, then a default."""
    ap.add_argument("--root", default=SOAK, help="run directory (logs, state, results); default: the instance dir")
    ap.add_argument("--team-id", default=os.environ.get("REVENIUM_TEAM_ID", ""),
                    help="Revenium team id the read key can see (env REVENIUM_TEAM_ID); required")
    ap.add_argument("--python", default=VENV_PY, help="interpreter for the generator and bridge (env HARNESS_PYTHON)")
    ap.add_argument("--otelcol", default=OTELCOL, help="otelcol-contrib binary (env OTELCOL_BIN)")
    ap.add_argument("--bridge-src", default=BRIDGE_SRC, help="the bridge's src/ directory (env BRIDGE_SRC)")
    ap.add_argument("--busy-guard", action="store_true",
                    help="opt-in: hold a `job-agent` systemd unit via sudo -n systemd-run while running")
    return ap


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="Soak supervisor for instance @SOAK@ (see verification/RUNNING.md)")
    add_common_args(ap)
    ap.add_argument("--profile", choices=sorted(PROFILES))
    ap.add_argument("--reconcile-only", action="store_true")
    ap.add_argument("--seed", type=int, default=None, help="override the profile's seed (give parallel instances distinct seeds)")
    ap.add_argument("--chaos-shift-s", type=int, default=0,
                    help="add this many seconds to every scheduled chaos time (fixed-schedule profiles)")
    ap.add_argument("--power-off", action="store_true",
                    help="opt-in: power the machine off at the end (full/hour only, and only if no other harness runs)")
    a = ap.parse_args(argv)
    if not a.reconcile_only and not a.profile:
        ap.error("--profile is required unless --reconcile-only")
    return a


def bridge_namespace(src):
    """TOOL_EVENT_NAMESPACE as written in the bridge's events.py, or None."""
    try:
        with open(os.path.join(src, "revenium_tool_events", "events.py")) as f:
            m = re.search(r'TOOL_EVENT_NAMESPACE = uuid\.UUID\("([0-9a-f-]+)"\)', f.read())
    except OSError:
        return None
    return uuid.UUID(m.group(1)) if m else None


def _resolve(cmd):
    """A bare command name is looked up on PATH; anything else is made absolute (symlinks kept: a venv's python is one)."""
    if os.sep not in cmd:
        cmd = shutil.which(cmd) or cmd
    return os.path.abspath(cmd)


def configure(a, need_run=True):
    """Set the module paths and team from parsed args. Returns an error message, or None when all is well."""
    global VENV_PY, OTELCOL, BRIDGE_SRC, TEAM
    if not a.team_id:
        return "REVENIUM_TEAM_ID is not set (or pass --team-id): the reconciliation needs the team the read key can see"
    if not TEAM_RE.fullmatch(a.team_id):
        return "the team id must be letters, digits, '-' or '_'"
    TEAM = a.team_id
    VENV_PY, OTELCOL, BRIDGE_SRC = _resolve(a.python), _resolve(a.otelcol), os.path.abspath(a.bridge_src)
    if not need_run:
        return None
    for what, path in (("--python / HARNESS_PYTHON", VENV_PY), ("--otelcol / OTELCOL_BIN", OTELCOL)):
        if not (os.path.isfile(path) and os.access(path, os.X_OK)):
            return f"{what}: not an executable file: {path}"
    ns = bridge_namespace(BRIDGE_SRC)
    if ns is None:
        return f"--bridge-src / BRIDGE_SRC: no revenium_tool_events/events.py with TOOL_EVENT_NAMESPACE under {BRIDGE_SRC}"
    if ns != NS:
        return f"namespace mismatch: harness {NS}, bridge {ns} (transactionIds would not match the ledger)"
    return None


def build_profile(name, seed=None, chaos_shift_s=0):
    prof = dict(PROFILES[name], name=name)
    if seed is not None:
        prof["seed"] = seed
    if chaos_shift_s:
        chaos = prof["chaos"] if prof["chaos"] is not None else full_chaos(prof["seed"])
        prof["chaos"] = [(t + chaos_shift_s, k, h) for t, k, h in chaos]
    return prof


def _is_chaos_event(c):
    """[at_s, kind, hold_s], as run() records a dropped event."""
    num = (int, float)
    return (isinstance(c, list) and len(c) == 3 and isinstance(c[0], num) and not isinstance(c[0], bool)
            and isinstance(c[1], str) and (c[2] is None or (isinstance(c[2], num) and not isinstance(c[2], bool))))


def load_prior_run(root, log):
    """For --reconcile-only: carry the finished run's dropped chaos, so a recheck can't PASS a run that FAILed
    because planned chaos never ran. Down intervals and SIGTERM data are not carried (see RUNNING.md)."""
    err = None
    try:
        with open(os.path.join(root, "result.json")) as f:
            prior = json.load(f)
    except (OSError, ValueError, RecursionError) as e:
        err = type(e).__name__
    else:
        dropped = prior.get("chaos_dropped", []) if isinstance(prior, dict) else None
        if not (isinstance(dropped, list) and all(_is_chaos_event(c) for c in dropped)):
            err = "unexpected_shape"
    if err:
        log.event("recheck_without_prior_result", error=err,
                  note="no usable result.json: dropped chaos from the run is unknown to this recheck")
        return
    DROPPED.extend(dropped)


def read_keys(stream):
    """Two lines: metering key, then read key. Returned to the caller only; never logged."""
    mk = stream.readline().strip()
    rk = stream.readline().strip()
    if not (mk.startswith("rev_mk_") and rk.startswith("rev_rk_")):
        print(f"keys not as expected (mk prefix ok={mk.startswith('rev_mk_')}, rk prefix ok={rk.startswith('rev_rk_')}); stopping",
              flush=True)
        return None, None
    print(f"keys read from stdin: mk {len(mk)} chars, rk {len(rk)} chars (held in memory only)", flush=True)
    return mk, rk


def take_busy_guard(enabled, lockpath, log):
    """Opt-in (--busy-guard). A transient `job-agent` unit that waits on our lock, so an idle-shutdown script that
    treats that unit as busy leaves the machine up; it ends the moment this supervisor exits."""
    if not enabled:
        return None
    argv = ["sudo", "-n", "systemd-run", "--unit=job-agent", "--collect", "--quiet",
            f"--uid={os.getuid()}", "/usr/bin/flock", lockpath, "/bin/true"]
    r = subprocess.run(argv, capture_output=True, text=True)
    log.event("busy_guard", ok=r.returncode == 0, rc=r.returncode, err=r.stderr.strip()[:200])
    import threading

    def keep_guard():
        while True:
            time.sleep(60)
            if subprocess.run(["systemctl", "is-active", "--quiet", "job-agent"]).returncode != 0:
                rr = subprocess.run(argv, capture_output=True, text=True)
                log.event("busy_guard_retake", rc=rr.returncode)
    threading.Thread(target=keep_guard, daemon=True).start()
    return r.returncode == 0


def maybe_power_off(enabled, prof, log, wait_s=5):
    """Opt-in (--power-off), full/hour only: the last harness out powers the machine off. Returns True if it asked to."""
    if not (enabled and prof.get("shutdown")):
        return False
    time.sleep(wait_s)
    busy = subprocess.run(["pgrep", "-f", "mutmut"], capture_output=True).returncode == 0
    if busy or other_soaks_running():
        log.line("another harness or mutmut still running: the last one out powers off")
        return False
    log.line("--power-off and nothing else running: sudo -n shutdown -h now")
    subprocess.run(["sudo", "-n", "shutdown", "-h", "now"])
    return True


def main(argv=None):
    a = parse_args(argv)
    err = configure(a, need_run=not a.reconcile_only)
    if err:
        print(f"supervisor: {err}", file=sys.stderr, flush=True)
        return 2
    mk, rk = read_keys(sys.stdin)
    if mk is None:
        return 2
    root = os.path.abspath(a.root)
    os.makedirs(os.path.join(root, "logs"), exist_ok=True)
    os.umask(0o077)

    if a.reconcile_only:
        log = Log(root)
        log.stage("recheck")
        load_prior_run(root, log)
        rc = reconcile(root, rk, log, [0], [], {}, suffix=".recheck")
        log.stage_exit("recheck", rc)
        return rc

    prof = build_profile(a.profile, a.seed, a.chaos_shift_s)
    daemonize(root)
    log = Log(root)
    log.stage("setup")
    lockpath = os.path.join(root, "run.lock")
    lockfd = os.open(lockpath, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(lockfd, fcntl.LOCK_EX)
    take_busy_guard(a.busy_guard and prof["guard"], lockpath, log)
    log.event("supervisor", pid=os.getpid(), profile=a.profile, seed=prof["seed"], busy_guard=a.busy_guard,
              power_off=a.power_off, otelcol=OTELCOL, python=VENV_PY, bridge_src=BRIDGE_SRC)
    log.stage_exit("setup", 0)
    try:
        rc = run(root, prof, mk, rk, log)
    except Exception as e:
        import traceback
        log.line("supervisor error: " + "".join(traceback.format_exception_only(type(e), e)).strip())
        log.run.write(traceback.format_exc())
        rc = 1
    finally:
        cleanup_children(log)

    log.stage("key_scan")
    results = {os.path.join(root, "RESULT.md"), os.path.join(root, "result.json")}
    hyg = scan_files(root, mk, rk, skip=results)
    hyg["argv_hits_at_end"] = scan_argv(mk, rk)
    try:
        res = json.load(open(os.path.join(root, "result.json")))
        res["key_hygiene"] = hyg
        write_result(root, res, "")
        post = scan_files(root, mk, rk)
        if post["files_with_key_material"]:
            hyg["post_write_hits"] = post
    except (OSError, ValueError):
        pass
    log.line(f"key hygiene {json.dumps(hyg, sort_keys=True)}")
    log.stage_exit("key_scan", 0 if not hyg["files_with_key_material"] and not hyg["argv_hits_at_end"] else 1)
    log.run.write("== done\n")
    log.line(f"supervisor finished rc={rc}")
    os.close(lockfd)  # releases the job-agent guard, if one was taken
    del mk, rk
    maybe_power_off(a.power_off, prof, log)
    return rc


if __name__ == "__main__":
    sys.exit(main())
