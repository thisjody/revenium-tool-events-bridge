"""Tests for the mutation survivors of rteb-mut-92f5425 on lines changed since 41627b4.

Each test names the mutants it kills; verification/results/mutation-92f5425/TRIAGE.md has the reasoning.
"""

import pytest

import spans as S
from conftest import FakeRevenium, RecordingSender, flush_all
from helpers import A, B, C
import revenium_tool_events.cli as cli
from revenium_tool_events import Bridge, Config, HttpSender, Store
from revenium_tool_events.otlp import _attrs, _clean, _status_code, iter_spans


def _one_span(sp):
    import json
    (span,) = list(iter_spans(json.loads(S.line(sp))))
    return span


# -- otlp: status codes --------------------------------------------------------------------
# Kills otlp _status_code 22, 23, 25, 27-35: "0" and "1" were read as ERROR (a success billed as a failure).
@pytest.mark.parametrize("code,expect", [("0", 0), ("1", 1), ("2", 2), (" 1 ", 1)])
def test_a_status_code_written_as_a_decimal_string_is_that_code(code, expect):
    assert _status_code({"code": code}) == expect


def test_a_tool_run_with_status_code_string_1_is_billed_as_a_success(tmp_path):
    sender = RecordingSender()
    tool = S.tool(B, A, "lookup")
    tool["status"] = {"code": "1"}
    src = tmp_path / "in.jsonl"
    src.write_bytes(S.line(S.agent(A, ""), tool))
    bridge = Bridge(Store(str(tmp_path / "s.db")), sender, Config(max_rps=0))
    bridge.process_file(str(src))
    bridge.flush()
    (event,) = sender.events()
    assert event["success"] is True and "errorMessage" not in event


# Kills otlp _status_code 37: a boolean code was read as 1 (true) or 0 (false), so as a success.
@pytest.mark.parametrize("code", [True, False])
def test_a_boolean_status_code_is_unreadable_and_billed_as_a_failure(code):
    assert _status_code({"code": code}) is None
    sp = S.tool(B, A, "lookup")
    sp["status"] = {"code": code}
    assert _one_span(sp).status_code == 2


# -- otlp: attributes ----------------------------------------------------------------------
# Kills otlp _attrs 25: a whitespace-only value marked the run failed (error.type) or was kept as "".
def test_a_whitespace_only_error_type_is_not_an_error():
    sp = S.tool(B, A, "lookup", attrs={"error.type": "   "})
    span = _one_span(sp)
    assert "error.type" not in span.attrs and span.status_code == 0
    out = _attrs([S.attr("gen_ai.agent.name", "a sentence that is far too long to be a name: no")])
    assert out == {}


# Kills otlp _clean 7: only revenium.job.id may be longer than 128 characters.
def test_only_a_job_id_may_run_past_128_characters():
    long = "a" * 200
    assert _clean("revenium.job.id", long) == long
    for key in ("gen_ai.tool.name", "gen_ai.tool.call.id", "gen_ai.agent.id", "gen_ai.tool.type", "error.type"):
        assert _clean(key, long) is None, key
    assert _clean("gen_ai.tool.call.id", "a" * 128) == "a" * 128


# Kills otlp iter_spans 118-120: an exception event's class never replaces an error.type the span set.
def test_an_error_type_on_the_span_wins_over_an_exception_event():
    exc = [{"name": "exception", "attributes": [S.attr("exception.type", "ValueError")]}]
    sp = S.tool(B, A, "lookup", attrs={"error.type": "TimeoutError"}, status=2, events=exc)
    assert _one_span(sp).attrs["error.type"] == "TimeoutError"


# -- bridge: waits -------------------------------------------------------------------------
def _bridge(tmp_path, now, wait=60.0):
    sender = RecordingSender()
    return Bridge(Store(str(tmp_path / "s.db")), sender, Config(max_rps=0, max_wait_seconds=wait),
                  clock=lambda: now[0]), sender


