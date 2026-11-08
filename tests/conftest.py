"""Shared test helpers: fixtures on disk, a strict schema check, a fake Revenium."""

from __future__ import annotations

import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, List

import jsonschema
import pytest

from revenium_tool_events import Bridge, Config, HttpSender, Store

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"
SPEC = json.loads((ROOT / "schema" / "revenium_tool_event_openapi.json").read_text())

CANARIES = ("CANARY-APIKEY", "CANARY-ARG", "CANARY-EXC", "hunter2", "sk-live-")


def fixture_path(framework: str, kind: str) -> Path:
    return FIXTURES / framework / f"{kind}.jsonl"


def fixture_lines(framework: str, kind: str) -> List[bytes]:
    return [l for l in fixture_path(framework, kind).read_bytes().splitlines(keepends=True) if l.strip()]


# -- strict schema -----------------------------------------------------------
_ISO_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,9})?Z$")


def strict_tool_event_schema() -> dict:
    """Revenium's published ToolEventMetadataResource, closed to unknown fields."""
    schema = json.loads(json.dumps(SPEC["components"]["schemas"]["ToolEventMetadataResource"]))
    schema["additionalProperties"] = False
    return schema


_VALIDATOR = jsonschema.Draft202012Validator(strict_tool_event_schema())
_KEY_SCHEMA = next(
    p["schema"] for p in SPEC["paths"]["/v2/tool/events"]["post"]["parameters"] if p["name"] == "Idempotency-Key"
)


def assert_valid_event(event: dict) -> None:
    errors = sorted(_VALIDATOR.iter_errors(event), key=str)
    assert not errors, [e.message for e in errors]
    assert _ISO_UTC.match(event["timestamp"]), event["timestamp"]


def assert_valid_idempotency_key(key: str) -> None:
    jsonschema.validate(key, _KEY_SCHEMA)


# -- fakes -------------------------------------------------------------------
class RecordingSender:
    """In-process sender: records every send, answers 2xx."""

    def __init__(self) -> None:
        self.sends: List[tuple] = []

    def send(self, transaction_id, body):
        from revenium_tool_events.sender import SENT, SendResult

        self.sends.append((transaction_id, body))
        return SendResult(SENT, 201)

    def events(self) -> List[dict]:
        return [json.loads(b) for _, b in self.sends]


class FakeRevenium:
    """A local HTTP server with Revenium's documented idempotency behaviour.

    Same key + same body -> replay (not stored again); same key + different
    body -> 409 idempotency_key_mismatch. ``stored`` is what Revenium would
    have recorded; ``requests`` is every request that reached it.

    With ``key_ttl`` set, a key is remembered only that many seconds after it
    was first stored (Revenium documents 24 hours), on ``clock``: a resend
    after that is stored again. ``billed`` lists every key each time it is
    stored, so a key in it twice is an event billed twice.
    """

    def __init__(self, key_ttl: float | None = None, clock=time.time) -> None:
        self.stored: Dict[str, str] = {}
        self.billed: List[str] = []
        self.key_ttl = key_ttl
        self.clock = clock
        self._stored_at: Dict[str, float] = {}
        self.requests: List[dict] = []
        self.fail_next = 0  # answer this many requests with 503 first
        self.fail_keys: Dict[str, int] = {}  # key -> this many 503s for that key (-1: forever)
        self.reject_keys: Dict[str, int] = {}  # key -> answer every request for it with this 4xx
        self.error_headers: Dict[str, str] = {}  # extra headers on every non-2xx answer (e.g. Retry-After)
        self.lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
                key = self.headers.get("Idempotency-Key")
                with outer.lock:
                    if (outer.key_ttl is not None and key in outer.stored
                            and outer.clock() - outer._stored_at[key] > outer.key_ttl):
                        del outer.stored[key]  # the idempotency window has passed: Revenium forgot the key
                    outer.requests.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
                    if outer.fail_next:
                        outer.fail_next -= 1
                        status, resp = 503, {"error": {"code": "unavailable"}}
                    elif key in outer.reject_keys:
                        status, resp = outer.reject_keys[key], {"error": {"code": "invalid_request"}}
                    elif outer.fail_keys.get(key):
                        if outer.fail_keys[key] > 0:
                            outer.fail_keys[key] -= 1
                        status, resp = 503, {"error": {"code": "unavailable"}}
                    elif key in outer.stored and outer.stored[key] != body:
                        status, resp = 409, {"error": {"code": "idempotency_key_mismatch"}}
                    else:
                        if key not in outer.stored:
                            outer.stored[key] = body
                            outer._stored_at[key] = outer.clock()
                            outer.billed.append(key)
                        status, resp = 201, {"id": key, "label": "x", "resourceType": "tool-event", "signature": "s"}
                data = json.dumps(resp).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                if status >= 300:
                    for k, v in outer.error_headers.items():
                        self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/meter/v2/tool/events"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture()
def revenium():
    fake = FakeRevenium()
    yield fake
    fake.close()


def run_lines(lines: List[bytes], tmp_path: Path, sender=None, db: str = "state.db", config: Config | None = None):
    """Write lines to a file and run the bridge over it once; returns (bridge, sender)."""
    sender = sender or RecordingSender()
    tmp_path.mkdir(parents=True, exist_ok=True)
    src = tmp_path / "in.jsonl"
    src.write_bytes(b"".join(lines))
    bridge = Bridge(Store(str(tmp_path / db)), sender, config)
    bridge.process_file(str(src))
    bridge.flush()
    return bridge, sender


def http_sender(fake: FakeRevenium) -> HttpSender:
    return HttpSender("rev_mk_test_FAKEKEY", fake.url, timeout=5)


def flush_all(bridge, stop=lambda: False) -> dict:
    """Flush slice after slice until nothing is due, Revenium asks to back off, or a stop.

    A deterministic drain for tests: one flush hands back after Config.flush_seconds.
    """
    total = None
    while True:
        counts = bridge.flush(stop)
        if total is None:
            total = dict(counts)
        else:
            for k, v in counts.items():
                total[k] = max(total[k], v) if k in ("retry_after", "paused") else total[k] + v
        total["more"] = counts["more"]
        if not counts["more"] or counts["paused"] or stop():
            return total
