"""Delivery: one bad event never stops metering.

A billing meter can't let one event that keeps failing hold up every event
behind it. A rejected event is dead-lettered; a transiently failing one waits
its own backoff while the rest go out; only an outage pauses sending.
"""

import json
import logging
import sqlite3

import pytest

import spans as S
from conftest import RecordingSender, http_sender
from revenium_tool_events import Bridge, Config, Store
from revenium_tool_events.cli import main as cli_main
from revenium_tool_events.events import transaction_id
from revenium_tool_events.sender import SENT, SendResult, classify


def _tool_lines(names):
    """One agent and one tool per name, in this order, each its own export line."""
    out = []
    for i, name in enumerate(names):
        a, t = f"{i:x}".rjust(16, "a"), f"{i:x}".rjust(16, "b")
        out.append(S.line(S.agent(a, "", "agent_x"), S.tool(t, a, name, start=1_762_000_000_000_000_000 + i)))
    return out


def _tid(i):
    return transaction_id(S.TRACE, f"{i:x}".rjust(16, "b"))


def _bridge(tmp_path, lines, sender, now, config=None):
    src = tmp_path / "in.jsonl"
    src.write_bytes(b"".join(lines))
    bridge = Bridge(Store(str(tmp_path / "state.db")), sender, config, clock=lambda: now[0])
    bridge.process_file(str(src))
    return bridge


class ByTool:
    """Answers by toolId: a fixed HTTP status, or 201."""

    def __init__(self, status_by_tool, raise_for=()):
        self.status_by_tool = status_by_tool
        self.raise_for = set(raise_for)
        self.sends = []

    def send(self, tid, body):
        tool = json.loads(body)["toolId"]
        self.sends.append((tid, tool))
        if tool in self.raise_for:
            raise TimeoutError("read timed out")
        status = self.status_by_tool.get(tool, 201)
        return SendResult(classify(status, ""), status)

    def sent(self, tool):
        return [s for s in self.sends if s[1] == tool]


# -- head-of-line blocking ---------------------------------------------------------
@pytest.mark.parametrize("poison", [500, 503, 422, 400, "timeout"])
def test_a_poison_event_does_not_stop_the_events_behind_it(poison, tmp_path):
    """FAILS ON 0.1.0 for 5xx/timeout: the first failure ended the flush, so nothing behind it was sent."""
    sender = ByTool({"poison": poison} if poison != "timeout" else {}, raise_for={"poison"} if poison == "timeout" else ())
    now = [1000.0]
    bridge = _bridge(tmp_path, _tool_lines(["poison", "good_1", "good_2", "good_3"]), sender, now)
    bridge.flush()
    assert [t for _, t in sender.sends if t != "poison"] == ["good_1", "good_2", "good_3"]
    assert bridge.store.counts()["sent"] == 3
    # and it keeps not blocking: later events still go out while the poison event waits or is dead
    with open(tmp_path / "in.jsonl", "ab") as f:
        f.write(_tool_lines(["p", "q", "r", "s", "late"])[-1])
    now[0] += 3600
    bridge.process_file(str(tmp_path / "in.jsonl")); bridge.flush()
    assert len(sender.sent("late")) == 1


@pytest.mark.parametrize("status", [400, 413, 422, 409])
def test_a_permanently_rejected_event_is_dead_lettered_with_its_status(status, tmp_path, caplog):
    """FAILS ON 0.1.0: there was no dead-letter table."""
    caplog.set_level(logging.DEBUG)
    sender = ByTool({"poison": status})
    now = [1000.0]
    bridge = _bridge(tmp_path, _tool_lines(["poison", "good"]), sender, now)
    bridge.flush()
    counts = bridge.store.counts()
    assert counts["dead_letter"] == 1 and counts["sent"] == 1 and not counts.get("ready")
    (row,) = bridge.store.dead_letters()
    assert row["transactionId"] == _tid(0)
    assert row["status"] == status and row["reason"] == "rejected" and row["attempts"] == 1
    # logged by event key, with no event content
    assert _tid(0) in caplog.text and "dead-lettered" in caplog.text
    assert "poison" not in caplog.text and "agent_x" not in caplog.text
    # never sent again
    now[0] += 86400
    bridge.flush()
    assert len(sender.sent("poison")) == 1


