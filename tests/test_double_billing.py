"""Paths that could bill one tool run twice, or bill it wrong.

Revenium deduplicates a resend under the same Idempotency-Key for 24 hours
and no longer. Each test drives one path to a resend past that window. Where
the path goes through a real POST, the fake Revenium here forgets a key 24
hours after storing it, the way Revenium does, so a resend is stored, and
billed, a second time.
"""

import json
import logging
import sqlite3
from collections import Counter

import pytest

import spans as S
from conftest import FakeRevenium, RecordingSender, http_sender, run_lines
from revenium_tool_events import Bridge, Config, Store
from revenium_tool_events.sender import HALT, REJECTED, RETRY, SENT, SendResult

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
    return S.line(S.agent(a, "", "agent_x"), S.tool(t, a, name))


def _bridge(tmp_path, sender, now, config=None, lines=(_line(1),)):
    src = tmp_path / "in.jsonl"
    if not src.exists():
        src.write_bytes(b"".join(lines))
    return Bridge(Store(str(tmp_path / "s.db")), sender, config, clock=lambda: now[0]), str(src)


class LostAnswer:
    """Sends for real, then loses the first ``n`` answers: the POST landed, the bridge saw a timeout."""

    def __init__(self, inner, n=1):
        self.inner, self.n = inner, n

    def send(self, tid, body):
        result = self.inner.send(tid, body)
        if self.n:
            self.n -= 1
            return SendResult(RETRY, 0)
        return result


class Script:
    """Answers with the given outcomes in order, then 201."""

    def __init__(self, outcomes):
        self.outcomes, self.sends = list(outcomes), []

    def send(self, tid, body):
        self.sends.append(tid)
        return SendResult(*(self.outcomes.pop(0) if self.outcomes else (SENT, 201)))


# -- reading the input ---------------------------------------------------------
def test_an_append_during_a_read_is_not_a_truncation(tmp_path, now, revenium_24h):
    bridge, src = _bridge(tmp_path, http_sender(revenium_24h), now, lines=[_line(1, "old_tool")])
    bridge.process_file(src); bridge.flush()
    now[0] += DAY + 60
    bridge.tick()  # the sent row is pruned; only the file offset still says the line was read

    real, appended = bridge._read_lines, []

    def collector_appends_mid_poll():
        if not appended:
            appended.append(True)
            with open(src, "ab") as f:  # lands after the poll's os.stat(), before the read
                f.write(_line(2, "new_tool"))
        return real()

    bridge._read_lines = collector_appends_mid_poll
    bridge.process_file(src); bridge.flush()
    assert sorted(Counter(revenium_24h.billed).values()) == [1, 1]


def test_a_real_truncation_still_starts_over(tmp_path):
    src = tmp_path / "in.jsonl"
    src.write_bytes(_line(1, "a") + _line(2, "b"))
    sender = RecordingSender()
    bridge = Bridge(Store(str(tmp_path / "s.db")), sender)
    bridge.process_file(str(src)); bridge.flush()
    with open(src, "r+b") as f:
        f.truncate(0)
        f.write(_line(3, "c"))
    bridge.process_file(str(src)); bridge.flush()
    assert sorted(e["toolId"] for e in sender.events()) == ["a", "b", "c"]


# -- span times ----------------------------------------------------------------
@pytest.mark.parametrize("start, end", [
    (str(10**30), str(10**30 + 25_000_000)),  # past 2100: read as 0, was sent dated 1970
    ("-5", "1762000000025000000"),            # read as 0: was sent with a 56-year duration
    ("1762000000025000000", "1762000000000000000"),  # ends before it starts
])
def test_a_span_with_unusable_times_is_not_sent(tmp_path, start, end):
    sp = S.tool("b" * 16, "", "t")
    sp["startTimeUnixNano"], sp["endTimeUnixNano"] = start, end
    _, sender = run_lines([S.line(sp)], tmp_path)
    assert sender.events() == []


