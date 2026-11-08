"""The command line: tail and status."""

import signal

from helpers import tool_line
import revenium_tool_events.cli as cli
from revenium_tool_events.cli import main as cli_main


def test_tail_without_a_key_exits_2_and_sends_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv("REVENIUM_METERING_API_KEY", raising=False)
    src = tmp_path / "in.jsonl"
    src.write_bytes(tool_line(1))
    assert cli_main(["tail", "--input", str(src), "--state", str(tmp_path / "s.db")]) == 2
    assert not (tmp_path / "s.db").exists()


def test_tail_with_a_plain_http_remote_url_exits_2(tmp_path, monkeypatch):
    monkeypatch.setenv("REVENIUM_METERING_API_KEY", "rev_mk_test_FAKEKEY")
    monkeypatch.setenv("REVENIUM_METERING_BASE_URL", "http://api.revenium.ai")
    src = tmp_path / "in.jsonl"
    src.write_bytes(tool_line(1))
    assert cli_main(["tail", "--input", str(src), "--state", str(tmp_path / "s.db")]) == 2


def _capture_cli(monkeypatch, tmp_path, argv):
    """Run cli main with Bridge.run / signal.signal captured; returns (config, run args, handlers)."""
    seen = {}
    real = cli.Bridge

    class Rec(real):
        def __init__(self, store, sender, config=None, **kw):
            seen["config"] = config
            super().__init__(store, sender, config, **kw)

        def run(self, path, poll_seconds=1.0, stop=lambda: False):
            seen["run"] = (path, poll_seconds, stop)

    handlers = {}
    monkeypatch.setattr(cli, "Bridge", Rec)
    monkeypatch.setattr(cli.signal, "signal", lambda sig, h: handlers.__setitem__(sig, h))
    monkeypatch.setenv("REVENIUM_METERING_API_KEY", "rev_mk_test_FAKEKEY")
    tmp_path.mkdir(parents=True, exist_ok=True)
    src = tmp_path / "in.jsonl"
    src.write_bytes(b"")
    assert cli.main(["tail", "--input", str(src), "--state", str(tmp_path / "s.db"), *argv]) == 0
    return seen, handlers, str(src)


def test_tail_runs_with_the_fixed_settings(tmp_path, monkeypatch):
    seen, _, src = _capture_cli(monkeypatch, tmp_path, ["--skip-tool", "lookup"])
    config = seen["config"]
    assert (config.max_rps, config.max_wait_seconds, config.skip_tools) == (100.0, 900.0, frozenset({"lookup"}))
    assert seen["run"][:2] == (src, 1.0)
    seen, _, _ = _capture_cli(monkeypatch, tmp_path / "w", ["--max-wait-seconds", "42"])
    assert seen["config"].max_wait_seconds == 42.0


def test_cli_tail_follows_the_input_and_stops_on_sigterm_and_sigint(tmp_path, monkeypatch):
    for sig in (signal.SIGTERM, signal.SIGINT):
        d = tmp_path / str(int(sig))
        d.mkdir()
        seen, handlers, src = _capture_cli(monkeypatch, d, [])
        path, poll, stop = seen["run"]
        assert (path, poll) == (src, 1.0)
        assert stop() is False
        handlers[sig](sig, None)
        assert stop() is True
