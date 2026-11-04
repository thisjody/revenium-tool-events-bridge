"""Rules Revenium's own code and docs set for tool events, one per test.

Each rule is cited where it comes from: revenium-python-sdk (the reference
SDK), the published metering spec (schema/), the Rate Limits and Idempotency
docs, or revenium-mcp's notes on the Tool Registry.
"""

import json
import uuid
from datetime import datetime, timezone

import pytest

import spans as S
from conftest import RecordingSender, http_sender, run_lines
from revenium_tool_events import Bridge, Config, Store
from revenium_tool_events.cli import main as cli_main
from revenium_tool_events.events import TOOL_EVENT_NAMESPACE, build_event, encode, transaction_id
from revenium_tool_events.otlp import iter_spans
from revenium_tool_events.sender import REJECTED, RETRY, SENT, SendResult


def _spans(line: bytes):
    return {s.span_id: s for s in iter_spans(json.loads(line))}


def _many_tools(n, name="lookup"):
    """One agent and ``n`` tool runs of ``name`` in one export line."""
    agent = S.agent("a" * 16, "", "agent_x")
    tools = [S.tool(f"{i + 1:016x}", "a" * 16, name) for i in range(n)]
    return [S.line(agent, *tools)]


def _src(tmp_path, lines):
    src = tmp_path / "in.jsonl"
    src.write_bytes(b"".join(lines))
    return src


# -- 1. transactionId: a UUIDv5 of trace + span, and the Idempotency-Key ------------
def test_transaction_id_is_a_uuid5_of_trace_and_span_and_is_the_idempotency_key(tmp_path, revenium):
    # Revenium "dedupes on it and parses it as a UUID" (python SDK decorator.py,
    # _derive_tool_event_transaction_id); an OTel span id (16 hex) is not one.
    run_lines([S.line(S.agent("a" * 16, ""), S.tool("b" * 16, "a" * 16, "lookup"))], tmp_path,
              sender=http_sender(revenium))
    (req,) = revenium.requests
    tid = json.loads(req["body"])["transactionId"]
    assert uuid.UUID(tid).version == 5
    assert tid == str(uuid.uuid5(TOOL_EVENT_NAMESPACE, f"{S.TRACE}:{'b' * 16}"))
    assert req["headers"]["idempotency-key"] == tid


# -- 2. toolId stays low-cardinality ----------------------------------------------------
@pytest.mark.parametrize("dynamic", [
    "https://api.example.com/v1/orders",              # a URL
    "lookup_6f1f3c0e-5b7a-4d1e-9a52-3e0b8c6d2a41",    # a UUID
    "call_0af7651916cd43dd",                          # a hex id
    "get_order_1762000000",                           # a long number
])
def test_a_per_call_tool_id_is_dead_lettered_not_sent(dynamic, tmp_path):
    # Revenium registers every unseen toolId as a new $0 tool (revenium-mcp
    # tool_management.py, BACK-5127): a per-call toolId adds a row per call.
    lines = [S.line(S.agent("a" * 16, ""), S.tool("b" * 16, "a" * 16, dynamic), S.tool("c" * 16, "a" * 16, "lookup"))]
    bridge, sender = run_lines(lines, tmp_path)
    assert [e["toolId"] for e in sender.events()] == ["lookup"]
    (dead,) = bridge.store.dead_letters()
    assert dead["reason"] == "dynamic_tool_id" and dead["status"] == 0 and dead["attempts"] == 0
    # An operator who knows the id is stable can still send it.
    assert bridge.store.requeue([dead["transactionId"]], 0)[0] == 1
    bridge.flush()
    assert dynamic in [e["toolId"] for e in sender.events()]


# -- 3. agenticJobId only when it is valid ------------------------------------------------
@pytest.mark.parametrize("job,sent", [("job-42", True), ("job-1\n", False), ("types", False),
                                      ("-leading-dash", False), ("has space", False), ("j" * 256, False)])
def test_agentic_job_id_is_sent_only_when_revenium_would_accept_it(job, sent):
    # Same rule as revenium-python-sdk is_valid_agentic_job_id: the spec
    # pattern, matched against the WHOLE string (Python's $ accepts a trailing
    # newline; the server's Java matches() does not, and 400s the whole event).
    (tool,) = [s for s in _spans(S.line(S.tool("b" * 16, "", "lookup"))).values()]
    event = build_event(tool, agent=None, job_id=job, organization=None, product=None)
    assert ("agenticJobId" in event) is sent
    if sent:
        assert event["agenticJobId"] == job


