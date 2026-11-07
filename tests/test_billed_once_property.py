"""Model-based property test: every tool span is billed exactly once.

A Hypothesis state machine drives the real Bridge, Store and CLI against an
in-process Revenium model and checks, after every step and again once the
bridge has settled, that:

  * no tool run is billed twice (Revenium forgets a key 24 hours after it first
    stored it, on Revenium's own clock, so a resend past that bills again);
  * every complete tool span is billed once, unless it is in the dead-letter
    table (with its reason) or the input it was in was lost in a way the README
    documents;
  * every billed body has the span's toolId, end-time timestamp, durationMs,
    success, traceId and transactionId (checked against an oracle computed from
    the raw fixture JSON, not from the bridge's own parser);
  * no outbox row disappears without being sent or dead-lettered.

The operations are random: appending complete or partial lines of real ADK and
Strands spans (fresh trace/span ids per instance, tool spans before their agent
spans, duplicates), rotating or truncating the file, `tail` ticks and `once`
runs, crashes (before the POST, after the POST landed, before or after any
SQLite statement), injected Revenium answers (timeouts that did or didn't land,
5xx, 429 with Retry-After, 4xx, 409s, endpoint refusals), small clock steps,
jumps past 24 hours, backward steps of the host clock, dead-letter requeues
(with and without --force), `status`, and the off switch.

Documented exceptions encoded as allowed (README):
  * `dead-letter --requeue --force` of an event that was POSTed before may bill
    it again;
  * lines written to a file after the bridge's last read are missed when the
    file is replaced while the bridge is stopped (crashed, between `once` runs,
    or before its first read);
  * lines destroyed by a truncation before the bridge read them are gone;
  * a span skipped with --skip-tool is never sent;
  * the off switch sends nothing (the harness doesn't model Revenium metering
    the same spans itself, so turning the bridge back on can't double-count).

Profiles: HYPOTHESIS_PROFILE=ci (default, a few seconds) or long
(RTEB_PROP_EXAMPLES, default 2000, and RTEB_PROP_STEPS, default 60).
RTEB_PROP_TMP puts the scratch files somewhere fast, such as /dev/shm.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import sqlite3
import tempfile
import types
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Set

from hypothesis import HealthCheck, Phase, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, precondition, rule

from revenium_tool_events import Bridge, Config, Store
from revenium_tool_events import cli
from revenium_tool_events.sender import RETRY, SendResult, classify

ROOT = Path(__file__).resolve().parent.parent
DAY = 86400.0

settings.register_profile(
    "ci", max_examples=12, stateful_step_count=40, deadline=None,
    suppress_health_check=list(HealthCheck), database=None)
settings.register_profile(
    "long", max_examples=int(os.environ.get("RTEB_PROP_EXAMPLES", "2000")),
    stateful_step_count=int(os.environ.get("RTEB_PROP_STEPS", "60")), deadline=None,
    suppress_health_check=list(HealthCheck))
settings.register_profile(
    "noshrink", parent=settings.get_profile("long"), phases=[Phase.explicit, Phase.reuse, Phase.generate])
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))

STATS = Counter()


# -- the oracle: expected events, computed from the raw fixture JSON ------------
NAMESPACE = uuid.UUID("6f1f3c0e-5b7a-4d1e-9a52-3e0b8c6d2a41")  # README: uuid5(namespace, "<trace>:<span>")
_IDENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:/@+-]{0,127}")


def _scalar(v):
    for k in ("stringValue", "intValue", "doubleValue"):
        if k in v:
            return str(v[k])
    if "boolValue" in v:
        return "true" if v["boolValue"] else "false"
    return None


def _attrs(items):
    return {a["key"]: _scalar(a.get("value") or {}) for a in items or []}


def _iso_ms(ns: int) -> str:
    secs, ms = divmod(ns // 1_000_000, 1000)
    return datetime.fromtimestamp(secs, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + f".{ms:03d}Z"


@dataclass
class Expected:
    key: str
    toolId: str
    timestamp: str
    durationMs: int
    success: bool
    traceId: str
    agents: Set[str]


def _load_templates():
    traces: Dict[tuple, list] = {}
    for fw in ("adk", "strands"):
        for kind in ("raw", "recipe"):
            for line in (ROOT / "fixtures" / fw / f"{kind}.jsonl").read_text().splitlines():
                if not line.strip():
                    continue
                for rs in json.loads(line).get("resourceSpans", []):
                    for ss in rs.get("scopeSpans", []):
                        for sp in ss.get("spans", []):
                            traces.setdefault((fw, kind, sp["traceId"]), []).append(
                                (rs.get("resource", {}), ss.get("scope", {}), sp))
    return [traces[k] for k in sorted(traces)]


TEMPLATES = _load_templates()
TOOL_NAMES = sorted({_attrs(sp.get("attributes")).get("gen_ai.tool.name") or "" for t in TEMPLATES
                     for _, _, sp in t if _attrs(sp.get("attributes")).get("gen_ai.operation.name") == "execute_tool"}
                    - {""})


def _expected(sp: dict, trace_agents: Set[str]) -> Optional[Expected]:
    a = _attrs(sp.get("attributes"))
    if a.get("gen_ai.operation.name") != "execute_tool":
        return None
    name = (a.get("gen_ai.tool.name") or "").strip()
    if not _IDENT.fullmatch(name):
        return None  # e.g. ADK's "(merged tools)" wrapper: not a tool run
    start, end = int(sp["startTimeUnixNano"]), int(sp["endTimeUnixNano"])
    err = (a.get("error.type") or "").strip()
    failed = (sp.get("status") or {}).get("code") == 2 or bool(err)  # README: any error.type is a failure
    return Expected(
        key=str(uuid.uuid5(NAMESPACE, f"{sp['traceId']}:{sp['spanId']}")),
        toolId=name, timestamp=_iso_ms(end), durationMs=(end - start) // 1_000_000,
        success=not failed, traceId=sp["traceId"], agents=trace_agents)


# -- crashes ----------------------------------------------------------------------
class Crash(BaseException):
    """SIGKILL stand-in: not an Exception, so no handler in the bridge sees it; the
    process's connection is then closed with its transaction uncommitted."""


