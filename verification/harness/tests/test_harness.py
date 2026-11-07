"""Tests for the soak harness itself (supervisor.py), run before any live soak.

Each test renders a fresh soak instance (render.py) into a temp HOME and imports its supervisor.
Run (from verification/harness): python3 -m pytest -q
"""
import ast
import importlib.util
import os
import subprocess
import sys
import time

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # verification/harness


def load(tmp_path, monkeypatch, name="soak5t", port=14399):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    subprocess.run([sys.executable, os.path.join(HERE, "render.py"), name, str(port), str(home / name)], check=True)
    path = home / name / "tools" / "supervisor.py"
    spec = importlib.util.spec_from_file_location(f"sup_{name}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod, home / name


class FakeLog:
    def __init__(self):
        self.events = []

    def event(self, kind, **kw):
        self.events.append((kind, kw))

    def line(self, msg):
        pass


class FakeProcs:
    def __init__(self, path):
        self.input = str(path)


def test_rendered_instance_has_its_own_name_and_port(tmp_path, monkeypatch):
    sup, root = load(tmp_path, monkeypatch, "soak5x", 14377)
    assert sup.SOAK == str(root)
    assert sup.PORT == 14377
    assert "14377" in open(root / "tools" / "collector.tmpl.yaml").read()
    gen = open(root / "tools" / "generator.py").read()
    assert "soak5x_lookup" in gen and "soak4" not in gen and "@SOAK@" not in gen


def test_deferring_chaos_near_a_rotation_does_not_crash(tmp_path, monkeypatch):
    # soak4 died here: Log.event() got multiple values for argument 'kind'
    sup, root = load(tmp_path, monkeypatch)
    f = tmp_path / "in.jsonl"
    f.write_bytes(b"x" * (1_048_576 - 1000))
    real_log = sup.Log.__new__(sup.Log)
    real_log.events = open(tmp_path / "ev.jsonl", "w")
    real_log.run = open(tmp_path / "run.log", "w")
    for kind in ("kill", "outage", "term", "kill_mid_send"):
        assert sup.near_rotation(FakeProcs(f), (0, kind, 1.0), real_log) is True


def test_no_log_event_call_passes_kind_as_a_keyword(tmp_path, monkeypatch):
    sup, root = load(tmp_path, monkeypatch)
    tree = ast.parse(open(root / "tools" / "supervisor.py").read())
    bad = [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
           and n.func.attr == "event" and any(k.arg == "kind" for k in n.keywords)]
    assert bad == []


def test_key_scan_ignores_its_own_needles_but_finds_real_keys(tmp_path, monkeypatch):
    sup, root = load(tmp_path, monkeypatch)
    mk, rk = "rev_mk_" + "A" * 30, "rev_rk_" + "B" * 30
    (root / "logs").mkdir(exist_ok=True)
    (root / "tools" / "__pycache__").mkdir(exist_ok=True)
    (root / "tools" / "__pycache__" / "supervisor.cpython-311.pyc").write_bytes(b'..."rev_mk_"..."rev_rk_"...')
    r = sup.scan_files(str(root), mk, rk)
    assert r["files_with_key_material"] == 0, r
    (root / "logs" / "leak.log").write_text("x " + mk)
    (root / "tools" / "leak2.txt").write_text("y " + rk)
    (root / "logs" / "prefix.log").write_text("rev_mk_partial")
    r = sup.scan_files(str(root), mk, rk)
    assert sorted(os.path.basename(p) for p in r["paths"]) == ["leak.log", "leak2.txt", "prefix.log"], r


def test_cleanup_kills_every_child_left_running(tmp_path, monkeypatch):
    # soak4: the supervisor died and the bridge + collector ran for 19 h
    sup, root = load(tmp_path, monkeypatch)
    kids = [sup.spawn(["sleep", "300"], start_new_session=True) for _ in range(3)]
    sup.cleanup_children(FakeLog(), grace_s=2)
    for k in kids:
        assert k.poll() is not None


def test_cleanup_escalates_to_sigkill(tmp_path, monkeypatch):
    sup, root = load(tmp_path, monkeypatch)
    k = sup.spawn(["bash", "-c", "trap '' TERM; sleep 300"], start_new_session=True)
    time.sleep(0.3)
    t0 = time.time()
    sup.cleanup_children(FakeLog(), grace_s=1)
    assert k.poll() is not None and time.time() - t0 < 10


def test_shutdown_waits_for_other_soaks(tmp_path, monkeypatch):
    sup, root = load(tmp_path, monkeypatch)
    # The default pattern sees any supervisor on the host, so a real soak running beside the tests would make a
    # "no other soak" check fail. The not-running half looks for this test's own fake path only.
    fake = f"/x/{os.getpid()}soak5z/tools/supervisor.py"
    other = subprocess.Popen(["bash", "-c", f"exec -a 'python3 -I {fake} --profile full' sleep 30"])
    try:
        time.sleep(0.3)
        assert sup.other_soaks_running() is True
        assert sup.other_soaks_running(pattern=fake.replace(".py", "[.]py")) is True
    finally:
        other.kill()
        other.wait()
    assert sup.other_soaks_running(pattern=fake.replace(".py", "[.]py")) is False


def test_every_profile_powers_off_and_hour_profile_has_every_chaos_kind(tmp_path, monkeypatch):
    sup, root = load(tmp_path, monkeypatch)
    for name, p in sup.PROFILES.items():
        if name not in ("smoke", "rehearse"):
            assert p["shutdown"] is True, name
    kinds = {k for _, k, _ in sup.PROFILES["hour"]["chaos"]}
    assert {"kill", "kill_mid_send", "term", "outage", "collector_restart"} <= kinds


def test_full_profile_has_a_quiet_gap_longer_than_20_minutes(tmp_path, monkeypatch):
    sup, root = load(tmp_path, monkeypatch)
    assert sup.PROFILES["full"]["forced_quiet"][1] >= 1200


# 11/7 rehearsal (soak5r2): max_tools=150 ended generation at t+150 s and the harness silently dropped
# the outage, the collector restart, the forced quiet gap and the last kill. A soak whose chaos never ran
# proves nothing about that chaos, so a drop must fail the verdict, and no profile may cap before its plan ends.
# Rates: soak4 (gap 6 s) ran at 0.46 tool spans/s; the rehearsal (gap 2 s, bursts) at ~1.0/s. Margins on top.
RATE = {"smoke": 1.2, "rehearse": 1.3, "full": 0.6, "hour": 0.6}


def test_no_profile_caps_tools_before_its_duration_ends(tmp_path, monkeypatch):
    sup, root = load(tmp_path, monkeypatch)
    for name, p in sup.PROFILES.items():
        assert p["max_tools"] >= RATE[name] * p["duration_s"], name


def test_dropped_chaos_fails_the_verdict(tmp_path, monkeypatch):
    sup, root = load(tmp_path, monkeypatch)
    assert sup.verdict(once=3, expected=3, twice=0, mismatch=0, extras=0, dropped=[]) == "PASS"
    assert sup.verdict(once=3, expected=3, twice=0, mismatch=0, extras=0, dropped=[[160, "outage", 45.0]]) == "FAIL"
    assert sup.verdict(once=2, expected=3, twice=0, mismatch=0, extras=0, dropped=[]) == "FAIL"


def test_result_header_names_the_deployed_sha_not_a_constant(tmp_path, monkeypatch):
    sup, root = load(tmp_path, monkeypatch)
    src = open(os.path.join(root, "tools", "supervisor.py")).read()
    assert "d01cdfc" not in src
    (root / "DEPLOYED_SHA").write_text("abc1234\n")
    assert sup.deployed_sha() == "abc1234"


# 11/7 soak5r3: 7 spans ended during the 3 s collector restart; the generator's OTLP export failed, the collector
# never wrote them, the bridge never saw them. The bridge's promise covers what reaches the collector, so those are
# upstream losses: reported, never billed, and not counted against the bridge. Anything else missing still fails.
def test_upstream_lost_spans_do_not_fail_the_bridge_but_other_misses_do(tmp_path, monkeypatch):
    sup, root = load(tmp_path, monkeypatch)
    assert sup.verdict(once=474, expected=481, twice=0, mismatch=0, extras=0, dropped=[], upstream_lost=7) == "PASS"
    assert sup.verdict(once=473, expected=481, twice=0, mismatch=0, extras=0, dropped=[], upstream_lost=7) == "FAIL"
    assert sup.verdict(once=481, expected=481, twice=0, mismatch=0, extras=0, dropped=[], upstream_lost=0) == "PASS"


def test_upstream_loss_needs_a_failed_export_and_no_collector_copy(tmp_path, monkeypatch):
    sup, root = load(tmp_path, monkeypatch)
    lost = {"export_failed": True, "exported_ok": False, "in_collector_file": None, "bridge": "absent", "sends": []}
    assert sup.is_upstream_lost(lost)
    assert not sup.is_upstream_lost(dict(lost, in_collector_file=["genai-traces.jsonl"]))  # collector wrote it: bridge owes it
    assert not sup.is_upstream_lost(dict(lost, exported_ok=True))
    assert not sup.is_upstream_lost(dict(lost, export_failed=False))
    assert not sup.is_upstream_lost(dict(lost, bridge="pending"))
    assert not sup.is_upstream_lost(dict(lost, sends=[{"status": 503}]))


# The bridge's outbox body is the only per-event check of durationMs and success (line items don't return them).
# A wrong success is exactly a quietly wrong invoice, so a body mismatch fails the verdict.
def test_a_bridge_body_mismatch_fails_the_verdict(tmp_path, monkeypatch):
    sup, root = load(tmp_path, monkeypatch)
    ok = dict(once=3, expected=3, twice=0, mismatch=0, extras=0, dropped=[])
    assert sup.verdict(**ok, body_mismatch=[]) == "PASS"
    assert sup.verdict(**ok, body_mismatch=[{"tid": "t1", "fields": ["success"]}]) == "FAIL"
