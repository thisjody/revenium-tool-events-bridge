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

Sending is paced to ``Config.max_rps`` (Revenium allows 100 requests per
second per key on metering), and every body is validated locally first, so a
malformed event is dead-lettered without ever reaching Revenium.

One event can't hold up the rest. A rejected event (a 4xx resending can't fix)
goes to the dead-letter table. A transiently failing one (5xx, timeout, 408,
429, key in progress) is rescheduled with its own backoff and the flush moves on
to the next event; only a run of consecutive transient failures, a 429, a run of
consecutive 4xx rejections or an endpoint-wide refusal (3xx, 401/403/404)
pauses sending. A pause waits at least as long as Revenium's Retry-After.

The bridge fails open: a bad line is skipped, a send failure leaves the event
in the outbox, and nothing here raises into the process that produced the spans.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import stat
import time
from dataclasses import dataclass
from typing import Callable, FrozenSet, Optional, Protocol, Tuple

from .events import build_event, dynamic_tool_id, encode, invalid, is_tool_run, off_allow_list, tool_name
from .otlp import Span, iter_spans
from .sender import HALT, MAX_RETRY_AFTER, REJECTED, RETRY, SENT, SendResult
from .store import DYNAMIC_TOOL_ID, INVALID, OUTBOX_FULL, REJECTED_BY_REVENIUM, RETRY_WINDOW_SECONDS, Store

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
    # A flush hands back after this long, even with more due, so the input is
    # read again (a collector rotation is followed between slices, not missed
    # behind a long backlog) and a stop (SIGTERM) is noticed. The loop starts
    # the next slice at once.
    flush_seconds: float = 5.0
    # Per-event retry backoff after a transient failure: base * 2**attempts,
    # capped. Each event keeps its own schedule, so one failing event never
    # delays the others.
    retry_base_seconds: float = 1.0
    retry_max_seconds: float = 300.0
    # A transiently failing event is dead-lettered (reason
    # "retry_window_expired") this long after its first POST that could have
    # reached Revenium: Revenium deduplicates a resend under the same
    # Idempotency-Key for 24 hours from when it stores it, so retrying past
    # that could store a second event if an earlier attempt landed unseen.
    # 23 hours, an hour short of Revenium's 24, so a host clock stepped back
    # (NTP, a VM restore) or a slow last POST can't carry a resend past it.
    retry_window_seconds: float = RETRY_WINDOW_SECONDS
    # This many transient failures in a row looks like an outage, not a bad
    # event: stop this flush and let the caller back off.
    outage_after_failures: int = 5
    # This many 4xx rejections in a row pause the flush too. Revenium puts a
    # key that keeps getting 4xx into a cooldown (doubling, up to an hour),
    # which would also slow every completion metered under that key.
    pause_after_rejections: int = 5
    # Sends per second, at most. Revenium meters 100 requests per second per
    # key; lower this if an SDK meters completions under the same key. 0 = no limit.
    max_rps: float = 100.0
    # Tools never sent: ones already metered another way (@meter_tool or
    # meterTool on the same function, hermes-revenium's tool events), so they
    # aren't counted twice.
    skip_tools: FrozenSet[str] = frozenset()
    # Dead-letter rows kept; beyond this the oldest are forgotten (logged).
    max_dead_letter: int = 100_000
    # Longer input lines are skipped and logged. A collector export is far
    # smaller: an SDK exports at most 512 spans a batch by default, and a
    # stripped span is well under a kilobyte.
    max_line_bytes: int = 16 * 1024 * 1024
    # Span skeletons kept for attribution; beyond this the oldest are forgotten
    # (logged). A tool span whose agent span was forgotten waits out
    # max_wait_seconds and is sent without an agent.
    max_spans: int = 1_000_000
    # Ancestors walked looking for the owning invoke_agent span. A tool nested
    # deeper than this under its agent is sent without one.
    max_ancestors: int = 64
    # Keys of sent and dead-lettered events are remembered this long after they
    # leave the outbox, so a duplicate span arriving later isn't billed again.
    dedupe_seconds: float = 30 * 86400.0