# -- span names ----------------------------------------------------------------
def test_a_tool_name_with_spaces_is_not_cut_to_its_first_word(tmp_path, caplog):
    lines = [S.line(S.agent("a" * 16, ""),
                    S.tool("b" * 16, "a" * 16, "Read website content"),
                    S.tool("c" * 16, "a" * 16, "Read a file"))]
    with caplog.at_level(logging.INFO, logger="revenium_tool_events"):
        _, sender = run_lines(lines, tmp_path)
    assert sender.events() == []  # two different tools would both have been billed as "Read"
    assert sum("names no usable tool" in r.getMessage() for r in caplog.records) == 2


# -- the retry window ------------------------------------------------------------
def test_requeue_keeps_the_retry_window(tmp_path, now, revenium_24h):
    bridge, src = _bridge(tmp_path, LostAnswer(http_sender(revenium_24h)), now, Config(max_outbox=0))
    bridge.process_file(src); bridge.flush()  # stored at t=1000; the bridge saw a timeout
    bridge.tick()                             # outbox full: dead-lettered
    now[0] += 3600
    assert bridge.store.requeue(None, now[0]) == (1, [])  # an hour old: allowed
    bridge.config.max_outbox = 100
    now[0] = 1000.0 + DAY + 1800
    bridge.tick(); bridge.flush()
    assert revenium_24h.billed == [revenium_24h.billed[0]]
    assert bridge.store.dead_letters()[0]["reason"] == "retry_window_expired"


def test_a_second_dead_letter_keeps_the_requeue_refusal(tmp_path, now):
    bridge, src = _bridge(tmp_path, Script([(RETRY, 0)]), now, Config(max_outbox=0))
    bridge.process_file(src); bridge.flush(); bridge.tick()  # a timeout, then outbox_full
    now[0] += 60
    bridge.store.requeue(None, now[0]); bridge.tick()        # dead again before any new attempt
    now[0] += 2 * DAY
    n, refused = bridge.store.requeue(None, now[0])
    assert n == 0 and len(refused) == 1


def test_a_requeued_event_that_never_landed_gets_a_fresh_window(tmp_path, now):
    sender = Script([(REJECTED, 400)])
    bridge, src = _bridge(tmp_path, sender, now)
    bridge.process_file(src); bridge.flush()  # a 400: nothing was stored
    now[0] += 3 * DAY
    assert bridge.store.requeue(None, now[0]) == (1, [])
    sender.outcomes = [(RETRY, 503)]
    bridge.flush()                            # a 503 now may have landed: the window starts here
    now[0] += 60
    bridge.tick(); bridge.flush()
    assert len(sender.sends) == 3 and bridge.store.counts().get("sent") == 1


def test_a_kill_after_the_post_is_covered_by_the_window(tmp_path, now, revenium_24h):
    inner = http_sender(revenium_24h)

    class KilledAfterPost:
        def send(self, tid, body):
            inner.send(tid, body)
            raise KeyboardInterrupt  # SIGKILL, OOM or a box stop, after Revenium stored it

    bridge, src = _bridge(tmp_path, KilledAfterPost(), now)
    bridge.process_file(src)
    with pytest.raises(KeyboardInterrupt):
        bridge.flush()
    bridge.store.close()

    now[0] += DAY + 3600
    restarted, _ = _bridge(tmp_path, http_sender(revenium_24h), now)
    restarted.process_file(src); restarted.tick(); restarted.flush()
    assert len(revenium_24h.billed) == 1
    assert restarted.store.dead_letters()[0]["reason"] == "retry_window_expired"


def test_once_mode_keeps_the_window(tmp_path, now, revenium_24h):
    sender = LostAnswer(http_sender(revenium_24h))
    first, src = _bridge(tmp_path, sender, now)
    first.process_file(src); first.drain(); first.flush()  # what `once` does
    first.store.close()
    now[0] += 2 * DAY
    second, _ = _bridge(tmp_path, sender, now)
    second.process_file(src); second.drain(); second.flush()
    assert len(revenium_24h.billed) == 1


