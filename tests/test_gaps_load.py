"""Found by the live load test (2026-11-06): a flush that ran the whole backlog
before reading input again, a SIGTERM ignored until it finished, and a new
connection per POST."""

import http.server
import threading

import pytest

import spans as S
from conftest import RecordingSender
from revenium_tool_events import Bridge, Config, HttpSender, Store
from revenium_tool_events.sender import SENT, SendResult


def _lines(n, name, base):
    out = []
    for i in range(n):
        a, t = f"a{base + i:015x}", f"b{base + i:015x}"
        out.append(S.line(S.agent(a, ""), S.tool(t, a, name, start=1_762_000_000_000_000_000 + base + i)))
    return b"".join(out)


def test_rotations_during_a_long_backlog_are_followed(tmp_path):
    """The collector rotates twice while a backlog drains, one rotation per send. Before
    the fix the backlog drained in one flush, the input wasn't read in between, and
    the middle file was never read."""
    src = tmp_path / "genai-traces.jsonl"
    src.write_bytes(_lines(6, "in_file_A", 0))

    class Rotating(RecordingSender):
        def send(self, tid, body):
            n = len(self.sends)
            if n == 0:
                src.rename(tmp_path / "genai-traces-1.jsonl")
                src.write_bytes(_lines(2, "in_file_B", 100))
            elif n == 1:
                src.rename(tmp_path / "genai-traces-2.jsonl")
                src.write_bytes(_lines(2, "in_file_C", 200))
            return super().send(tid, body)

    sender = Rotating()
    bridge = Bridge(Store(str(tmp_path / "s.db")), sender, Config(flush_seconds=0, max_rps=0),
                    sleep=lambda s: None)
    loops = []
    bridge.run(str(src), poll_seconds=0, stop=lambda: loops.append(1) or len(loops) > 40)
    sent = sorted(e["toolId"] for e in sender.events())
    assert sent == ["in_file_A"] * 6 + ["in_file_B"] * 2 + ["in_file_C"] * 2, sent


@pytest.mark.xfail(strict=True, reason="known limit, documented: two rotations between two reads of the input "
                                       "(here inside one POST) lose the middle file")
def test_two_rotations_inside_one_post_lose_the_middle_file(tmp_path):
    src = tmp_path / "genai-traces.jsonl"
    src.write_bytes(_lines(1, "in_file_A", 0))

    class Rotating(RecordingSender):
        def send(self, tid, body):
            if not self.sends:
                src.rename(tmp_path / "genai-traces-1.jsonl")
                src.write_bytes(_lines(1, "in_file_B", 100))
                src.rename(tmp_path / "genai-traces-2.jsonl")
                src.write_bytes(_lines(1, "in_file_C", 200))
            return super().send(tid, body)

    sender = Rotating()
    bridge = Bridge(Store(str(tmp_path / "s.db")), sender, Config(max_rps=0), sleep=lambda s: None)
    loops = []
    bridge.run(str(src), poll_seconds=0, stop=lambda: loops.append(1) or len(loops) > 10)
    assert sorted(e["toolId"] for e in sender.events()) == ["in_file_A", "in_file_B", "in_file_C"]


def test_a_stop_is_honoured_inside_a_long_flush(tmp_path):
    src = tmp_path / "in.jsonl"
    src.write_bytes(_lines(200, "lookup", 0))
    stopping = []

    class TermAtFirstSend(RecordingSender):
        def send(self, tid, body):
            stopping.append(True)
            return super().send(tid, body)

    sender = TermAtFirstSend()
    bridge = Bridge(Store(str(tmp_path / "s.db")), sender, Config(max_rps=0), sleep=lambda s: None)
    bridge.run(str(src), poll_seconds=0, stop=lambda: bool(stopping))
    assert len(sender.sends) == 1, len(sender.sends)
    # The rest are still due: nothing lost, nothing marked sent that wasn't.
    assert bridge.store.counts().get("ready") == 199


