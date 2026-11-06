"""Hostile input and a hostile host: what the bridge refuses, and what it bounds.

The bridge trusts its input file (see the README), but a bad line, a crafted
trace or a row written into its state file must not make it send free text,
spend unbounded time or memory, or leave its state readable by others.
"""

import json
import os
import re
import stat
import threading
from collections import Counter

import pytest

import spans as S
from conftest import ROOT, RecordingSender, fixture_lines, run_lines
from revenium_tool_events import Bridge, Config, Store
from revenium_tool_events.events import off_allow_list


# -- the parent-chain walk -------------------------------------------------------
def test_the_ancestor_walk_is_capped(tmp_path):
    depth = 300
    ids = [f"{i + 1:016x}" for i in range(depth + 1)]
    chain = [S.agent(ids[0], "", "root_agent")]
    chain += [S.tool(ids[i], ids[i - 1], "t") for i in range(1, depth + 1)]  # each tool runs under the last
    src = tmp_path / "in.jsonl"
    src.write_bytes(S.line(*chain))
    sender = RecordingSender()
    bridge = Bridge(Store(str(tmp_path / "s.db")), sender)
    lookups = []
    real = bridge.store.get_span
    bridge.store.get_span = lambda *a: lookups.append(a) or real(*a)
    bridge.process_file(str(src)); bridge.flush()
    # Uncapped, the walk is quadratic in the chain's depth (45,150 lookups here).
    assert len(lookups) <= depth * Config().max_ancestors
    agents = Counter(e.get("agent") for e in sender.events())
    assert agents == {"root_agent": Config().max_ancestors, None: depth - Config().max_ancestors}


# -- names -------------------------------------------------------------------------
@pytest.mark.parametrize("name, kept", [
    ("Billing Support Squad", True),
    ("support-agent-v2", True),
    ("Billing Support Squad East", True),
    ("one two three four five", False),                         # more than four words
    ("refund John Smith card 4111 1111 1111 1111 now", False),  # a sentence: more than four words
    ("card 4111-1111-1111-1111", False),                        # a long run of digits
    ("acct 5551234567", False),
    ("ref 2026 11 0509", False),
])
def test_names_are_short_and_carry_no_long_numbers(tmp_path, name, kept):
    lines = [S.line(S.agent("a" * 16, "", "planner"),
                    S.tool("b" * 16, "a" * 16, "lookup", attrs={"gen_ai.agent.name": name}),
                    resource={"service.name": "t", "revenium.organization.name": name})]
    _, sender = run_lines(lines, tmp_path)
    (event,) = sender.events()
    assert (event.get("agent") == name) is kept
    assert (event.get("organizationName") == name) is kept
    if not kept:
        assert event["agent"] == "planner"  # the agent span's name, not the planted one


# -- the outbox is checked against the bridge's own allow-list ------------------------
TID = "11111111-2222-3333-4444-555555555555"
CLEAN = {"transactionId": TID, "toolId": "lookup", "operation": "execute", "durationMs": 1, "success": True,
         "timestamp": "2026-11-05T00:00:00.000Z", "traceId": "0af7651916cd43dd8448eb211c80319c",
         "agent": "planner", "usageMetadata": {"spanId": "00f067aa0ba902b7"}}


@pytest.mark.parametrize("change", [
    {"agent": "CANARY the user's prompt here"},
    {"organizationName": "a b c d e"},
    {"workflowId": "CANARY"},
    {"subscriberCredential": "CANARY"},
    {"costUsd": 1.0},
    {"operation": "CANARY free text"},
    {"errorMessage": "ValueError: password=CANARY"},
    {"usageMetadata": {"spanId": "00f067aa0ba902b7", "prompt": "CANARY"}},
    {"usageMetadata": {"spanId": "00f067aa0ba902b7", "toolCallId": "CANARY with spaces"}},
    {"usageMetadata": {"spanId": 5}},  # not a string: must be refused, not crash the flush
])
def test_a_row_written_into_the_outbox_is_not_sent(tmp_path, change):
    store = Store(str(tmp_path / "s.db"))
    planted = {**CLEAN, **change}
    good = {**CLEAN, "transactionId": "11111111-2222-3333-4444-666666666666"}
    for i, body in enumerate((planted, good)):
        store.db.execute("INSERT INTO outbox(transaction_id, body, created) VALUES (?,?,?)",
                         (body["transactionId"], json.dumps(body), 1000.0 + i))
    sender = RecordingSender()
    counts = Bridge(store, sender, Config(max_rps=0)).flush()
    assert [e["transactionId"] for e in sender.events()] == [good["transactionId"]]
    assert counts["invalid"] == 1 and store.dead_letters()[0]["reason"] == "invalid"


