"""The bridge's contract, one property per test. Each test can fail."""

import json
import logging

import pytest

import spans as S
from conftest import (
    CANARIES,
    RecordingSender,
    assert_valid_event,
    assert_valid_idempotency_key,
    fixture_lines,
    http_sender,
    run_lines,
)
from revenium_tool_events import Bridge, Config, Store
from revenium_tool_events.events import transaction_id

ALLOWED_KEYS = {
    "transactionId", "toolId", "operation", "durationMs", "success", "timestamp", "traceId",
    "errorMessage", "agent", "agenticJobId", "organizationName", "productName", "usageMetadata",
}


# -- no content, no secrets ----------------------------------------------------
def _plant(line: bytes) -> bytes:
    """Put secrets everywhere a span can carry them, on every span in the line."""
    req = json.loads(line)
    for rs in req["resourceSpans"]:
        rs["resource"].setdefault("attributes", []).append(S.attr("revenium.api_key", "rev_mk_CANARY-APIKEY-res"))
        for ss in rs["scopeSpans"]:
            for sp in ss["spans"]:
                sp.setdefault("attributes", []).extend([
                    S.attr("gen_ai.tool.call.arguments", '{"api_key": "sk-live-CANARY-APIKEY-args"}'),
                    S.attr("gen_ai.tool.call.result", "CANARY-ARG result"),
                    S.attr("gen_ai.input.messages", "CANARY-ARG prompt"),
                    S.attr("http.request.header.authorization", "Bearer sk-live-CANARY-APIKEY-hdr"),
                ])
                sp["status"] = {"code": 2, "message": "CANARY-EXC status hunter2"}
                sp.setdefault("events", []).append({
                    "name": "exception", "timeUnixNano": sp["startTimeUnixNano"],
                    "attributes": [
                        S.attr("exception.type", "ValueError"),
                        S.attr("exception.message", "CANARY-EXC password=hunter2"),
                        S.attr("exception.stacktrace", "Traceback ... CANARY-EXC"),
                    ],
                })
    return (json.dumps(req) + "\n").encode()


@pytest.mark.parametrize("framework", ["adk", "strands"])
def test_planted_secrets_never_reach_the_wire_or_the_logs(framework, tmp_path, revenium, caplog):
    caplog.set_level(logging.DEBUG)
    lines = [_plant(l) for l in fixture_lines(framework, "raw")]
    assert any(c.encode() in b"".join(lines) for c in CANARIES)  # they really are in the input
    bridge, _ = run_lines(lines, tmp_path, sender=http_sender(revenium))
    assert revenium.requests, "nothing was sent"
    wire = json.dumps(revenium.requests)
    state = b"".join(p.read_bytes() for p in tmp_path.glob("state.db*"))  # db + WAL
    for canary in CANARIES:
        assert canary not in wire, canary
        assert canary not in caplog.text, canary
        assert canary.encode() not in state, canary
    for r in revenium.requests:
        assert r["headers"]["x-api-key"] == "rev_mk_test_FAKEKEY"
        assert_valid_idempotency_key(r["headers"]["idempotency-key"])
    assert "rev_mk_test_FAKEKEY" not in caplog.text


def test_free_text_in_identifier_fields_is_dropped(tmp_path):
    lines = [S.line(
        S.agent("a" * 16, "", 'helper {"api_key": "sk-live-CANARY-APIKEY"}'),
        S.tool("b" * 16, "a" * 16, "lookup", status=2,
               attrs={"error.type": "ValueError: password=hunter2", "gen_ai.tool.call.id": "id with CANARY-ARG spaces"}),
    )]
    _, sender = run_lines(lines, tmp_path)
    (event,) = sender.events()
    assert "agent" not in event
    assert event["errorMessage"] == "error"
    assert "toolCallId" not in event["usageMetadata"]
    assert not any(c in json.dumps(event) for c in CANARIES)