def test_a_flush_hands_back_after_its_budget(tmp_path):
    src = tmp_path / "in.jsonl"
    src.write_bytes(_lines(50, "lookup", 0))
    t = [0.0]

    class Slow(RecordingSender):
        def send(self, tid, body):
            t[0] += 1.0  # each POST takes a second
            return super().send(tid, body)

    sender = Slow()
    bridge = Bridge(Store(str(tmp_path / "s.db")), sender, Config(flush_seconds=5, max_rps=0),
                    pace_clock=lambda: t[0], sleep=lambda s: None)
    bridge.process_file(str(src))
    counts = bridge.flush()
    assert counts["more"] == 1 and len(sender.sends) == 5


class _Counting(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    connections = set()
    posts = 0

    def do_POST(self):
        type(self).connections.add(self.client_address)
        type(self).posts += 1
        self.rfile.read(int(self.headers["Content-Length"]))
        body = b'{"ok":true}'
        self.send_response(201)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def test_one_connection_carries_many_posts():
    _Counting.connections, _Counting.posts = set(), 0
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Counting)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        sender = HttpSender("rev_mk_test_FAKEKEY", f"http://127.0.0.1:{srv.server_address[1]}/meter/v2/tool/events")
        results = [sender.send(f"00000000-0000-5000-8000-{i:012d}", "{}") for i in range(20)]
        sender.close()
    finally:
        srv.shutdown()
    assert all(r.outcome == SENT for r in results)
    assert _Counting.posts == 20 and len(_Counting.connections) == 1


def test_a_kept_alive_connection_the_server_closed_is_resent_at_once():
    """The server answers, then drops the idle connection. The next POST fails before
    any answer; it is resent on a fresh connection under the same key, not deferred."""
    class OneShot(_Counting):
        def do_POST(self):
            super().do_POST()
            self.close_connection = True  # without Connection: close, as an idle timeout would

    OneShot.connections, OneShot.posts = set(), 0
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), OneShot)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        sender = HttpSender("rev_mk_test_FAKEKEY", f"http://127.0.0.1:{srv.server_address[1]}/meter/v2/tool/events")
        first = sender.send("00000000-0000-5000-8000-000000000001", "{}")
        second = sender.send("00000000-0000-5000-8000-000000000002", "{}")
    finally:
        srv.shutdown()
    assert first.outcome == SENT and second.outcome == SENT
    assert OneShot.posts == 2


def test_once_still_sends_everything_across_slices(tmp_path):
    """`once` must drain the whole outbox even though one flush now hands back after its budget."""
    from revenium_tool_events.cli import flush_all

    src = tmp_path / "in.jsonl"
    src.write_bytes(_lines(30, "lookup", 0))
    sender = RecordingSender()
    bridge = Bridge(Store(str(tmp_path / "s.db")), sender, Config(flush_seconds=0, max_rps=0),
                    sleep=lambda s: None)
    bridge.process_file(str(src))
    bridge.drain()
    counts = flush_all(bridge)
    assert len(sender.sends) == 30 and counts["sent"] == 30 and counts["more"] == 0


def _slow_failing(tmp_path, n, seconds_per_post):
    """A backlog against an outage where each POST takes `seconds_per_post` to fail."""
    from revenium_tool_events.sender import RETRY

    src = tmp_path / "in.jsonl"
    src.write_bytes(_lines(n, "lookup", 0))
    t = [1_762_000_000.0]
    posts = []

    class SlowTimeout:
        def send(self, tid, body):
            posts.append(tid)
            t[0] += seconds_per_post
            return SendResult(RETRY)

    bridge = Bridge(Store(str(tmp_path / "s.db")), SlowTimeout(), Config(max_rps=0),
                    clock=lambda: t[0], pace_clock=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s))
    bridge.process_file(str(src))
    bridge.drain()
    return bridge, posts, t


def test_slow_failures_still_add_up_to_the_outage_pause(tmp_path):
    """Found in review: each slice reset the failure streak, so with 10 s timeouts (one POST per
    5 s slice) the bridge never paused, attempted the whole backlog, and `once` kept going for
    23 hours until every event was dead-lettered as retry_window_expired."""
    from revenium_tool_events.cli import flush_all

    bridge, posts, t = _slow_failing(tmp_path, 50, 10.0)
    t0 = t[0]
    counts = flush_all(bridge, stop=lambda: (t[0] - t0) > 30 * 3600)
    assert counts["paused"] == 1
    assert len(posts) == bridge.config.outage_after_failures
    assert bridge.store.counts()["dead_letter"] == 0


