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
           events that will not be sent: rejected by Revenium, still failing
           after the retry window, or failing the local check. One row per event
           key with its HTTP status, error code and reason. No body, no content.
  done     the keys of sent and dead-lettered events pruned from the outbox,
           kept 30 days so a late duplicate span isn't queued, and billed, again.
  meta     the input file id and offset.

Everything one input line changes is written in a single transaction together
with the new offset, so a crash replays the line or doesn't, never half of it.

Only a state file this version created is opened. Any other layout is refused,
never migrated or read: move it aside and start a new one.
"""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import asdict
from typing import Iterable, List, Optional, Tuple

from .otlp import Span

_TABLES = {
    "spans": "trace_id TEXT NOT NULL, span_id TEXT NOT NULL, parent_span_id TEXT NOT NULL, "
             "operation TEXT NOT NULL, agent TEXT, job_id TEXT, organization TEXT, product TEXT, "
             "seen_at REAL NOT NULL, PRIMARY KEY (trace_id, span_id)",
    "pending": "trace_id TEXT NOT NULL, span_id TEXT NOT NULL, span_json TEXT NOT NULL, "
               "first_seen REAL NOT NULL, PRIMARY KEY (trace_id, span_id)",
    # next_attempt: when a retry is due (0 = never attempted). first_attempt: the first POST that could
    # have reached Revenium, the start of the retry window (0 = none).
    "outbox": "transaction_id TEXT PRIMARY KEY, body TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'ready', "
              "attempts INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL, next_attempt REAL NOT NULL DEFAULT 0, "
              "last_status INTEGER NOT NULL DEFAULT 0, last_code TEXT NOT NULL DEFAULT '', "
              "first_attempt REAL NOT NULL DEFAULT 0",
    "dead_letter": "transaction_id TEXT PRIMARY KEY, status INTEGER NOT NULL, code TEXT NOT NULL, "
                   "reason TEXT NOT NULL, attempts INTEGER NOT NULL, created REAL NOT NULL, dead_at REAL NOT NULL",
    "meta": "key TEXT PRIMARY KEY, value TEXT NOT NULL",
    "done": "transaction_id TEXT PRIMARY KEY, created REAL NOT NULL",
}
_INDEXES = (
    "CREATE INDEX IF NOT EXISTS outbox_due ON outbox(state, next_attempt, created)",
    "CREATE INDEX IF NOT EXISTS pending_age ON pending(first_seen)",
    "CREATE INDEX IF NOT EXISTS spans_age ON spans(seen_at)",
)


def _layout(db) -> dict:
    tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    return {t: [r[1] for r in db.execute(f"PRAGMA table_info({t})")] for t in tables}


def _create(db) -> None:
    for table, decl in _TABLES.items():
        db.execute(f"CREATE TABLE IF NOT EXISTS {table} ({decl})")
    for index in _INDEXES:
        db.execute(index)


_mem = sqlite3.connect(":memory:")
_create(_mem)
_LAYOUT = _layout(_mem)  # this version's tables and columns, exactly as it creates them
_mem.close()

# Dead-letter reasons.
REJECTED_BY_REVENIUM = "rejected"            # a 4xx that resending can't fix
RETRY_WINDOW_EXPIRED = "retry_window_expired"  # transient failures past the retry window
INVALID = "invalid"                          # failed local validation; never sent
DYNAMIC_TOOL_ID = "dynamic_tool_id"          # toolId looks per-call; never sent

# Revenium deduplicates a resend under the same Idempotency-Key for 24 hours. The bridge
# judges that window on the host clock, so it works to 23: a host clock stepped back up
# to an hour (NTP, a VM restore), or a slow last POST, still lands inside Revenium's 24.
RETRY_WINDOW_SECONDS = 23 * 3600.0


class StateFileError(Exception):
    """The state file wasn't created by this version of the bridge."""