def test_a_transient_failure_retries_with_backoff_and_is_stored_exactly_once(tmp_path, revenium):
    """FAILS ON 0.1.0: the first 503 ended the flush, so the event behind it waited too."""
    flaky = _tid(0)
    revenium.fail_keys[flaky] = 3
    now = [1000.0]
    bridge = _bridge(tmp_path, _tool_lines(["flaky", "steady"]), http_sender(revenium), now)

    bridge.flush()
    assert [json.loads(b)["toolId"] for b in revenium.stored.values()] == ["steady"]  # not held behind "flaky"
    assert bridge.store.counts()["retrying"] == 1

    def requests_for(key):
        return [r for r in revenium.requests if r["headers"]["idempotency-key"] == key]

    # backoff: 1s, 2s, 4s. Nothing is re-sent before it is due.
    for wait, expected in [(0.5, 1), (0.6, 2), (1.0, 2), (1.1, 3), (3.9, 3), (0.2, 4)]:
        now[0] += wait
        bridge.flush()
        assert len(requests_for(flaky)) == expected, (wait, expected)

    assert flaky in revenium.stored and len(revenium.stored) == 2
    tries = requests_for(flaky)
    assert len({r["body"] for r in tries}) == 1  # same body every time
    assert all(r["headers"]["idempotency-key"] == json.loads(r["body"])["transactionId"] for r in tries)
    assert bridge.store.counts().get("ready", 0) == 0 and bridge.store.counts()["sent"] == 2

    now[0] += 3600
    bridge.flush()
    assert len(requests_for(flaky)) == 4  # sent once, never again


def test_an_outage_pauses_sending_instead_of_hammering(tmp_path):
    sender = ByTool({f"t{i}": 503 for i in range(20)})
    now = [1000.0]
    bridge = _bridge(tmp_path, _tool_lines([f"t{i}" for i in range(20)]), sender, now)
    counts = bridge.flush()
    assert counts["paused"] == 1 and len(sender.sends) == Config().outage_after_failures
    # the events that failed step aside: the next pass tries different ones
    first = {t for _, t in sender.sends}
    bridge.flush()
    assert first.isdisjoint({t for _, t in sender.sends[len(first):]})


def test_429_pauses_at_once(tmp_path):
    sender = ByTool({"t0": 429})
    now = [1000.0]
    bridge = _bridge(tmp_path, _tool_lines(["t0", "t1"]), sender, now)
    assert bridge.flush()["paused"] == 1 and len(sender.sends) == 1
    bridge.flush()
    assert sender.sent("t1")  # and the rate-limited event doesn't go first next time


def test_one_failing_event_does_not_pause_the_bridge(tmp_path):
    sender = ByTool({"poison": 503})
    now = [1000.0]
    bridge = _bridge(tmp_path, _tool_lines(["poison", "a", "b"]), sender, now)
    assert bridge.flush()["paused"] == 0


def test_transient_failures_past_the_retry_window_are_dead_lettered(tmp_path):
    sender = ByTool({"never": 503})
    now = [1000.0]
    bridge = _bridge(tmp_path, _tool_lines(["never"]), sender, now, Config(retry_window_seconds=600))
    bridge.flush(); bridge.tick()
    assert bridge.store.counts()["dead_letter"] == 0
    now[0] += 601
    bridge.tick()
    (row,) = bridge.store.dead_letters()
    assert row["reason"] == "retry_window_expired" and row["status"] == 503
    now[0] += 3600
    bridge.flush()
    assert len(sender.sends) == 1


def test_outbox_overflow_is_dead_lettered_not_silently_dropped(tmp_path):
    now = [1000.0]
    bridge = _bridge(tmp_path, _tool_lines(["a", "b", "c"]), None, now, Config(max_outbox=1))
    bridge.tick()
    rows = bridge.store.dead_letters()
    assert sorted(r["transactionId"] for r in rows) == sorted([_tid(0), _tid(1)])
    assert {r["reason"] for r in rows} == {"outbox_full"}


def test_requeue_sends_a_dead_lettered_event_again_under_the_same_key(tmp_path, revenium):
    key = _tid(0)
    revenium.reject_keys[key] = 422
    now = [1000.0]
    bridge = _bridge(tmp_path, _tool_lines(["fixed_later"]), http_sender(revenium), now)
    bridge.flush()
    assert bridge.store.counts()["dead_letter"] == 1 and not revenium.stored
    del revenium.reject_keys[key]  # e.g. the tool got registered
    assert bridge.store.requeue([key], now[0]) == (1, [])
    bridge.flush()
    assert list(revenium.stored) == [key]
    assert bridge.store.counts()["dead_letter"] == 0


