"""The bridge: OTLP/JSON lines in, Revenium tool events out.

For each input line (one OTel Collector ``file`` exporter batch):
  1. record a content-free skeleton of every span;
  2. hold each ``execute_tool`` span as pending;
  3. release a pending tool span once its owning agent is known: the nearest
     ``invoke_agent`` ancestor, which in OTel ends, and so is exported, after
     the tools it ran, often in a later batch;
  4. queue the finished event in the outbox, and commit all of it with the new
     file offset in one transaction.
Then the outbox is flushed. A crash at any point replays at most one line and
re-sends at most the events not yet marked sent, under the same
``Idempotency-Key`` and the same body.

One event can't hold up the rest. A rejected event (a 4xx resending can't fix)
goes to the dead-letter table. A transiently failing one (5xx, timeout, 408,
429, key in progress) is rescheduled with its own backoff and the flush moves on
to the next event; only a run of consecutive transient failures, a 429 or an
endpoint-wide refusal (3xx, 401/403/404) pauses sending.

The bridge fails open: a bad line is skipped, a send failure leaves the event
in the outbox, and nothing here raises into the process that produced the spans.
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass
from typing import Callable, Optional, Protocol, Tuple

from .events import build_event, encode, is_tool_run
from .otlp import Span, iter_spans
from .sender import HALT, REJECTED, RETRY, SENT, SendResult
from .store import OUTBOX_FULL, REJECTED_BY_REVENIUM, Store

log = logging.getLogger("revenium_tool_events")


class Sender(Protocol):
    def send(self, transaction_id: str, body: str) -> SendResult: ...


@dataclass
class Config:
    # How long a tool span waits for its agent span before it is sent without
    # one. Agent spans end after their tools, so this should cover your
    # longest agent invocation.
    max_wait_seconds: float = 900.0
    # Span skeletons older than this are forgotten.
    span_ttl_seconds: float = 86400.0
    # Ready events kept while Revenium is unreachable; beyond this the oldest
    # are dead-lettered (reason "outbox_full").
    max_outbox: int = 100_000
    flush_batch: int = 500
    # Per-event retry backoff after a transient failure: base * 2**attempts,
    # capped. Each event keeps its own schedule, so one failing event never
    # delays the others.
    retry_base_seconds: float = 1.0
    retry_max_seconds: float = 300.0
    # A transiently failing event is dead-lettered (reason
    # "retry_window_expired") once it is this old: Revenium deduplicates a
    # resend under the same Idempotency-Key for 24 hours, so retrying past
    # that could store a second event if an earlier attempt landed unseen.
    retry_window_seconds: float = 86400.0
    # This many transient failures in a row looks like an outage, not a bad
    # event: stop this flush and let the caller back off.
    outage_after_failures: int = 5
    # Dead-letter rows kept; beyond this the oldest are forgotten (logged).
    max_dead_letter: int = 100_000
    # Longer input lines are skipped (a collector export is far smaller).
    max_line_bytes: int = 64 * 1024 * 1024


_WAIT = object()


class Bridge:
    def __init__(
        self,
        store: Store,
        sender: Optional[Sender],
        config: Optional[Config] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.store = store
        self.sender = sender
        self.config = config or Config()
        self.clock = clock

    # -- attribution ------------------------------------------------------
    def _resolve(self, tool: Span):
        """(agent, job, org, product) for a tool span, or _WAIT if an ancestor is missing.

        Walks up to and including the nearest ``invoke_agent`` span, taking the
        first job, organization and product found on the way. The agent is the
        tool span's own agent name if it has one, else that ``invoke_agent``
        span's. A span that names its agent never waits.
        """
        a, r = tool.attrs, tool.resource
        explicit = a.get("revenium.agent.name") or a.get("gen_ai.agent.name")
        job = a.get("revenium.job.id")
        org = a.get("revenium.organization.name")
        product = a.get("revenium.product.name")
        agent = explicit
        cur, seen = tool.parent_span_id, set()
        while cur and cur not in seen:
            seen.add(cur)
            row = self.store.get_span(tool.trace_id, cur)
            if row is None:
                if explicit:
                    break
                return _WAIT
            parent, op, p_agent, p_job, p_org, p_product = row
            job, org, product = job or p_job, org or p_org, product or p_product
            if op == "invoke_agent":
                agent = agent or p_agent
                break
            cur = parent
        return (
            agent or r.get("revenium.agent.name"),
            job or r.get("revenium.job.id"),
            org or r.get("revenium.organization.name"),
            product or r.get("revenium.product.name"),
        )

    def _fallback(self, tool: Span) -> Tuple:
        a, r = tool.attrs, tool.resource
        return (
            a.get("revenium.agent.name") or a.get("gen_ai.agent.name") or r.get("revenium.agent.name"),
            a.get("revenium.job.id") or r.get("revenium.job.id"),
            a.get("revenium.organization.name") or r.get("revenium.organization.name"),
            a.get("revenium.product.name") or r.get("revenium.product.name"),
        )

    def _release_pending(self, now: float, final: bool = False, trace_ids=None, expired_only: bool = False) -> None:
        """Queue every pending tool span whose agent is now known, or whose wait is over.

        ``trace_ids`` limits the scan to the traces that just got new spans,
        the only ones whose attribution can have changed; ``expired_only``
        limits it to spans whose wait is over. ``final`` releases everything.
        """
        if final:
            candidates = self.store.pending()
        elif expired_only:
            candidates = self.store.pending(seen_before=now - self.config.max_wait_seconds)
        else:
            candidates = self.store.pending(trace_ids=trace_ids or ())
        for tool, first_seen in candidates:
            resolved = self._resolve(tool)
            if resolved is _WAIT:
                if not final and now - first_seen < self.config.max_wait_seconds:
                    continue
                log.info("tool span %s: agent span never arrived; sending unattributed", tool.span_id)
                resolved = self._fallback(tool)
            agent, job, org, product = resolved
            try:
                event = build_event(tool, agent=agent, job_id=job, organization=org, product=product)
            except Exception as e:  # e.g. an out-of-range timestamp: drop this span, not the loop
                log.warning("tool span %s: cannot build an event (%s); dropped", tool.span_id, type(e).__name__)
                event = None
            if event is not None:
                self.store.enqueue(event["transactionId"], encode(event), now)
            self.store.drop_pending(tool)

    # -- ingest -----------------------------------------------------------
    def ingest_line(self, line: bytes, end_offset: int) -> None:
        """Apply one input line and advance the offset, atomically."""
        now = self.clock()
        self.store.begin()
        try:
            try:
                request = json.loads(line)
            except (ValueError, RecursionError):
                log.warning("skipping a line that is not JSON (offset %d)", end_offset)
                request = None
            spans = []
            if isinstance(request, dict):
                try:
                    spans = list(iter_spans(request))
                except Exception as e:  # malformed export: skip the line, keep going
                    log.warning("skipping a malformed export (offset %d): %s", end_offset, type(e).__name__)
            for span in spans:
                self.store.add_span(span, now)
                if is_tool_run(span):
                    self.store.add_pending(span, now)
            self._release_pending(now, trace_ids={s.trace_id for s in spans})
            self.store.set_offset(end_offset)
            self.store.commit()
        except Exception:
            self.store.rollback()
            raise

    def tick(self) -> None:
        """Housekeeping with no new input: time out waits, prune, trim."""
        now = self.clock()
        self.store.begin()
        try:
            self._release_pending(now, expired_only=True)
            self.store.prune_spans(now - self.config.span_ttl_seconds)
            self.store.prune_outbox(now - self.config.span_ttl_seconds)
            expired = self.store.expire_retries(now - self.config.retry_window_seconds, now)
            dropped = self.store.trim_outbox(self.config.max_outbox, now)
            forgotten = self.store.trim_dead_letter(self.config.max_dead_letter)
            self.store.commit()
        except Exception:
            self.store.rollback()
            raise
        if expired:
            log.error("%d tool events still failing after the retry window; dead-lettered", expired)
        if dropped:
            log.error("outbox full: dead-lettered the %d oldest unsent tool events (%s)", dropped, OUTBOX_FULL)
        if forgotten:
            log.error("dead-letter table full: forgot the %d oldest entries", forgotten)

    def drain(self) -> None:
        """Release every pending tool span now (used at shutdown of a one-shot run)."""
        self.store.begin()
        try:
            self._release_pending(self.clock(), final=True)
            self.store.commit()
        except Exception:
            self.store.rollback()
            raise

    # -- send -------------------------------------------------------------
    def _retry_delay(self, attempts: int) -> float:
        # Never zero: a retry due "now" would be picked again in the same flush.
        delay = min(self.config.retry_max_seconds, self.config.retry_base_seconds * (2 ** min(attempts, 30)))
        return max(delay, 0.001)

    def flush(self) -> dict:
        """Send the events that are due. Never raises.

        Returns counts by outcome, plus ``paused`` (1 when sending stopped
        early because Revenium looks unavailable or refused the key, so the
        caller should back off; 0 otherwise).

        Delivery order doesn't matter. Each tool event stands alone: it carries
        its own transactionId, timestamp, agent and trace, and no event
        refers to another, so Revenium's result is the same in any order. That
        is what lets a failing event step aside while the ones behind it go out.
        """
        counts = {SENT: 0, RETRY: 0, REJECTED: 0, HALT: 0, "paused": 0}
        if self.sender is None:
            return counts
        now = self.clock()
        streak = 0
        while True:
            batch = self.store.ready(self.config.flush_batch, now)
            if not batch:
                return counts
            for tid, body, attempts in batch:
                try:
                    result = self.sender.send(tid, body)
                except Exception as e:  # a custom sender misbehaving: fail open
                    log.warning("tool event %s: sender raised %s", tid, type(e).__name__)
                    result = SendResult(RETRY)
                if result.outcome not in (SENT, RETRY, REJECTED, HALT):  # a custom sender's own value
                    log.warning("tool event %s: unknown send outcome; retrying", tid)
                    result = SendResult(RETRY, result.status, result.code)
                counts[result.outcome] += 1
                if result.outcome == SENT:
                    self.store.mark_sent(tid, result.status)
                    streak = 0
                elif result.outcome == REJECTED:
                    # Resending the same body can't succeed. Set it aside for an operator.
                    log.error("tool event %s dead-lettered: HTTP %s %s", tid, result.status, result.code)
                    self.store.dead_letter(tid, result.status, result.code, REJECTED_BY_REVENIUM, self.clock())
                    streak = 0
                elif result.outcome == HALT:
                    # The endpoint or the key is wrong for every event, not this one: hold them all.
                    self.store.bump_attempt(tid)
                    log.error("Revenium refused the request (HTTP %s); holding the outbox", result.status)
                    counts["paused"] = 1
                    return counts
                else:
                    # Transient: this event waits its own backoff, under the same key and body,
                    # and the flush moves on to the next one.
                    delay = self._retry_delay(attempts)
                    self.store.schedule_retry(tid, now + delay, result.status, result.code)
                    log.warning("tool event %s: HTTP %s %s; retrying in %.0fs",
                                tid, result.status or "-", result.code, delay)
                    streak += 1
                    if result.status == 429 or streak >= self.config.outage_after_failures:
                        counts["paused"] = 1
                        return counts

    # -- file tailing -------------------------------------------------------
    # The input is followed through an open handle, like ``tail -F``. When the
    # collector rotates the file (renames it and starts a new one), the old
    # handle is read to its end before the bridge switches to the new file, so
    # the lines written just before rotation are not lost.

    def _read_lines(self) -> int:
        lines = 0
        offset = self.store.offset()
        self._fh.seek(offset)
        cap = self.config.max_line_bytes
        while True:
            line = self._fh.readline(cap + 1)
            if len(line) > cap:
                skipped = self._skip_to_newline(len(line))
                if skipped is None:
                    break  # the oversized line isn't finished yet
                offset += skipped
                log.warning("skipped an input line over %d bytes", cap)
                self.store.begin()
                self.store.set_offset(offset)
                self.store.commit()
                continue
            if not line or not line.endswith(b"\n"):
                break  # EOF, or a line still being written
            offset += len(line)
            if line.strip():
                self.ingest_line(line, offset)
                lines += 1
            else:
                self.store.begin()
                self.store.set_offset(offset)
                self.store.commit()
        return lines

    def _skip_to_newline(self, already: int) -> Optional[int]:
        """Read past the rest of an oversized line; its full length, or None if it has no end yet."""
        total = already
        while True:
            chunk = self._fh.readline(1024 * 1024)
            if not chunk:
                return None
            total += len(chunk)
            if chunk.endswith(b"\n"):
                return total

    def _open(self, path: str, fresh: bool) -> None:
        self._fh = open(path, "rb")
        st = os.fstat(self._fh.fileno())
        self._file_id = f"{st.st_dev}:{st.st_ino}"
        stored = self.store.file_id()
        if fresh or (stored and stored != self._file_id):
            if not fresh:
                log.warning("input file was replaced while the bridge was stopped; starting the new file from 0")
            self.store.set_position(self._file_id, 0)
        elif not stored:
            self.store.set_position(self._file_id, min(self.store.offset(), st.st_size))
        elif self.store.offset() > st.st_size:  # truncated in place
            log.info("input shrank below the stored offset; starting from 0")
            self.store.set_position(self._file_id, 0)

    def process_file(self, path: str) -> int:
        """Ingest every complete line after the stored position; returns lines read."""
        try:
            st = os.stat(path)
        except OSError:
            st = None
        if getattr(self, "_fh", None) is None:
            if st is None:
                return 0
            self._open(path, fresh=False)
        # Read what the open file holds. If the path has already moved on to a
        # new file, the open one is complete: drain it, then switch.
        lines = self._read_lines()
        if st is not None and f"{st.st_dev}:{st.st_ino}" != self._file_id:
            lines += self._read_lines()
            self._fh.close()
            log.info("input file rotated; following the new file")
            self._open(path, fresh=True)
            lines += self._read_lines()
        elif st is not None and st.st_size < self.store.offset():
            log.info("input truncated; starting from 0")
            self.store.set_position(self._file_id, 0)
            lines += self._read_lines()
        return lines

    def close(self) -> None:
        if getattr(self, "_fh", None) is not None:
            self._fh.close()
            self._fh = None
        self.store.close()

    def run(self, path: str, poll_seconds: float = 1.0, stop: Callable[[], bool] = lambda: False) -> None:
        """Follow ``path`` until ``stop()``.

        Sending backs off (to 5 minutes) only while Revenium looks unavailable
        or refuses the key. A single failing event is retried on its own
        schedule and doesn't slow the rest.
        """
        backoff, next_send = poll_seconds, 0.0
        while not stop():
            try:
                self.process_file(path)
                self.tick()
                if time.monotonic() >= next_send:
                    counts = self.flush()
                    if counts["paused"]:
                        next_send = time.monotonic() + backoff
                        backoff = min(backoff * 2, 300.0)
                    else:
                        backoff = poll_seconds
            except Exception:
                log.exception("bridge loop error; continuing")
            time.sleep(poll_seconds)
