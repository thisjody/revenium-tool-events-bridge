"""Regressions from the third review, of 354ec5e. Each test failed on 354ec5e before its fix."""

import json
import logging
import re
from pathlib import Path

import pytest

import spans as S
from conftest import RecordingSender
from revenium_tool_events import Bridge, Config, Store, __version__
from revenium_tool_events.otlp import iter_spans

DAY = 86400.0
A, B, C, D = "a" * 16, "b" * 16, "c" * 16, "d" * 16


def _bridge(tmp_path, sender=None, **kw):
    return Bridge(Store(str(tmp_path / "s.db")), sender or RecordingSender(), **kw)


# -- A. a tool with no agent name of its own keeps what the walk found before a missing ancestor ---------
def test_a_tool_without_its_own_agent_keeps_the_job_found_before_the_gap(tmp_path):
    now = [1000.0]
    mid = S.span(C, A, attrs={"revenium.job.id": "job-7", "revenium.organization.name": "Org M",
                              "revenium.product.name": "Prod M"})
    src = tmp_path / "in.jsonl"
    src.write_bytes(S.line(S.tool(B, C, "lookup"), mid))     # A, the invoke_agent span, never arrives
    sender = RecordingSender()
    bridge = _bridge(tmp_path, sender, config=Config(max_wait_seconds=60), clock=lambda: now[0])
    bridge.process_file(str(src)); bridge.flush()
    assert sender.sends == []
    now[0] += 61
    bridge.tick(); bridge.flush()
    (event,) = sender.events()
    assert event.get("agent") is None
    assert (event.get("agenticJobId"), event.get("organizationName"), event.get("productName")) == \
        ("job-7", "Org M", "Prod M")


# -- F1. a wait can't run out while unread input remains -------------------------------------------------
def test_a_restart_after_long_downtime_reads_the_backlog_before_any_wait_runs_out(tmp_path):
    now = [1000.0]
    src = tmp_path / "in.jsonl"
    src.write_bytes(S.line(S.tool(B, A, "lookup")))
    first = _bridge(tmp_path, config=Config(max_wait_seconds=900), clock=lambda: now[0])
    first.process_file(str(src))
    first.close()                                            # stopped, tool B still waiting for agent A
    with open(src, "ab") as f:                               # written while the bridge was down
        f.write(S.line(S.tool(D, A, "fetch")))
        f.write(S.line(S.agent(A, "", "planner")))
    now[0] += 2 * 900
    sender = RecordingSender()
    restarted = _bridge(tmp_path, sender, config=Config(max_wait_seconds=900), clock=lambda: now[0])
    restarted.process_file(str(src)); restarted.tick(); restarted.flush()
    assert sorted((e["toolId"], e.get("agent")) for e in sender.events()) == \
        [("fetch", "planner"), ("lookup", "planner")]


def test_a_wait_that_cannot_reach_the_end_of_the_input_still_ends_within_a_bound(tmp_path, monkeypatch):
    """Input that can't be read to its end (here every read fails) holds a wait past max_wait, not forever."""
    import revenium_tool_events.bridge as bridge_mod

    factor = getattr(bridge_mod, "HARD_WAIT_FACTOR", 10)
    now = [1000.0]
    src = tmp_path / "in.jsonl"
    src.write_bytes(S.line(S.tool(B, A, "lookup")))
    sender = RecordingSender()
    bridge = _bridge(tmp_path, sender, config=Config(max_wait_seconds=60), clock=lambda: now[0])
    bridge.process_file(str(src))

    def unreadable():
        raise OSError("input can't be read")

    monkeypatch.setattr(bridge, "_read_lines", unreadable)
    now[0] += 61
    with pytest.raises(OSError):
        bridge.process_file(str(src))
    bridge.tick(); bridge.flush()
    assert sender.sends == []                                # unread input may hold its agent span
    now[0] = 1000.0 + 60 * factor + 1
    bridge.tick(); bridge.flush()
    assert len(sender.sends) == 1


# -- F4. a job id up to Revenium's 255 characters is kept --------------------------------------------------
@pytest.mark.parametrize("length,kept", [(200, True), (255, True), (256, False)])
def test_a_job_id_up_to_255_characters_is_sent(tmp_path, length, kept):
    job = "j" * length
    src = tmp_path / "in.jsonl"
    src.write_bytes(S.line(S.agent(A, ""), S.tool(B, A, "lookup", attrs={"revenium.job.id": job})))
    sender = RecordingSender()
    bridge = _bridge(tmp_path, sender)
    bridge.process_file(str(src)); bridge.flush()
    (event,) = sender.events()
    assert (event.get("agenticJobId") == job) is kept


# -- F5. a span whose ids can't be read is logged, ids only -------------------------------------------------
def test_a_span_with_an_unreadable_id_is_logged_without_its_value(caplog):
    bad = S.tool(B, A, "lookup")
    bad["traceId"] = "CANARY-not-an-id"
    req = json.loads(S.line(bad))
    with caplog.at_level(logging.INFO, logger="revenium_tool_events"):
        assert list(iter_spans(req)) == []
    text = caplog.text
    assert "traceId" in text and B in text
    assert "CANARY" not in text


# -- status enum: names in any case are read; an unknown value never reads as success -------------------
@pytest.mark.parametrize("code,success", [
    ("ERROR", False), ("error", False), ("Error", False), ("STATUS_CODE_ERROR", False), ("status_code_error", False),
    ("OK", True), ("ok", True), ("STATUS_CODE_OK", True), ("UNSET", True), ("unset", True),
    (0, True), (1, True), (2, False), ("2", False),
    ("bogus", False), (7, False), ("3", False), ([], False),
    # values int() can't take: read as ERROR, and the other spans on the line are still billed
    ("\u00b2", False), ("9" * 5000, False), (float("nan"), False), (float("inf"), False), (2.5, False),
    (2.0, False),
])
def test_a_status_code_in_any_form_is_read_and_an_unknown_one_is_a_failure(tmp_path, code, success):
    tool = S.tool(B, A, "lookup")
    tool["status"] = {"code": code}
    src = tmp_path / "in.jsonl"
    other = S.tool(C, A, "fetch")
    src.write_bytes(S.line(S.agent(A, ""), tool, other))
    sender = RecordingSender()
    bridge = _bridge(tmp_path, sender)
    bridge.process_file(str(src)); bridge.flush()
    events = {e["toolId"]: e for e in sender.events()}
    assert events["lookup"]["success"] is success and events["fetch"]["success"] is True


def test_a_missing_status_is_unset():
    tool = S.tool(B, A, "lookup")
    del tool["status"]
    (span,) = [s for s in iter_spans(json.loads(S.line(tool)))]
    assert span.status_code == 0


# -- D. the package version is not the name of an old state layout --------------------------------------
def test_the_version_is_0_2_0_everywhere():
    root = Path(__file__).resolve().parent.parent
    pyproject = re.search(r'^version = "([^"]+)"', (root / "pyproject.toml").read_text(), re.M).group(1)
    assert pyproject == __version__ == "0.2.0"