@pytest.mark.parametrize("framework", ["adk", "strands"])
@pytest.mark.parametrize("kind", ["raw", "recipe"])
def test_every_fixture_event_passes_the_allow_list(tmp_path, framework, kind):
    _, sender = run_lines(fixture_lines(framework, kind), tmp_path)
    events = sender.events()
    assert events and all(off_allow_list(e) is None for e in events)


# -- the state file ------------------------------------------------------------------
def test_the_state_file_is_owner_only(tmp_path):
    old = os.umask(0o022)
    try:
        store = Store(str(tmp_path / "s.db"))
        store.begin(); store.set_offset(1); store.commit()
    finally:
        os.umask(old)
    files = [p for p in tmp_path.iterdir() if p.name.startswith("s.db")]
    assert {p.name for p in files} >= {"s.db", "s.db-wal", "s.db-shm"}
    for p in files:
        assert stat.S_IMODE(p.stat().st_mode) == 0o600, p.name


def test_the_state_file_is_never_opened_through_a_symlink(tmp_path):
    target = tmp_path / "elsewhere.db"
    (tmp_path / "s.db").symlink_to(target)
    with pytest.raises(OSError):
        Store(str(tmp_path / "s.db"))
    assert not target.exists()


# -- the input -------------------------------------------------------------------------
def test_a_line_over_16_mib_is_skipped(tmp_path):
    pad = S.attr("gen_ai.tool.call.result", "x" * (16 * 1024 * 1024))
    big = S.line(S.tool("b" * 16, "", "too_big", attrs={}))
    req = json.loads(big)
    req["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["attributes"].append(pad)
    big = (json.dumps(req) + "\n").encode()
    assert len(big) > 16 * 1024 * 1024
    _, sender = run_lines([big, S.line(S.tool("c" * 16, "", "ok"))], tmp_path)
    assert [e["toolId"] for e in sender.events()] == ["ok"]


def test_a_line_just_over_the_cap_is_skipped_alone(tmp_path):
    cap = 2000
    filler = b'{"x": "' + b"a" * (cap - 9) + b'"}'   # cap bytes, then its newline: one byte over
    assert len(filler) == cap
    good = S.line(S.agent("a" * 16, ""), S.tool("b" * 16, "a" * 16, "ok"))
    src = tmp_path / "in.jsonl"
    src.write_bytes(filler + b"\n" + good)
    sender = RecordingSender()
    bridge = Bridge(Store(str(tmp_path / "s.db")), sender, Config(max_line_bytes=cap))
    bridge.process_file(str(src)); bridge.flush()
    assert [e["toolId"] for e in sender.events()] == ["ok"]   # the next line is read, not swallowed
    assert bridge.store.offset() == src.stat().st_size


def test_the_span_table_is_capped_oldest_first(tmp_path):
    now = [1000.0]
    src = tmp_path / "in.jsonl"
    src.write_bytes(b"".join(S.line(S.span(f"{i + 1:016x}", "", "chat")) for i in range(30)))
    bridge = Bridge(Store(str(tmp_path / "s.db")), None, Config(max_spans=10), clock=lambda: now[0])
    real = bridge.ingest_line

    def one_second_apart(line, end_offset):
        now[0] += 1
        real(line, end_offset)

    bridge.ingest_line = one_second_apart
    bridge.process_file(str(src)); bridge.tick()
    kept = [r[0] for r in bridge.store.db.execute("SELECT span_id FROM spans ORDER BY seen_at")]
    assert kept == [f"{i + 1:016x}" for i in range(20, 30)]


def test_an_input_that_is_not_a_regular_file_is_refused(tmp_path):
    fifo = tmp_path / "in.jsonl"
    os.mkfifo(fifo)
    bridge = Bridge(Store(str(tmp_path / "s.db")), RecordingSender())
    outcome = []

    def poll():
        try:
            bridge.process_file(str(fifo))
            outcome.append("read")
        except OSError as e:
            outcome.append(e)

    t = threading.Thread(target=poll, daemon=True)
    t.start()
    t.join(5)
    if t.is_alive():  # blocked opening the FIFO: release it so the test can end
        os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
        t.join(5)
        pytest.fail("opening a FIFO blocked the bridge")
    assert outcome and isinstance(outcome[0], OSError) and "not a regular file" in str(outcome[0])
    # A regular file put in its place later is read.
    os.remove(fifo)
    fifo.write_bytes(S.line(S.agent("a" * 16, ""), S.tool("b" * 16, "a" * 16, "lookup")))
    assert bridge.process_file(str(fifo)) == 1


# -- the collector recipe ----------------------------------------------------------------
RECIPE = (ROOT / "collector" / "otel-collector.yaml").read_text()


def _kept(context):
    """The keep_matching_keys pattern the recipe applies to ``context``.attributes."""
    m = re.search(r'keep_matching_keys\(%s\.attributes, "(.+)"\)' % context, RECIPE)
    assert m, context
    return re.compile(m.group(1).replace("\\\\", "\\"))


# What Revenium's OTLP ingest reads (docs.revenium.io/integrations/otlp-integration).
FUNCTIONAL = [
    "revenium.organization.name", "revenium.product.name", "revenium.subscription.id",
    "revenium.subscriber.id", "revenium.subscriber.email", "revenium.system.fingerprint",
    "revenium.agent.name", "revenium.task.type", "revenium.trace.type", "revenium.trace.name",
    "revenium.transaction.name", "revenium.squad.id", "revenium.squad.name", "revenium.squad.role",
    "revenium.job.id", "revenium.job.name", "revenium.job.type", "revenium.job.version",
    "revenium.operation.subtype", "revenium.retry.number", "revenium.request.stream",
    "revenium.middleware.source",
]
CREDENTIAL_SHAPED = [
    "revenium.api_key", "revenium.apiKey", "revenium.api.key", "revenium.subscriber.credential.value",
    "revenium.subscriber.credential.name", "revenium.token", "revenium.secret", "revenium.prompt",
    "revenium.agent.name.secret",
]


@pytest.mark.parametrize("context", ["resource", "span"])
def test_the_recipe_keeps_what_revenium_reads_and_no_credentials(context):
    kept = _kept(context)
    assert [k for k in FUNCTIONAL if not kept.fullmatch(k)] == []
    assert [k for k in CREDENTIAL_SHAPED if kept.fullmatch(k)] == []


def test_the_recipe_keeps_the_genai_attributes_revenium_meters():
    kept = _kept("span")
    for key in ("gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens", "gen_ai.usage.cache_read_input_tokens",
                "gen_ai.usage.cache_creation_tokens", "gen_ai.usage.cache_read.input_tokens",
                "gen_ai.usage.cache_creation.input_tokens", "gen_ai.response.model", "gen_ai.request.model",
                "gen_ai.provider.name", "gen_ai.system", "gen_ai.operation.name", "gen_ai.response.finish_reasons",
                "gen_ai.request.temperature", "gen_ai.response.id", "http.response.status_code", "error.type",
                "gen_ai.tool.name", "gen_ai.tool.call.id", "gen_ai.agent.name"):
        assert kept.fullmatch(key), key
    for key in ("gen_ai.tool.call.arguments", "gen_ai.tool.call.result", "gen_ai.input.messages",
                "gen_ai.usage.notes", "gcp.vertex.agent.llm_request", "gen_ai.conversation.id", "server.address"):
        assert not kept.fullmatch(key), key
    assert _kept("resource").fullmatch("cloud.region")


def test_the_recipe_strips_scope_attributes_and_trace_state():
    assert 'delete_matching_keys(scope.attributes, ".*")' in RECIPE
    assert 'set(span.trace_state, "")' in RECIPE