def test_a_refused_key_does_not_start_the_window(tmp_path, now):
    sender = Script([(HALT, 403)])
    bridge, src = _bridge(tmp_path, sender, now)
    bridge.process_file(src); bridge.flush()  # wrong key: nothing stored
    now[0] += DAY + 3600                      # the key is fixed a day later
    bridge.tick(); bridge.flush()
    assert len(sender.sends) == 2 and bridge.store.counts().get("sent") == 1


def test_a_refused_key_then_outbox_full_is_still_requeued_after_the_window(tmp_path, now):
    """A 401 stores nothing. An event refused that way and then dropped from a full outbox
    was never stored, so requeue sends it a day later without --force."""
    sender = Script([(HALT, 401)])
    bridge, src = _bridge(tmp_path, sender, now, Config(max_outbox=1), lines=(_line(1), _line(2)))
    bridge.process_file(src); bridge.flush()  # the first event is refused; both stay queued
    bridge.tick()                             # over the cap: the oldest, the refused one, is dead-lettered
    (row,) = bridge.store.dead_letters()
    assert row["reason"] == "outbox_full"
    now[0] += 2 * DAY
    assert bridge.store.requeue(None, now[0]) == (1, [])
    bridge.flush()
    assert len(sender.sends) == 3 and bridge.store.counts()["sent"] == 2


# -- a long flush ----------------------------------------------------------------
def test_a_long_flush_does_not_send_past_the_window(tmp_path, now, revenium_24h):
    """The window is checked again right before each POST, not only when the flush starts."""
    window = Config().retry_window_seconds
    inner = http_sender(revenium_24h)
    posted = []

    class Phases:
        later = False

        def send(self, tid, body):
            tool = json.loads(body)["toolId"]
            if not self.later:
                if tool == "landed":
                    inner.send(tid, body)          # Revenium stores it...
                    return SendResult(RETRY, 0)    # ...the bridge sees a timeout
                return SendResult(RETRY, 503)
            posted.append(tool)
            if tool == "slow":
                now[0] += 2 * 3600                 # the flush runs long: a paced backlog, slow answers
                return SendResult(SENT, 201)
            return inner.send(tid, body)

    sender = Phases()
    bridge, src = _bridge(tmp_path, sender, now, Config(max_rps=0), lines=[_line(1, "slow")])
    bridge.process_file(src); bridge.flush()                 # slow: a 503, due first
    now[0] = 1000.5
    with open(src, "ab") as f:
        f.write(_line(2, "landed"))
    bridge.process_file(src); bridge.flush()                 # landed: stored at 1000.5, the bridge saw a timeout
    sender.later = True
    now[0] = 1000.5 + window - 5                             # both inside the window when the flush starts
    bridge.flush()
    assert posted == ["slow"]
    assert sorted(Counter(revenium_24h.billed).values()) == [1]
    assert [r["reason"] for r in bridge.store.dead_letters()] == ["retry_window_expired"]


# -- what may have landed ----------------------------------------------------------
def test_a_crash_cut_attempt_then_outbox_full_keeps_the_requeue_refusal(tmp_path, now, revenium_24h):
    inner = http_sender(revenium_24h)

    class KilledAfterPost:
        def send(self, tid, body):
            inner.send(tid, body)
            raise KeyboardInterrupt

    bridge, src = _bridge(tmp_path, KilledAfterPost(), now)
    bridge.process_file(src)
    with pytest.raises(KeyboardInterrupt):
        bridge.flush()
    bridge.store.close()

    now[0] += 60
    restarted, _ = _bridge(tmp_path, http_sender(revenium_24h), now, Config(max_outbox=0))
    restarted.process_file(src); restarted.tick()            # an outage backlog: outbox_full
    (row,) = restarted.store.dead_letters()
    assert row["reason"] == "outbox_full" and row["attempts"] == 1
    now[0] += 3 * DAY
    assert restarted.store.requeue(None, now[0]) == (0, [row["transactionId"]])
    restarted.config.max_outbox = 100
    restarted.flush()
    assert len(revenium_24h.billed) == 1