class CrashingDB:
    """Wraps the store's sqlite3 connection; crashes before or after its k-th statement."""

    def __init__(self, real, k: int, after: bool):
        self._real, self._k, self._after = real, k, after

    def execute(self, *a, **kw):
        self._k -= 1
        if self._k == 0 and not self._after:
            raise Crash(f"before statement: {a[0][:60]!r}")
        cur = self._real.execute(*a, **kw)
        if self._k == 0 and self._after:
            raise Crash(f"after statement: {a[0][:60]!r}")
        return cur

    def __getattr__(self, name):
        return getattr(self._real, name)


# -- Revenium ---------------------------------------------------------------------
# outcome -> (status, code, retry_after, landed): what Revenium answers, and
# whether the request was stored before the answer was lost or sent.
OUTCOMES = {
    "timeout_landed": (0, "", 0, True), "timeout_lost": (0, "", 0, False),
    "503": (503, "unavailable", 0, False), "503_ra30": (503, "unavailable", 30, False),
    "504_landed": (504, "", 0, True), "408_landed": (408, "", 0, True),
    "429_1": (429, "rate_limited", 1, False), "429_120": (429, "rate_limited", 120, False),
    "429_3600": (429, "rate_limited", 3600, False),
    "409_in_progress": (409, "idempotency_key_in_progress", 0, True),
    "400": (400, "invalid.agenticJobId", 0, False), "422": (422, "", 0, False),
    "409_conflict": (409, "conflict", 0, False),
    "401": (401, "", 0, False), "403": (403, "", 0, False), "404": (404, "", 0, False),
    "301": (301, "", 0, False),
}
REJECTIONS = {"400", "422", "409_conflict"}