class Store:
    def __init__(self, path: str) -> None:
        # Created owner-only, and never through a symlink. SQLite gives the -wal and
        # -shm files the same mode as this one.
        os.close(os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600))
        self.db = sqlite3.connect(path, isolation_level=None)
        try:
            self._check_layout(path)
        except Exception:
            self.db.close()
            raise
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.begin()  # all tables or none, so a crash here can't leave a file the check refuses
        try:
            _create(self.db)
            self.commit()
        except Exception:
            self.rollback()
            raise

    def _check_layout(self, path: str) -> None:
        """Refuse a state file with any tables but this version's, exactly as it creates them."""
        found = _layout(self.db)
        if found and found != _LAYOUT:
            raise StateFileError(
                f"{path} was not written by this version of revenium-tool-events; it is not read or "
                "changed. Move it aside and start with a new state file. A new state file reads the input "
                "from its start: move the input aside too, or lines older than 24 hours are billed again.")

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

    def file_id(self) -> str:
        row = self.db.execute("SELECT value FROM meta WHERE key='file_id'").fetchone()
        return row[0] if row else ""

    def set_position(self, file_id: str, offset: int) -> None:
        """Switch to a new input file (rotation) at ``offset``, in one transaction."""
        self.begin()
        try:
            self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('file_id', ?)", (file_id,))
            self.set_offset(offset)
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
        leaves both set. Only the first attempt sets them. True when this call set the flag, so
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

    def dead_letter(self, transaction_id: str, status: int, code: str, reason: str, now: float) -> None:
        """Move one event, just refused by Revenium, out of the send path into the dead-letter table."""
        self._move_to_dead_letter("transaction_id=?", (transaction_id,), status, code, reason, now, attempted=1)

    def set_aside(self, transaction_id: str, reason: str, now: float) -> None:
        """Dead-letter one ready event that was never sent (status 0, attempts unchanged)."""
        self._move_to_dead_letter("transaction_id=?", (transaction_id,), 0, "", reason, now)

    def _move_to_dead_letter(self, where: str, args: tuple, status, code, reason: str, now: float,
                             attempted: int = 0) -> int:
        """Dead-letter every ready event matching ``where``, in one transaction; returns how many.

        ``status`` and ``code`` are values, or None to keep each event's last
        recorded failure.
        """
        own = not self.db.in_transaction
        if own:
            self.begin()
        try:
            self.db.execute(
                "INSERT OR REPLACE INTO dead_letter(transaction_id, status, code, reason, attempts, created, dead_at) "
                "SELECT transaction_id, COALESCE(?, last_status), COALESCE(?, last_code), ?, "
                # A POST cut off by a crash left next_attempt set but attempts at 0: it counts.
                f"MAX(attempts + ?, next_attempt > 0), created, ? FROM outbox WHERE state='ready' AND ({where})",
                (status, code, reason, attempted, now) + args,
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
        an event's first POST that could have reached Revenium."""
        return self._move_to_dead_letter(
            "next_attempt > 0 AND first_attempt < ?", (started_before,), None, None, RETRY_WINDOW_EXPIRED, now
        )

    def expire_one(self, transaction_id: str, started_before: float, now: float) -> int:
        """expire_retries for one event, checked again right before its POST: a long flush
        can outlast an event's window after the check at its start."""
        return self._move_to_dead_letter(
            "transaction_id=? AND next_attempt > 0 AND first_attempt < ?", (transaction_id, started_before),
            None, None, RETRY_WINDOW_EXPIRED, now)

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

    def prune_outbox(self, older_than: float) -> None:
        """Forget sent and dead events, keeping their keys in ``done``. The file offset
        already prevents re-reads; ``done`` stops a duplicate span exported later."""
        where = "state IN ('sent','dead') AND created < ?"
        self.db.execute(f"INSERT OR IGNORE INTO done SELECT transaction_id, created FROM outbox WHERE {where}",
                        (older_than,))
        self.db.execute(f"DELETE FROM outbox WHERE {where}", (older_than,))

    def prune_done(self, older_than: float) -> None:
        """Forget the keys of events pruned from the outbox (kept only to drop late duplicates)."""
        self.db.execute("DELETE FROM done WHERE created < ?", (older_than,))