# -- one event per tool run --------------------------------------------------------
def test_transaction_id_is_keyed_on_trace_and_span():
    assert transaction_id("t" * 32, "s" * 16) == transaction_id("t" * 32, "s" * 16)
    assert transaction_id("t" * 32, "s" * 16) != transaction_id("t" * 32, "x" * 16)


def test_duplicate_span_in_a_retried_export_sends_one_event(tmp_path):
    batch = S.line(S.agent("a" * 16, ""), S.tool("b" * 16, "a" * 16, "lookup"))
    _, sender = run_lines([batch, batch, batch], tmp_path)  # exporter retried the same batch
    assert len(sender.sends) == 1


def test_replaying_the_whole_input_sends_nothing_new(tmp_path):
    lines = fixture_lines("strands", "recipe")
    bridge, sender = run_lines(lines, tmp_path)
    first = len(sender.sends)
    bridge.store.set_offset(0)  # e.g. the input was copied back in full
    bridge.process_file(str(tmp_path / "in.jsonl"))
    bridge.flush()
    assert first == 4 and len(sender.sends) == first


def test_fresh_state_replay_is_deduplicated_by_revenium_idempotency(tmp_path, revenium):
    lines = fixture_lines("adk", "recipe")
    run_lines(lines, tmp_path / "a", sender=http_sender(revenium))
    run_lines(lines, tmp_path / "b", sender=http_sender(revenium))  # state lost: everything re-sent
    assert len(revenium.requests) == 14
    assert len(revenium.stored) == 7  # same key + same body -> replayed, not stored
    assert all(r["headers"]["idempotency-key"] == json.loads(r["body"])["transactionId"] for r in revenium.requests)


def test_retry_after_503_sends_the_same_key_and_body(tmp_path, revenium):
    revenium.fail_next = 1
    lines = [S.line(S.agent("a" * 16, ""), S.tool("b" * 16, "a" * 16, "lookup"))]
    bridge, _ = run_lines(lines, tmp_path, sender=http_sender(revenium))
    assert len(revenium.stored) == 0 and bridge.store.counts().get("ready") == 1
    bridge.flush()
    first, second = revenium.requests
    assert first["body"] == second["body"]
    assert first["headers"]["idempotency-key"] == second["headers"]["idempotency-key"]
    assert len(revenium.stored) == 1 and bridge.store.counts().get("sent") == 1


# -- restart mid-batch ---------------------------------------------------------------
class Crash(Exception):
    pass


def test_crash_mid_ingest_then_restart_loses_nothing_and_duplicates_nothing(tmp_path, revenium, monkeypatch):
    lines = fixture_lines("strands", "recipe")
    src = tmp_path / "in.jsonl"
    src.write_bytes(b"".join(lines))
    db = str(tmp_path / "state.db")

    store = Store(db)
    calls = {"n": 0}
    real = store.set_offset

    def dying_set_offset(offset):
        calls["n"] += 1
        if calls["n"] == 4:
            raise Crash()  # dies inside line 4's transaction
        real(offset)

    monkeypatch.setattr(store, "set_offset", dying_set_offset)
    bridge = Bridge(store, http_sender(revenium))
    with pytest.raises(Crash):
        bridge.process_file(str(src))
    bridge.flush()
    store.close()

    restarted = Bridge(Store(db), http_sender(revenium))
    restarted.process_file(str(src))
    restarted.flush()
    assert sorted(json.loads(b)["toolId"] for b in revenium.stored.values()) == [
        "ask_researcher", "charge_card", "fetch_invoice", "web_lookup"]
    assert len(revenium.requests) == len(revenium.stored)


