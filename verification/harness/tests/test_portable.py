"""Tests for the portable flags: nothing is tied to one machine, the team id is required, and nothing that touches
the machine itself (sudo systemd-run, shutdown) happens unless asked for.

Run (from verification/harness): python3 -m pytest -q
"""
import importlib.util
import io
import os
import shutil
import stat
import subprocess
import sys
import time

import pytest

from test_harness import HERE, FakeLog, load

NS_LINE = 'TOOL_EVENT_NAMESPACE = uuid.UUID("6f1f3c0e-5b7a-4d1e-9a52-3e0b8c6d2a41")\n'
REPO = os.path.dirname(os.path.dirname(HERE))


def exe(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


def bridge_src(path, line=NS_LINE):
    (path / "revenium_tool_events").mkdir(parents=True)
    (path / "revenium_tool_events" / "events.py").write_text("import uuid\n" + line)
    return str(path)


class NoStdin:
    def readline(self):
        raise AssertionError("stdin read before the configuration was checked")


class Recorder:
    """Stands in for subprocess.run: records argv, never runs anything."""

    def __init__(self):
        self.calls = []

    def __call__(self, argv, *a, **kw):
        self.calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="")


def load_load(root):
    path = root / "tools" / "load_supervisor.py"
    spec = importlib.util.spec_from_file_location(f"load_{root.name}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------- opt-ins are off by default
def test_busy_guard_and_power_off_default_off(tmp_path, monkeypatch):
    sup, root = load(tmp_path, monkeypatch)
    a = sup.parse_args(["--profile", "full", "--team-id", "t1"])
    assert a.busy_guard is False and a.power_off is False
    a = sup.parse_args(["--profile", "full", "--team-id", "t1", "--busy-guard", "--power-off"])
    assert a.busy_guard is True and a.power_off is True


def test_power_off_never_runs_unless_asked(tmp_path, monkeypatch):
    sup, root = load(tmp_path, monkeypatch)
    rec = Recorder()
    monkeypatch.setattr(sup.subprocess, "run", rec)
    for name in sup.PROFILES:
        assert sup.maybe_power_off(False, sup.build_profile(name), FakeLog(), wait_s=0) is False
    assert rec.calls == []
    # asked for, but rehearse/smoke are not eligible
    assert sup.maybe_power_off(True, sup.build_profile("rehearse"), FakeLog(), wait_s=0) is False
    assert rec.calls == []
    # asked for on an eligible profile, nothing else running: it asks to power off (recorded, not run)
    assert sup.maybe_power_off(True, sup.build_profile("hour"), FakeLog(), wait_s=0) is True
    assert ["sudo", "-n", "shutdown", "-h", "now"] in rec.calls


def test_busy_guard_never_runs_unless_asked(tmp_path, monkeypatch):
    sup, root = load(tmp_path, monkeypatch)
    rec = Recorder()
    monkeypatch.setattr(sup.subprocess, "run", rec)
    assert sup.take_busy_guard(False, str(tmp_path / "lock"), FakeLog()) is None
    assert rec.calls == []


def test_no_sudo_outside_the_opt_in_helpers(tmp_path, monkeypatch):
    sup, root = load(tmp_path, monkeypatch)
    for fn in ("supervisor.py", "load_supervisor.py"):
        src = open(root / "tools" / fn).read()
        body = src
        for helper in ("def take_busy_guard", "def maybe_power_off"):
            if helper in body:
                start = body.index(helper)
                end = body.index("\ndef ", start + 1)
                body = body[:start] + body[end:]
        assert '"sudo"' not in body, fn


def test_load_supervisor_has_the_same_flags_and_never_powers_off(tmp_path, monkeypatch):
    sup, root = load(tmp_path, monkeypatch, "load9t", 14398)
    ld = load_load(root)
    a = ld.parse_args(["--team-id", "t1"])
    assert a.busy_guard is False
    assert not hasattr(a, "power_off")
    assert ld.S.PORT == 14398 and ld.S.SOAK == str(root)
    assert "shutdown" not in open(root / "tools" / "load_supervisor.py").read().replace("shutdown()", "")


# ---------------------------------------------------------------- team id
def test_team_id_is_required_before_stdin_is_read(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("REVENIUM_TEAM_ID", raising=False)
    sup, root = load(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "stdin", NoStdin())
    assert sup.main(["--profile", "rehearse"]) == 2
    assert "REVENIUM_TEAM_ID" in capsys.readouterr().err
    assert sup.main(["--reconcile-only"]) == 2
    ld = load_load(root)
    assert ld.main([]) == 2
    assert "REVENIUM_TEAM_ID" in capsys.readouterr().err


def test_team_id_from_env_or_flag_and_no_url_metacharacters(tmp_path, monkeypatch):
    monkeypatch.setenv("REVENIUM_TEAM_ID", "envTeam1")
    sup, root = load(tmp_path, monkeypatch)
    assert sup.configure(sup.parse_args(["--reconcile-only"]), need_run=False) is None
    assert sup.TEAM == "envTeam1"
    assert sup.configure(sup.parse_args(["--reconcile-only", "--team-id", "flag_Team-2"]), need_run=False) is None
    assert sup.TEAM == "flag_Team-2"
    for bad in ("a&size=1", "a/b", "a b", "x" * 65):
        assert sup.configure(sup.parse_args(["--reconcile-only", "--team-id", bad]), need_run=False), bad


def test_no_team_id_is_baked_in(tmp_path, monkeypatch):
    monkeypatch.delenv("REVENIUM_TEAM_ID", raising=False)
    sup, root = load(tmp_path, monkeypatch)
    assert sup.TEAM == ""
    src = open(root / "tools" / "supervisor.py").read()
    assert "teamId={TEAM}" not in src  # quoted, and only from configure()


# ---------------------------------------------------------------- paths
def test_paths_default_to_the_instance_and_are_overridable_by_flag(tmp_path, monkeypatch):
    for v in ("HARNESS_PYTHON", "OTELCOL_BIN", "BRIDGE_SRC"):
        monkeypatch.delenv(v, raising=False)
    sup, root = load(tmp_path, monkeypatch)
    assert sup.BRIDGE_SRC == str(root / "bridge" / "src")
    assert sup.VENV_PY == sys.executable
    assert sup.TOOLS_DIR == str(root / "tools")
    py, oc = exe(tmp_path / "x" / "py"), exe(tmp_path / "x" / "otelcol")
    bs = bridge_src(tmp_path / "x" / "src")
    a = sup.parse_args(["--profile", "rehearse", "--team-id", "t1", "--python", py, "--otelcol", oc, "--bridge-src", bs,
                        "--root", str(tmp_path / "run")])
    assert sup.configure(a) is None
    assert (sup.VENV_PY, sup.OTELCOL, sup.BRIDGE_SRC) == (py, oc, bs)
    assert a.root == str(tmp_path / "run")


def test_paths_are_overridable_by_env(tmp_path, monkeypatch):
    py, oc = exe(tmp_path / "e" / "py"), exe(tmp_path / "e" / "otelcol")
    bs = bridge_src(tmp_path / "e" / "src")
    monkeypatch.setenv("HARNESS_PYTHON", py)
    monkeypatch.setenv("OTELCOL_BIN", oc)
    monkeypatch.setenv("BRIDGE_SRC", bs)
    sup, root = load(tmp_path, monkeypatch)
    assert (sup.VENV_PY, sup.OTELCOL, sup.BRIDGE_SRC) == (py, oc, bs)
    assert sup.configure(sup.parse_args(["--profile", "hour", "--team-id", "t1"])) is None


def test_otelcol_in_the_instance_bin_is_the_default(tmp_path, monkeypatch):
    monkeypatch.delenv("OTELCOL_BIN", raising=False)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    subprocess.run([sys.executable, os.path.join(HERE, "render.py"), "soak5b", "14390", str(home / "soak5b")], check=True)
    exe(home / "soak5b" / "bin" / "otelcol-contrib")
    spec = importlib.util.spec_from_file_location("sup_bin", home / "soak5b" / "tools" / "supervisor.py")
    sup = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sup)
    assert sup.OTELCOL == str(home / "soak5b" / "bin" / "otelcol-contrib")


def test_missing_binaries_and_wrong_bridge_are_clear_errors(tmp_path, monkeypatch):
    sup, root = load(tmp_path, monkeypatch)
    py, oc = exe(tmp_path / "m" / "py"), exe(tmp_path / "m" / "otelcol")
    good = bridge_src(tmp_path / "m" / "good")
    base = ["--profile", "rehearse", "--team-id", "t1", "--python", py, "--otelcol", oc, "--bridge-src", good]
    assert sup.configure(sup.parse_args(base)) is None
    err = sup.configure(sup.parse_args(base[:-4] + ["--otelcol", str(tmp_path / "nope"), "--bridge-src", good]))
    assert err and "otelcol" in err
    err = sup.configure(sup.parse_args(base[:-2] + ["--bridge-src", str(tmp_path / "nope")]))
    assert err and "events.py" in err
    other = bridge_src(tmp_path / "m" / "other", NS_LINE.replace("6f1f", "0000"))
    err = sup.configure(sup.parse_args(base[:-2] + ["--bridge-src", other]))
    assert err and "namespace mismatch" in err


# ---------------------------------------------------------------- per-instance name, port, seed
def test_seed_and_chaos_shift_are_flags_not_source_edits(tmp_path, monkeypatch):
    sup, root = load(tmp_path, monkeypatch)
    before = [list(c) for c in sup.PROFILES["hour"]["chaos"]]
    p = sup.build_profile("hour", seed=42, chaos_shift_s=150)
    assert p["seed"] == 42 and p["name"] == "hour"
    assert [c[0] for c in p["chaos"]] == [c[0] + 150 for c in before]
    assert [list(c) for c in sup.PROFILES["hour"]["chaos"]] == before  # the table itself is untouched
    assert sup.build_profile("full", seed=9)["chaos"] is None  # full builds its schedule from the seed
    assert sup.full_chaos(9) != sup.full_chaos(10)


def test_render_rejects_names_that_could_collide_and_bad_ports(tmp_path):
    for name, port in (("soak_x", "14390"), ("Soak1", "14390"), ("1soak", "14390"), ("s", "14390"),
                       ("soak1", "80"), ("soak1", "x")):
        r = subprocess.run([sys.executable, os.path.join(HERE, "render.py"), name, port, str(tmp_path / name / port)],
                           capture_output=True, text=True)
        assert r.returncode == 2, (name, port)
        assert not (tmp_path / name / port).exists()


def test_other_soaks_running_sees_a_load_supervisor_too(tmp_path, monkeypatch):
    sup, root = load(tmp_path, monkeypatch)
    other = subprocess.Popen(["bash", "-c", "exec -a 'python -I /x/load1/tools/load_supervisor.py' sleep 30"])
    try:
        time.sleep(0.3)
        assert sup.other_soaks_running() is True
    finally:
        other.kill()
        other.wait()


# ---------------------------------------------------------------- key hygiene, everywhere
def test_a_full_key_is_found_anywhere_including_venv_bin_bridge_and_tools(tmp_path, monkeypatch):
    sup, root = load(tmp_path, monkeypatch)
    mk, rk = "rev_mk_" + "C" * 30, "rev_rk_" + "D" * 30
    for d in ("venv/lib", "bin", "bridge/src", "tools"):
        (root / d).mkdir(parents=True, exist_ok=True)
        (root / d / "prefix_only.txt").write_text("docs mention rev_mk_ and rev_rk_")
    assert sup.scan_files(str(root), mk, rk)["files_with_key_material"] == 0
    (root / "venv" / "lib" / "a.py").write_text(mk)
    (root / "bin" / "b").write_bytes(b"\x00" + rk.encode())
    (root / "bridge" / "src" / "c.py").write_text("x=" + mk)
    (root / "tools" / "d.py").write_text("y=" + rk)
    (root / "state").mkdir(exist_ok=True)
    (root / "state" / "e.db").write_bytes(b"..." + mk.encode())
    r = sup.scan_files(str(root), mk, rk)
    assert sorted(os.path.relpath(p, root) for p in r["paths"]) == [
        "bin/b", "bridge/src/c.py", "state/e.db", "tools/d.py", "venv/lib/a.py"], r


def test_read_keys_holds_two_lines_and_checks_prefixes(tmp_path, monkeypatch, capsys):
    sup, root = load(tmp_path, monkeypatch)
    mk, rk = "rev_mk_" + "E" * 30, "rev_rk_" + "F" * 30
    assert sup.read_keys(io.StringIO(f"{mk}\n{rk}\n")) == (mk, rk)
    assert sup.read_keys(io.StringIO(f"{rk}\n{mk}\n")) == (None, None)
    out = capsys.readouterr().out
    assert mk not in out and rk not in out and "E" * 30 not in out


# ---------------------------------------------------------------- prepare.sh against this repo
@pytest.mark.skipif(shutil.which("git") is None or not os.path.isdir(os.path.join(REPO, ".git")),
                    reason="needs git and the bridge repo")
def test_prepare_builds_an_instance_from_a_commit(tmp_path, monkeypatch):
    dest = tmp_path / "soak7"
    r = subprocess.run(["bash", os.path.join(HERE, "prepare.sh"), "soak7", "14391", str(dest), "HEAD"],
                       capture_output=True, text=True, env=dict(os.environ, PYTHON=sys.executable))
    assert r.returncode == 0, r.stderr
    sha = subprocess.run(["git", "-C", REPO, "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
    assert (dest / "DEPLOYED_SHA").read_text().strip() == sha
    assert (dest / "bridge" / "src" / "revenium_tool_events" / "events.py").exists()
    assert "soak7_lookup" in (dest / "tools" / "generator.py").read_text()
    r2 = subprocess.run(["bash", os.path.join(HERE, "prepare.sh"), "soak7", "14391", str(dest)], capture_output=True, text=True)
    assert r2.returncode == 3 and "exists" in r2.stderr


# ---------------------------------------------------------------- review fixes (desk review of 2d86e82)
def test_chaos_shift_also_moves_the_full_schedule(tmp_path, monkeypatch):
    # full builds its chaos from the seed; --chaos-shift-s was silently ignored there
    sup, root = load(tmp_path, monkeypatch)
    base = sup.full_chaos(61107)
    p = sup.build_profile("full", seed=61107, chaos_shift_s=150)
    assert p["chaos"] is not None
    assert [c[0] for c in p["chaos"]] == [c[0] + 150 for c in base]
    assert sup.build_profile("full", seed=61107)["chaos"] in (None, base)


def test_reconcile_only_keeps_the_runs_dropped_chaos(tmp_path, monkeypatch):
    # a recheck must not turn a FAIL for chaos that never ran into a PASS
    sup, root = load(tmp_path, monkeypatch)
    (root / "result.json").write_text('{"chaos_dropped": [[160, "outage", 45.0]]}')
    sup.DROPPED.clear()
    log = FakeLog()
    sup.load_prior_run(str(root), log)
    assert sup.DROPPED == [[160, "outage", 45.0]]
    sup.DROPPED.clear()
    (root / "result.json").unlink()
    sup.load_prior_run(str(root), log)
    assert sup.DROPPED == []
    assert any(k == "recheck_without_prior_result" for k, _ in log.events)  # never silent


def test_reconcile_only_main_wires_the_prior_run_in(tmp_path, monkeypatch):
    sup, root = load(tmp_path, monkeypatch)
    (root / "result.json").write_text('{"chaos_dropped": [[40, "kill", 3.0]]}')
    seen = []

    def fake_reconcile(r, rk, log, pulls, down, final, suffix):
        seen.append([list(x) for x in sup.DROPPED])
        return 0
    monkeypatch.setattr(sup, "reconcile", fake_reconcile)
    monkeypatch.setattr(sys, "stdin", io.StringIO("rev_mk_" + "G" * 30 + "\nrev_rk_" + "H" * 30 + "\n"))
    sup.DROPPED.clear()
    assert sup.main(["--reconcile-only", "--team-id", "t1", "--root", str(root)]) == 0
    assert seen == [[[40, "kill", 3.0]]]


@pytest.mark.parametrize("body", ["[]", "null", '"x"', '{"chaos_dropped": 5}', '{"chaos_dropped": "abc"}', "{bad",
                                  "[" * 100000, '{"chaos_dropped": [[]]}', '{"chaos_dropped": [["a"]]}',
                                  '{"chaos_dropped": [[1, 2, 3]]}', '{"chaos_dropped": [[1, "kill", 2, 4]]}'])
def test_reconcile_only_logs_an_unusable_prior_result_instead_of_crashing(tmp_path, monkeypatch, body):
    sup, root = load(tmp_path, monkeypatch)
    (root / "result.json").write_text(body)
    sup.DROPPED.clear()
    log = FakeLog()
    sup.load_prior_run(str(root), log)
    assert sup.DROPPED == []
    assert [k for k, _ in log.events] == ["recheck_without_prior_result"]
