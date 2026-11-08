"""The state file: pruning, trimming, atomicity."""

import sqlite3

import pytest

import spans as S
from helpers import A, B, C, DAY, span_obj
from revenium_tool_events import Bridge, Config, Store


def _store(tmp_path):
    return Store(str(tmp_path / "s.db"))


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
    # Either both moved or neither: never ready AND dead-lettered at once .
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