# -- 4. success is always explicit --------------------------------------------------------
def test_success_is_always_an_explicit_boolean(tmp_path):
    # revenium-cli's `meter tool-event` defaults --success to false, so a
    # writer that leaves it out risks a recorded failure. Every event sets it.
    lines = [S.line(S.agent("a" * 16, ""), S.tool("b" * 16, "a" * 16, "ok_tool"),
                    S.tool("c" * 16, "a" * 16, "bad_tool", status=2))]
    _, sender = run_lines(lines, tmp_path)
    got = {e["toolId"]: e["success"] for e in sender.events()}
    assert got == {"ok_tool": True, "bad_tool": False}
    assert all(type(v) is bool for v in got.values())


# -- 5. gen_ai.tool.call.id goes in usageMetadata --------------------------------------
def test_tool_call_id_goes_in_usage_metadata(tmp_path):
    # usageMetadata is an open object in ToolEventMetadataResource; the schema
    # has no first-class field for a call id.
    lines = [S.line(S.agent("a" * 16, ""), S.tool("b" * 16, "a" * 16, "lookup",
                                                  attrs={"gen_ai.tool.call.id": "call_abc123"}))]
    _, sender = run_lines(lines, tmp_path)
    (event,) = sender.events()
    assert event["usageMetadata"]["toolCallId"] == "call_abc123"
    assert event["usageMetadata"]["spanId"] == "b" * 16


# -- 6. throughput: 100 rps per key, back off after sustained 4xx, validate first ------
def test_sends_never_exceed_max_rps(tmp_path):
    # "A single key cannot exceed 100 requests per second on /meter/v2/**"
    # (docs: integrations/rate-limits).
    t = [0.0]
    times = []

    class Timed:
        def send(self, tid, body):
            times.append(t[0])
            return SendResult(SENT, 201)

    def sleep(d):
        t[0] += d

    bridge = Bridge(Store(str(tmp_path / "s.db")), Timed(), clock=lambda: 1000.0,
                    pace_clock=lambda: t[0], sleep=sleep)
    bridge.process_file(str(_src(tmp_path, _many_tools(250))))
    bridge.flush()
    assert len(times) == 250
    for i in range(len(times) - 100):  # any 101 consecutive sends span at least a second
        assert times[i + 100] - times[i] >= 1.0 - 1e-6


def test_sustained_rejections_pause_sending(tmp_path):
    # "Sustained 4xx over a short window triggers a temporary block ... doubling
    # the cooldown, capped at one hour" (rate-limits, error-pattern protection).
    class Always422:
        sends = 0

        def send(self, tid, body):
            Always422.sends += 1
            return SendResult(REJECTED, 422)

    bridge = Bridge(Store(str(tmp_path / "s.db")), Always422(), Config(max_rps=0))
    bridge.process_file(str(_src(tmp_path, _many_tools(20))))
    counts = bridge.flush()
    assert Always422.sends == 5 and counts["paused"] == 1
    assert bridge.store.counts()["ready"] == 15 and bridge.store.counts()["dead_letter"] == 5


def test_an_invalid_body_is_dead_lettered_without_being_sent(tmp_path):
    good = build_event(next(iter(_spans(S.line(S.tool("b" * 16, "", "lookup"))).values())),
                       agent=None, job_id=None, organization=None, product=None)
    bad = {
        "unknown-field": {**good, "middlewareSource": "x"},
        "not-a-uuid": {**good, "transactionId": "b" * 16},
        "no-success": {k: v for k, v in good.items() if k != "success"},
        "bad-job": {**good, "agenticJobId": "job-1\n"},
        "empty-tool": {**good, "toolId": ""},
    }
    store = Store(str(tmp_path / "s.db"))
    for i, (name, event) in enumerate(bad.items()):
        event = {**event}
        tid = str(uuid.uuid5(TOOL_EVENT_NAMESPACE, name)) if name != "not-a-uuid" else event["transactionId"]
        if name != "not-a-uuid":
            event["transactionId"] = tid
        store.enqueue(tid, encode(event), 0)
    store.enqueue("0" * 8 + "-0000-5000-8000-" + "0" * 12, encode(good), 0)  # key != body's transactionId
    sender = RecordingSender()
    counts = Bridge(store, sender, Config(max_rps=0)).flush()
    assert sender.sends == []
    assert counts["invalid"] == len(bad) + 1
    assert {d["reason"] for d in store.dead_letters()} == {"invalid"}


