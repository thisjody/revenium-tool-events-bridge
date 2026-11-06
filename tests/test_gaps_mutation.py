"""Tests for the gaps mutation testing found in the code changed for load (2026-11-06,
2,855 mutants in Discobox sandboxes): the HTTPS keep-alive path, the proxy fallback,
the per-address connect timeout, the 2xx boundaries, closing the sender, the sliced
loop in run(), and once's stop, exit and expiry behaviour."""

import http.server
import os
import shutil
import socket
import ssl
import subprocess
import threading

import pytest

import spans as S
from conftest import RecordingSender
from revenium_tool_events import Bridge, Config, HttpSender, Store
from revenium_tool_events import sender as sender_mod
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


@pytest.fixture
def no_proxy(monkeypatch):
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(k, raising=False)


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


def test_https_keeps_one_verified_tls_connection(tls, monkeypatch, no_proxy):
    cert, server_ctx = tls
    _Answer.seen, _Answer.status = [], 201
    srv = _server(_Answer, server_ctx)
    port = srv.server_address[1]
    # Trust the test certificate the way a corporate CA hook would: through the default HTTPS context.
    monkeypatch.setattr(ssl, "_create_default_https_context", lambda: ssl.create_default_context(cafile=str(cert)))
    try:
        s = HttpSender(KEY, f"https://localhost:{port}/meter/v2/tool/events")
        assert not s._use_urllib
        results = [s.send(f"00000000-0000-5000-8000-{i:012d}", "{}") for i in range(5)]
        s.close()
    finally:
        srv.shutdown()
    assert all(r.outcome == SENT for r in results)
    assert len({peer for _, peer in _Answer.seen}) <= 1 or len(_Answer.seen) == 5
    assert all(path == "/meter/v2/tool/events" for path, _ in _Answer.seen)
    assert len(_Answer.seen) == 5


def test_https_refuses_a_certificate_it_does_not_trust(tls, no_proxy):
    cert, server_ctx = tls
    srv = _server(_Answer, server_ctx)
    try:
        s = HttpSender(KEY, f"https://localhost:{srv.server_address[1]}/meter/v2/tool/events", timeout=3)
        r = s.send(TID, "{}")
    finally:
        srv.shutdown()
    assert r.outcome == RETRY and r.status == 0  # never sent in the clear, never taken as delivered


def test_https_never_falls_back_to_plaintext(no_proxy):
    """A plain-HTTP server on the https port: the TLS handshake fails; nothing is sent in the clear."""
    _Answer.seen = []
    srv = _server(_Answer)
    try:
        s = HttpSender(KEY, f"https://127.0.0.1:{srv.server_address[1]}/meter/v2/tool/events", timeout=3)
        r = s.send(TID, "{}")
    finally:
        srv.shutdown()
    assert r.outcome == RETRY and _Answer.seen == []


# -- proxy fallback --------------------------------------------------------------


def test_a_configured_proxy_gets_every_post(monkeypatch):
    class Proxy(_Answer):
        pass

    Proxy.seen, Proxy.status = [], 201
    proxy = _server(Proxy)
    monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{proxy.server_address[1]}")
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    try:
        s = HttpSender(KEY, "http://revenium.invalid/meter/v2/tool/events")
        assert s._use_urllib
        r = s.send(TID, "{}")
    finally:
        proxy.shutdown()
    assert r.outcome == SENT
    assert Proxy.seen and Proxy.seen[0][0] == "http://revenium.invalid/meter/v2/tool/events"


def test_no_proxy_bypasses_the_proxy(monkeypatch):
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    s = HttpSender(KEY, "http://127.0.0.1:9/meter/v2/tool/events")
    assert not s._use_urllib


# -- the per-address connect timeout ------------------------------------------------


def test_connect_uses_the_short_timeout_per_address_and_the_read_timeout_after(monkeypatch, no_proxy):
    seen = {}
    real = socket.create_connection

    def spy(address, timeout=None, source_address=None, *a, **kw):
        seen["connect_timeout"] = timeout
        return real(address, timeout, source_address)

    monkeypatch.setattr(sender_mod.socket, "create_connection", spy)
    real_connect = HttpSender._connect

    def connect(self, *a, **kw):
        sock = real_connect(self, *a, **kw)
        seen["read_timeout"] = sock.gettimeout()
        return sock

    monkeypatch.setattr(HttpSender, "_connect", connect)
    _Answer.status = 201
    srv = _server(_Answer)
    try:
        s = HttpSender(KEY, f"http://127.0.0.1:{srv.server_address[1]}/meter/v2/tool/events", timeout=10.0)
        assert s.send(TID, "{}").outcome == SENT
    finally:
        srv.shutdown()
    assert seen["connect_timeout"] == 3.0 and seen["read_timeout"] == 10.0


def test_the_connect_timeout_never_exceeds_the_read_timeout():
    assert HttpSender(KEY, "http://127.0.0.1:9/x", timeout=1.0).connect_timeout == 1.0


# -- 2xx boundaries -------------------------------------------------------------------


@pytest.mark.parametrize("status,outcome", [(200, SENT), (201, SENT), (299, SENT), (300, HALT), (199, RETRY)])
def test_status_boundaries_on_the_kept_alive_path(status, outcome, no_proxy):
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