def test_a_retry_is_scheduled_from_when_it_failed_not_from_when_the_pass_started(tmp_path):
    bridge, posts, t = _slow_failing(tmp_path, 3, 10.0)
    bridge.flush()
    # 1 s backoff after a 10 s POST: due at failure time + 1 s, so not due when the next slice starts.
    rows = bridge.store.db.execute("SELECT next_attempt FROM outbox WHERE next_attempt > 0").fetchall()
    assert rows and all(r[0] > 1_762_000_000.0 + 10.0 for r in rows)


def test_an_interim_1xx_answer_does_not_desync_the_connection():
    """Found in review: http.client returns a 103 as the final answer. Reused, the 201 behind it
    was read as the next POST's answer: A dead-lettered though stored, B marked sent though not."""
    import socket
    import time

    ls = socket.socket()
    ls.bind(("127.0.0.1", 0))
    ls.listen(2)
    port = ls.getsockname()[1]

    def serve():
        while True:
            try:
                c, _ = ls.accept()
            except OSError:
                return
            f = c.makefile("rb")
            while True:
                n, line = 0, None
                while (line := f.readline()) not in (b"\r\n", b""):
                    if line.lower().startswith(b"content-length"):
                        n = int(line.split(b":")[1])
                if line == b"":
                    break
                f.read(n)
                c.sendall(b"HTTP/1.1 103 Early Hints\r\nLink: </x>\r\n\r\n")
                time.sleep(0.2)
                c.sendall(b"HTTP/1.1 201 Created\r\nContent-Length: 2\r\n\r\n{}")
            c.close()

    threading.Thread(target=serve, daemon=True).start()
    try:
        s = HttpSender("rev_mk_test_FAKEKEY", f"http://127.0.0.1:{port}/meter/v2/tool/events")
        a = s.send("00000000-0000-5000-8000-000000000001", "{}")
        b = s.send("00000000-0000-5000-8000-000000000002", "{}")
        s.close()
    finally:
        ls.close()
    from revenium_tool_events.sender import RETRY

    # Neither may be taken for an answer it didn't get: a 103 is retried, never dead-lettered.
    assert a.outcome == RETRY and a.status == 103
    assert b.outcome == RETRY and b.status == 103


def test_tail_backoff_still_grows_in_a_slow_outage(tmp_path):
    """Found in review: every slice cut short by its budget reset the backoff, so with 10 s
    timeouts the bridge paused for 1 s each time and kept attempting new events, starting each
    one's 23 h window. The backoff must grow toward 300 s as it did with one flush per pass."""
    from revenium_tool_events.sender import RETRY

    src = tmp_path / "in.jsonl"
    src.write_bytes(_lines(2000, "x", 0))
    t = [1_762_000_000.0]
    posts = []

    class SlowTimeout:
        def send(self, tid, body):
            posts.append(tid)
            t[0] += 10.0
            return SendResult(RETRY)

    bridge = Bridge(Store(str(tmp_path / "s.db")), SlowTimeout(), Config(max_rps=0),
                    clock=lambda: t[0], pace_clock=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s))
    t0 = t[0]
    bridge.run(str(src), poll_seconds=1.0, stop=lambda: t[0] - t0 > 2 * 3600)
    # One pass per cycle as before the slices: 5 POSTs, then 1, 2, 4 ... up to 300 s apart.
    assert len(posts) < 200, len(posts)


# -- found by the blind /desk-review of 61c21bf --------------------------------


def test_a_failed_reopen_after_rotation_recovers_on_the_next_poll(tmp_path):
    """The old handle was closed but kept when opening the new file failed, so every later
    poll read a closed file and the bridge stopped reading until restart."""
    import os

    src = tmp_path / "in.jsonl"
    src.write_bytes(_lines(1, "before", 0))
    sender = RecordingSender()
    bridge = Bridge(Store(str(tmp_path / "s.db")), sender, Config(max_rps=0), sleep=lambda s: None)
    bridge.process_file(str(src))
    src.rename(tmp_path / "in.old")
    src.write_bytes(_lines(1, "after", 100))
    os.chmod(src, 0)
    try:
        with pytest.raises(OSError):
            bridge.process_file(str(src))
    finally:
        os.chmod(src, 0o600)
    bridge.process_file(str(src))  # recovers instead of ValueError on a closed file
    bridge.drain()
    bridge.flush()
    assert sorted(e["toolId"] for e in sender.events()) == ["after", "before"]


