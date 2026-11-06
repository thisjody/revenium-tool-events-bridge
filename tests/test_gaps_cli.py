"""The command line: the off switch, dead-letter requeue, once and tail."""

import json
import signal
import threading
import time

import pytest

import spans as S
from helpers import DAY, dead_letter, tool_line
from revenium_tool_events import Store
import revenium_tool_events.cli as cli
from revenium_tool_events.cli import disabled, main as cli_main
from revenium_tool_events.events import transaction_id
from revenium_tool_events.store import OUTBOX_FULL


@pytest.mark.parametrize("value", ["1", "yes", "on", " TRUE "])
def test_every_documented_disable_value_disables(monkeypatch, value):
    monkeypatch.setenv("REVENIUM_TOOL_EVENTS_DISABLED", value)
    assert disabled()


def test_dead_letter_requeue_of_named_ids_only_touches_those(tmp_path, capsys):
    state = str(tmp_path / "s.db")
    store = Store(state)
    k1, k2 = transaction_id(S.TRACE, "1" * 16), transaction_id(S.TRACE, "2" * 16)
    for k in (k1, k2):
        dead_letter(store, k, status=0, attempts=0, reason="invalid", created=time.time())
    store.close()
    assert cli_main(["dead-letter", "--state", state, "--requeue", k1]) == 0
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1]) == {"requeued": 1, "refused": 0}
    assert [r["transactionId"] for r in Store(state).dead_letters()] == [k2]


def test_dead_letter_force_reaches_the_store(tmp_path, capsys):
    state = str(tmp_path / "s.db")
    store = Store(state)
    k = transaction_id(S.TRACE, "1" * 16)
    dead_letter(store, k, status=503, attempts=1, reason=OUTBOX_FULL, created=time.time() - 2 * DAY)
    store.close()
    assert cli_main(["dead-letter", "--state", state, "--requeue-all"]) == 0
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1]) == {"requeued": 0, "refused": 1}
    assert cli_main(["dead-letter", "--state", state, "--requeue-all", "--force"]) == 0
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1]) == {"requeued": 1, "refused": 0}


def test_once_without_a_key_exits_2_and_sends_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv("REVENIUM_METERING_API_KEY", raising=False)
    monkeypatch.delenv("REVENIUM_TOOL_EVENTS_DISABLED", raising=False)
    src = tmp_path / "in.jsonl"
    src.write_bytes(tool_line(1))
    assert cli_main(["once", "--input", str(src), "--state", str(tmp_path / "s.db")]) == 2


def test_once_with_a_plain_http_remote_url_exits_2(tmp_path, monkeypatch):
    monkeypatch.setenv("REVENIUM_METERING_API_KEY", "rev_mk_test_FAKEKEY")
    monkeypatch.setenv("REVENIUM_METERING_BASE_URL", "http://api.revenium.ai")
    monkeypatch.delenv("REVENIUM_TOOL_EVENTS_DISABLED", raising=False)
    src = tmp_path / "in.jsonl"
    src.write_bytes(tool_line(1))
    assert cli_main(["once", "--input", str(src), "--state", str(tmp_path / "s.db")]) == 2


def test_once_sends_through_the_cli_and_exits(tmp_path, monkeypatch, revenium, capsys):
    monkeypatch.setenv("REVENIUM_METERING_API_KEY", "rev_mk_test_FAKEKEY")
    monkeypatch.setenv("REVENIUM_METERING_BASE_URL", revenium.url)
    monkeypatch.delenv("REVENIUM_TOOL_EVENTS_DISABLED", raising=False)
    src = tmp_path / "in.jsonl"
    src.write_bytes(tool_line(1))
    done = []
    t = threading.Thread(target=lambda: done.append(
        cli_main(["once", "--input", str(src), "--state", str(tmp_path / "s.db")])), daemon=True)
    t.start(); t.join(20)
    assert done == [0] and len(revenium.billed) == 1


class _Captured(Exception):
    pass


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
    monkeypatch.delenv("REVENIUM_TOOL_EVENTS_DISABLED", raising=False)
    tmp_path.mkdir(parents=True, exist_ok=True)
    src = tmp_path / "in.jsonl"
    src.write_bytes(b"")
    assert cli.main([argv[0], "--input", str(src), "--state", str(tmp_path / "s.db"), *argv[1:]]) == 0
    return seen, handlers, str(src)


def test_cli_passes_max_rps_and_max_wait_to_the_bridge(tmp_path, monkeypatch):
    seen, _, _ = _capture_cli(monkeypatch, tmp_path, ["once", "--max-rps", "7", "--max-wait-seconds", "42"])
    assert (seen["config"].max_rps, seen["config"].max_wait_seconds) == (7.0, 42.0)
    seen, _, _ = _capture_cli(monkeypatch, tmp_path / "d", ["once"])
    assert (seen["config"].max_rps, seen["config"].max_wait_seconds) == (100.0, 900.0)


def test_cli_tail_follows_the_input_and_stops_on_sigterm_and_sigint(tmp_path, monkeypatch):
    for sig in (signal.SIGTERM, signal.SIGINT):
        d = tmp_path / str(int(sig))
        d.mkdir()
        seen, handlers, src = _capture_cli(monkeypatch, d, ["tail", "--poll-seconds", "0.25"])
        path, poll, stop = seen["run"]
        assert (path, poll) == (src, 0.25)
        assert stop() is False
        handlers[sig](sig, None)
        assert stop() is True
    seen, _, _ = _capture_cli(monkeypatch, tmp_path / "dflt", ["tail"])
    assert seen["run"][1] == 1.0