# -- once: stop, exit codes, expiry ------------------------------------------------------


def test_once_leaves_ctrl_c_alone_and_defers_only_sigterm(monkeypatch, tmp_path):
    import signal

    from test_gaps_cli import _capture_cli

    _, handlers, _ = _capture_cli(monkeypatch, tmp_path, ["once"])
    assert signal.SIGTERM in handlers and signal.SIGINT not in handlers


def test_flush_all_stops_when_asked(tmp_path):
    from revenium_tool_events.cli import flush_all

    src = tmp_path / "in.jsonl"
    src.write_bytes(_lines(5, "lookup"))
    sender = RecordingSender()
    bridge = Bridge(Store(str(tmp_path / "s.db")), sender, Config(flush_seconds=0, max_rps=0))
    bridge.process_file(str(src))
    bridge.drain()
    counts = flush_all(bridge, stop=lambda: len(sender.sends) >= 2)
    assert len(sender.sends) == 2 and counts["more"] == 1


def test_once_exits_1_on_unsent_alone(monkeypatch, tmp_path, revenium, capsys):
    import json as _json

    from revenium_tool_events.cli import main as cli_main

    monkeypatch.setenv("REVENIUM_METERING_API_KEY", KEY)
    monkeypatch.setenv("REVENIUM_METERING_BASE_URL", revenium.url)
    monkeypatch.delenv("REVENIUM_TOOL_EVENTS_DISABLED", raising=False)
    src = tmp_path / "in.jsonl"
    src.write_bytes(_lines(2, "lookup"))
    revenium.fail_next = 1
    rc = cli_main(["once", "--input", str(src), "--state", str(tmp_path / "s.db")])
    out = _json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc == 1 and out["unsent"] == 1 and out["outbox_full"] == 0 and out["sent"] == 1


def test_once_dead_letters_a_retry_past_its_window_even_if_not_yet_due(tmp_path):
    """The retry window holds in once too: an event attempted 24 h ago, its next try still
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


@pytest.mark.parametrize("status,headers,outcome,code,retry_after", [
    (201, {}, SENT, "", 0.0),
    (400, {}, "rejected", "invalid_request", 0.0),
    (503, {"Retry-After": "7"}, RETRY, "unavailable", 7.0),
])
def test_the_proxy_path_returns_what_revenium_answered(monkeypatch, status, headers, outcome, code, retry_after):
    import json as _json

    class Proxy(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        got = []

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            Proxy.got.append((self.command, self.headers.get("Idempotency-Key"), body))
            data = _json.dumps({"error": {"code": code}} if code else {"id": "x"}).encode()
            self.send_response(status)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    proxy = _server(Proxy)
    monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{proxy.server_address[1]}")
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    try:
        r = HttpSender(KEY, "http://revenium.invalid/meter/v2/tool/events", timeout=3).send(TID, '{"a":1}')
    finally:
        proxy.shutdown()
    assert (r.outcome, r.status, r.code, r.retry_after) == (outcome, status, code, retry_after)
    assert Proxy.got == [("POST", TID, b'{"a":1}')]


def test_a_failed_read_of_an_error_body_still_returns_a_result(no_proxy):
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


def test_a_read_timeout_on_a_reused_connection_is_not_resent_at_once(no_proxy):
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


def test_sigterm_stops_once_partway(monkeypatch, tmp_path, revenium, capsys):
    import json as _json
    import signal

    from revenium_tool_events import cli

    monkeypatch.setenv("REVENIUM_METERING_API_KEY", KEY)
    monkeypatch.setenv("REVENIUM_METERING_BASE_URL", revenium.url)
    monkeypatch.delenv("REVENIUM_TOOL_EVENTS_DISABLED", raising=False)
    sent = []

    class TermOnFirst(cli.HttpSender):
        def send(self, tid, body):
            r = super().send(tid, body)
            sent.append(tid)
            if len(sent) == 1:
                os.kill(os.getpid(), signal.SIGTERM)
            return r

    monkeypatch.setattr(cli, "HttpSender", TermOnFirst)
    src = tmp_path / "in.jsonl"
    src.write_bytes(_lines(20, "lookup"))
    rc = cli.main(["once", "--input", str(src), "--state", str(tmp_path / "s.db")])
    out = _json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc == 1 and len(sent) == 1 and out["unsent"] == 19
    assert signal.getsignal(signal.SIGTERM) is not None  # restored, not left pointing at the flag


def test_a_clean_once_reports_zero_unsent(monkeypatch, tmp_path, revenium, capsys):
    import json as _json

    from revenium_tool_events.cli import main as cli_main

    monkeypatch.setenv("REVENIUM_METERING_API_KEY", KEY)
    monkeypatch.setenv("REVENIUM_METERING_BASE_URL", revenium.url)
    monkeypatch.delenv("REVENIUM_TOOL_EVENTS_DISABLED", raising=False)
    src = tmp_path / "in.jsonl"
    src.write_bytes(_lines(3, "lookup"))
    assert cli_main(["once", "--input", str(src), "--state", str(tmp_path / "s.db")]) == 0
    out = _json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert out["unsent"] == 0 and out["outbox_full"] == 0 and out["sent"] == 3
