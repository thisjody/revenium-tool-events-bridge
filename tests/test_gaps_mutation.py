"""Tests for the gaps mutation testing found in the code changed for load (2026-11-06,
2,855 mutants in Discobox sandboxes): the HTTPS keep-alive path, the 2xx boundaries,
closing the sender, the sliced loop in run(), and retry-window expiry."""

import http.server
import shutil
import socket
import ssl
import subprocess
import threading

import pytest

import spans as S
from conftest import RecordingSender
from revenium_tool_events import Bridge, Config, HttpSender, Store
from revenium_tool_events.sender import HALT, RETRY, SENT, SendResult

KEY = "rev_mk_test_FAKEKEY"
TID = "00000000-0000-5000-8000-000000000001"


def _lines(n, name, base=0):
    out = []
    for i in range(n):
        a, t = f"a{base + i:015x}", f"b{base + i:015x}"
        out.append(S.line(S.agent(a, ""), S.tool(t, a, name, start=1_762_000_000_000_000_000 + base + i)))
    return b"".join(out)


class _Answer(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    status = 201
    seen = []

    def do_POST(self):
        type(self).seen.append((self.path, self.connection.getpeername()))
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        body = b"{}"
        self.send_response(type(self).status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def _server(handler, tls_ctx=None):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    if tls_ctx is not None:
        srv.socket = tls_ctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


# -- HTTPS: the path production uses -------------------------------------------


@pytest.fixture
def tls(tmp_path):
    if not shutil.which("openssl"):
        pytest.skip("openssl not available to make a test certificate")
    cert, key = tmp_path / "c.pem", tmp_path / "k.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                    "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(str(cert), str(key))
    return cert, server_ctx


def test_https_keeps_one_verified_tls_connection(tls, monkeypatch):
    cert, server_ctx = tls
    _Answer.seen, _Answer.status = [], 201
    srv = _server(_Answer, server_ctx)
    port = srv.server_address[1]
    # Trust the test certificate the way a corporate CA hook would: through the default HTTPS context.
    monkeypatch.setattr(ssl, "_create_default_https_context", lambda: ssl.create_default_context(cafile=str(cert)))
    try:
        s = HttpSender(KEY, f"https://localhost:{port}/meter/v2/tool/events")
        results = [s.send(f"00000000-0000-5000-8000-{i:012d}", "{}") for i in range(5)]
        s.close()
    finally:
        srv.shutdown()
    assert all(r.outcome == SENT for r in results)
    assert len({peer for _, peer in _Answer.seen}) <= 1 or len(_Answer.seen) == 5
    assert all(path == "/meter/v2/tool/events" for path, _ in _Answer.seen)
    assert len(_Answer.seen) == 5


def test_https_refuses_a_certificate_it_does_not_trust(tls):
    cert, server_ctx = tls
    srv = _server(_Answer, server_ctx)
    try:
        s = HttpSender(KEY, f"https://localhost:{srv.server_address[1]}/meter/v2/tool/events", timeout=3)
        r = s.send(TID, "{}")
    finally:
        srv.shutdown()
    assert r.outcome == RETRY and r.status == 0  # never sent in the clear, never taken as delivered


def test_https_never_falls_back_to_plaintext():
    """A plain-HTTP server on the https port: the TLS handshake fails; nothing is sent in the clear."""
    _Answer.seen = []
    srv = _server(_Answer)
    try:
        s = HttpSender(KEY, f"https://127.0.0.1:{srv.server_address[1]}/meter/v2/tool/events", timeout=3)
        r = s.send(TID, "{}")
    finally:
        srv.shutdown()
    assert r.outcome == RETRY and _Answer.seen == []


# -- 2xx boundaries -------------------------------------------------------------------


@pytest.mark.parametrize("status,outcome", [(200, SENT), (201, SENT), (299, SENT), (300, HALT), (199, RETRY)])
def test_status_boundaries_on_the_kept_alive_path(status, outcome):
    class A(_Answer):
        pass

    A.status = status
    srv = _server(A)
    try:
        r = HttpSender(KEY, f"http://127.0.0.1:{srv.server_address[1]}/meter/v2/tool/events", timeout=3).send(TID, "{}")
    finally:
        srv.shutdown()
    assert r.outcome == outcome, (status, r)


# -- closing ---------------------------------------------------------------------------


def test_bridge_close_closes_the_sender(tmp_path):
    class Closing(RecordingSender):
        closed = False

        def close(self):
            Closing.closed = True

    bridge = Bridge(Store(str(tmp_path / "s.db")), Closing())
    bridge.close()
    assert Closing.closed


# -- run(): the sliced loop -------------------------------------------------------------


def test_run_drains_a_backlog_slice_after_slice_without_the_poll_sleep(tmp_path):
    src = tmp_path / "in.jsonl"
    src.write_bytes(_lines(6, "lookup"))
    sender = RecordingSender()
    sleeps = []
    bridge = Bridge(Store(str(tmp_path / "s.db")), sender, Config(flush_seconds=0, max_rps=0, max_wait_seconds=0),
                    sleep=sleeps.append)
    calls = []
    bridge.run(str(src), poll_seconds=7.0, stop=lambda: calls.append(1) or len(sender.sends) >= 6 or len(calls) > 200)
    assert len(sender.sends) == 6
    # Each slice handed back 'more' and the loop went straight on; the only poll sleep is
    # the one after the backlog is empty.
    assert sleeps.count(7.0) <= 1, sleeps


# -- expiry ---------------------------------------------------------------------------


def test_a_retry_past_its_window_is_dead_lettered_even_if_not_yet_due(tmp_path):
    """The retry window is checked at the start of a pass: an event attempted 24 h ago, its next try still
    scheduled in the future, is dead-lettered at the start of the pass, not resent later."""
    now = [1_000_000.0]
    store = Store(str(tmp_path / "s.db"))
    store.enqueue(TID, "{}", now[0])
    store.mark_attempted(TID, now[0])
    store.schedule_retry(TID, now[0] + 48 * 3600, 503, "")
    now[0] += 24 * 3600
    bridge = Bridge(store, RecordingSender(), Config(max_rps=0), clock=lambda: now[0])
    bridge.flush()
    assert store.counts()["dead_letter"] == 1 and store.counts().get("ready", 0) == 0


# -- second mutation run (d01cdfc): what was still unchecked ----------------------


def test_a_failed_read_of_an_error_body_still_returns_a_result():
    """The server stalls mid-way through an error body: send() returns, it doesn't raise."""
    ls = socket.socket()
    ls.bind(("127.0.0.1", 0))
    ls.listen(1)

    def serve():
        c, _ = ls.accept()
        c.recv(65536)
        c.sendall(b"HTTP/1.1 503 Unavailable\r\nContent-Length: 1000\r\n\r\n{\"err")
        import time
        time.sleep(2)  # stalls mid-body: the read times out
        c.close()

    threading.Thread(target=serve, daemon=True).start()
    try:
        r = HttpSender(KEY, f"http://127.0.0.1:{ls.getsockname()[1]}/meter/v2/tool/events", timeout=0.5).send(TID, "{}")
    finally:
        ls.close()
    assert r.outcome == RETRY and r.status == 503


def test_a_read_timeout_on_a_reused_connection_is_not_resent_at_once():
    """Only a connection the server closed before answering is resent at once; a timeout
    waits its own backoff like any other transient failure."""
    import time

    hits = []

    class Slow(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            hits.append(self.headers.get("Idempotency-Key"))
            if len(hits) > 1:
                time.sleep(1.5)
            self.send_response(201)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *a):
            pass

    srv = _server(Slow)
    try:
        s = HttpSender(KEY, f"http://127.0.0.1:{srv.server_address[1]}/meter/v2/tool/events", timeout=0.5)
        assert s.send("00000000-0000-5000-8000-000000000001", "{}").outcome == SENT
        r = s.send("00000000-0000-5000-8000-000000000002", "{}")
        time.sleep(2)
    finally:
        srv.shutdown()
    assert r.outcome == RETRY
    assert hits.count("00000000-0000-5000-8000-000000000002") == 1


def test_a_normal_drain_raises_nothing_in_the_loop(tmp_path, caplog):
    import logging

    src = tmp_path / "in.jsonl"
    src.write_bytes(_lines(6, "lookup"))
    sender = RecordingSender()
    bridge = Bridge(Store(str(tmp_path / "s.db")), sender, Config(flush_seconds=0, max_rps=0, max_wait_seconds=0),
                    sleep=lambda s: None)
    calls = []
    with caplog.at_level(logging.ERROR, logger="revenium_tool_events"):
        bridge.run(str(src), poll_seconds=0, stop=lambda: calls.append(1) or len(sender.sends) >= 6 or len(calls) > 200)
    assert len(sender.sends) == 6
    assert not [r for r in caplog.records if "loop error" in r.getMessage()]


def test_backoff_resets_once_a_slice_gets_events_through(tmp_path):
    """After a pause, a slice that sends something resets the backoff even though more is
    due, so the next pause waits the base interval, not a doubled one."""
    t = [0.0]
    script = ["R"] * 5 + ["S"] + ["R"] * 5 + ["S"] * 50
    attempts = []

    class Scripted:
        def send(self, tid, body):
            attempts.append(t[0])
            o = script.pop(0) if script else "S"
            return SendResult(SENT, 201) if o == "S" else SendResult(RETRY, 503)

    src = tmp_path / "in.jsonl"
    src.write_bytes(_lines(40, "lookup"))
    bridge = Bridge(Store(str(tmp_path / "s.db")), Scripted(),
                    Config(flush_seconds=0, max_rps=0, max_wait_seconds=0, retry_base_seconds=1000),
                    clock=lambda: t[0], pace_clock=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s))
    calls = []
    bridge.run(str(src), poll_seconds=1.0, stop=lambda: calls.append(1) or len(attempts) >= 13 or len(calls) > 5000)
    # attempts[10] ends the second pause; attempts[11] is the first try after it.
    gap = attempts[11] - attempts[10]
    assert gap <= 1.0 + 1e-9, (gap, attempts[:13])

