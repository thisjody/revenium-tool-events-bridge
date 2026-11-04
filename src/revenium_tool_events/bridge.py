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
from .store import Store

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
    # Ready events kept while Revenium is unreachable; the oldest go first.
    max_outbox: int = 100_000
    flush_batch: int = 500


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
        """(agent, job, org, product) for a tool span, or _WAIT if an ancestor is missing."""
        a, r = tool.attrs, tool.resource
        explicit = a.get("revenium.agent.name") or a.get("gen_ai.agent.name")
        job = a.get("revenium.job.id")
        org = a.get("revenium.organization.name")
        product = a.get("revenium.product.name")
        agent = explicit
        cur, seen = tool.parent_span_id, set()
        while cur and cur not in seen and agent is None:
            seen.add(cur)
            row = self.store.get_span(tool.trace_id, cur)
            if row is None:
                return _WAIT
            parent, op, p_agent, p_job, p_org, p_product = row
            job, org, product = job or p_job, org or p_org, product or p_product
            if op == "invoke_agent":
                agent = p_agent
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

    def _release_pending(self, now: float, final: bool = False) -> None:
        for tool, first_seen in list(self.store.pending()):
            resolved = self._resolve(tool)
            if resolved is _WAIT:
                if not final and now - first_seen < self.config.max_wait_seconds:
                    continue
                log.info("tool span %s: agent span never arrived; sending unattributed", tool.span_id)
                resolved = self._fallback(tool)
            agent, job, org, product = resolved
            event = build_event(tool, agent=agent, job_id=job, organization=org, product=product)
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
            except ValueError:
                log.warning("skipping a line that is not JSON (offset %d)", end_offset)
                request = None
            if isinstance(request, dict):
                for span in iter_spans(request):
                    self.store.add_span(span, now)
                    if is_tool_run(span):
                        self.store.add_pending(span, now)
            self._release_pending(now)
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
            self._release_pending(now)
            self.store.prune_spans(now - self.config.span_ttl_seconds)
            dropped = self.store.trim_outbox(self.config.max_outbox)
            self.store.commit()
        except Exception:
            self.store.rollback()
            raise
        if dropped:
            log.warning("outbox full: dropped %d oldest unsent tool events", dropped)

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
    def flush(self) -> dict:
        """Send ready events. Never raises; returns counts by outcome."""
        counts = {SENT: 0, RETRY: 0, REJECTED: 0, HALT: 0}
        if self.sender is None:
            return counts
        while True:
            batch = self.store.ready(self.config.flush_batch)
            if not batch:
                return counts
            for tid, body in batch:
                try:
                    result = self.sender.send(tid, body)
                except Exception as e:  # a custom sender misbehaving: fail open
                    log.warning("tool event %s: sender raised %s", tid, type(e).__name__)
                    result = SendResult(RETRY)
                counts[result.outcome] += 1
                if result.outcome == SENT:
                    self.store.mark(tid, "sent")
                elif result.outcome == REJECTED:
                    log.error("tool event %s rejected: HTTP %s %s", tid, result.status, result.code)
                    self.store.mark(tid, "rejected")
                else:
                    self.store.bump_attempt(tid)
                    if result.outcome == HALT:
                        log.error("Revenium refused the API key (HTTP %s); holding the outbox", result.status)
                    return counts

    # -- file tailing -------------------------------------------------------
    def process_file(self, path: str) -> int:
        """Ingest every complete line after the stored offset; returns lines read."""
        try:
            size = os.path.getsize(path)
        except OSError:
            return 0
        offset = self.store.offset()
        if offset > size:  # truncated or rotated
            log.info("input shrank (size %d < offset %d); starting from 0", size, offset)
            offset = 0
        lines = 0
        with open(path, "rb") as f:
            f.seek(offset)
            while True:
                line = f.readline()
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

    def run(self, path: str, poll_seconds: float = 1.0, stop: Callable[[], bool] = lambda: False) -> None:
        self.flush()  # anything left from before a restart
        while not stop():
            try:
                self.process_file(path)
                self.tick()
                self.flush()
            except Exception:
                log.exception("bridge loop error; continuing")
            time.sleep(poll_seconds)