# Kills bridge _release_pending 24: a trace scan (new input) ended a wait, so a tool span read
# again after a long stop went out without the agent span that comes later in the same backlog.
def test_new_input_in_a_trace_never_ends_a_wait_even_after_a_long_stop(tmp_path):
    now = [1000.0]
    bridge, sender = _bridge(tmp_path, now)
    src = tmp_path / "in.jsonl"
    src.write_bytes(S.line(S.tool(B, A, "lookup")))  # its agent span A is not there yet
    bridge.process_file(str(src))
    assert bridge.store.counts()["pending"] == 1
    now[0] += 60.0 * 20  # stopped for longer than any wait, even HARD_WAIT_FACTOR times
    with open(src, "ab") as f:
        f.write(S.line(S.span(C, "", name="", attrs={})))  # another span of the same trace
        f.write(S.line(S.agent(A, "")))
    bridge.process_file(str(src))
    flush_all(bridge)
    (event,) = sender.events()
    assert event["agent"] == "agent_a"


# Kills bridge __init__ 11, 12: a bridge that has not read a file yet ends a wait at max_wait_seconds.
def test_a_new_bridge_ends_waits_at_max_wait_seconds(tmp_path):
    now = [1000.0]
    bridge, sender = _bridge(tmp_path, now)
    line = S.line(S.tool(B, A, "lookup"))
    bridge.ingest_line(line, len(line))
    now[0] += 61.0
    bridge.tick()
    assert bridge.store.counts()["pending"] == 0
    flush_all(bridge)
    (event,) = sender.events()
    assert "agent" not in event


# Kills bridge _expire_waits 2, 4, 5: process_file ends the waits that are over once it has read to the end.
def test_process_file_ends_waits_that_are_over_without_housekeeping(tmp_path):
    now = [1000.0]
    bridge, sender = _bridge(tmp_path, now)
    src = tmp_path / "in.jsonl"
    src.write_bytes(S.line(S.tool(B, A, "lookup")))
    bridge.process_file(str(src))
    assert bridge.store.counts()["pending"] == 1
    now[0] += 61.0
    bridge.process_file(str(src))  # nothing new to read; no tick()
    assert bridge.store.counts()["pending"] == 0
    flush_all(bridge)
    assert len(sender.events()) == 1


# -- cli -----------------------------------------------------------------------------------
# Kills cli _tail 46, 52, 53: tail sends through an HttpSender with the configured key and address.
def test_tail_sends_to_the_configured_address_with_the_key(tmp_path, monkeypatch):
    fake = FakeRevenium()
    try:
        real = cli.Bridge
        seen = {}

        class Once(real):
            def run(self, path, poll_seconds=1.0, stop=lambda: False):
                seen["sender"] = self.sender
                self.process_file(path)
                self.drain()
                flush_all(self)

        monkeypatch.setattr(cli, "Bridge", Once)
        monkeypatch.setattr(cli.signal, "signal", lambda sig, h: None)
        monkeypatch.setenv("REVENIUM_METERING_API_KEY", "rev_mk_test_FAKEKEY")
        monkeypatch.setenv("REVENIUM_METERING_BASE_URL", fake.url.rsplit("/meter/", 1)[0])
        src = tmp_path / "in.jsonl"
        src.write_bytes(S.line(S.agent(A, ""), S.tool(B, A, "lookup")))
        assert cli.main(["tail", "--input", str(src), "--state", str(tmp_path / "s.db")]) == 0
        assert isinstance(seen["sender"], HttpSender) and seen["sender"].url == fake.url
        assert len(fake.billed) == 1
        (req,) = fake.requests
        assert req["path"] == "/meter/v2/tool/events" and req["headers"]["x-api-key"] == "rev_mk_test_FAKEKEY"
    finally:
        fake.close()


# Kills cli main 23, 26, 30 (--input) and 35, 38, 42 (--state): both are required by tail.
@pytest.mark.parametrize("drop", ["--input", "--state"])
def test_tail_refuses_to_start_without_input_or_state(tmp_path, monkeypatch, capsys, drop):
    monkeypatch.delenv("REVENIUM_METERING_API_KEY", raising=False)  # a mutant that gets past argparse exits 2
    args = {"--input": str(tmp_path / "in.jsonl"), "--state": str(tmp_path / "s.db")}
    del args[drop]
    with pytest.raises(SystemExit) as e:
        cli.main(["tail", *[x for kv in args.items() for x in kv]])
    assert e.value.code == 2 and drop in capsys.readouterr().err
