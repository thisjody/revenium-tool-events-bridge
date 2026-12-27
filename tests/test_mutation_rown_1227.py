"""Two billed-once paths a 12/27 test-gap probe found unpinned (mutants m02 and m04 survived the suite).

m02: the retry window starts at an event's first POST and never moves. If each retry restarted it,
an event whose first POST landed unseen would keep retrying past Revenium's 24 hours and be stored
again.

m04: a dead-lettered key is remembered after the outbox prune, like a sent one. If only sent keys
were kept, a late duplicate of an event whose POST may have landed would be queued and sent again.
"""

from collections import Counter

import pytest

import spans as S
from conftest import FakeRevenium, http_sender
from revenium_tool_events import Bridge, Config, Store

DAY = 86400.0
HOUR = 3600.0


@pytest.fixture()
def now():
    return [1000.0]


@pytest.fixture()
def revenium_24h(now):
    fake = FakeRevenium(key_ttl=DAY, clock=lambda: now[0])
    yield fake
    fake.close()


def _line():
    a, t = "a" * 16, "b" * 16
    return S.line(S.agent(a, "", "agent_x"), S.tool(t, a, "t", start=1_762_000_000_000_000_000))


class LostFirstAnswer:
    """The first POST lands at Revenium, but the bridge sees a timeout."""

    def __init__(self, inner):
        self.inner, self.lost = inner, False

    def send(self, tid, body):
        from revenium_tool_events.sender import RETRY, SendResult

        result = self.inner.send(tid, body)
        if not self.lost:
            self.lost = True
            return SendResult(RETRY, 0)
        return result


def _first_post_lands_then_503(tmp_path, now, revenium_24h):
    """One tool event: its first POST is stored but answered with a timeout; every later POST gets a 503."""
    src = tmp_path / "in.jsonl"
    src.write_bytes(_line())
    store = Store(str(tmp_path / "s.db"))
    bridge = Bridge(store, LostFirstAnswer(http_sender(revenium_24h)), Config(max_rps=0),
                    clock=lambda: now[0])
    bridge.process_file(str(src)); bridge.tick(); bridge.flush()
    assert revenium_24h.billed and len(revenium_24h.requests) == 1
    tid = revenium_24h.billed[0]
    revenium_24h.fail_keys[tid] = -1     # Revenium answers 503 for this key from now on
    return src, store, bridge, tid


def _run_for(bridge, now, seconds, step=600.0):
    end = now[0] + seconds
    while now[0] < end:
        now[0] += step
        bridge.tick(); bridge.flush()


# -- m02: the retry window never restarts -------------------------------------------------------
def test_a_retry_does_not_move_the_start_of_the_retry_window(tmp_path):
    store = Store(str(tmp_path / "s.db"))
    store.enqueue("k", "{}", 100.0)
    assert store.mark_attempted("k", 100.0) is True
    store.schedule_retry("k", 200.0, 503, "")
    assert store.mark_attempted("k", 200.0) is False     # a later POST doesn't set it again
    assert store.db.execute("SELECT first_attempt FROM outbox WHERE transaction_id='k'").fetchone()[0] == 100.0


def test_an_event_retried_all_day_is_not_billed_twice(tmp_path, now, revenium_24h):
    """The first POST landed unseen; every retry gets a 503. The event is dead-lettered 23 hours after
    that first POST, and nothing is sent once Revenium has forgotten the key."""
    _, store, bridge, tid = _first_post_lands_then_503(tmp_path, now, revenium_24h)
    first_post = revenium_24h._stored_at[tid]
    _run_for(bridge, now, 24 * HOUR + 60, step=60.0)
    del revenium_24h.fail_keys[tid]      # Revenium recovers just after it has forgotten the key
    _run_for(bridge, now, 2 * HOUR, step=60.0)
    assert list(Counter(revenium_24h.billed).values()) == [1]
    assert revenium_24h._stored_at[tid] == first_post
    [dead] = store.dead_letters()
    assert dead["reason"] == "retry_window_expired"
    assert dead["deadAt"] <= first_post + 23 * HOUR + 60   # 23 hours from the first POST, not later


# -- m04: a dead-lettered key is kept for dedup after the prune ---------------------------------
def test_a_pruned_dead_key_is_not_queued_again(tmp_path):
    store = Store(str(tmp_path / "s.db"))
    store.enqueue("k", "{}", 100.0)
    store.mark_attempted("k", 100.0)
    store.dead_letter("k", 400, "invalid_request", "rejected", 150.0)
    store.prune_outbox(1000.0)
    store.enqueue("k", "{}", 2000.0)
    assert store.db.execute("SELECT COUNT(*) FROM outbox WHERE transaction_id='k'").fetchone()[0] == 0


def test_a_late_duplicate_of_a_dead_lettered_event_is_not_billed_again(tmp_path, now, revenium_24h):
    """The first POST landed unseen, the retries failed until the window closed, and the event was
    dead-lettered. A day later the same span is exported again: it is not queued or sent."""
    src, store, bridge, tid = _first_post_lands_then_503(tmp_path, now, revenium_24h)
    _run_for(bridge, now, 24 * HOUR)
    assert store.counts()["dead_letter"] == 1
    del revenium_24h.fail_keys[tid]
    _run_for(bridge, now, 2 * HOUR)      # past a day: the dead row is pruned from the outbox
    assert store.db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 0
    with open(src, "ab") as f:
        f.write(_line())                 # the same span again (a re-export, a replayed batch)
    bridge.process_file(str(src)); bridge.tick(); bridge.flush()
    _run_for(bridge, now, HOUR)
    assert list(Counter(revenium_24h.billed).values()) == [1]
    assert store.offset() == src.stat().st_size                  # the duplicate line was read
    assert store.pending() == []
    assert store.db.execute("SELECT COUNT(*) FROM done WHERE transaction_id=?", (tid,)).fetchone()[0] == 1