@pytest.mark.parametrize("status, code", [(409, "idempotency_key_in_progress"), (425, "")])
def test_a_key_in_progress_or_too_early_keeps_the_requeue_refusal(tmp_path, now, revenium_24h, status, code):
    inner = http_sender(revenium_24h)

    class Answers:
        n = 0

        def send(self, tid, body):
            self.n += 1
            if self.n == 1:
                inner.send(tid, body)
                return SendResult(RETRY, 0)        # landed, the answer was lost
            if self.n == 2:
                return SendResult(RETRY, status, code)
            return inner.send(tid, body)

    bridge, src = _bridge(tmp_path, Answers(), now)
    bridge.process_file(src); bridge.flush()
    now[0] += 5
    bridge.flush()
    bridge.config.max_outbox = 0
    bridge.tick()
    (row,) = bridge.store.dead_letters()
    assert (row["reason"], row["status"]) == ("outbox_full", status)
    now[0] += 3 * DAY
    assert bridge.store.requeue(None, now[0]) == (0, [row["transactionId"]])
    bridge.config.max_outbox = 100
    bridge.flush()
    assert len(revenium_24h.billed) == 1


def test_force_inside_the_window_keeps_the_window(tmp_path, now, revenium_24h):
    """--force overrides the past-window refusal; it doesn't restart a window still running."""
    bridge, src = _bridge(tmp_path, LostAnswer(http_sender(revenium_24h)), now, Config(max_outbox=0))
    bridge.process_file(src); bridge.flush(); bridge.tick()  # stored at 1000, the bridge saw a timeout; outbox_full
    tid = bridge.store.dead_letters()[0]["transactionId"]
    now[0] += 3 * 3600                                       # a fresh window from here would run past Revenium's
    assert bridge.store.requeue(None, now[0], force=True) == (1, [])   # --requeue-all --force
    bridge.config.max_outbox = 100
    revenium_24h.fail_keys[tid] = -1
    bridge.flush()                                           # Revenium degraded: a 503
    revenium_24h.fail_keys.clear()
    now[0] = 1000.0 + DAY + 1800
    bridge.tick(); bridge.flush()
    assert len(revenium_24h.billed) == 1
    assert bridge.store.dead_letters()[0]["reason"] == "retry_window_expired"


# -- the retry window starts at the first POST that could reach Revenium, not at queueing ----
# Revenium's 24 hours start when it first stores a key, and nothing can be stored before the
# first POST. An event queued long before its first real attempt (a refused key fixed a day
# later, or a backlog older than the window) still has its whole window: a transient failure
# then must be retried, not dead-lettered, or the tool run is never billed.
def test_a_transient_failure_after_a_day_of_refused_key_is_still_retried(tmp_path, now, revenium_24h):
    sender = Script([(HALT, 401)])
    bridge, src = _bridge(tmp_path, sender, now)
    bridge.process_file(src); bridge.flush()     # queued and refused at t=1000: nothing stored
    now[0] += DAY + 3600                          # the key is fixed a day later
    sender.outcomes = [(RETRY, 503)]
    bridge.tick(); bridge.flush()                 # the first POST Revenium could have stored: a 503
    now[0] += 60
    bridge.tick(); bridge.flush()
    assert len(sender.sends) == 3 and bridge.store.counts().get("sent") == 1
    assert bridge.store.dead_letters() == []


def test_a_backlog_older_than_the_window_is_retried_after_its_first_transient_failure(tmp_path, now):
    sender = Script([(RETRY, 503)])
    bridge, src = _bridge(tmp_path, None, now)
    bridge.process_file(src)                      # queued at t=1000; nothing sends it yet
    bridge.sender = sender
    now[0] += DAY + 3600
    bridge.tick(); bridge.flush()                 # first POST, a day later: a 503
    now[0] += 60
    bridge.tick(); bridge.flush()
    assert len(sender.sends) == 2 and bridge.store.counts().get("sent") == 1
    assert bridge.store.dead_letters() == []


