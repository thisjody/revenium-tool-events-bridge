"""POST tool events to Revenium's ``/meter/v2/tool/events``.

Every send carries ``Idempotency-Key: <transactionId>`` and the same canonical
body, so a retry after a lost response is replayed by Revenium, not stored
twice. The API key goes in ``x-api-key`` and is never logged.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import logging
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Optional

log = logging.getLogger("revenium_tool_events")

DEFAULT_BASE_URL = "https://api.revenium.ai"
TOOL_EVENTS_PATH = "/meter/v2/tool/events"

# Outcomes a send can have.
SENT = "sent"          # stored (2xx), replayed, or already held under this key (409 mismatch)
RETRY = "retry"        # try again later: network, 408, 429, 5xx, key in progress
REJECTED = "rejected"  # the event itself was refused: 400, 413, 422
HALT = "halt"          # can't send at all (3xx, 401/403/404): stop, keep the outbox


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def tool_events_url(base_url: Optional[str]) -> str:
    """Compose the endpoint from a base address, the way Revenium's SDKs do.

    The API key travels with every request, so the address must be https
    (plain http only to a loopback host, for testing) and may not carry
    credentials of its own.
    """
    root = (base_url or DEFAULT_BASE_URL).strip().rstrip("/")
    parts = urllib.parse.urlsplit(root)
    host = parts.hostname or ""
    if parts.username or parts.password:
        raise ValueError("the Revenium base URL must not contain credentials")
    if not host or not (parts.scheme == "https" or (parts.scheme == "http" and _is_loopback(host))):
        raise ValueError("the Revenium base URL must be https (http only to a loopback host)")
    if root.endswith(TOOL_EVENTS_PATH):
        return root
    if root.endswith("/meter"):
        root = root[: -len("/meter")]
    return root + TOOL_EVENTS_PATH


@dataclass(frozen=True)
class SendResult:
    outcome: str
    status: int = 0
    code: str = ""
    # Seconds Revenium asked us to wait (its Retry-After header); 0 when it didn't say.
    retry_after: float = 0.0


MAX_RETRY_AFTER = 3600.0  # Revenium's error-pattern cooldown caps at one hour


def _retry_after(headers) -> float:
    """Revenium's Retry-After in seconds (it sends an integer), capped at an hour; 0 if absent or unreadable."""
    try:
        value = float((headers or {}).get("Retry-After", "") or 0)
    except (TypeError, ValueError):
        return 0.0
    return min(max(value, 0.0), MAX_RETRY_AFTER) if value == value else 0.0


_CODE = re.compile(r"[A-Za-z0-9_.-]{1,64}")


def _error_code(raw: bytes) -> str:
    """Revenium's machine-readable error code, if the body has one. Nothing else is kept.

    Idempotency and rate-limit errors carry ``error.code``. Field validation
    errors don't: live, a 400 looks like ``{"status": 400, "error": "Bad
    Request", "message": ..., "details": {"agenticJobId": "<sentence>"}}`` or
    ``"details": {"Missing required parameter": "timestamp"}``. For those the
    code names the field (``invalid.agenticJobId``, ``missing.timestamp``),
    so a dead-letter row says what was wrong. Only an identifier-shaped field
    name is kept, never the server's message.
    """
    try:
        body = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return ""
    if not isinstance(body, dict):
        return ""
    err = body.get("error")
    if isinstance(err, dict) and isinstance(err.get("code"), str):
        code = err["code"][:64]
        return code if _CODE.fullmatch(code) else ""
    details = body.get("details")
    if isinstance(details, dict):
        for key, value in details.items():
            if isinstance(key, str) and _CODE.fullmatch(key):
                return ("invalid." + key)[:64]
            if (isinstance(key, str) and key.lower().startswith("missing")
                    and isinstance(value, str) and _CODE.fullmatch(value)):
                return ("missing." + value)[:64]
    return ""