# -- the CLI shows them ------------------------------------------------------------------
def test_dead_lettered_events_are_visible_through_the_cli(tmp_path, revenium, monkeypatch, capsys):
    """FAILS ON 0.1.0: the CLI had only tail and once."""
    lines = _tool_lines(["rejected_tool", "ok_tool"])
    src = tmp_path / "in.jsonl"
    src.write_bytes(b"".join(lines))
    state = str(tmp_path / "state.db")
    revenium.reject_keys[_tid(0)] = 422
    monkeypatch.setenv("REVENIUM_METERING_API_KEY", "rev_mk_test_FAKEKEY")
    monkeypatch.setenv("REVENIUM_METERING_BASE_URL", revenium.url)

    assert cli_main(["once", "--input", str(src), "--state", state]) == 0
    capsys.readouterr()

    assert cli_main(["status", "--state", state]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["dead_letter"] == 1 and status["sent"] == 1

    assert cli_main(["dead-letter", "--state", state]) == 0
    out = capsys.readouterr().out
    (row,) = [json.loads(l) for l in out.splitlines()]
    assert row["transactionId"] == _tid(0) and row["status"] == 422 and row["reason"] == "rejected"
    assert row["code"] == "invalid_request"
    assert "rejected_tool" not in out and "body" not in row  # no event content

    del revenium.reject_keys[_tid(0)]
    assert cli_main(["dead-letter", "--state", state, "--requeue-all"]) == 0
    assert json.loads(capsys.readouterr().out) == {"requeued": 1, "refused": 0}
    assert cli_main(["once", "--input", str(src), "--state", state]) == 0
    assert _tid(0) in revenium.stored


def test_status_on_a_missing_state_file_does_not_create_one(tmp_path):
    assert cli_main(["status", "--state", str(tmp_path / "nope.db")]) == 2
    assert not (tmp_path / "nope.db").exists()


# -- bounded pending scan -----------------------------------------------------------------
def test_ingest_only_rescans_pending_spans_of_the_traces_it_touched(tmp_path, monkeypatch):
    """FAILS ON 0.1.0: every line re-resolved every pending orphan."""
    orphans = [S.line(S.tool(f"{i:x}".rjust(16, "c"), "f" * 16, f"orphan{i}", trace=f"{i:x}".rjust(32, "1")))
               for i in range(50)]
    now = [1000.0]
    bridge = _bridge(tmp_path, orphans, RecordingSender(), now)
    assert bridge.store.counts()["pending"] == 50

    resolved = []
    real = bridge._resolve
    monkeypatch.setattr(bridge, "_resolve", lambda tool: resolved.append(tool.trace_id) or real(tool))
    with open(tmp_path / "in.jsonl", "ab") as f:
        f.write(S.line(S.agent("a" * 16, ""), S.tool("b" * 16, "a" * 16, "fresh")))
    bridge.process_file(str(tmp_path / "in.jsonl"))
    assert resolved == [S.TRACE]
    resolved.clear()
    bridge.tick()  # no wait is over yet: nothing to look at
    assert resolved == []
    now[0] += Config().max_wait_seconds + 1
    bridge.tick()
    assert len(resolved) == 50 and bridge.store.counts()["pending"] == 0


# -- an 0.1.0 state file still opens --------------------------------------------------------
def test_a_state_file_from_0_1_0_is_migrated(tmp_path):
    db = tmp_path / "old.db"
    k1 = _tid(1)
    body = json.dumps({"transactionId": k1, "toolId": "x", "operation": "execute", "durationMs": 1,
                       "success": True, "timestamp": "2025-11-01T12:00:00.000Z"})
    con = sqlite3.connect(db)
    con.executescript("""
        CREATE TABLE outbox (transaction_id TEXT PRIMARY KEY, body TEXT NOT NULL,
          state TEXT NOT NULL DEFAULT 'ready', attempts INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL);
        CREATE INDEX outbox_ready ON outbox(state, created);
        INSERT INTO outbox(transaction_id, body, state, created) VALUES ('k2', '{"toolId": "y"}', 'rejected', 1.0);
    """)
    con.execute("INSERT INTO outbox(transaction_id, body, created) VALUES (?, ?, 1.0)", (k1, body))
    con.commit(); con.close()
    sender = RecordingSender()
    bridge = Bridge(Store(str(db)), sender, clock=lambda: 1000.0)
    bridge.flush()
    assert [tid for tid, _ in sender.sends] == [k1]
    counts = bridge.store.counts()
    assert counts["sent"] == 1 and counts["dead_letter"] == 1 and "rejected" not in counts
    (row,) = bridge.store.dead_letters()
    assert row["transactionId"] == "k2" and row["reason"] == "rejected"


def test_sent_outcome_is_still_sent(tmp_path):
    assert classify(201, "") == SENT and classify(409, "idempotency_key_mismatch") == SENT


def test_requeue_refuses_what_may_already_be_stored_past_the_idempotency_window(tmp_path):
    """A timed-out event may have landed; after 24 hours its key no longer protects a resend."""
    sender = ByTool({}, raise_for={"maybe_landed"})
    now = [1000.0]
    bridge = _bridge(tmp_path, _tool_lines(["maybe_landed"]), sender, now, Config(retry_window_seconds=86400))
    bridge.flush()
    now[0] += 86401
    bridge.tick()
    assert bridge.store.dead_letters()[0]["reason"] == "retry_window_expired"
    assert bridge.store.requeue(None, now[0]) == (0, [_tid(0)])
    assert bridge.store.counts()["dead_letter"] == 1
    assert bridge.store.requeue(None, now[0], force=True) == (1, [])


def test_an_unknown_send_outcome_is_retried_not_raised(tmp_path):
    class Odd:
        def __init__(self):
            self.n = 0

        def send(self, tid, body):
            self.n += 1
            return SendResult("weird") if self.n == 1 else SendResult(SENT, 201)

    now = [1000.0]
    sender = Odd()
    bridge = _bridge(tmp_path, _tool_lines(["first", "second"]), sender, now)
    counts = bridge.flush()
    assert counts["retry"] == 1 and counts["sent"] == 1