_WAIT = object()
HARD_CEILING_FACTOR = 10  # uncapped passes still trim beyond max_outbox * this
# Bytes at the end of the last line read whose SHA-256 is kept to recognise the file at the stored
# offset. Most lines are shorter, so it covers the whole line, span ids and times included; the last
# 64 bytes of two exports are often the same. Bounded, so the check stays O(1) per read.
_TAIL = 64 * 1024


class Bridge:
    def __init__(
        self,
        store: Store,
        sender: Optional[Sender],
        config: Optional[Config] = None,
        clock: Callable[[], float] = time.time,
        pace_clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.store = store
        self.sender = sender
        self.config = config or Config()
        self.clock = clock
        self.pace_clock = pace_clock
        self._carry = None  # (streak, rejected_streak) handed from one slice of a pass to the next
        self.sleep = sleep
        self._next_slot = 0.0

    # -- attribution ------------------------------------------------------
    def _resolve(self, tool: Span):
        """(agent, job, org, product) for a tool span, or _WAIT if an ancestor is missing."""
        return self._walk(tool, waited=False)

    def _walk(self, tool: Span, waited: bool):
        """_resolve's walk; ``waited`` once the span's wait is over.

        Walks up to and including the nearest ``invoke_agent`` span, taking the
        first job, organization and product found on the way. The agent is the
        tool span's own agent name if it has one, else that ``invoke_agent``
        span's. A span that names its agent still waits for its ancestors, which
        may carry the job, organization and product; once its wait is over
        (``waited``), it keeps its name and what the walk found before the gap.
        """
        a, r = tool.attrs, tool.resource
        explicit = a.get("revenium.agent.name") or a.get("gen_ai.agent.name")
        job = a.get("revenium.job.id")
        org = a.get("revenium.organization.name")
        product = a.get("revenium.product.name")
        agent = explicit
        cur, seen = tool.parent_span_id, set()
        while cur and cur not in seen and len(seen) < self.config.max_ancestors:
            seen.add(cur)
            row = self.store.get_span(tool.trace_id, cur)
            if row is None:
                if explicit and waited:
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
            if tool_name(tool) in self.config.skip_tools:
                self.store.drop_pending(tool)  # metered elsewhere; sending it would count it twice
                continue
            resolved = self._resolve(tool)
            if resolved is _WAIT:
                if not final and now - first_seen < self.config.max_wait_seconds:
                    continue
                log.info("tool span %s: an ancestor span never arrived; sending with what is known", tool.span_id)
                resolved = self._walk(tool, waited=True)
                if resolved is _WAIT:
                    resolved = self._fallback(tool)
            agent, job, org, product = resolved
            try:
                event = build_event(tool, agent=agent, job_id=job, organization=org, product=product)
            except Exception as e:  # e.g. an out-of-range timestamp: drop this span, not the loop
                log.warning("tool span %s: cannot build an event (%s); dropped", tool.span_id, type(e).__name__)
                event = None
            if event is not None:
                tid = event["transactionId"]
                self.store.enqueue(tid, encode(event), now)
                if dynamic_tool_id(event["toolId"]):
                    # Every new toolId becomes a $0 tool in Revenium's registry; one carrying a
                    # per-call value would add one per call. Keep it out of the send path.
                    log.error("tool event %s dead-lettered: its toolId looks per-call (%s)", tid, DYNAMIC_TOOL_ID)
                    self.store.set_aside(tid, DYNAMIC_TOOL_ID, now)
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
                elif span.operation == "execute_tool":
                    log.info("execute_tool span %s names no usable tool; not sent", span.span_id)
            self._release_pending(now, trace_ids={s.trace_id for s in spans})
            self.store.set_offset(end_offset)
            self.store.set_tail(line[-_TAIL:])
            self.store.commit()
        except Exception:
            self.store.rollback()
            raise

    def tick(self, cap: bool = True) -> int:
        """Housekeeping with no new input: time out waits, prune, trim.

        Returns how many unsent events the outbox cap dead-lettered (reason ``outbox_full``).
        ``cap=False`` leaves the cap for later: ``tail`` applies it only after a pass that
        couldn't send, so a large backlog read in one poll isn't dead-lettered while
        Revenium is healthy.
        """
        self._no_open_transaction("housekeeping")
        now = self.clock()
        self.store.begin()
        try:
            self._release_pending(now, expired_only=True)
            self.store.prune_spans(now - self.config.span_ttl_seconds)
            self.store.prune_outbox(now - self.config.span_ttl_seconds)
            self.store.prune_done(now - self.config.dedupe_seconds)
            expired = self.store.expire_retries(now - self.config.retry_window_seconds, now)
            # Uncapped (Revenium healthy, a backlog draining) the outbox may still not grow
            # past a hard ceiling: degraded sending or input faster than one bridge can send
            # would otherwise grow it without bound.
            limit = self.config.max_outbox if cap else self.config.max_outbox * HARD_CEILING_FACTOR
            dropped = self.store.trim_outbox(limit, now)
            forgotten = self.store.trim_dead_letter(self.config.max_dead_letter)
            spans_forgotten = self.store.trim_spans(self.config.max_spans)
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
        if spans_forgotten:
            log.warning("span table full: forgot the %d oldest span skeletons", spans_forgotten)
        return dropped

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

    def _pace(self) -> None:
        """Wait for the next send slot, so sends stay under ``max_rps``."""
        if self.config.max_rps <= 0:
            return
        now = self.pace_clock()
        if self._next_slot > now:
            self.sleep(self._next_slot - now)
            now = self._next_slot
        self._next_slot = now + 1.0 / self.config.max_rps

    def flush(self, stop: Callable[[], bool] = lambda: False) -> dict:
        """Send the events that are due. Never raises.

        Returns counts by outcome, plus ``paused`` (1 when sending stopped
        early because Revenium looks unavailable, refused the key or keeps
        rejecting events, so the caller should back off; 0 otherwise),
        ``retry_after`` (the longest wait Revenium asked for, in seconds) and
        ``invalid`` (events dead-lettered by local validation, never sent) and
        ``more`` (1 when it handed back after ``flush_seconds`` or a ``stop()``
        with events still due, so the caller reads input and comes back).

        Delivery order doesn't matter. Each tool event stands alone: it carries
        its own transactionId, timestamp, agent and trace, and no event
        refers to another, so Revenium's result is the same in any order. That
        is what lets a failing event step aside while the ones behind it go out.
        """
        counts = {SENT: 0, RETRY: 0, REJECTED: 0, HALT: 0, "paused": 0, "retry_after": 0.0, "invalid": 0,
                  "more": 0}
        if self.sender is None:
            return counts
        self._no_open_transaction("send")
        now = self.clock()
        # The retry window holds in every mode, `once` included, not only in tick().
        expired = self.store.expire_retries(now - self.config.retry_window_seconds, now)
        if expired:
            log.error("%d tool events still failing after the retry window; dead-lettered", expired)
        # Failure streaks carry across slices of one pass: a slice cut short by its
        # budget is not a fresh start, or slow failures (a 10 s timeout each) would
        # never add up to the outage pause.
        streak, rejected_streak = self._carry or (0, 0)
        self._carry = None
        started, handled = self.pace_clock(), 0
        while True:
            batch = self.store.ready(self.config.flush_batch, now)
            if not batch:
                return counts
            for tid, body, attempts in batch:
                # At least one event per slice, so a zero budget still makes progress.
                if stop() or (handled and self.pace_clock() - started >= self.config.flush_seconds):
                    counts["more"] = 1
                    self._carry = (streak, rejected_streak)
                    return counts
                handled += 1
                try:
                    parsed = json.loads(body)
                    why = invalid(parsed) or off_allow_list(parsed)
                except (ValueError, RecursionError):
                    why = "not JSON"
                if why is None and tid != parsed.get("transactionId"):
                    why = "Idempotency-Key is not the transactionId"
                if why is not None:
                    log.error("tool event %s dead-lettered before sending: %s", tid, why)
                    self.store.set_aside(tid, INVALID, self.clock())
                    counts["invalid"] += 1
                    continue
                self._pace()
                # The window was checked at the start of the flush, but pacing and slow answers
                # can run a long flush past this event's window since then. Check it again.
                t = self.clock()
                if self.store.expire_one(tid, t - self.config.retry_window_seconds, t):
                    log.error("tool event %s still failing after the retry window; dead-lettered", tid)
                    continue
                # Committed before the POST: if the process dies after Revenium stores the
                # event, the retry window still covers it on restart.
                marked = self.store.mark_attempted(tid, now)
                try:
                    result = self.sender.send(tid, body)
                except Exception as e:  # a custom sender misbehaving: fail open
                    log.warning("tool event %s: sender raised %s", tid, type(e).__name__)
                    result = SendResult(RETRY)
                if result.outcome not in (SENT, RETRY, REJECTED, HALT):  # a custom sender's own value
                    log.warning("tool event %s: unknown send outcome; retrying", tid)
                    result = SendResult(RETRY, result.status, result.code)
                counts[result.outcome] += 1
                retry_after = min(max(float(getattr(result, "retry_after", 0) or 0), 0.0), MAX_RETRY_AFTER)
                counts["retry_after"] = max(counts["retry_after"], retry_after)
                if result.outcome == SENT:
                    self.store.mark_sent(tid, result.status)
                    streak = rejected_streak = 0
                elif result.outcome == REJECTED:
                    # Resending the same body can't succeed. Set it aside for an operator.
                    log.error("tool event %s dead-lettered: HTTP %s %s", tid, result.status, result.code)
                    # Not this event's first POST (``marked`` false): an earlier one may be stored, and
                    # the row keeps its first attempt so requeue still refuses it past the window.
                    self.store.dead_letter(tid, result.status, result.code, REJECTED_BY_REVENIUM, self.clock(),
                                           first_post=marked)
                    streak = 0
                    rejected_streak += 1
                    if rejected_streak >= self.config.pause_after_rejections:
                        # Sustained 4xx puts the key into Revenium's error-pattern cooldown. Stop and back off.
                        log.error("%d tool events rejected in a row; pausing sending", rejected_streak)
                        counts["paused"] = 1
                        return counts
                elif result.outcome == HALT:
                    # The endpoint or the key is wrong for every event, not this one: hold them all.
                    # Nothing was stored, so this POST doesn't start the retry window and doesn't
                    # count as an attempt: a requeue later must not take it for one that may have landed.
                    if marked:
                        self.store.unmark_attempted(tid)
                    log.error("Revenium refused the request (HTTP %s); holding the outbox", result.status)
                    counts["paused"] = 1
                    return counts
                else:
                    # Transient: this event waits its own backoff, under the same key and body,
                    # and the flush moves on to the next one.
                    delay = max(self._retry_delay(attempts), retry_after)
                    # From now, not from when the pass started: a later slice must not find it due at once.
                    self.store.schedule_retry(tid, self.clock() + delay, result.status, result.code)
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
                # A line that already ends here is skipped whole; reading on would swallow the next one.
                skipped = len(line) if line.endswith(b"\n") else self._skip_to_newline(len(line))
                if skipped is None:
                    break  # the oversized line isn't finished yet
                offset += skipped
                log.warning("skipped an input line over %d bytes", cap)
                self._save_position(offset, b"")
                continue
            if not line or not line.endswith(b"\n"):
                break  # EOF, or a line still being written
            offset += len(line)
            if line.strip():
                self.ingest_line(line, offset)
                lines += 1
            else:
                self._save_position(offset, line[-_TAIL:])
        return lines

    def _save_position(self, offset: int, tail: bytes) -> None:
        self.store.begin()
        try:
            self.store.set_offset(offset)
            self.store.set_tail(tail)
            self.store.commit()
        except Exception:
            self.store.rollback()  # never leave a transaction open for the next writer
            raise

    def _no_open_transaction(self, where: str) -> None:
        """Backstop: a transaction left open by a failed write would swallow every later
        write (sent marks, attempt marks) without reaching disk, so a restart would resend."""
        if self.store.db.in_transaction:
            log.error("%s: a database transaction was left open by an earlier failure; rolling it back", where)
            self.store.rollback()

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
        # O_NONBLOCK so a FIFO is refused here instead of blocking the open; it
        # changes nothing for a regular file. A FIFO, a device or a socket is
        # refused: the bridge seeks by offset and tells rotation by inode.
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            os.close(fd)
            self._fh = None
            raise OSError(f"input is not a regular file: {path}")
        os.set_blocking(fd, True)
        self._fh = os.fdopen(fd, "rb")
        self._file_id = f"{st.st_dev}:{st.st_ino}"
        stored = self.store.file_id()
        if fresh or (stored and stored != self._file_id):
            if not fresh:
                log.warning("input file was replaced while the bridge was stopped; starting the new file from 0")
            self.store.set_position(self._file_id, 0)
        elif not stored:
            self.store.set_position(self._file_id, min(self.store.offset(), st.st_size))
        elif self._truncated():  # truncated in place
            log.info("input was truncated below the stored offset; starting from 0")
            self.store.set_position(self._file_id, 0)

    def _truncated(self) -> bool:
        """The open file no longer holds what was read up to the stored offset.

        Judged on the open handle. A size below the offset is a truncation; so is a
        size at or past it whose bytes just before the offset don't match the
        fingerprint of the last ones read: the file was truncated and written again
        before this poll.
        """
        offset = self.store.offset()
        if os.fstat(self._fh.fileno()).st_size < offset:
            return True
        n, digest = self.store.tail()
        if not offset or not n or n > offset:
            return False
        self._fh.seek(offset - n)
        return hashlib.sha256(self._fh.read(n)).hexdigest() != digest

    def process_file(self, path: str) -> int:
        """Ingest every complete line after the stored position; returns lines read."""
        try:
            st = os.stat(path)
        except OSError:
            st = None
        if getattr(self, "_fh", None) is None:
            if st is None:
                return 0
            # After a rotation whose reopen failed, the new file is known to be new: no
            # "replaced while stopped" warning, same result (it is read from 0).
            self._open(path, fresh=getattr(self, "_reopen_after_rotation", False))
            self._reopen_after_rotation = False
        # Truncation is judged on the open handle before reading. Comparing a size
        # taken before the read with the offset after it would mistake an append
        # during the read for a truncation and re-read the whole file.
        if self._truncated():
            log.info("input truncated; starting from 0")
            self.store.set_position(self._file_id, 0)
        # Read what the open file holds. If the path has already moved on to a
        # new file, the open one is complete: drain it, then switch.
        lines = self._read_lines()
        if st is not None and f"{st.st_dev}:{st.st_ino}" != self._file_id:
            lines += self._read_lines()
            self._fh.close()
            # Forget the closed handle first: if opening the new file fails, the next
            # poll opens it again instead of reading a closed file forever.
            self._fh = None
            self._reopen_after_rotation = True
            log.info("input file rotated; following the new file")
            self._open(path, fresh=True)
            self._reopen_after_rotation = False
            lines += self._read_lines()
        return lines

    def close(self) -> None:
        if getattr(self, "_fh", None) is not None:
            self._fh.close()
            self._fh = None
        close_sender = getattr(self.sender, "close", None)
        if callable(close_sender):
            close_sender()
        self.store.close()

    def run(self, path: str, poll_seconds: float = 1.0, stop: Callable[[], bool] = lambda: False) -> None:
        """Follow ``path`` until ``stop()``.

        Sending backs off (to 5 minutes, or longer when Revenium's Retry-After
        says so) only while Revenium looks unavailable, refuses the key or
        keeps rejecting events. A single failing event is retried on its own
        schedule and doesn't slow the rest.
        """
        backoff, next_send = poll_seconds, 0.0
        while not stop():
            # Reading the input and sending are separate: a failing read (a file that
            # can't be opened right now) must not stop the outbox from going out.
            try:
                self.process_file(path)
            except Exception:
                log.exception("bridge loop error reading input; continuing")
            try:
                self.tick(cap=False)  # housekeeping runs even while the input can't be read
            except Exception:
                log.exception("bridge loop error in housekeeping; continuing")
            try:
                if self.pace_clock() >= next_send:
                    counts = self.flush(stop)
                    if counts["paused"]:
                        # Revenium isn't taking events: now the outbox cap applies.
                        self.tick()
                        next_send = self.pace_clock() + max(backoff, counts.get("retry_after", 0.0))
                        backoff = min(backoff * 2, 300.0)
                    else:
                        # A slice cut short by its budget keeps the backoff unless something got
                        # through: slow failures must still grow it toward 300 s.
                        if counts[SENT] or not counts["more"]:
                            backoff = poll_seconds
                        if counts["more"]:
                            continue  # read input, then the next slice of the backlog, without the poll sleep
            except Exception:
                log.exception("bridge loop error sending; continuing")
            self.sleep(poll_seconds)
