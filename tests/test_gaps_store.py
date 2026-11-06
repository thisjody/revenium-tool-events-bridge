"""The state file: requeue and the retry window, migration, pruning, trimming, atomicity."""

import sqlite3

import pytest

import spans as S
from helpers import A, B, C, DAY, dead_letter, span_obj
from revenium_tool_events import Bridge, Config, Store
from revenium_tool_events.events import transaction_id
from revenium_tool_events.store import OUTBOX_FULL


def _store(tmp_path):
    return Store(str(tmp_path / "s.db"))


def test_a_never_attempted_event_is_requeued_even_after_the_window(tmp_path):
    store = _store(tmp_path)
    tid = transaction_id(S.TRACE, B)
    dead_letter(store, tid, status=0, attempts=0, reason="invalid", created=1_700_000_000.0)
    assert store.requeue(None, 1_700_000_000.0 + 3 * DAY) == (1, [])
    assert store.counts()["ready"] == 1


@pytest.mark.parametrize("status", [408, 429, 500, 503])
def test_an_outbox_full_event_that_may_have_landed_is_refused_past_the_window(tmp_path, status):
    store = _store(tmp_path)
    tid = transaction_id(S.TRACE, B)
    dead_letter(store, tid, status=status, attempts=1, reason=OUTBOX_FULL, created=1_700_000_000.0)
    assert store.dead_letters()[0]["status"] == status
    assert store.requeue(None, 1_700_000_000.0 + DAY + 1) == (0, [tid])


def test_a_maybe_landed_event_inside_the_window_is_requeued_on_a_real_clock(tmp_path):
    store = _store(tmp_path)
    tid = transaction_id(S.TRACE, B)
    dead_letter(store, tid, status=503, attempts=1, reason=OUTBOX_FULL, created=1_700_000_000.0)
    assert store.requeue(None, 1_700_000_000.0 + 3600) == (1, [])


def test_requeue_at_exactly_the_window_is_still_allowed(tmp_path):
    store = _store(tmp_path)
    tid = transaction_id(S.TRACE, B)
    dead_letter(store, tid, status=503, attempts=1, reason=OUTBOX_FULL, created=1_700_000_000.0)
    w = 20 * 3600.0
    assert store.requeue(None, 1_700_000_000.0 + w, window_seconds=w) == (1, [])


def test_requeue_goes_past_an_unknown_id_and_a_refused_one(tmp_path):
    store = _store(tmp_path)
    t = 1_700_000_000.0
    old, ok1, ok2 = (transaction_id(S.TRACE, s) for s in ("1" * 16, "2" * 16, "3" * 16))
    dead_letter(store, old, status=0, attempts=1, reason=OUTBOX_FULL, created=t)            # maybe landed, old
    dead_letter(store, ok1, status=0, attempts=0, reason="invalid", created=t + 2 * DAY)
    dead_letter(store, ok2, status=0, attempts=0, reason="invalid", created=t + 2 * DAY)
    assert store.requeue(["no-such-id", old, ok1, ok2], t + 2 * DAY + 10) == (2, [old])


def test_a_0_1_0_dropped_row_is_migrated_to_the_dead_letter_table(tmp_path):
    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    con.executescript("""
        CREATE TABLE outbox (transaction_id TEXT PRIMARY KEY, body TEXT NOT NULL,
          state TEXT NOT NULL DEFAULT 'ready', attempts INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL);
        INSERT INTO outbox VALUES ('k1', '{}', 'dropped', 0, 1.0);
    """)
    con.commit(); con.close()
    store = Store(str(db))
    (row,) = store.dead_letters()
    assert row["transactionId"] == "k1" and row["reason"] == OUTBOX_FULL
    assert store.db.execute("SELECT state FROM outbox").fetchone()[0] == "dead"


def test_old_sent_and_dead_rows_are_pruned_but_recent_ones_kept(tmp_path):
    now = [1_700_000_000.0]
    store = _store(tmp_path)
    bridge = Bridge(store, None, clock=lambda: now[0])
    for i, (state, age) in enumerate([("sent", 2 * DAY), ("dead", 2 * DAY), ("sent", 60), ("ready", 2 * DAY)]):
        store.enqueue(f"k{i}", "{}", now[0] - age)
        store.db.execute("UPDATE outbox SET state=? WHERE transaction_id=?", (state, f"k{i}"))
    bridge.tick()
    left = sorted(r[0] for r in store.db.execute("SELECT transaction_id FROM outbox"))
    assert left == ["k2", "k3"]   # old sent/dead pruned; a recent sent row and a ready row kept


def test_status_counts_leave_dead_outbox_rows_out(tmp_path):
    store = _store(tmp_path)
    store.enqueue("k1", "{}", 1.0)
    store.set_aside("k1", "invalid", 2.0)
    counts = store.counts()
    assert "dead" not in counts and "DEAD" not in counts and counts["dead_letter"] == 1


def test_the_dead_letter_table_is_trimmed_oldest_first(tmp_path):
    store = _store(tmp_path)
    for i in range(3):
        store.enqueue(f"k{i}", "{}", float(i))
        store.set_aside(f"k{i}", "invalid", float(10 + i))
    assert store.trim_dead_letter(2) == 1
    assert sorted(r["transactionId"] for r in store.dead_letters()) == ["k1", "k2"]


def test_the_span_table_trims_a_single_excess_row(tmp_path):
    store = _store(tmp_path)
    for i, sid in enumerate((A, B)):
        store.add_span(span_obj(span_id=sid), float(i))
    assert store.trim_spans(1) == 1
    assert store.get_span(S.TRACE, A) is None and store.get_span(S.TRACE, B) is not None


class _FailOn:
    """A connection proxy that raises on the first statement containing ``needle``."""

    def __init__(self, db, needle):
        self._db, self._needle = db, needle

    def execute(self, sql, *a):
        if self._needle in sql:
            self._needle = "\0never"
            raise sqlite3.OperationalError("injected")
        return self._db.execute(sql, *a)

    def __getattr__(self, name):
        return getattr(self._db, name)


def test_dead_lettering_is_atomic(tmp_path):
    store = _store(tmp_path)
    store.enqueue("k1", "{}", 1.0)
    real = store.db
    store.db = _FailOn(real, "UPDATE outbox SET state='dead'")
    with pytest.raises(sqlite3.OperationalError):
        store.set_aside("k1", "invalid", 2.0)
    store.db = real
    # Either both moved or neither: never ready AND dead-lettered at once (a requeue would duplicate it).
    assert store.counts().get("ready") == 1 and store.counts()["dead_letter"] == 0


def test_tick_prunes_old_span_skeletons(tmp_path):
    now = [1_700_000_000.0]
    store = Store(str(tmp_path / "s.db"))
    store.add_span(span_obj(span_id=A), now[0] - 2 * DAY)
    store.add_span(span_obj(span_id=C), now[0])
    Bridge(store, None, clock=lambda: now[0]).tick()
    assert store.get_span(S.TRACE, A) is None and store.get_span(S.TRACE, C) is not None


def test_tick_trims_the_dead_letter_table(tmp_path):
    store = Store(str(tmp_path / "s.db"))
    for i in range(3):
        store.enqueue(f"k{i}", "{}", 1_700_000_000.0)
        store.set_aside(f"k{i}", "invalid", float(10 + i))
    Bridge(store, None, Config(max_dead_letter=1), clock=lambda: 1_700_000_000.0).tick()
    assert [r["transactionId"] for r in store.dead_letters()] == ["k2"]
