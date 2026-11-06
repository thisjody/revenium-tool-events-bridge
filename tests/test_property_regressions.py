"""Fixed cases for the sequences test_billed_once_property.py found and shrank.

Each one billed a tool run twice, or with the wrong timestamp, before its fix.
"""

from collections import Counter

import pytest

import spans as S
from conftest import FakeRevenium, http_sender
from revenium_tool_events import Bridge, Config, Store
from revenium_tool_events.events import build_event, transaction_id
from revenium_tool_events.otlp import iter_spans

DAY = 86400.0


@pytest.fixture()
def now():
    return [1000.0]


@pytest.fixture()
def revenium_24h(now):
    fake = FakeRevenium(key_ttl=DAY, clock=lambda: now[0])
    yield fake
    fake.close()


def _line(i, name="t"):
    a, t = f"{i:x}".rjust(16, "a"), f"{i:x}".rjust(16, "b")
    return S.line(S.agent(a, "", "agent_x"), S.tool(t, a, name, start=1_762_000_000_000_000_000 + i * 10**9))


class LostAnswer:
    """Sends for real, then loses the answer: the POST landed, the bridge saw a timeout."""

    def __init__(self, inner, n=1):
        self.inner, self.n = inner, n

    def send(self, tid, body):
        from revenium_tool_events.sender import RETRY, SendResult

        result = self.inner.send(tid, body)
        if self.n:
            self.n -= 1
            return SendResult(RETRY, 0)
        return result


# -- the end-time timestamp is truncated to the millisecond, never rounded up ------------------
@pytest.mark.parametrize("end_ns, expected", [
    (1_793_813_638_249_999_700, "2026-11-04T17:33:58.249Z"),
    (1_793_813_639_999_999_600, "2026-11-04T17:33:59.999Z"),  # float math stamped 17:34:00.000Z
])
def test_timestamp_is_the_end_millisecond(end_ns, expected):
    sp = S.tool("b" * 16, "", "t", start=end_ns - 25_000_000, dur_ms=0)
    sp["endTimeUnixNano"] = str(end_ns)
    span = next(iter_spans(__import__("json").loads(S.line(sp))))
    event = build_event(span, agent=None, job_id=None, organization=None, product=None)
    assert event["timestamp"] == expected


# -- a truncation the file regrows past before the next poll is still a truncation ------------
def test_a_truncation_regrown_past_the_offset_is_still_a_truncation(tmp_path):
    from conftest import RecordingSender

    src = tmp_path / "in.jsonl"
    src.write_bytes(_line(1, "a"))
    sender = RecordingSender()
    bridge = Bridge(Store(str(tmp_path / "s.db")), sender)
    bridge.process_file(str(src)); bridge.flush()
    with open(src, "r+b") as f:  # copytruncate, then the collector writes more than was there
        f.truncate(0)
        f.write(_line(2, "b") + _line(3, "c"))
    bridge.process_file(str(src)); bridge.flush()
    assert sorted(e["toolId"] for e in sender.events()) == ["a", "b", "c"]


# -- a duplicate span after its outbox row is pruned (24 h) is not queued again ----------------
def test_a_duplicate_span_after_a_day_is_not_billed_again(tmp_path, now, revenium_24h):
    src = tmp_path / "in.jsonl"
    src.write_bytes(_line(1, "a"))
    bridge = Bridge(Store(str(tmp_path / "s.db")), http_sender(revenium_24h), clock=lambda: now[0])
    bridge.process_file(str(src)); bridge.tick(); bridge.flush()
    now[0] += DAY + 60
    bridge.tick()                                   # the sent row is pruned
    with open(src, "ab") as f:
        f.write(_line(1, "a"))                      # the same span again (a re-export, a replayed batch)
    bridge.process_file(str(src)); bridge.tick(); bridge.flush()
    assert list(Counter(revenium_24h.billed).values()) == [1]


def test_a_duplicate_inside_the_window_held_for_its_agent_is_not_billed_again(tmp_path, now, revenium_24h):
    lone_tool = S.line(S.tool("b" * 16, "a" * 16, "a"))      # its agent span never arrives
    src = tmp_path / "in.jsonl"
    src.write_bytes(lone_tool)
    bridge = Bridge(Store(str(tmp_path / "s.db")), http_sender(revenium_24h), Config(max_wait_seconds=900),
                    clock=lambda: now[0])
    bridge.process_file(str(src)); bridge.tick()
    now[0] += 901
    bridge.tick(); bridge.flush()                   # sent unattributed after its wait
    now[0] += 23.9 * 3600
    with open(src, "ab") as f:
        f.write(lone_tool)                          # the same span again, inside Revenium's 24 hours
    bridge.process_file(str(src)); bridge.tick(); bridge.flush()
    now[0] += 600                                   # still waiting for its agent: the first row is pruned
    bridge.tick(); bridge.flush()
    now[0] += 301                                   # the wait is over: queued again, and sent
    bridge.tick(); bridge.flush()
    assert list(Counter(revenium_24h.billed).values()) == [1]


# -- an attempt cut off by a crash counts when the event is requeued ---------------------------
def test_a_crash_cut_attempt_keeps_the_requeue_refusal(tmp_path, now, revenium_24h):
    inner = http_sender(revenium_24h)

    class KilledAfterPost:
        def send(self, tid, body):
            inner.send(tid, body)
            raise KeyboardInterrupt  # SIGKILL after Revenium stored it

    src = tmp_path / "in.jsonl"
    src.write_bytes(_line(1, "a"))
    db = str(tmp_path / "s.db")
    bridge = Bridge(Store(db), KilledAfterPost(), Config(max_outbox=1), clock=lambda: now[0])
    bridge.process_file(str(src))
    with pytest.raises(KeyboardInterrupt):
        bridge.flush()
    bridge.store.close()

    with open(src, "ab") as f:
        f.write(_line(2, "b"))
    restarted = Bridge(Store(db), http_sender(revenium_24h), Config(max_outbox=1), clock=lambda: now[0])
    restarted.process_file(str(src))
    restarted.tick()                                # two ready, max 1: the crashed one is dead-lettered
    assert [r["reason"] for r in restarted.store.dead_letters()] == ["outbox_full"]
    now[0] += DAY + 3600
    n, refused = restarted.store.requeue(None, now[0])
    restarted.flush()
    assert max(Counter(revenium_24h.billed).values()) == 1  # not requeued with a fresh window
    assert (n, len(refused)) == (0, 1)


# -- the window is judged on the host clock; an hour's backward step stays inside Revenium's ----
def test_a_backward_clock_step_does_not_stretch_the_window(tmp_path, now, revenium_24h):
    host = [now[0]]
    src = tmp_path / "in.jsonl"
    src.write_bytes(_line(1, "a"))
    bridge = Bridge(Store(str(tmp_path / "s.db")), LostAnswer(http_sender(revenium_24h)), Config(max_outbox=0),
                    clock=lambda: host[0])
    bridge.process_file(str(src)); bridge.flush()   # stored at t=1000; the bridge saw a timeout
    bridge.tick()                                    # outbox full: dead-lettered
    host[0] -= 3600                                  # NTP steps the host clock back an hour
    now[0] += DAY + 600; host[0] += DAY + 600        # a day and 10 minutes later Revenium has forgotten the key;
    bridge.store.requeue(None, host[0])              # the host thinks 23h10m: past the bridge's 23h, refused
    bridge.config.max_outbox = 100
    bridge.tick(); bridge.flush()
    assert max(Counter(revenium_24h.billed).values()) == 1