def test_the_window_runs_from_the_first_post_after_a_refused_key(tmp_path, now):
    """A 401 is un-marked, so it starts nothing; the window starts at the 503 an hour later."""
    sender = Script([(HALT, 401)])
    bridge, src = _bridge(tmp_path, sender, now)
    bridge.process_file(src); bridge.flush()      # t=1000: refused, nothing stored
    now[0] += 3600
    sender.outcomes = [(RETRY, 503)]
    bridge.flush()                                # t=4600: the first POST that could land
    now[0] = 1000.0 + 23 * 3600 + 1800            # 23.5h after queueing, 22.5h after the 503
    bridge.tick(); bridge.flush()
    assert bridge.store.counts().get("sent") == 1 and bridge.store.dead_letters() == []


def test_the_window_still_expires_23_hours_after_the_first_post(tmp_path, now, revenium_24h):
    bridge, src = _bridge(tmp_path, None, now)
    bridge.process_file(src)                      # queued at t=1000
    now[0] += 2 * DAY
    first = now[0]
    bridge.sender = LostAnswer(http_sender(revenium_24h))
    bridge.flush()                                # stored at `first`; the bridge saw a timeout
    now[0] = first + DAY + 600                    # Revenium has forgotten the key
    bridge.tick(); bridge.flush()
    assert len(revenium_24h.billed) == 1
    assert bridge.store.dead_letters()[0]["reason"] == "retry_window_expired"


def test_a_crash_cut_first_post_dates_the_window_from_that_post(tmp_path, now, revenium_24h):
    """The first-attempt time is written before the POST, so a kill after Revenium stores
    the event still expires on time after restart, and a restart inside the window resends."""
    inner = http_sender(revenium_24h)

    class KilledAfterPost:
        def send(self, tid, body):
            inner.send(tid, body)
            raise KeyboardInterrupt

    bridge, src = _bridge(tmp_path, None, now)
    bridge.process_file(src)                      # queued at t=1000
    now[0] += 2 * DAY
    first = now[0]
    bridge.sender = KilledAfterPost()
    with pytest.raises(KeyboardInterrupt):
        bridge.flush()                            # stored at `first`, then the process dies
    bridge.store.close()

    now[0] = first + 3600                         # back inside the window: resent, deduplicated
    restarted, _ = _bridge(tmp_path, http_sender(revenium_24h), now)
    restarted.process_file(src); restarted.tick(); restarted.flush()
    assert restarted.store.counts().get("sent") == 1 and restarted.store.dead_letters() == []
    assert len(revenium_24h.billed) == 1


def test_requeue_measures_the_window_from_the_first_post(tmp_path, now, revenium_24h):
    """An event queued two days before its first POST, which then timed out and was dropped
    from a full outbox, is still inside its window an hour later: requeue sends it."""
    bridge, src = _bridge(tmp_path, None, now, Config(max_outbox=0))
    bridge.process_file(src)                      # queued at t=1000
    now[0] += 2 * DAY
    bridge.sender = LostAnswer(http_sender(revenium_24h))
    bridge.flush(); bridge.tick()                 # stored, the bridge saw a timeout; outbox_full
    now[0] += 3600
    assert bridge.store.requeue(None, now[0]) == (1, [])
    bridge.config.max_outbox = 100
    bridge.flush()
    assert len(revenium_24h.billed) == 1 and bridge.store.counts().get("sent") == 1


def test_requeue_still_refuses_23_hours_after_the_first_post(tmp_path, now, revenium_24h):
    bridge, src = _bridge(tmp_path, None, now, Config(max_outbox=0))
    bridge.process_file(src)
    now[0] += 2 * DAY
    first = now[0]
    bridge.sender = LostAnswer(http_sender(revenium_24h))
    bridge.flush(); bridge.tick()
    now[0] = first + DAY + 600
    n, refused = bridge.store.requeue(None, now[0])
    assert (n, len(refused)) == (0, 1)


