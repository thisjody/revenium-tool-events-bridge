"""Durable bridge state in one SQLite file.

Tables:
  spans    a skeleton of every span seen (ids, parent, operation, agent and job
           names). No content: the span parser never reads any.
  pending  tool spans waiting for their owning agent span to arrive.
  outbox   finished tool events, keyed by transactionId, with a state
           ('ready', 'sent' or 'dead'), for a transient failure when the next
           attempt is due, and when the first POST that could have reached
           Revenium was made (the start of the event's retry window).
  dead_letter
           events that will not be sent without an operator: rejected by
           Revenium, still failing after the retry window, or dropped from a
           full outbox. One row per event key with its HTTP status, error code
           and reason. The body (the event itself, content-free) is kept so
           ``revenium-tool-events dead-letter --requeue`` can send it again.
  done     the keys of sent and dead-lettered events pruned from the outbox,
           kept 30 days so a late duplicate span isn't queued, and billed, again.
  meta     the input file id, offset, and a fingerprint (length and SHA-256) of the
           last bytes read before the offset.

Everything one input line changes is written in a single transaction together
with the new offset, so a crash replays the line or doesn't, never half of it.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from dataclasses import asdict
from typing import Iterable, List, Optional, Tuple

from .otlp import Span

_SCHEMA = """
CREATE TABLE IF NOT EXISTS spans (
  trace_id TEXT NOT NULL, span_id TEXT NOT NULL, parent_span_id TEXT NOT NULL,
  operation TEXT NOT NULL, agent TEXT, job_id TEXT, organization TEXT, product TEXT,
  seen_at REAL NOT NULL,
  PRIMARY KEY (trace_id, span_id)
);
CREATE TABLE IF NOT EXISTS pending (
  trace_id TEXT NOT NULL, span_id TEXT NOT NULL, span_json TEXT NOT NULL,
  first_seen REAL NOT NULL,
  PRIMARY KEY (trace_id, span_id)
);
CREATE TABLE IF NOT EXISTS outbox (
  transaction_id TEXT PRIMARY KEY, body TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'ready', attempts INTEGER NOT NULL DEFAULT 0,
  created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS dead_letter (
  transaction_id TEXT PRIMARY KEY, body TEXT NOT NULL,
  status INTEGER NOT NULL, code TEXT NOT NULL, reason TEXT NOT NULL,
  attempts INTEGER NOT NULL, created REAL NOT NULL, dead_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS done (transaction_id TEXT PRIMARY KEY, created REAL NOT NULL);
"""

# Columns added after 0.1.0; an older state file gets them on open.
_OUTBOX_COLUMNS = {
    "next_attempt": "REAL NOT NULL DEFAULT 0",  # wall-clock time a retry is due; 0 = now
    "last_status": "INTEGER NOT NULL DEFAULT 0",
    "last_code": "TEXT NOT NULL DEFAULT ''",
    # When the first POST that could have reached Revenium was made: its 24-hour
    # idempotency window, and so the bridge's retry window, starts there. 0 = none
    # recorded, either never attempted (next_attempt is 0 too) or attempted under a
    # version that didn't record it; _WINDOW_START (and requeue) then fall back to `created`.
    "first_attempt": "REAL NOT NULL DEFAULT 0",
}
# Added with first_attempt: a dead-lettered event keeps its window for requeue.
_DEAD_LETTER_COLUMNS = {
    "first_attempt": "REAL NOT NULL DEFAULT 0",
}

# The start of an event's retry window. A row with no first attempt recorded uses
# `created`, which is never later than its first POST: an older state file keeps the
# old, earlier expiry, never "never expires".
_WINDOW_START = "(CASE WHEN first_attempt > 0 THEN first_attempt ELSE created END)"

_INDEXES = """
CREATE INDEX IF NOT EXISTS outbox_due ON outbox(state, next_attempt, created);
CREATE INDEX IF NOT EXISTS pending_age ON pending(first_seen);
CREATE INDEX IF NOT EXISTS spans_age ON spans(seen_at);
DROP INDEX IF EXISTS outbox_ready;
"""

# Dead-letter reasons.
REJECTED_BY_REVENIUM = "rejected"            # a 4xx that resending can't fix
RETRY_WINDOW_EXPIRED = "retry_window_expired"  # transient failures past the retry window
OUTBOX_FULL = "outbox_full"                  # dropped to keep the outbox bounded
INVALID = "invalid"                          # failed local validation; never sent
DYNAMIC_TOOL_ID = "dynamic_tool_id"          # toolId looks per-call; never sent (requeue sends it as is)

# Revenium deduplicates a resend under the same Idempotency-Key for 24 hours. The bridge
# judges that window on the host clock, so it works to 23: a host clock stepped back up
# to an hour (NTP, a VM restore), or a slow last POST, still lands inside Revenium's 24.
# Config.retry_window_seconds defaults to this; expiry, requeue's refusal and requeue's
# fresh-window decision all use the same value.
RETRY_WINDOW_SECONDS = 23 * 3600.0

# Statuses after which an earlier POST may have been stored even though the bridge
# didn't see a 2xx: no answer (0), a timeout or overload answer, a key still in
# progress (409 on a key Revenium is still storing; any other 409 is a rejection),
# or an interim 1xx with no final answer read.
_MAYBE_LANDED = (0, 408, 409, 425, 429)


class Store:
    def __init__(self, path: str) -> None:
        # Created owner-only, and never through a symlink. SQLite gives the -wal and
        # -shm files the same mode as this one.
        os.close(os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600))
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript(_SCHEMA)
        have = {r[1] for r in self.db.execute("PRAGMA table_info(outbox)")}
        missing = [name for name in _OUTBOX_COLUMNS if name not in have]
        if missing:
            self.begin()
            try:
                for name in missing:
                    self.db.execute(f"ALTER TABLE outbox ADD COLUMN {name} {_OUTBOX_COLUMNS[name]}")
                if "next_attempt" in missing:
                    # A 0.1.0 file: 0.1.0 counted a failed POST by bumping `attempts` on a 'ready' row.
                    # Such a row was POSTed and may be stored: flag it attempted (next_attempt > 0), with
                    # no first attempt recorded, so its window runs from `created`, never from now.
                    self.db.execute("UPDATE outbox SET next_attempt=MAX(created, 1) WHERE state='ready' AND attempts > 0")
                self.commit()
            except Exception:
                self.rollback()
                raise
        have = {r[1] for r in self.db.execute("PRAGMA table_info(dead_letter)")}
        for name, decl in _DEAD_LETTER_COLUMNS.items():
            if name not in have:
                self.db.execute(f"ALTER TABLE dead_letter ADD COLUMN {name} {decl}")
        self.db.executescript(_INDEXES)
        # 0.1.0 parked refused events in the outbox as 'rejected' or 'dropped'.
        # Give them to the dead-letter table so they stay visible and requeueable. A 'rejected'
        # row with more than one attempt failed a POST before its 4xx, and that POST may be
        # stored: it gets `created` as its first attempt, so requeue's refusal applies to it.
        for old_state, reason in (("rejected", REJECTED_BY_REVENIUM), ("dropped", OUTBOX_FULL)):
            self.begin()
            try:
                self.db.execute(
                    "INSERT OR IGNORE INTO dead_letter(transaction_id, body, status, code, reason, attempts, "
                    "created, dead_at, first_attempt) SELECT transaction_id, body, 0, '', ?, attempts, created, "
                    "created, CASE WHEN state='rejected' AND attempts > 1 THEN created ELSE 0 END "
                    "FROM outbox WHERE state=?",
                    (reason, old_state),
                )
                self.db.execute("UPDATE outbox SET state='dead' WHERE state=?", (old_state,))
                self.commit()
            except Exception:
                self.rollback()
                raise

    def close(self) -> None:
        self.db.close()

    # -- transactions -----------------------------------------------------
    def begin(self) -> None:
        self.db.execute("BEGIN IMMEDIATE")

    def commit(self) -> None:
        self.db.execute("COMMIT")

    def rollback(self) -> None:
        self.db.execute("ROLLBACK")

    # -- offset -----------------------------------------------------------
    def offset(self) -> int:
        row = self.db.execute("SELECT value FROM meta WHERE key='offset'").fetchone()
        return int(row[0]) if row else 0

    def set_offset(self, offset: int) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('offset', ?)", (str(offset),))

    def set_tail(self, tail: bytes) -> None:
        """Fingerprint the last bytes read before the offset (their length and SHA-256), so a
        truncation the file has already regrown past is still told from an append. Empty: don't check."""
        value = f"{len(tail)}:{hashlib.sha256(tail).hexdigest()}" if tail else ""
        self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('tail_sha256', ?)", (value,))
        self.db.execute("DELETE FROM meta WHERE key='tail'")

    def tail(self) -> Tuple[int, str]:
        """(length, SHA-256 hex) of the last bytes read before the offset; (0, '') when none."""
        row = self.db.execute("SELECT value FROM meta WHERE key='tail_sha256'").fetchone()
        if row and row[0]:
            n, digest = row[0].split(":", 1)
            return int(n), digest
        # A state file from before the fingerprint was a hash keeps the raw bytes.
        row = self.db.execute("SELECT value FROM meta WHERE key='tail'").fetchone()
        raw = bytes.fromhex(row[0]) if row else b""
        return (len(raw), hashlib.sha256(raw).hexdigest()) if raw else (0, "")

    def file_id(self) -> str:
        row = self.db.execute("SELECT value FROM meta WHERE key='file_id'").fetchone()
        return row[0] if row else ""

    def set_position(self, file_id: str, offset: int) -> None:
        """Switch to a new input file (rotation) at ``offset``, in one transaction."""
        self.begin()
        try:
            self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('file_id', ?)", (file_id,))
            self.set_offset(offset)
            self.set_tail(b"")
            self.commit()
        except Exception:
            self.rollback()
            raise

    # -- spans ------------------------------------------------------------
    def add_span(self, span: Span, now: float) -> None:
        a = span.attrs
        self.db.execute(
            "INSERT OR IGNORE INTO spans VALUES (?,?,?,?,?,?,?,?,?)",
            (
                span.trace_id, span.span_id, span.parent_span_id, span.operation,
                a.get("revenium.agent.name") or a.get("gen_ai.agent.name"),
                a.get("revenium.job.id"),
                a.get("revenium.organization.name"),
                a.get("revenium.product.name"),
                now,
            ),
        )

    def get_span(self, trace_id: str, span_id: str) -> Optional[Tuple]:
        return self.db.execute(
            "SELECT parent_span_id, operation, agent, job_id, organization, product "
            "FROM spans WHERE trace_id=? AND span_id=?",
            (trace_id, span_id),
        ).fetchone()

    def prune_spans(self, older_than: float) -> None:
        self.db.execute("DELETE FROM spans WHERE seen_at < ?", (older_than,))

    def trim_spans(self, max_rows: int) -> int:
        """Forget the oldest span skeletons beyond ``max_rows``; returns how many."""
        n = self.db.execute("SELECT COUNT(*) FROM spans").fetchone()[0]
        excess = n - max_rows
        if excess <= 0:
            return 0
        self.db.execute(
            "DELETE FROM spans WHERE rowid IN (SELECT rowid FROM spans ORDER BY seen_at, rowid LIMIT ?)", (excess,))
        return excess

    # -- pending tool spans -------------------------------------------------
    def add_pending(self, span: Span, now: float) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO pending VALUES (?,?,?,?)",
            (span.trace_id, span.span_id, json.dumps(asdict(span)), now),
        )

    def pending(self, trace_ids: Optional[Iterable[str]] = None,
                seen_before: Optional[float] = None) -> List[Tuple[Span, float]]:
        """Pending tool spans: all of them, those in ``trace_ids``, or those first seen before ``seen_before``.

        A pending span can only resolve when a span of its own trace arrives,
        so ingest looks only at the traces in the new line, and housekeeping
        only at spans whose wait is over. Neither rescans the whole table.
        """
        if trace_ids is not None:
            rows: List[Tuple[str, float]] = []
            for trace_id in sorted(set(trace_ids)):
                rows += self.db.execute(
                    "SELECT span_json, first_seen FROM pending WHERE trace_id=? ORDER BY first_seen", (trace_id,)
                ).fetchall()
        elif seen_before is not None:
            rows = self.db.execute(
                "SELECT span_json, first_seen FROM pending WHERE first_seen <= ? ORDER BY first_seen", (seen_before,)
            ).fetchall()
        else:
            rows = self.db.execute("SELECT span_json, first_seen FROM pending ORDER BY first_seen").fetchall()
        return [(Span(**json.loads(span_json)), first_seen) for span_json, first_seen in rows]

    def drop_pending(self, span: Span) -> None:
        self.db.execute("DELETE FROM pending WHERE trace_id=? AND span_id=?", (span.trace_id, span.span_id))

    # -- outbox -----------------------------------------------------------
    def enqueue(self, transaction_id: str, body: str, now: float) -> None:
        # A key already sent or dead-lettered and pruned from the outbox is not queued again:
        # past Revenium's 24 hours, a resend of a duplicate span would bill it twice.
        self.db.execute(
            "INSERT OR IGNORE INTO outbox(transaction_id, body, created) "
            "SELECT ?,?,? WHERE NOT EXISTS (SELECT 1 FROM done WHERE transaction_id=?)",
            (transaction_id, body, now, transaction_id),
        )

    def ready(self, limit: int, now: float) -> List[Tuple[str, str, int]]:
        """Events due for a send: (transactionId, body, attempts so far), soonest first."""
        return self.db.execute(
            "SELECT transaction_id, body, attempts FROM outbox WHERE state='ready' AND next_attempt <= ? "
            "ORDER BY next_attempt, created, rowid LIMIT ?",
            (now, limit),
        ).fetchall()

    def mark_sent(self, transaction_id: str, status: int) -> None:
        self.db.execute(
            "UPDATE outbox SET state='sent', attempts=attempts+1, last_status=?, last_code='' WHERE transaction_id=?",
            (status, transaction_id),
        )

    def schedule_retry(self, transaction_id: str, due: float, status: int, code: str) -> None:
        """A transient failure: try this event again at ``due``. Other events go on being sent."""
        self.db.execute(
            "UPDATE outbox SET attempts=attempts+1, next_attempt=?, last_status=?, last_code=? WHERE transaction_id=?",
            (due, status, code, transaction_id),
        )

    def mark_attempted(self, transaction_id: str, now: float) -> bool:
        """Before a POST: flag the event as tried (next_attempt > 0) so expire_retries covers it,
        and record ``now`` as its first attempt, the start of its retry window.

        One statement, committed before the POST, so a crash after Revenium stores the event
        leaves both set. Only the first attempt sets them (next_attempt is 0 until then, and
        first_attempt is 0 whenever next_attempt is). True when this call set the flag, so
        ``unmark_attempted`` can take it back.
        """
        return self.db.execute(
            "UPDATE outbox SET next_attempt=?, first_attempt=? WHERE transaction_id=? AND next_attempt=0",
            (now, now, transaction_id),
        ).rowcount == 1

    def unmark_attempted(self, transaction_id: str) -> None:
        """After an endpoint-wide refusal (3xx, 401, 403, 404): nothing was stored, so the POST doesn't
        count and doesn't start the retry window."""
        self.db.execute("UPDATE outbox SET next_attempt=0, first_attempt=0 WHERE transaction_id=?",
                        (transaction_id,))

    def dead_letter(self, transaction_id: str, status: int, code: str, reason: str, now: float,
                    first_post: bool = False) -> None:
        """Move one event, just refused by Revenium, out of the send path into the dead-letter table.

        ``first_post``: the refused POST was the event's first since its window started, so
        nothing earlier can be stored and the row keeps no first attempt. Otherwise an earlier
        attempt (a timeout, a 5xx, a POST cut off by a crash) may have reached Revenium: the row
        keeps its first attempt (``created`` when none was recorded), and with it requeue's
        refusal past the window.
        """
        self._move_to_dead_letter("transaction_id=?", (transaction_id,), status, code, reason, now, attempted=1,
                                  keep_first_attempt=not first_post)

    def set_aside(self, transaction_id: str, reason: str, now: float) -> None:
        """Dead-letter one ready event that was never sent (status 0, attempts unchanged)."""
        self._move_to_dead_letter("transaction_id=?", (transaction_id,), 0, "", reason, now)

    def _move_to_dead_letter(self, where: str, args: tuple, status, code, reason: str, now: float,
                             attempted: int = 0, keep_first_attempt: bool = True) -> int:
        """Dead-letter every ready event matching ``where``, in one transaction; returns how many.

        ``status`` and ``code`` are values, or None to keep each event's last
        recorded failure.
        """
        own = not self.db.in_transaction
        if own:
            self.begin()
        try:
            self.db.execute(
                "INSERT OR REPLACE INTO dead_letter(transaction_id, body, status, code, reason, attempts, "
                "created, dead_at, first_attempt) "
                "SELECT transaction_id, body, COALESCE(?, last_status), COALESCE(?, last_code), ?, "
                # A POST cut off by a crash left next_attempt set but attempts at 0. It may have
                # landed, so it counts as an attempt, or requeue would treat the event as never sent.
                # An event attempted with no first attempt recorded (0.1.0, or a version before
                # first_attempt) dates its window from `created`, as requeue would.
                f"MAX(attempts + ?, next_attempt > 0), created, ?, CASE WHEN ? THEN (CASE WHEN first_attempt > 0 "
                f"THEN first_attempt WHEN next_attempt > 0 THEN created ELSE 0 END) ELSE 0 END "
                f"FROM outbox WHERE state='ready' AND ({where})",
                (status, code, reason, attempted, now, int(keep_first_attempt)) + args,
            )
            n = self.db.execute(
                f"UPDATE outbox SET state='dead', attempts=attempts + ? WHERE state='ready' AND ({where})",
                (attempted,) + args,
            ).rowcount
            if own:
                self.commit()
            return n
        except Exception:
            if own:
                self.rollback()
            raise

    def expire_retries(self, started_before: float, now: float) -> int:
        """Dead-letter events still failing transiently after the retry window, which starts at
        an event's first POST that could have reached Revenium (see ``_WINDOW_START``)."""
        return self._move_to_dead_letter(
            f"next_attempt > 0 AND {_WINDOW_START} < ?", (started_before,), None, None, RETRY_WINDOW_EXPIRED, now
        )

    def expire_one(self, transaction_id: str, started_before: float, now: float) -> int:
        """expire_retries for one event, checked again right before its POST: a long flush
        can outlast an event's window after the check at its start."""
        return self._move_to_dead_letter(
            f"transaction_id=? AND next_attempt > 0 AND {_WINDOW_START} < ?", (transaction_id, started_before),
            None, None, RETRY_WINDOW_EXPIRED, now)

    def trim_outbox(self, max_ready: int, now: float) -> int:
        """Dead-letter the oldest ready events beyond ``max_ready``; returns how many."""
        n = self.db.execute("SELECT COUNT(*) FROM outbox WHERE state='ready'").fetchone()[0]
        excess = n - max_ready
        if excess <= 0:
            return 0
        return self._move_to_dead_letter(
            "transaction_id IN (SELECT transaction_id FROM outbox WHERE state='ready' ORDER BY created, rowid LIMIT ?)",
            (excess,), None, None, OUTBOX_FULL, now,
        )

    def trim_dead_letter(self, max_rows: int) -> int:
        """Forget the oldest dead-letter rows beyond ``max_rows``; returns how many."""
        n = self.db.execute("SELECT COUNT(*) FROM dead_letter").fetchone()[0]
        excess = n - max_rows
        if excess <= 0:
            return 0
        self.db.execute(
            "DELETE FROM dead_letter WHERE transaction_id IN ("
            "SELECT transaction_id FROM dead_letter ORDER BY dead_at, transaction_id LIMIT ?)",
            (excess,),
        )
        return excess

    def counts(self) -> dict:
        # 'dead' outbox rows are bookkeeping until pruned; the dead_letter table is the count that matters.
        out = {s: n for s, n in self.db.execute(
            "SELECT state, COUNT(*) FROM outbox WHERE state != 'dead' GROUP BY state")}
        out["pending"] = self.db.execute("SELECT COUNT(*) FROM pending").fetchone()[0]
        out["retrying"] = self.db.execute(
            "SELECT COUNT(*) FROM outbox WHERE state='ready' AND next_attempt > 0").fetchone()[0]
        out["dead_letter"] = self.db.execute("SELECT COUNT(*) FROM dead_letter").fetchone()[0]
        return out

    def dead_letters(self, limit: int = 100) -> List[dict]:
        """Dead-lettered events, newest first: key, status, code, reason, attempts, times. No body."""
        cols = ("transactionId", "status", "code", "reason", "attempts", "created", "deadAt")
        rows = self.db.execute(
            "SELECT transaction_id, status, code, reason, attempts, created, dead_at FROM dead_letter "
            "ORDER BY dead_at DESC, transaction_id LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(zip(cols, r)) for r in rows]

    def requeue(self, transaction_ids: Optional[Iterable[str]], now: float,
                window_seconds: float = RETRY_WINDOW_SECONDS,
                force: bool = False) -> Tuple[int, List[str]]:
        """Put dead-lettered events back in the outbox, same key and body; all of them if ids is None.

        Returns (requeued, refused ids). Without ``force``, an event is refused
        when an earlier attempt may have reached Revenium unseen (a timeout, an
        attempt cut off by a crash, 408, 409 in progress, 425, 429 or 5xx, even
        when a 4xx came after it, or reason retry_window_expired) and its first POST that could have
        reached Revenium was more than ``window_seconds`` ago (for a row with no
        first attempt recorded, when it was first queued): Revenium may no longer deduplicate its key, so
        a resend could store it twice. ``force`` sends those anyway; it
        changes nothing for an event still inside its window.
        """
        self.begin()
        try:
            if transaction_ids is None:
                ids = [r[0] for r in self.db.execute("SELECT transaction_id FROM dead_letter ORDER BY dead_at")]
            else:
                ids = list(dict.fromkeys(transaction_ids))
            n, refused = 0, []
            for tid in ids:
                row = self.db.execute(
                    "SELECT body, status, reason, attempts, created, first_attempt FROM dead_letter "
                    "WHERE transaction_id=?", (tid,)
                ).fetchone()
                if row is None:
                    continue
                body, status, reason, attempts, created, first_attempt = row
                started = first_attempt if first_attempt > 0 else created
                # A recorded first attempt is one that may have reached Revenium: a POST that was
                # stored, refused or answered 4xx first is never left with one (see dead_letter).
                # Otherwise a 4xx rejection was refused outright, and a never-attempted event was never sent.
                maybe_landed = reason == RETRY_WINDOW_EXPIRED or first_attempt > 0 or (
                    reason != REJECTED_BY_REVENIUM and attempts > 0 and (status in _MAYBE_LANDED or status >= 500 or 100 <= status < 200))
                if maybe_landed and now - started > window_seconds and not force:
                    refused.append(tid)
                    continue
                # An event that may already be stored keeps its history: `first_attempt` (or, if
                # none was recorded, `created`) still dates its window, next_attempt > 0 keeps it
                # under expire_retries, and attempts and status keep the refusal above in force if
                # it is dead-lettered again, even when --force requeued it inside its window. Any other event can't have been
                # stored, and one forced past its window is the operator's call, so its window
                # starts at its next POST.
                fresh = not maybe_landed or (force and now - started > window_seconds)
                self.db.execute(
                    "INSERT OR REPLACE INTO outbox(transaction_id, body, state, attempts, created, next_attempt, "
                    "last_status, last_code, first_attempt) VALUES (?, ?, 'ready', ?, ?, ?, ?, '', ?)",
                    (tid, body, attempts, now if fresh else created, 0 if fresh else 1, status,
                     0 if fresh else first_attempt),
                )
                self.db.execute("DELETE FROM dead_letter WHERE transaction_id=?", (tid,))
                n += 1
            self.commit()
            return n, refused
        except Exception:
            self.rollback()
            raise

    def prune_outbox(self, older_than: float) -> None:
        """Forget sent and dead events, keeping their keys in ``done``. The file offset
        already prevents re-reads; ``done`` stops a duplicate span exported later.

        The dead_letter table is not pruned: it is the record an operator reads.
        ('rejected' and 'dropped' are states written by 0.1.0.)
        """
        where = "state IN ('sent','dead','rejected','dropped') AND created < ?"
        self.db.execute(f"INSERT OR IGNORE INTO done SELECT transaction_id, created FROM outbox WHERE {where}",
                        (older_than,))
        self.db.execute(f"DELETE FROM outbox WHERE {where}", (older_than,))

    def prune_done(self, older_than: float) -> None:
        """Forget the keys of events pruned from the outbox (kept only to drop late duplicates)."""
        self.db.execute("DELETE FROM done WHERE created < ?", (older_than,))

    def iter_bodies(self, states: Iterable[str]) -> List[str]:
        q = ",".join("?" for _ in states)
        return [r[0] for r in self.db.execute(f"SELECT body FROM outbox WHERE state IN ({q})", tuple(states))]
