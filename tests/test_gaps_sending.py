"""Sending: flush counts, streaks, Retry-After, endpoint refusals, run() backoff, pacing, the HTTP sender."""

import json
import socket
import threading

import pytest

import spans as S
from conftest import RecordingSender, http_sender
from helpers import B, good_body, tool_line
from revenium_tool_events import Bridge, Config, HttpSender, Store
from revenium_tool_events.events import transaction_id
from revenium_tool_events.sender import HALT, REJECTED, RETRY, SENT, SendResult, _error_code, classify, tool_events_url


class _Script:
    """Answers with the given SendResults in order, then 201."""

    def __init__(self, results):
        self.results, self.sends = list(results), []

    def send(self, tid, body):
        self.sends.append(tid)
        return self.results.pop(0) if self.results else SendResult(SENT, 201)


def _queued(tmp_path, n, sender, now=None, config=None):
    now = now or [1000.0]
    src = tmp_path / "in.jsonl"
    src.write_bytes(b"".join(tool_line(i) for i in range(n)))
    bridge = Bridge(Store(str(tmp_path / "s.db")), sender, config, clock=lambda: now[0])
    bridge.process_file(str(src))
    return bridge


def test_a_clean_flush_reports_exact_counts(tmp_path):
    counts = _queued(tmp_path, 2, RecordingSender()).flush()
    assert counts == {SENT: 2, RETRY: 0, REJECTED: 0, HALT: 0, "paused": 0, "retry_after": 0.0, "invalid": 0,
                      "more": 0}


def test_a_body_that_is_not_json_is_dead_lettered_not_raised(tmp_path):
    store = Store(str(tmp_path / "s.db"))
    store.enqueue("k-bad", "{not json", 1.0)
    sender = RecordingSender()
    counts = Bridge(store, sender, clock=lambda: 1000.0).flush()
    assert counts["invalid"] == 1 and sender.sends == []
    assert store.dead_letters()[0]["reason"] == "invalid"


def test_retry_after_is_reported_and_respected(tmp_path):
    now = [1000.0]
    bridge = _queued(tmp_path, 1, _Script([SendResult(RETRY, 503, "", 7.0)]), now)
    counts = bridge.flush()
    assert counts["retry_after"] == 7.0
    now[0] += 6.9
    assert bridge.flush()[SENT] == 0       # not due yet
    now[0] += 0.2
    assert bridge.flush()[SENT] == 1


def test_a_retry_without_retry_after_waits_only_its_own_backoff(tmp_path):
    now = [1000.0]
    bridge = _queued(tmp_path, 1, _Script([SendResult(RETRY, 503)]), now, Config(retry_base_seconds=0.5))
    assert bridge.flush()["retry_after"] == 0.0
    now[0] += 0.6
    assert bridge.flush()[SENT] == 1


def test_a_success_resets_the_rejection_streak(tmp_path):
    script = [SendResult(SENT, 201)] + [SendResult(REJECTED, 400)] * 4
    counts = _queued(tmp_path, 5, _Script(script)).flush()
    assert counts["paused"] == 0 and counts[REJECTED] == 4


def test_a_rejection_resets_the_transient_streak(tmp_path):
    script = [SendResult(RETRY, 503)] * 4 + [SendResult(REJECTED, 400)] + [SendResult(RETRY, 503)] * 4
    counts = _queued(tmp_path, 9, _Script(script)).flush()
    assert counts["paused"] == 0 and counts[RETRY] == 8


def test_an_endpoint_refusal_pauses_and_holds_the_event(tmp_path):
    bridge = _queued(tmp_path, 2, _Script([SendResult(HALT, 401)]))
    counts = bridge.flush()
    assert counts["paused"] == 1 and counts[HALT] == 1 and counts[SENT] == 0
    assert bridge.store.counts()["ready"] == 2
    # Nothing was stored, so the refusal is not counted as an attempt.
    assert bridge.store.db.execute("SELECT MAX(attempts), MAX(next_attempt) FROM outbox").fetchone() == (0, 0)


def _run_schedule(tmp_path, result, until=70):
    t = [0.0]
    sends = []

    class S_:
        def send(self, tid, body):
            sends.append(t[0])
            return result

    def sleep(s):
        t[0] += s

    src = tmp_path / "in.jsonl"
    src.write_bytes(tool_line(1))
    bridge = Bridge(Store(str(tmp_path / "s.db")), S_(), Config(max_rps=0),
                    clock=lambda: 10_000 + t[0], pace_clock=lambda: t[0], sleep=sleep)
    bridge.run(str(src), poll_seconds=1.0, stop=lambda: t[0] > until)
    return sends