# -- a state file from before the first-attempt time was recorded ------------------------
def _old_state(db, rows, dead=()):
    """A state file as eda87ab left it: outbox and dead_letter without a first-attempt column."""
    con = sqlite3.connect(db)
    con.executescript("""
        CREATE TABLE outbox (transaction_id TEXT PRIMARY KEY, body TEXT NOT NULL,
          state TEXT NOT NULL DEFAULT 'ready', attempts INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL,
          next_attempt REAL NOT NULL DEFAULT 0, last_status INTEGER NOT NULL DEFAULT 0,
          last_code TEXT NOT NULL DEFAULT '');
        CREATE TABLE dead_letter (
          transaction_id TEXT PRIMARY KEY, body TEXT NOT NULL,
          status INTEGER NOT NULL, code TEXT NOT NULL, reason TEXT NOT NULL,
          attempts INTEGER NOT NULL, created REAL NOT NULL, dead_at REAL NOT NULL);
    """)
    con.executemany("INSERT INTO outbox VALUES (?,?,'ready',?,?,?,503,'')", rows)
    con.executemany("INSERT INTO dead_letter VALUES (?,?,?,'',?,?,?,?)", dead)
    con.commit(); con.close()


def _body(tid):
    return json.dumps({"transactionId": tid, "toolId": "x", "operation": "execute", "durationMs": 1,
                       "success": True, "timestamp": "2025-11-01T12:00:00.000Z"})


def test_an_old_attempted_row_keeps_the_window_from_when_it_was_queued(tmp_path, now):
    """No first-attempt time recorded: the window falls back to `created`, never to 'never expires'."""
    db = tmp_path / "s.db"
    tid, fresh = "0" * 8 + "-0000-4000-8000-" + "0" * 12, "1" * 8 + "-1111-4111-8111-" + "1" * 12
    _old_state(db, [(tid, _body(tid), 1, 1000.0, 1001.0),       # attempted, a 503
                    (fresh, _body(fresh), 0, 1000.0, 0.0)])     # queued, never attempted
    store = Store(str(db))
    sender = Script([(RETRY, 503)])
    bridge = Bridge(store, sender, Config(), clock=lambda: now[0])
    now[0] = 1000.0 + DAY
    bridge.tick(); bridge.flush()
    (row,) = store.dead_letters()
    assert row["transactionId"] == tid and row["reason"] == "retry_window_expired"
    assert sender.sends == [fresh]                # never attempted: its window starts at this POST
    now[0] += 60
    bridge.flush()
    assert sender.sends == [fresh, fresh] and store.counts().get("sent") == 1


def test_an_old_dead_letter_row_keeps_the_requeue_refusal_from_when_it_was_queued(tmp_path, now):
    db = tmp_path / "s.db"
    tid = "2" * 8 + "-2222-4222-8222-" + "2" * 12
    _old_state(db, [], dead=[(tid, _body(tid), 503, "retry_window_expired", 1, 1000.0, 1000.0 + DAY)])
    store = Store(str(db))
    assert store.requeue(None, 1000.0 + DAY + 60) == (0, [tid])
    assert store.requeue(None, 1000.0 + 3600) == (1, [])   # inside the window from `created`: allowed


# -- what requeue writes back to the outbox ------------------------------------------------
# A wall-clock start: `now + started` and `now - started` only tell apart at real epoch values.
EPOCH = 1_762_000_000.0


def _outbox_row(store, tid):
    return store.db.execute("SELECT created, next_attempt, first_attempt FROM outbox WHERE transaction_id=?",
                            (tid,)).fetchone()


