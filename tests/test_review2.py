"""Regressions from the second blind review of 41627b4. Each test failed before its fix."""

import json
import sqlite3

import spans as S
from conftest import FakeRevenium, RecordingSender, http_sender, run_lines
from helpers import good_body
from revenium_tool_events import Bridge, Config, Store
from revenium_tool_events.events import transaction_id
from revenium_tool_events.sender import REJECTED, RETRY, SendResult

DAY = 86400.0
A, B, C = "a" * 16, "b" * 16, "c" * 16


# -- 1. a tool that names its own agent still takes job, org and product from its invoke_agent --------
def test_a_tool_that_names_its_agent_waits_for_the_job_on_its_invoke_agent(tmp_path):
    tool = S.line(S.tool(B, A, "lookup", attrs={"gen_ai.agent.name": "helper"}))
    agent = S.line(S.agent(A, "", "planner", attrs={
        "revenium.job.id": "job-42", "revenium.organization.name": "Org J", "revenium.product.name": "Prod J"}))
    src = tmp_path / "in.jsonl"
    src.write_bytes(tool)
    sender = RecordingSender()
    bridge = Bridge(Store(str(tmp_path / "s.db")), sender)
    bridge.process_file(str(src)); bridge.flush()
    assert sender.sends == []                      # its invoke_agent span is in a later export
    with open(src, "ab") as f:
        f.write(agent)
    bridge.process_file(str(src)); bridge.flush()
    (event,) = sender.events()
    assert (event["agent"], event["agenticJobId"], event["organizationName"], event["productName"]) == \
        ("helper", "job-42", "Org J", "Prod J")    # the span's own agent name stays authoritative
    _, replay = run_lines([tool, agent], tmp_path / "replay")
    assert replay.sends == sender.sends            # a replay on fresh state builds the same body


# -- 2. a 0.1.0 state file: a row 0.1.0 already POSTed keeps its retry window ----------------------------
# The 0.1.0 schema (commit 9643dbc). 0.1.0 counted a failed POST by bumping `attempts` on a 'ready' row.
_SCHEMA_0_1_0 = """
CREATE TABLE spans (
  trace_id TEXT NOT NULL, span_id TEXT NOT NULL, parent_span_id TEXT NOT NULL,
  operation TEXT NOT NULL, agent TEXT, job_id TEXT, organization TEXT, product TEXT,
  seen_at REAL NOT NULL, PRIMARY KEY (trace_id, span_id));
CREATE TABLE pending (
  trace_id TEXT NOT NULL, span_id TEXT NOT NULL, span_json TEXT NOT NULL,
  first_seen REAL NOT NULL, PRIMARY KEY (trace_id, span_id));
CREATE TABLE outbox (
  transaction_id TEXT PRIMARY KEY, body TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'ready', attempts INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL);
CREATE INDEX outbox_ready ON outbox(state, created);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def test_a_0_1_0_row_already_posted_is_not_sent_again_past_the_window(tmp_path):
    t = 1000.0
    now = [t + 30 * 3600]
    fake = FakeRevenium(key_ttl=DAY, clock=lambda: now[0])
    try:
        tid = transaction_id(S.TRACE, B)
        body = json.dumps(good_body())
        db = tmp_path / "old.db"
        con = sqlite3.connect(db)
        con.executescript(_SCHEMA_0_1_0)
        con.execute("INSERT INTO outbox VALUES (?, ?, 'ready', 2, ?)", (tid, body, t))       # two failed POSTs
        con.commit(); con.close()
        # 0.1.0's first POST landed at t (its answer was lost); Revenium forgets the key 24 hours later.
        fake.stored[tid], fake._stored_at[tid] = body, t
        fake.billed.append(tid)
        bridge = Bridge(Store(str(db)), http_sender(fake), Config(), clock=lambda: now[0])
        bridge.tick(); bridge.flush()
        assert fake.billed == [tid] and fake.requests == []
        (row,) = bridge.store.dead_letters()
        assert (row["transactionId"], row["reason"]) == (tid, "retry_window_expired")
        assert bridge.store.requeue(None, now[0]) == (0, [tid])
    finally:
        fake.close()
