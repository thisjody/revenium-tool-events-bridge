"""Durable bridge state in one SQLite file.

Tables:
  spans    a skeleton of every span seen (ids, parent, operation, agent and job
           names). No content: the span parser never reads any.
  pending  tool spans waiting for their owning agent span to arrive.
  outbox   finished tool events, keyed by transactionId, with a sent flag.
  meta     the input file offset.

Everything one input line changes is written in a single transaction together
with the new offset, so a crash replays the line or doesn't, never half of it.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from typing import Iterable, Iterator, List, Optional, Tuple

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
CREATE INDEX IF NOT EXISTS outbox_ready ON outbox(state, created);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class Store:
    def __init__(self, path: str) -> None:
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript(_SCHEMA)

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

    # -- pending tool spans -------------------------------------------------
    def add_pending(self, span: Span, now: float) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO pending VALUES (?,?,?,?)",
            (span.trace_id, span.span_id, json.dumps(asdict(span)), now),
        )

    def pending(self) -> Iterator[Tuple[Span, float]]:
        rows = self.db.execute("SELECT span_json, first_seen FROM pending ORDER BY first_seen").fetchall()
        for span_json, first_seen in rows:
            yield Span(**json.loads(span_json)), first_seen

    def drop_pending(self, span: Span) -> None:
        self.db.execute("DELETE FROM pending WHERE trace_id=? AND span_id=?", (span.trace_id, span.span_id))

    # -- outbox -----------------------------------------------------------
    def enqueue(self, transaction_id: str, body: str, now: float) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO outbox(transaction_id, body, created) VALUES (?,?,?)",
            (transaction_id, body, now),
        )

    def ready(self, limit: int) -> List[Tuple[str, str]]:
        return self.db.execute(
            "SELECT transaction_id, body FROM outbox WHERE state='ready' ORDER BY created LIMIT ?",
            (limit,),
        ).fetchall()

    def mark(self, transaction_id: str, state: str) -> None:
        self.db.execute(
            "UPDATE outbox SET state=?, attempts=attempts+1 WHERE transaction_id=?",
            (state, transaction_id),
        )

    def bump_attempt(self, transaction_id: str) -> None:
        self.db.execute("UPDATE outbox SET attempts=attempts+1 WHERE transaction_id=?", (transaction_id,))

    def counts(self) -> dict:
        out = {s: n for s, n in self.db.execute("SELECT state, COUNT(*) FROM outbox GROUP BY state")}
        out["pending"] = self.db.execute("SELECT COUNT(*) FROM pending").fetchone()[0]
        return out

    def trim_outbox(self, max_ready: int) -> int:
        """Drop the oldest ready events beyond ``max_ready``; returns how many."""
        n = self.db.execute("SELECT COUNT(*) FROM outbox WHERE state='ready'").fetchone()[0]
        excess = n - max_ready
        if excess > 0:
            self.db.execute(
                "UPDATE outbox SET state='dropped' WHERE transaction_id IN ("
                "SELECT transaction_id FROM outbox WHERE state='ready' ORDER BY created LIMIT ?)",
                (excess,),
            )
            return excess
        return 0

    def prune_outbox(self, older_than: float) -> None:
        """Forget sent, rejected and dropped events. The file offset already prevents re-reads."""
        self.db.execute(
            "DELETE FROM outbox WHERE state IN ('sent','rejected','dropped') AND created < ?", (older_than,)
        )

    def iter_bodies(self, states: Iterable[str]) -> List[str]:
        q = ",".join("?" for _ in states)
        return [r[0] for r in self.db.execute(f"SELECT body FROM outbox WHERE state IN ({q})", tuple(states))]