def test_force_inside_the_window_keeps_the_first_attempt_on_a_real_clock(tmp_path, now, revenium_24h):
    """--force on an event that may have landed, still inside its window, changes nothing: the
    window still ends 23 hours after the ORIGINAL first POST, before Revenium forgets the key."""
    now[0] = EPOCH
    bridge, src = _bridge(tmp_path, LostAnswer(http_sender(revenium_24h)), now, Config(max_outbox=0))
    bridge.process_file(src); bridge.flush(); bridge.tick()  # stored at EPOCH, the bridge saw a timeout; outbox_full
    tid = bridge.store.dead_letters()[0]["transactionId"]
    now[0] = EPOCH + 3 * 3600
    assert bridge.store.requeue(None, now[0], force=True) == (1, [])
    created, next_attempt, first_attempt = _outbox_row(bridge.store, tid)
    assert (created, first_attempt) == (EPOCH, EPOCH) and next_attempt > 0
    bridge.config.max_outbox = 100
    revenium_24h.fail_keys[tid] = -1
    bridge.flush()                                           # a 503: must not restart the window
    revenium_24h.fail_keys.clear()
    now[0] = EPOCH + 23 * 3600 + 60
    bridge.tick(); bridge.flush()
    assert revenium_24h.billed == [tid]
    assert bridge.store.dead_letters()[0]["reason"] == "retry_window_expired"


def test_requeue_of_an_old_attempted_row_keeps_its_window_from_when_it_was_queued(tmp_path, now):
    """A dead-letter row from before first_attempt existed: requeue inside its window keeps `created`,
    so the window stays anchored there and expires 23 hours after it was queued."""
    db = tmp_path / "s.db"
    tid = "3" * 8 + "-3333-4333-8333-" + "3" * 12
    _old_state(db, [], dead=[(tid, _body(tid), 503, "outbox_full", 1, 1000.0, 1001.0)])
    store = Store(str(db))
    assert store.requeue(None, 1000.0 + 3600) == (1, [])
    created, next_attempt, first_attempt = _outbox_row(store, tid)
    assert (created, first_attempt) == (1000.0, 0) and next_attempt > 0
    sender = Script([(RETRY, 503)] * 10)
    bridge = Bridge(store, sender, Config(), clock=lambda: now[0])
    now[0] = 1000.0 + 23 * 3600 + 60
    bridge.tick(); bridge.flush()
    assert sender.sends == []
    assert store.dead_letters()[0]["reason"] == "retry_window_expired"


def test_a_fresh_requeue_is_dated_from_the_requeue(tmp_path, now):
    """An event that can't have been stored (a 400) starts over: `created` is the requeue time."""
    bridge, src = _bridge(tmp_path, Script([(REJECTED, 400)]), now)
    bridge.process_file(src); bridge.flush()
    tid = bridge.store.dead_letters()[0]["transactionId"]
    now[0] += 3 * DAY
    assert bridge.store.requeue(None, now[0]) == (1, [])
    assert _outbox_row(bridge.store, tid)[0] == now[0]


def test_a_fresh_requeue_has_no_first_attempt_without_an_attempt(tmp_path, now, revenium_24h):
    """first_attempt is 0 whenever next_attempt is, for every kind of fresh requeue: one that was
    never stored, and one forced past its window."""
    bridge, src = _bridge(tmp_path, Script([(REJECTED, 400)]), now)
    bridge.process_file(src); bridge.flush()                 # attempted at 1000, then refused
    rejected = bridge.store.dead_letters()[0]["transactionId"]
    now[0] += 3 * DAY
    assert bridge.store.requeue(None, now[0]) == (1, [])
    assert _outbox_row(bridge.store, rejected)[1:] == (0, 0)

    other = tmp_path / "forced"; other.mkdir()
    now[0] = 1000.0
    forced, src = _bridge(other, LostAnswer(http_sender(revenium_24h)), now, Config(max_outbox=0))
    forced.process_file(src); forced.flush(); forced.tick()  # may have landed; outbox_full
    tid = forced.store.dead_letters()[0]["transactionId"]
    now[0] += 2 * DAY
    assert forced.store.requeue(None, now[0], force=True) == (1, [])   # past its window: the operator's call
    assert _outbox_row(forced.store, tid) == (now[0], 0, 0)