def test_retry_after_is_read_from_revenium(tmp_path, revenium):
    revenium.reject_keys["k"] = 429
    revenium.error_headers["Retry-After"] = "7"
    result = http_sender(revenium).send("k", "{}")
    assert result.outcome == RETRY and result.retry_after == 7


def test_the_bridge_waits_out_retry_after_before_sending_again(tmp_path):
    # "On 429, wait at least that many seconds before retrying" (rate-limits).
    t = [0.0]
    sends = []

    class Cooldown:
        def send(self, tid, body):
            sends.append(t[0])
            return SendResult(RETRY, 429, "rate_limit_exceeded", 600.0)

    def sleep(d):
        t[0] += d

    src = _src(tmp_path, [S.line(S.agent("a" * 16, ""), S.tool("b" * 16, "a" * 16, "lookup"))])
    bridge = Bridge(Store(str(tmp_path / "s.db")), Cooldown(), Config(max_rps=0),
                    clock=lambda: 10_000 + t[0], pace_clock=lambda: t[0], sleep=sleep)
    bridge.run(str(src), poll_seconds=1.0, stop=lambda: t[0] > 1000)
    assert sends[0] == 0 and len(sends) == 2 and sends[1] >= 600


# -- 7. running alongside Revenium's own metering ---------------------------------------
def test_skip_tool_is_never_sent(tmp_path):
    # A tool also wrapped in @meter_tool / meterTool would be counted twice.
    lines = [S.line(S.agent("a" * 16, ""), S.tool("b" * 16, "a" * 16, "lookup"), S.tool("c" * 16, "a" * 16, "fetch"))]
    bridge, sender = run_lines(lines, tmp_path, config=Config(skip_tools=frozenset({"lookup"})))
    assert [e["toolId"] for e in sender.events()] == ["fetch"]
    assert bridge.store.counts()["pending"] == 0


def test_skip_tool_flag_reaches_the_bridge(tmp_path, capsys):
    lines = [S.line(S.agent("a" * 16, ""), S.tool("b" * 16, "a" * 16, "lookup"), S.tool("c" * 16, "a" * 16, "fetch"))]
    src = _src(tmp_path, lines)
    assert cli_main(["once", "--input", str(src), "--state", str(tmp_path / "s.db"), "--dry-run",
                     "--skip-tool", "lookup"]) == 0
    printed = [json.loads(l) for l in capsys.readouterr().out.splitlines() if l.strip()]
    assert [e["toolId"] for e in printed] == ["fetch"]


def test_disable_switch_sends_nothing_and_touches_nothing(tmp_path, revenium, monkeypatch):
    # For the day Revenium meters execute_tool spans itself.
    monkeypatch.setenv("REVENIUM_METERING_API_KEY", "rev_mk_test_FAKEKEY")
    monkeypatch.setenv("REVENIUM_METERING_BASE_URL", revenium.url)
    monkeypatch.setenv("REVENIUM_TOOL_EVENTS_DISABLED", "true")
    src = _src(tmp_path, [S.line(S.agent("a" * 16, ""), S.tool("b" * 16, "a" * 16, "lookup"))])
    assert cli_main(["once", "--input", str(src), "--state", str(tmp_path / "s.db")]) == 0
    assert revenium.requests == []
    assert not (tmp_path / "s.db").exists()


# -- 8. field parity with the SDKs -------------------------------------------------------
def test_timestamp_is_when_the_call_finished_like_the_sdks(tmp_path):
    # Python stamps datetime.now() after the call (decorator.py), Node
    # new Date() at report, Go time.Now() when the event is built.
    start = 1_762_000_000_000_000_000
    _, sender = run_lines([S.line(S.agent("a" * 16, ""), S.tool("b" * 16, "a" * 16, "lookup", start=start, dur_ms=1500))],
                          tmp_path)
    (event,) = sender.events()
    end = datetime.fromtimestamp((start + 1_500_000_000) / 1e9, tz=timezone.utc)
    assert event["timestamp"] == end.strftime("%Y-%m-%dT%H:%M:%S.") + f"{end.microsecond // 1000:03d}Z"
    assert event["durationMs"] == 1500