class Revenium:
    """Revenium's documented idempotency, on its own clock: same key + same body
    replays; same key + different body is 409 idempotency_key_mismatch; a key is
    remembered 24 hours after it was first stored, then a resend is stored (billed)
    again. Answers go through the bridge's own ``classify``."""

    def __init__(self, machine):
        self.m = machine
        self.stored: Dict[str, tuple] = {}
        self.billed: List[str] = []
        self.posts = Counter()
        self.script: List[str] = []
        self.crash: Optional[str] = None

    def send(self, tid: str, body: str) -> SendResult:
        if self.crash == "before_post":
            self.crash = None
            raise Crash("before the POST")
        self.posts[tid] += 1
        outcome = self.script.pop(0) if self.script else "ok"
        now = self.m.world
        if tid in self.stored and now - self.stored[tid][1] > DAY:
            del self.stored[tid]  # past the idempotency window: Revenium forgot the key
        if outcome in REJECTIONS and tid in self.stored:
            outcome = "ok"  # a 4xx is a verdict on the body; a stored body is replayed instead
        status, code, retry_after, landed = OUTCOMES.get(outcome, (201, "", 0, True))
        if landed:
            if tid in self.stored:
                if self.stored[tid][0] != body and outcome == "ok":
                    status, code = 409, "idempotency_key_mismatch"
            else:
                self.stored[tid] = (body, now)
                self.billed.append(tid)
                self.m.check_billed_body(tid, body)
        if self.crash == "after_post":
            self.crash = None
            raise Crash("after the POST landed")
        if status == 0:
            return SendResult(RETRY)  # what HttpSender returns on a timeout
        return SendResult(classify(status, code), status, code, retry_after)


# -- the input file ---------------------------------------------------------------
@dataclass
class Line:
    keys: List[str]
    start: int
    end: int
    complete: bool = False
    excused: Optional[str] = None


@dataclass
class File:
    fid: str
    lines: List[Line] = field(default_factory=list)
    size: int = 0
    trunc_pending: Optional[int] = None  # stored offset at an in-place truncation the bridge hasn't seen yet


def _line_bytes(spans) -> bytes:
    req = {"resourceSpans": [{"resource": res, "scopeSpans": [{"scope": scope, "spans": [sp]}]}
                             for res, scope, sp in spans]}
    return (json.dumps(req, separators=(",", ":")) + "\n").encode()


JUNK = {"blank": b"\n", "notjson": b"{not json\n", "bad_export": b'{"resourceSpans": 5}\n'}
CRASHES = [None] * 8 + ["before_post", "after_post"] + [
    (kind, k) for kind in ("sql_before", "sql_after") for k in (1, 2, 3, 4, 6, 9, 14, 22, 35)]