def test_sending_continues_while_the_input_cannot_be_read(tmp_path):
    src = tmp_path / "in.jsonl"
    src.write_bytes(_lines(3, "lookup", 0))
    sender = RecordingSender()
    bridge = Bridge(Store(str(tmp_path / "s.db")), sender, Config(max_rps=0, max_wait_seconds=0),
                    sleep=lambda s: None)
    bridge.process_file(str(src))
    bridge.drain()

    def broken(path):
        raise PermissionError("can't read input")

    bridge.process_file = broken
    calls = []  # stop() is also asked inside flush, so cap by calls, not loops
    bridge.run(str(src), poll_seconds=0, stop=lambda: calls.append(1) or len(sender.sends) >= 3 or len(calls) > 200)
    assert len(sender.sends) == 3


def test_an_interim_1xx_counts_as_may_have_landed_on_requeue(tmp_path):
    """A 1xx means the POST reached Revenium with no final answer read. Dead-lettered later
    (outbox full) and requeued past the window, it must be refused without --force."""
    store = Store(str(tmp_path / "s.db"))
    store.enqueue("t1", "{}", 1000.0)
    store.mark_attempted("t1", 1000.0)
    store.schedule_retry("t1", 1001.0, 103, "")
    store.trim_outbox(0, 1002.0)
    result = store.requeue(None, 1000.0 + 30 * 3600)
    assert "t1" in str(result) and store.counts()["dead_letter"] == 1, result


def test_once_exits_1_and_says_so_while_events_wait_to_retry(tmp_path, monkeypatch, revenium):
    from revenium_tool_events.cli import main as cli_main

    monkeypatch.setenv("REVENIUM_METERING_API_KEY", "rev_mk_test_FAKEKEY")
    monkeypatch.setenv("REVENIUM_METERING_BASE_URL", revenium.url)
    monkeypatch.delenv("REVENIUM_TOOL_EVENTS_DISABLED", raising=False)
    src = tmp_path / "in.jsonl"
    src.write_bytes(_lines(2, "lookup", 0))
    revenium.fail_next = 1  # one 503: that event waits to retry when once finishes
    rc = cli_main(["once", "--input", str(src), "--state", str(tmp_path / "s.db")])
    assert rc == 1


def test_tail_refuses_dry_run(tmp_path):
    from revenium_tool_events.cli import main as cli_main

    src = tmp_path / "in.jsonl"
    src.write_bytes(b"")
    assert cli_main(["tail", "--input", str(src), "--state", str(tmp_path / "s.db"), "--dry-run"]) == 2


# -- found by the blind review of the fixes above -------------------------------


def test_housekeeping_runs_while_the_input_cannot_be_read(tmp_path):
    """tick() shared a try with process_file, so with unreadable input a tool span whose
    agent never arrived was never released and never sent."""
    src = tmp_path / "in.jsonl"
    src.write_bytes(S.line(S.tool("b" * 16, "a" * 16, "lookup")))  # its agent span never comes
    t = [1000.0]
    sender = RecordingSender()
    bridge = Bridge(Store(str(tmp_path / "s.db")), sender, Config(max_rps=0, max_wait_seconds=60),
                    clock=lambda: t[0], pace_clock=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s))
    bridge.process_file(str(src))

    def broken(path):
        raise PermissionError("can't read input")

    bridge.process_file = broken
    bridge.run(str(src), poll_seconds=10.0, stop=lambda: t[0] > 1000.0 + 600)
    assert len(sender.sends) == 1  # released after max_wait and sent, unattributed