def classify(status: int, code: str) -> str:
    if 200 <= status < 300:
        return SENT
    if status == 409:
        if code == "idempotency_key_in_progress":
            return RETRY
        if code == "idempotency_key_mismatch":
            return SENT  # Revenium already holds an event under this tool run's key
        return REJECTED
    if 300 <= status < 400 or status in (401, 403, 404):
        return HALT
    if status in (408, 425, 429) or status >= 500:
        return RETRY
    return REJECTED


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: it would carry x-api-key to another address."""

    def redirect_request(self, *args, **kwargs):
        return None


class HttpSender:
    """POSTs over one kept-alive connection.

    A new connection per POST measured badly live: ``api.revenium.ai``
    resolves to several addresses, and when one of them stops accepting
    connects, every POST that picked it waited the whole timeout before the
    next address was tried (3% of POSTs, 61% of send time). So the connection
    is reused, a connect gives up on an address after ``connect_timeout``,
    and ``timeout`` bounds each read once connected.

    When an HTTP(S) proxy is configured in the environment the old
    per-POST urllib path is used, so a proxy keeps working.
    """

    def __init__(self, api_key: str, url: str, timeout: float = 10.0, connect_timeout: float = 3.0) -> None:
        self._api_key = api_key
        self.url = url
        self.timeout = timeout
        self.connect_timeout = min(connect_timeout, timeout)
        self._opener = urllib.request.build_opener(_NoRedirect())
        parts = urllib.parse.urlsplit(url)
        self._scheme = parts.scheme
        self._host = parts.hostname or ""
        self._port = parts.port
        self._path = (parts.path or "/") + ("?" + parts.query if parts.query else "")
        proxies = urllib.request.getproxies()
        self._use_urllib = (self._scheme not in ("http", "https") or
                            (self._scheme in proxies and not urllib.request.proxy_bypass(self._host)))
        self._conn: Optional[http.client.HTTPConnection] = None

    def __repr__(self) -> str:  # never show the key
        return f"HttpSender(url={self.url!r})"

    def _headers(self, transaction_id: str) -> dict:
        return {
            "x-api-key": self._api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Idempotency-Key": transaction_id,
            "User-Agent": "revenium-tool-events-bridge/0.1",
        }

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None

    def _connect(self, address, timeout, source_address=None):
        # http.client passes the read timeout here; connect with the shorter one per address.
        sock = socket.create_connection(address, self.connect_timeout, source_address)
        sock.settimeout(self.timeout)
        return sock

    def _new_conn(self) -> http.client.HTTPConnection:
        if self._scheme == "https":
            conn = http.client.HTTPSConnection(self._host, self._port, timeout=self.timeout,
                                               context=ssl._create_default_https_context())  # as urllib does
        else:
            conn = http.client.HTTPConnection(self._host, self._port, timeout=self.timeout)
        conn._create_connection = self._connect
        return conn

    def send(self, transaction_id: str, body: str) -> SendResult:
        if self._use_urllib:
            return self._send_urllib(transaction_id, body)
        data = body.encode("utf-8")
        for attempt in (0, 1):
            reused = self._conn is not None
            if self._conn is None:
                self._conn = self._new_conn()
            try:
                self._conn.request("POST", self._path, body=data, headers=self._headers(transaction_id))
                resp = self._conn.getresponse()
            except Exception as e:  # network, TLS, timeout, a kept-alive connection the server closed
                self.close()
                # A reused connection the server had already closed fails before any answer.
                # Resending at once under the same Idempotency-Key is safe: Revenium replays it.
                if reused and attempt == 0 and isinstance(e, (http.client.RemoteDisconnected,
                                                              ConnectionResetError, BrokenPipeError,
                                                              http.client.CannotSendRequest,
                                                              ssl.SSLEOFError, ssl.SSLZeroReturnError)):
                    continue
                log.warning("tool event %s: send failed (%s)", transaction_id, type(e).__name__)
                return SendResult(RETRY)
            try:
                raw = resp.read(65537)
                if len(raw) > 65536 or resp.will_close:
                    self.close()
            except Exception:
                raw = b""
                self.close()
            status = resp.status
            if status < 200:
                # An interim answer (103 Early Hints) left on a kept-alive connection would be
                # read as the answer to the next POST. Drop the connection; the event retries.
                self.close()
                return SendResult(RETRY, status)
            if 200 <= status < 300:
                return SendResult(classify(status, ""), status)
            self.close()  # after an error answer, start the next POST on a fresh connection
            code = _error_code(raw[:4096])
            return SendResult(classify(status, code), status, code, _retry_after(resp.headers))
        return SendResult(RETRY)  # not reached

    def _send_urllib(self, transaction_id: str, body: str) -> SendResult:
        req = urllib.request.Request(self.url, data=body.encode("utf-8"), method="POST",
                                     headers=self._headers(transaction_id))
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                return SendResult(classify(resp.status, ""), resp.status)
        except urllib.error.HTTPError as e:
            try:
                code = _error_code(e.read(4096))
            except Exception:
                code = ""
            return SendResult(classify(e.code, code), e.code, code, _retry_after(e.headers))
        except Exception as e:  # network, TLS, timeout: fail open
            log.warning("tool event %s: send failed (%s)", transaction_id, type(e).__name__)
            return SendResult(RETRY)