class BilledOnce(RuleBasedStateMachine):
    def __init__(self):
        super().__init__()
        STATS["runs"] += 1
        self.dir = tempfile.mkdtemp(prefix="rteb-", dir=os.environ.get("RTEB_PROP_TMP") or None)
        self.path = os.path.join(self.dir, "in.jsonl")
        self.state = os.path.join(self.dir, "state.db")
        open(self.path, "wb").close()
        self.files: List[File] = [File(self._fid())]
        self.lines: List[Line] = []
        self.rotations = 0
        self.world, self.skew = 1_800_000_000.0, 0.0
        self.rev = Revenium(self)
        self.live: Optional[Bridge] = None
        self.rotated_since_tick = False
        self.pool: List[tuple] = []         # spans not yet written: (res, scope, span)
        self.written: List[tuple] = []      # spans written at least once
        self.partial: Optional[tuple] = None  # (Line, rest bytes)
        self.expected: Dict[str, Expected] = {}
        self.complete_keys: Set[str] = set()
        self.first_emit: Dict[str, float] = {}
        self.allowance = Counter()
        self.violations: List[str] = []
        self.seen_rows: Dict[str, str] = {}
        self.traces = 0
        self.config = Config()

    # -- clocks
    def host(self) -> float:
        return self.world + self.skew

    def _fid(self) -> str:
        st_ = os.stat(self.path)
        return f"{st_.st_dev}:{st_.st_ino}"

    # -- state peeks (a second connection, as `status` would open)
    def _q(self, sql, args=()):
        if not os.path.exists(self.state):
            return []
        con = sqlite3.connect(self.state)
        try:
            return con.execute(sql, args).fetchall()
        finally:
            con.close()

    def _position(self):
        rows = dict(self._q("SELECT key, value FROM meta"))
        return rows.get("file_id", ""), int(rows.get("offset", 0))

    @initialize(
        max_wait=st.sampled_from([0.0, 30.0, 900.0]),
        max_outbox=st.sampled_from([2, 4, 100_000]),
        outage=st.integers(1, 5), pause=st.integers(1, 5),
        batch=st.sampled_from([1, 3, 500]),
        skip=st.sampled_from([(), (), ("get_time",), ("charge_card", "web_lookup")]))
    def configure(self, max_wait, max_outbox, outage, pause, batch, skip):
        self.config = Config(max_wait_seconds=max_wait, max_outbox=max_outbox, outage_after_failures=outage,
                             pause_after_rejections=pause, flush_batch=batch, max_rps=0,
                             skip_tools=frozenset(skip))

    # -- the oracle hook, called by Revenium on every stored event
    def check_billed_body(self, tid: str, body: str) -> None:
        exp = self.expected.get(tid)
        if exp is None:
            self.violations.append(f"billed {tid}, which no tool span maps to")
            return
        if tid not in self.complete_keys:
            self.violations.append(f"billed {tid} ({exp.toolId}) from a line never written completely")
        if exp.toolId in self.config.skip_tools:
            self.violations.append(f"billed {tid}: {exp.toolId} is in --skip-tool")
        ev = json.loads(body)
        for f in ("toolId", "timestamp", "durationMs", "success", "traceId"):
            if ev.get(f) != getattr(exp, f):
                self.violations.append(f"billed {tid} with {f}={ev.get(f)!r}, span says {getattr(exp, f)!r}")
        if ev.get("transactionId") != tid:
            self.violations.append(f"billed {tid} with transactionId {ev.get('transactionId')!r}")
        if ev.get("agent") is not None and ev["agent"] not in exp.agents:
            self.violations.append(f"billed {tid} with agent {ev['agent']!r}, not an agent of its trace")

    # -- producing spans
    @precondition(lambda self: len(self.pool) < 40)
    @rule(t=st.integers(0, len(TEMPLATES) - 1), shift_ms=st.integers(0, 10**9), edge=st.booleans(),
          dynamic=st.booleans())
    def new_trace(self, t, shift_ms, edge, dynamic):
        self.traces += 1
        n = self.traces
        trace_id = f"{0x5eed0000 + n:032x}"
        ids = {}
        for _, _, sp in TEMPLATES[t]:
            ids.setdefault(sp["spanId"], f"{n:08x}{len(ids) + 1:08x}")
        spans, agents = [], set()
        made_dynamic = False
        for res, scope, sp in TEMPLATES[t]:
            sp = json.loads(json.dumps(sp))
            sp["traceId"], sp["spanId"] = trace_id, ids[sp["spanId"]]
            if sp.get("parentSpanId"):
                sp["parentSpanId"] = ids.get(sp["parentSpanId"], f"{n:08x}ffffffff")
            start = int(sp["startTimeUnixNano"]) + shift_ms * 1_000_000
            end = int(sp["endTimeUnixNano"]) + shift_ms * 1_000_000
            if edge:  # sub-millisecond part right under the next millisecond
                end = max(end, start) // 1_000_000 * 1_000_000 + 999_700
            sp["startTimeUnixNano"], sp["endTimeUnixNano"] = str(start), str(end)
            a = _attrs(sp.get("attributes"))
            if dynamic and not made_dynamic and a.get("gen_ai.operation.name") == "execute_tool" \
                    and _IDENT.fullmatch(a.get("gen_ai.tool.name") or ""):
                for item in sp["attributes"]:
                    if item["key"] == "gen_ai.tool.name":
                        item["value"] = {"stringValue": "fetch_20261105"}  # looks per-call: dynamic_tool_id
                sp["name"] = "execute_tool fetch_20261105"
                made_dynamic = True
            for k in ("gen_ai.agent.name", "revenium.agent.name"):
                if a.get(k):
                    agents.add(a[k].strip())
            ra = _attrs(res.get("attributes"))
            if ra.get("revenium.agent.name"):
                agents.add(ra["revenium.agent.name"].strip())
            spans.append((res, scope, sp))
        for res, scope, sp in spans:
            exp = _expected(sp, agents)
            if exp:
                self.expected[exp.key] = exp
        self.pool += spans

    def _key(self, sp) -> Optional[str]:
        k = str(uuid.uuid5(NAMESPACE, f"{sp['traceId']}:{sp['spanId']}"))
        return k if k in self.expected else None

    def _append(self, spans, partial=False, cut=0.5) -> None:
        data = _line_bytes(spans)
        cur = self.files[-1]
        keys = [k for k in (self._key(sp) for _, _, sp in spans) if k]
        line = Line(keys, cur.size, cur.size + len(data))
        cur.lines.append(line)
        self.lines.append(line)
        if partial:
            i = max(1, min(len(data) - 1, int(len(data) * cut)))
            self._write(data[:i])
            self.partial = (line, data[i:])
        else:
            self._write(data)
            self._completed(line)

    def _write(self, data: bytes) -> None:
        with open(self.path, "ab") as f:
            f.write(data)
        self.files[-1].size += len(data)

    def _completed(self, line: Line) -> None:
        line.complete = True
        for k in line.keys:
            self.complete_keys.add(k)
            self.first_emit.setdefault(k, self.world)

    def _take(self, picks):
        out = []
        for p in picks:
            if not self.pool:
                break
            out.append(self.pool.pop(p % len(self.pool)))
        return out

    @precondition(lambda self: self.pool and self.partial is None)
    @rule(picks=st.lists(st.integers(0, 10**6), min_size=1, max_size=6), partial=st.booleans(),
          cut=st.floats(0.05, 0.95))
    def write_line(self, picks, partial, cut):
        spans = self._take(picks)
        self.written += spans
        self._append(spans, partial, cut)

    @precondition(lambda self: self.partial is not None)
    @rule()
    def complete_partial(self):
        line, rest = self.partial
        self.partial = None
        self._write(rest)
        self._completed(line)

    @precondition(lambda self: self.written and self.partial is None)
    @rule(picks=st.lists(st.integers(0, 10**6), min_size=1, max_size=4))
    def duplicate(self, picks):
        spans = [self.written[p % len(self.written)] for p in picks]
        self._append(spans)

    @precondition(lambda self: self.partial is None)
    @rule(kind=st.sampled_from(sorted(JUNK)))
    def write_junk(self, kind):
        data = JUNK[kind]
        cur = self.files[-1]
        line = Line([], cur.size, cur.size + len(data))
        cur.lines.append(line)
        self._write(data)
        line.complete = True

    # -- rotation and truncation
    @precondition(lambda self: not (self.live is not None and getattr(self.live, "_fh", None) is not None
                                    and self.rotated_since_tick))
    @rule()
    def rotate(self):
        self.partial = None  # an unfinished last line stays unfinished in the old file
        self.rotations += 1
        os.rename(self.path, f"{self.path}.{self.rotations}")
        open(self.path, "wb").close()
        self.files.append(File(self._fid()))
        self.rotated_since_tick = True

    @rule()
    def truncate(self):
        cur = self.files[-1]
        fid, off = self._position()
        read_upto = off if (fid == cur.fid and cur.trunc_pending is None) else 0
        if self.partial is not None:
            self.partial = None
        for line in cur.lines:
            if line.end > read_upto and line.excused is None:
                line.excused = "destroyed by a truncation before it was read"
        with open(self.path, "r+b") as f:
            f.truncate(0)
        cur.lines, cur.size = [], 0
        if fid == cur.fid and off > 0:
            cur.trunc_pending = off  # cleared once a bridge op on this file completes

    def _before_read(self, bridge_has_handle: bool) -> None:
        """Mark lines the README says a bridge in this position may miss."""
        fid, off = self._position()
        cur = self.files[-1]
        if not bridge_has_handle and fid != cur.fid:
            # Replaced while stopped: the stored file's unread tail and every file between it and
            # the current one are missed; the current file is read from 0.
            ids = [f.fid for f in self.files]
            start = ids.index(fid) if fid in ids else -1
            for i, f in enumerate(self.files[:-1]):
                if i < start:
                    continue
                # After a truncation the bridge hasn't seen, none of the new content was read.
                read_upto = 0 if f.trunc_pending is not None else off
                for line in f.lines:
                    if line.excused is None and (i > start or line.end > read_upto):
                        line.excused = "file replaced while the bridge was stopped"

    # -- running the bridge
    def _new_bridge(self, sender) -> Bridge:
        return Bridge(Store(self.state), sender, self.config, clock=self.host, pace_clock=self.host,
                      sleep=lambda s: None)

    def _run(self, bridge: Bridge, ops, crash) -> bool:
        """Run ``ops`` on ``bridge`` with ``crash`` armed; True if it crashed."""
        STATS["bridge_ops"] += 1
        self._before_read(getattr(bridge, "_fh", None) is not None)
        fid_before = self._position()[0]
        real = bridge.store.db
        if isinstance(crash, tuple):
            bridge.store.db = CrashingDB(real, crash[1], crash[0] == "sql_after")
        elif crash:
            self.rev.crash = crash
        try:
            ops(bridge)
        except Crash:
            STATS["crashes"] += 1
            if getattr(bridge, "_fh", None) is not None:
                bridge._fh.close()
            real.close()  # an uncommitted transaction is rolled back, as after SIGKILL
            return True
        finally:
            self.rev.crash = None
            bridge.store.db = real
        for f in self.files:  # the bridge has now looked at the stored file
            if f.fid == fid_before:
                f.trunc_pending = None
        return False

    def _tail_ops(self, b: Bridge) -> None:
        b.process_file(self.path)
        b.tick()
        b.flush()

    @precondition(lambda self: self.live is None)
    @rule()
    def tail_start(self):
        self.live = self._new_bridge(self.rev)

    @precondition(lambda self: self.live is not None)
    @rule(crash=st.sampled_from(CRASHES), append_mid_read=st.booleans())
    def tail_tick(self, crash, append_mid_read):
        b = self.live
        if append_mid_read and self.partial is None:
            real_read, done = b._read_lines, []

            def read_with_append():
                if not done:
                    done.append(1)
                    spans = self._take([0, 1])
                    if spans:
                        self.written += spans
                        self._append(spans)
                    else:
                        self.write_junk("blank")
                return real_read()

            b._read_lines = read_with_append
        crashed = self._run(b, self._tail_ops, crash)
        b.__dict__.pop("_read_lines", None)
        self.rotated_since_tick = False
        if crashed:
            self.live = None

    @precondition(lambda self: self.live is not None)
    @rule()
    def tail_stop(self):
        self.live.close()
        self.live = None

    @precondition(lambda self: self.live is None)
    @rule(crash=st.sampled_from(CRASHES), dry_run=st.booleans())
    def once(self, crash, dry_run):
        b = self._new_bridge(None if dry_run else self.rev)

        def ops(b):
            b.process_file(self.path)
            b.drain()
            b.flush()

        if not self._run(b, ops, crash):
            b.close()

    # -- Revenium's answers
    @rule(outcomes=st.lists(st.sampled_from(sorted(OUTCOMES)), min_size=1, max_size=8))
    def inject(self, outcomes):
        self.rev.script += outcomes

    # -- clocks
    @rule(seconds=st.sampled_from([0.5, 1, 2, 5, 30, 61, 301, 900, 3600]))
    def advance(self, seconds):
        self.world += seconds

    @rule(hours=st.sampled_from([23.9, 24.01, 25, 30, 49]))
    def jump(self, hours):
        self.world += hours * 3600

    @rule(seconds=st.sampled_from([1, 30, 300, 3600]))
    def clock_back(self, seconds):
        # The host's clock steps back; Revenium's doesn't. Capped at an hour in all: the
        # bridge's 23-hour retry window leaves that much margin inside Revenium's 24.
        self.skew = max(self.skew - seconds, -3600.0)

    # -- the CLI
    def _cli(self, argv, env=None):
        out, err = io.StringIO(), io.StringIO()
        saved_time, saved_env = cli.time, dict(os.environ)
        cli.time = types.SimpleNamespace(time=self.host)
        os.environ.update(env or {})
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = cli.main(argv)
        finally:
            cli.time = saved_time
            os.environ.clear()
            os.environ.update(saved_env)
        return rc, out.getvalue()

    @rule(which=st.sampled_from(["all", "some"]), pick=st.integers(0, 10**6), force=st.booleans())
    def requeue(self, which, pick, force):
        dead = [r[0] for r in self._q("SELECT transaction_id FROM dead_letter ORDER BY transaction_id")]
        if not dead:
            return
        ids = dead if which == "all" else [dead[pick % len(dead)]]
        if force:
            for tid in ids:
                if self.rev.posts[tid]:
                    self.allowance[tid] += 1  # README: --force may bill an event that may have landed twice
        argv = ["dead-letter", "--state", self.state] + (
            ["--requeue-all"] if which == "all" else ["--requeue", *ids]) + (["--force"] if force else [])
        rc, out = self._cli(argv)
        assert rc == 0, out
        json.loads(out.strip().splitlines()[-1])

    @rule()
    def status(self):
        if not os.path.exists(self.state):
            return
        rc, out = self._cli(["status", "--state", self.state])
        assert rc == 0
        counts = json.loads(out)
        assert counts["dead_letter"] == len(self._q("SELECT 1 FROM dead_letter"))

    @rule()
    def off_switch(self):
        before = (self._q("SELECT * FROM outbox ORDER BY transaction_id"), self._position(),
                  sum(self.rev.posts.values()))
        rc, _ = self._cli(["once", "--input", self.path, "--state", self.state],
                          env={"REVENIUM_TOOL_EVENTS_DISABLED": "true", "REVENIUM_METERING_API_KEY": "rev_mk_FAKE"})
        assert rc == 0
        assert before == (self._q("SELECT * FROM outbox ORDER BY transaction_id"), self._position(),
                          sum(self.rev.posts.values())), "the off switch changed state or sent"

    # -- invariants after every step
    @invariant()
    def bodies_are_right(self):
        assert not self.violations, self.violations

    @invariant()
    def billed_at_most_once(self):
        for tid, n in Counter(self.rev.billed).items():
            assert n <= 1 + self.allowance[tid], (
                f"{tid} ({self.expected[tid].toolId}) billed {n} times; allowance {self.allowance[tid]}")

    @invariant()
    def no_row_lost(self):
        outbox = dict(self._q("SELECT transaction_id, state FROM outbox"))
        dead = {r[0] for r in self._q("SELECT transaction_id FROM dead_letter")}
        billed = set(self.rev.billed)
        for tid, state in outbox.items():
            if state == "dead":
                assert tid in dead, f"{tid} is dead in the outbox with no dead-letter row"
            if state == "sent":
                assert tid in billed, f"{tid} marked sent but Revenium never stored it"
        for tid, last in self.seen_rows.items():
            if tid not in outbox and tid not in dead:
                # Only a sent row may be pruned. (One step can take a row ready -> sent -> pruned,
                # so a row last seen ready may go if Revenium holds it.)
                assert last == "sent" or tid in billed, (
                    f"{tid} left the outbox as {last!r}, unsent and with no dead-letter record")
        for tid, state in outbox.items():
            self.seen_rows[tid] = state
        for tid in dead:
            self.seen_rows.setdefault(tid, "dead")
            if tid not in outbox:
                self.seen_rows[tid] = "dead"

    # -- quiescence
    def _settle(self) -> None:
        self.rev.script.clear()
        if self.live is None:
            self.live = self._new_bridge(self.rev)
        for _ in range(80):
            self._run(self.live, self._tail_ops, None)
            self.rotated_since_tick = False
            pending = self._q("SELECT COUNT(*) FROM pending")[0][0]
            due = [r[0] for r in self._q("SELECT next_attempt FROM outbox WHERE state='ready'")]
            if not pending and not due:
                self._run(self.live, self._tail_ops, None)
                return
            step = 301.0
            if due:
                step = max(1.0, min(due) - self.host() + 1.0)
            self.world += min(step, 3601.0)
        raise AssertionError("the bridge did not settle: "
                             f"{self._q('SELECT state, next_attempt, attempts FROM outbox')}")

    def _check_exactly_once(self) -> None:
        billed = Counter(self.rev.billed)
        dead = dict(self._q("SELECT transaction_id, reason FROM dead_letter"))
        owed = {k for line in self.lines if line.complete and not line.excused for k in line.keys
                if self.expected[k].toolId not in self.config.skip_tools}
        missing = [k for k in sorted(owed) if billed[k] == 0 and k not in dead]
        assert not missing, "never billed and not dead-lettered: " + ", ".join(
            f"{k} ({self.expected[k].toolId}; outbox={self._q('SELECT state FROM outbox WHERE transaction_id=?', (k,))})"
            for k in missing)
        STATS["owed_spans"] += len(owed)
        STATS["billed"] += len(billed)
        STATS["dead_lettered"] += len(dead)

    @rule()
    def settle_and_check(self):
        self._settle()
        self.bodies_are_right()
        self.billed_at_most_once()
        self.no_row_lost()
        self._check_exactly_once()

    def teardown(self):
        try:
            self.settle_and_check()
            STATS["settled_runs"] += 1
        finally:
            if self.live is not None:
                self.live.close()
            shutil.rmtree(self.dir, ignore_errors=True)


TestBilledOnce = BilledOnce.TestCase


def teardown_module(module):
    print(f"\nRTEB_PROP_STATS {json.dumps(dict(STATS), sort_keys=True)}")