def test_once_caps_the_outbox_visibly_and_exits_1(tmp_path, monkeypatch, revenium, capsys):
    """Found in review: skipping the cap after a paused once let a cron-driven once grow without
    bound during a long outage. The cap applies as in tail, and once says so: outbox_full in its
    counts, exit 1, the events requeueable."""
    import json as _json

    from revenium_tool_events.cli import main as cli_main

    monkeypatch.setenv("REVENIUM_METERING_API_KEY", "rev_mk_test_FAKEKEY")
    monkeypatch.setenv("REVENIUM_METERING_BASE_URL", revenium.url)
    monkeypatch.delenv("REVENIUM_TOOL_EVENTS_DISABLED", raising=False)
    src = tmp_path / "in.jsonl"
    src.write_bytes(_lines(503, "lookup", 0))
    revenium.fail_next = 100  # an outage: the pass pauses after 5 failures
    rc = cli_main(["once", "--input", str(src), "--state", str(tmp_path / "s.db"), "--max-outbox", "500"])
    out = _json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc == 1 and out["outbox_full"] == 3 and out["unsent"] == 500


def test_a_transaction_left_open_is_rolled_back_before_sending(tmp_path):
    """Found in review: with reading and sending in separate try blocks, a write that failed
    inside an open transaction let later POSTs run while their sent marks stayed uncommitted,
    so a restart would resend them, past 24 h billed twice."""
    import sqlite3

    src = tmp_path / "in.jsonl"
    src.write_bytes(_lines(3, "lookup", 0))
    sender = RecordingSender()
    db = str(tmp_path / "s.db")
    bridge = Bridge(Store(db), sender, Config(max_rps=0), sleep=lambda s: None)
    bridge.process_file(str(src))
    bridge.drain()
    bridge.store.begin()  # what a failed write mid-transaction leaves behind
    bridge.flush()
    assert len(sender.sends) == 3
    other = sqlite3.connect(db)  # what a restart would see
    sent = other.execute("SELECT COUNT(*) FROM outbox WHERE state='sent'").fetchone()[0]
    assert sent == 3, sent


def test_tail_does_not_cap_a_large_backlog_while_revenium_is_healthy(tmp_path):
    """Found in review: tail capped the outbox before sending, so a backlog over max_outbox
    read in one poll was dead-lettered while Revenium answered 2xx."""
    src = tmp_path / "in.jsonl"
    src.write_bytes(_lines(8, "lookup", 0))
    sender = RecordingSender()
    bridge = Bridge(Store(str(tmp_path / "s.db")), sender, Config(max_rps=0, max_outbox=3, max_wait_seconds=0),
                    sleep=lambda s: None)
    calls = []
    bridge.run(str(src), poll_seconds=0, stop=lambda: calls.append(1) or len(sender.sends) >= 8 or len(calls) > 500)
    assert len(sender.sends) == 8 and bridge.store.counts()["dead_letter"] == 0


def test_tail_caps_the_outbox_once_revenium_stops_taking_events(tmp_path):
    from revenium_tool_events.sender import RETRY

    src = tmp_path / "in.jsonl"
    src.write_bytes(_lines(8, "lookup", 0))

    class Down:
        def send(self, tid, body):
            return SendResult(RETRY, 503)

    bridge = Bridge(Store(str(tmp_path / "s.db")), Down(), Config(max_rps=0, max_outbox=3, max_wait_seconds=0),
                    sleep=lambda s: None)
    calls = []
    bridge.run(str(src), poll_seconds=0, stop=lambda: calls.append(1) or len(calls) > 50)
    assert bridge.store.counts()["dead_letter"] == 5


def test_the_hard_ceiling_bounds_the_outbox_while_sending_is_degraded(tmp_path):
    """Found in review: with every other POST failing, a pass never pauses, so the cap never
    applied and the outbox grew without bound. Uncapped passes still trim at 10x max_outbox."""
    from revenium_tool_events.bridge import HARD_CEILING_FACTOR

    store = Store(str(tmp_path / "s.db"))
    for i in range(60):
        store.enqueue(f"00000000-0000-5000-8000-{i:012d}", "{}", 1000.0 + i)
    bridge = Bridge(store, RecordingSender(), Config(max_outbox=5), clock=lambda: 2000.0)
    assert bridge.tick(cap=False) == 60 - 5 * HARD_CEILING_FACTOR
    assert bridge.tick(cap=True) == 5 * HARD_CEILING_FACTOR - 5
