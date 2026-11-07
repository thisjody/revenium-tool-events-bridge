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


# -- 3. a 4xx after an attempt that may have landed keeps requeue's refusal -------------------------------
class LandsThenRejected:
    """The first POST is stored but its answer is lost (a timeout); the next gets a 400 from an
    intermediary and never reaches Revenium."""

    def __init__(self, inner):
        self.inner, self.n = inner, 0

    def send(self, tid, body):
        self.n += 1
        if self.n == 1:
            self.inner.send(tid, body)
            return SendResult(RETRY, 0)
        return SendResult(REJECTED, 400, "bad_request")


def test_a_4xx_after_an_attempt_that_may_have_landed_keeps_the_requeue_refusal(tmp_path):
    now = [1000.0]
    fake = FakeRevenium(key_ttl=DAY, clock=lambda: now[0])
    try:
        src = tmp_path / "in.jsonl"
        src.write_bytes(S.line(S.agent(A, ""), S.tool(B, A, "lookup")))
        bridge = Bridge(Store(str(tmp_path / "s.db")), LandsThenRejected(http_sender(fake)), Config(),
                        clock=lambda: now[0])
        bridge.process_file(str(src)); bridge.flush()   # stored at 1000; the bridge saw a timeout
        now[0] += 5
        bridge.flush()                                    # a 400 from a proxy: dead-lettered 'rejected'
        (row,) = bridge.store.dead_letters()
        assert (row["reason"], row["status"]) == ("rejected", 400)
        now[0] = 1000.0 + DAY + 60
        assert bridge.store.requeue(None, now[0]) == (0, [row["transactionId"]])
        assert bridge.store.requeue(None, now[0], force=True) == (1, [])
        assert fake.billed == [row["transactionId"]]
    finally:
        fake.close()


def test_a_0_1_0_rejected_row_with_an_earlier_failed_post_keeps_the_requeue_refusal(tmp_path):
    t = 1000.0
    rej = transaction_id(S.TRACE, C)
    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    con.executescript(_SCHEMA_0_1_0)
    con.execute("INSERT INTO outbox VALUES (?, ?, 'rejected', 3, ?)",   # two failed POSTs, then a 4xx
                (rej, json.dumps(good_body(transactionId=rej)), t))
    con.commit(); con.close()
    store = Store(str(db))
    assert store.requeue(None, t + 30 * 3600) == (0, [rej])


# -- 4. copytruncate: a regrown file whose line ends match the old one is still read from the start -----
def _same_tail_line(n):
    trace = str(n) * 32
    return S.line(S.tool(B, A, f"tool_{n}", trace=trace), S.agent(A, "", trace=trace))


def test_a_regrown_file_whose_line_ends_match_the_old_one_is_read_from_the_start(tmp_path):
    one, two, three = (_same_tail_line(n) for n in (1, 2, 3))
    assert len(one) == len(two) and one[-64:] == two[-64:] and one != two
    src = tmp_path / "in.jsonl"
    src.write_bytes(one)
    sender = RecordingSender()
    bridge = Bridge(Store(str(tmp_path / "s.db")), sender)
    bridge.process_file(str(src)); bridge.flush()
    with open(src, "r+b") as f:   # copytruncate, then the collector writes again before the next poll:
        f.truncate(0)             # a line boundary lands on the old offset
        f.write(two + three)
    bridge.process_file(str(src)); bridge.flush()
    assert sorted(e["toolId"] for e in sender.events()) == ["tool_1", "tool_2", "tool_3"]


# -- 5. a free-text error.type still marks the run failed, and its text is never sent ----------------
def test_a_free_text_error_type_marks_the_run_failed_without_sending_its_text(tmp_path):
    lines = [S.line(S.agent(A, ""), S.tool(B, A, "lookup", attrs={"error.type": "Read timed out"}))]  # status UNSET
    _, sender = run_lines(lines, tmp_path)
    (event,) = sender.events()
    assert event["success"] is False and event["errorMessage"] == "error"
    assert "Read timed out" not in sender.sends[0][1]
    state = b"".join(p.read_bytes() for p in tmp_path.glob("state.db*"))
    assert b"Read timed out" not in state


# -- review of the fixes: a row attempted with no first attempt recorded, then a 4xx --------------------
def test_a_0_1_0_row_already_posted_then_a_4xx_keeps_the_requeue_refusal(tmp_path):
    """0.1.0 POSTed it (it may be stored) but recorded no first attempt; after the upgrade its next POST
    gets a 4xx. Requeue past the window from when it was queued must still refuse it."""
    t = 1000.0
    now = [t + 3600]
    tid = transaction_id(S.TRACE, B)
    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    con.executescript(_SCHEMA_0_1_0)
    con.execute("INSERT INTO outbox VALUES (?, ?, 'ready', 2, ?)", (tid, json.dumps(good_body()), t))
    con.commit(); con.close()
    sender = RecordingSender()
    sender.send = lambda k, b: SendResult(REJECTED, 400, "bad_request")
    bridge = Bridge(Store(str(db)), sender, Config(), clock=lambda: now[0])
    bridge.flush()
    (row,) = bridge.store.dead_letters()
    assert row["reason"] == "rejected"
    assert bridge.store.requeue(None, t + 30 * 3600) == (0, [tid])