def test_crash_after_send_before_mark_is_absorbed_by_idempotency(tmp_path, revenium):
    lines = [S.line(S.agent("a" * 16, ""), S.tool("b" * 16, "a" * 16, "lookup"))]
    src = tmp_path / "in.jsonl"
    src.write_bytes(b"".join(lines))
    db = str(tmp_path / "state.db")
    inner = http_sender(revenium)

    class SendThenDie:
        def send(self, tid, body):
            inner.send(tid, body)
            raise SystemExit("power cut after the POST")

    bridge = Bridge(Store(db), SendThenDie())
    bridge.process_file(str(src))
    with pytest.raises(SystemExit):
        bridge.flush()
    bridge.store.close()

    restarted = Bridge(Store(db), http_sender(revenium))
    restarted.flush()
    assert len(revenium.requests) == 2  # sent again on restart...
    assert len(revenium.stored) == 1    # ...and recorded once


# -- attribution -------------------------------------------------------------------
def test_parent_arriving_after_child_gets_the_right_agent(tmp_path):
    a, step, t1, t2 = "a" * 16, "c" * 16, "1" * 16, "2" * 16
    lines = [
        S.line(S.tool(t1, step, "first"), S.tool(t2, step, "second")),
        S.line(S.span(step, a, "execute_event_loop_cycle", {"gen_ai.operation.name": "execute_event_loop_cycle"})),
        S.line(S.agent(a, "", "late_agent")),
    ]
    bridge, sender = run_lines(lines[:2], tmp_path)
    assert sender.sends == [] and bridge.store.counts()["pending"] == 2
    src = tmp_path / "in.jsonl"
    src.write_bytes(b"".join(lines))
    bridge.process_file(str(src))
    bridge.flush()
    assert {e["toolId"]: e["agent"] for e in sender.events()} == {"first": "late_agent", "second": "late_agent"}


def test_nearest_invoke_agent_wins_in_nested_agents(tmp_path):
    outer, call, inner, t = "a" * 16, "b" * 16, "c" * 16, "d" * 16
    lines = [S.line(
        S.agent(outer, "", "outer"),
        S.tool(call, outer, "delegate"),
        S.agent(inner, call, "inner"),
        S.tool(t, inner, "work"),
    )]
    _, sender = run_lines(lines, tmp_path)
    assert {e["toolId"]: e["agent"] for e in sender.events()} == {"delegate": "outer", "work": "inner"}


def test_agent_that_never_arrives_is_sent_unattributed_after_the_wait(tmp_path):
    now = [1000.0]
    sender = RecordingSender()
    src = tmp_path / "in.jsonl"
    src.write_bytes(S.line(S.tool("b" * 16, "a" * 16, "orphan")))
    bridge = Bridge(Store(str(tmp_path / "s.db")), sender, Config(max_wait_seconds=60), clock=lambda: now[0])
    bridge.process_file(str(src)); bridge.tick(); bridge.flush()
    assert sender.sends == []
    now[0] += 61
    bridge.tick(); bridge.flush()
    (event,) = sender.events()
    assert event["toolId"] == "orphan" and "agent" not in event


# -- selection: positive allow-list ----------------------------------------------------
@pytest.mark.parametrize("op", ["invoke_agent", "create_agent", "chat", "generate_content", "embeddings",
                                "invoke_workflow", "execute_event_loop_cycle", "execute_tool_v2", "tool_call",
                                "EXECUTE_TOOL", ""])
def test_unknown_or_non_tool_operations_are_rejected(op, tmp_path):
    attrs = {"gen_ai.tool.name": "lookup", "gen_ai.agent.name": "a"}
    if op:
        attrs["gen_ai.operation.name"] = op
    # the span NAME says execute_tool; only the operation attribute counts
    lines = [S.line(S.span("b" * 16, "", "execute_tool lookup", attrs))]
    _, sender = run_lines(lines, tmp_path)
    assert sender.sends == []


def test_agent_spans_are_never_emitted(tmp_path):
    _, sender = run_lines(fixture_lines("adk", "recipe"), tmp_path)
    agents = {"weather_agent", "trip_fanout", "flights_agent", "hotels_agent", "concierge"}
    # booking_agent appears only as the AgentTool's tool call, which is a real tool run
    assert not agents & {e["toolId"] for e in sender.events()}