def test_run_backs_off_exponentially_while_revenium_refuses(tmp_path):
    assert _run_schedule(tmp_path, SendResult(HALT, 401))[:6] == [0, 1, 3, 7, 15, 31]


def test_run_waits_for_retry_after_when_it_is_longer(tmp_path):
    assert _run_schedule(tmp_path, SendResult(RETRY, 429, "", 50.0), until=160)[:4] == [0, 50, 100, 150]


def test_run_honours_retry_after_on_an_endpoint_refusal(tmp_path):
    assert _run_schedule(tmp_path, SendResult(HALT, 503, "", 50.0), until=120)[:3] == [0, 50, 100]


def test_run_resets_its_backoff_after_a_good_flush(tmp_path):
    t = [0.0]
    sends = []
    script = [SendResult(HALT, 401), SendResult(SENT, 201), SendResult(HALT, 401), SendResult(HALT, 401)]

    class S_:
        def send(self, tid, body):
            sends.append(t[0])
            return script.pop(0) if script else SendResult(SENT, 201)

    def sleep(s):
        t[0] += s
        if t[0] == 2.0:                       # a new event arrives after the good flush
            with open(src, "ab") as fh:
                fh.write(tool_line(2))

    src = tmp_path / "in.jsonl"
    src.write_bytes(tool_line(1))
    bridge = Bridge(Store(str(tmp_path / "s.db")), S_(), Config(max_rps=0),
                    clock=lambda: 10_000 + t[0], pace_clock=lambda: t[0], sleep=sleep)
    bridge.run(str(src), poll_seconds=1.0, stop=lambda: t[0] > 10)
    # refused at 0 (wait 1), sent at 1, new event refused at 2 (wait 1 again, not 4), refused at 3 (wait 2)
    assert sends[:5] == [0, 1, 2, 3, 5]


@pytest.mark.parametrize("rps,gap", [(10.0, 0.1), (1.0, 1.0)])
def test_sends_are_paced_to_max_rps(tmp_path, rps, gap):
    t = [100.0]
    sleeps = []

    def sleep(s):
        sleeps.append(s); t[0] += s

    src = tmp_path / "in.jsonl"
    src.write_bytes(b"".join(tool_line(i) for i in range(3)))
    bridge = Bridge(Store(str(tmp_path / "s.db")), RecordingSender(), Config(max_rps=rps),
                    clock=lambda: 1000.0, pace_clock=lambda: t[0], sleep=sleep)
    bridge.process_file(str(src))
    bridge.flush()
    assert sleeps == pytest.approx([gap, gap])


@pytest.mark.parametrize("status,outcome", [(200, SENT), (299, SENT), (300, HALT), (301, HALT), (404, HALT),
                                            (405, REJECTED), (408, RETRY), (425, RETRY), (409, REJECTED)])
def test_classify_table(status, outcome):
    assert classify(status, "") == outcome


def test_a_hung_revenium_times_out_instead_of_blocking_the_bridge():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0)); srv.listen(1)
    conns = []
    threading.Thread(target=lambda: conns.append(srv.accept()), daemon=True).start()
    sender = HttpSender("rev_mk_test_FAKEKEY", f"http://127.0.0.1:{srv.getsockname()[1]}/meter/v2/tool/events",
                        timeout=0.5)
    result = []
    t = threading.Thread(target=lambda: result.append(sender.send(transaction_id(S.TRACE, B), "{}")), daemon=True)
    t.start(); t.join(5)
    srv.close()
    assert result and result[0].outcome == RETRY


def test_requests_carry_json_content_type_and_record_the_status(revenium):
    result = http_sender(revenium).send(transaction_id(S.TRACE, B), json.dumps(good_body()))
    assert result.status == 201
    assert revenium.requests[0]["headers"]["content-type"] == "application/json"


def test_no_retry_after_header_means_no_wait(revenium):
    revenium.fail_next = 1
    result = http_sender(revenium).send(transaction_id(S.TRACE, B), json.dumps(good_body()))
    assert result.outcome == RETRY and result.retry_after == 0.0


def test_free_text_in_an_error_code_is_not_kept():
    assert _error_code(b'{"error": {"code": "password is hunter2"}}') == ""


@pytest.mark.parametrize("base,expect", [
    ("https://api.revenium.ai/", "https://api.revenium.ai/meter/v2/tool/events"),
    ("https://api.revenium.ai/meter", "https://api.revenium.ai/meter/v2/tool/events"),
])
def test_base_url_composition(base, expect):
    assert tool_events_url(base) == expect


def test_a_base_url_with_only_a_username_is_refused():
    with pytest.raises(ValueError):
        tool_events_url("https://user@api.revenium.ai")


def test_an_empty_https_url_is_refused():
    with pytest.raises(ValueError):
        tool_events_url("https://")