# -- no tokens or cost on a tool event ---------------------------------------------------
def test_llm_child_under_a_tool_span_adds_no_tokens_or_cost(tmp_path):
    a, t, llm = "a" * 16, "b" * 16, "c" * 16
    lines = [S.line(
        S.agent(a, ""),
        S.tool(t, a, "summarize", attrs={"gen_ai.usage.input_tokens": 900, "gen_ai.usage.output_tokens": 100}),
        S.span(llm, t, "chat stub", {"gen_ai.operation.name": "chat", "gen_ai.usage.input_tokens": 900,
                                      "gen_ai.usage.output_tokens": 100, "gen_ai.request.model": "stub"}),
    )]
    _, sender = run_lines(lines, tmp_path)
    (event,) = sender.events()
    assert set(event) <= ALLOWED_KEYS
    assert "costUsd" not in event
    assert not any("token" in k.lower() or "cost" in k.lower() for k in event["usageMetadata"])


def test_real_agenttool_call_carries_no_tokens(tmp_path):
    _, sender = run_lines(fixture_lines("adk", "raw"), tmp_path)
    for e in sender.events():
        assert set(e) <= ALLOWED_KEYS and "costUsd" not in e
        assert_valid_event(e)


# -- failures: class only -------------------------------------------------------------
@pytest.mark.parametrize("framework,tool,cls", [("adk", "search_hotels", "ValueError"),
                                                ("strands", "charge_card", "RuntimeError")])
def test_failed_tool_sends_only_the_exception_class(framework, tool, cls, tmp_path):
    raw = b"".join(fixture_lines(framework, "raw"))
    assert b"CANARY-EXC" in raw  # the message is really in the spans
    _, sender = run_lines(fixture_lines(framework, "raw"), tmp_path)
    (event,) = [e for e in sender.events() if e["toolId"] == tool]
    assert event["success"] is False and event["errorMessage"] == cls


# -- fail open ---------------------------------------------------------------------
def test_bad_lines_and_a_dead_endpoint_never_raise(tmp_path):
    from revenium_tool_events import HttpSender

    lines = [b"not json\n", b'{"resourceSpans": "nonsense"}\n', b"[1,2]\n",
             S.line(S.agent("a" * 16, ""), S.tool("b" * 16, "a" * 16, "lookup"))]
    dead = HttpSender("k", "http://127.0.0.1:9/meter/v2/tool/events", timeout=0.5)
    bridge, _ = run_lines(lines, tmp_path, sender=dead)
    assert bridge.store.counts().get("ready") == 1  # kept for later, not lost
    assert bridge.store.offset() == (tmp_path / "in.jsonl").stat().st_size


@pytest.mark.parametrize("status,code,state", [(401, "", "ready"), (422, "", "rejected"),
                                               (409, "idempotency_key_mismatch", "rejected"),
                                               (409, "idempotency_key_in_progress", "ready"),
                                               (429, "", "ready"), (500, "", "ready")])
def test_response_classification(status, code, state, tmp_path):
    from revenium_tool_events.sender import SendResult, classify

    class Fixed:
        def send(self, tid, body):
            return SendResult(classify(status, code), status, code)

    bridge, _ = run_lines([S.line(S.agent("a" * 16, ""), S.tool("b" * 16, "a" * 16, "x"))], tmp_path, sender=Fixed())
    assert bridge.store.counts().get(state) == 1


def test_partial_last_line_waits_for_its_newline(tmp_path):
    full = S.line(S.agent("a" * 16, ""), S.tool("b" * 16, "a" * 16, "x"))
    src = tmp_path / "in.jsonl"
    src.write_bytes(full[:-20])
    sender = RecordingSender()
    bridge = Bridge(Store(str(tmp_path / "s.db")), sender)
    bridge.process_file(str(src)); bridge.flush()
    assert sender.sends == [] and bridge.store.offset() == 0
    src.write_bytes(full)
    bridge.process_file(str(src)); bridge.flush()
    assert len(sender.sends) == 1
