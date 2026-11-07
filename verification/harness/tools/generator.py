"""Span generator (soak and load): the real OpenTelemetry Python SDK -> OTLP/HTTP -> local collector.

Needs opentelemetry-api, opentelemetry-sdk and opentelemetry-exporter-otlp-proto-http (tested with 1.38.0).
Two modes: phases (steady / burst / quiet, the soak) or --rate N (constant tool spans per second, the load test).

Emits GenAI-semconv traces: invoke_agent -> (chat, execute_tool...), sometimes a
nested agent run inside a tool, sometimes an orphan tool (no agent), sometimes a
parent agent span that ends (and is exported) long after its tools.

Attribution (README "What an event carries"): every top-level invoke_agent span carries revenium.job.id,
revenium.organization.name and revenium.product.name; a nested sub-agent carries none of them, all of its own, or
some of its own; about 30% of tool spans name their own agent (gen_ai.agent.name, ADK style), late and
flushed-before-their-agent tools included. These choices draw from their own rng (attribution_rng(seed)), so a seed
yields the same traces, durations and outcomes it did before they were added.

Every execute_tool span is written to the ledger at end ("emit"), with the agent, job, organization and product
the bridge should send for it (expected_attribution), and every
export attempt that carried it is written too ("export", ok true/false), so the
reconciliation can tell generator->collector loss from bridge loss.

Holds no keys. Takes none.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import threading
import time

from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.trace import SpanKind, Status, StatusCode

TOOLS = ["@SOAK@_lookup", "@SOAK@_search", "@SOAK@_fetch", "@SOAK@_compute", "@SOAK@_write", "@SOAK@_delegate"]
LEAF_TOOLS = TOOLS[:5]  # @SOAK@_delegate runs a nested agent
AGENTS = ["@SOAK@_planner", "@SOAK@_researcher", "@SOAK@_writer"]
SUB_AGENTS = ["@SOAK@_subagent"]
ERRORS = ["ValueError", "TimeoutError", "RuntimeError"]
# Attribution values, all in the instance's namespace. Names may carry a space (the bridge keeps up to four words).
ORGS = ["@SOAK@ Org Alpha", "@SOAK@ Org Beta", "@SOAK@_org_gamma"]
PRODUCTS = ["@SOAK@ Product One", "@SOAK@_product_two", "@SOAK@ Product Three"]
SUB_ORGS = ["@SOAK@ Sub Org"]
SUB_PRODUCTS = ["@SOAK@ Sub Product"]
OWN_AGENTS = ["@SOAK@_adk_worker", "@SOAK@ adk helper"]  # a tool's own agent name, never its invoke_agent's
OWN_AGENT_RATE = 0.30
JOB, ORG, PRODUCT = "revenium.job.id", "revenium.organization.name", "revenium.product.name"
RESOURCE = {
    "service.name": "rteb-@SOAK@", "service.version": "harness",
    "revenium.api_key": "CANARY-APIKEY-not-a-key",  # the recipe must drop this
}

_lock = threading.Lock()
_ledger = None
_counts = {"tool_spans": 0, "traces": 0, "export_ok": 0, "export_fail": 0}


def ledger(rec: dict) -> None:
    rec["t"] = time.time()
    line = json.dumps(rec, sort_keys=True)
    with _lock:
        _ledger.write(line + "\n")
        _ledger.flush()


class LedgerExporter(SpanExporter):
    """Wraps the real OTLP exporter; records which tool spans each export carried and whether it landed."""

    def __init__(self, inner: SpanExporter) -> None:
        self.inner = inner

    def export(self, spans):
        try:
            result = self.inner.export(spans)
        except Exception as e:  # never raise into the SDK
            result = SpanExportResult.FAILURE
            ledger({"kind": "export_error", "error": type(e).__name__})
        ok = result == SpanExportResult.SUCCESS
        tools = []
        for s in spans:
            if (s.attributes or {}).get("gen_ai.operation.name") == "execute_tool":
                tools.append(format(s.context.span_id, "016x"))
        with _lock:
            _counts["export_ok" if ok else "export_fail"] += 1
        ledger({"kind": "export", "ok": ok, "n_spans": len(spans), "tool_span_ids": tools})
        return result

    def shutdown(self):
        return self.inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000):
        return getattr(self.inner, "force_flush", lambda *a, **k: True)(timeout_millis)


def attribution_rng(seed: int) -> random.Random:
    """The attribution choices' own stream, so they never shift the main rng's traces."""
    return random.Random("attribution:%d" % seed)


def _agent_name(a: dict):
    return a.get("revenium.agent.name") or a.get("gen_ai.agent.name")


def expected_attribution(own: dict, chain, resource: dict) -> dict:
    """What the bridge should send for a tool span (README "What an event carries"; bridge.py _walk/_fallback).

    own: the tool span's attributes; chain: its ancestors nearest first, as (operation, attributes); resource: the
    resource attributes. The walk goes up to and including the nearest invoke_agent, taking the first job,
    organization and product found (the tool span's own first). The agent is the span's own name, else that
    invoke_agent's. Anything still missing comes from the resource.
    """
    agent, job, org, product = _agent_name(own), own.get(JOB), own.get(ORG), own.get(PRODUCT)
    for op, a in chain:
        job, org, product = job or a.get(JOB), org or a.get(ORG), product or a.get(PRODUCT)
        if op == "invoke_agent":
            agent = agent or _agent_name(a)
            break
    return {"agent": agent or resource.get("revenium.agent.name"), "job_id": job or resource.get(JOB),
            "organization": org or resource.get(ORG), "product": product or resource.get(PRODUCT)}


def pick_duration_ns(rng: random.Random) -> int:
    r = rng.random()
    if r < 0.15:
        return 0                                  # exactly 0 ms (start == end)
    if r < 0.25:
        return rng.randint(1_000, 999_999)        # sub-millisecond, floors to 0 ms
    ms = min(8000.0, rng.lognormvariate(3.5, 1.4))  # ~1 ms .. 8 s
    return int(ms * 1_000_000) + rng.randint(0, 999_999)


class Gen:
    def __init__(self, tracer, rng: random.Random, max_tools: int, late_max_s: float, arng: random.Random = None):
        self.tracer = tracer
        self.rng = rng
        self.arng = arng if arng is not None else attribution_rng(0)  # attribution only; never self.rng
        self.max_tools = max_tools
        self.late_max_s = late_max_s
        self.late = []  # (due_monotonic, span, end_ns)
        self.late_lock = threading.Lock()

    def budget_left(self) -> bool:
        return _counts["tool_spans"] < self.max_tools

    def _tool(self, parent_ctx, tool: str, start_ns: int, dur_ns: int, chain, phase: str, nested: bool, orphan: bool,
              agent_ends=None):
        """chain: the ancestors' (operation, attributes), nearest first. agent_ends: how the nearest invoke_agent is
        exported: "normal", "late" (ends long after its tools) or "after_flush" (its tools are flushed first)."""
        rng = self.rng
        end_ns = start_ns + dur_ns
        failed = rng.random() < 0.08
        attrs = {
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": tool,
            "gen_ai.tool.type": "function",
            "gen_ai.tool.call.id": "call_%d" % rng.randint(1, 10**12),
            "gen_ai.tool.call.arguments": "{\"q\": \"soak secret-looking CANARY-ARG\"}",  # content: recipe must strip
        }
        if self.arng.random() < OWN_AGENT_RATE:
            attrs["gen_ai.agent.name"] = self.arng.choice(OWN_AGENTS)  # ADK style: the tool span names its agent
        span = self.tracer.start_span("execute_tool " + tool, context=parent_ctx, kind=SpanKind.INTERNAL,
                                      start_time=start_ns, attributes=attrs)
        err = None
        if failed:
            err = rng.choice(ERRORS)
            span.add_event("exception", {"exception.type": err, "exception.message": "CANARY-EXC soak failure"},
                           timestamp=end_ns)
            span.set_status(Status(StatusCode.ERROR, "CANARY-STATUS soak"))
        sub_end = start_ns
        if tool == "@SOAK@_delegate":
            # nested agent run inside this tool
            sub_ctx = trace.set_span_in_context(span)
            sub_end = self._agent(sub_ctx, rng.choice(SUB_AGENTS), start_ns + 1000, dur_ns, phase, nested=True,
                                  chain=[("execute_tool", attrs)] + list(chain))
            end_ns = max(end_ns, sub_end + 1000)
        span.end(end_time=end_ns)
        ctx = span.get_span_context()
        with _lock:
            _counts["tool_spans"] += 1
        want = expected_attribution(attrs, chain, RESOURCE)
        ledger({
            "kind": "emit", "trace_id": format(ctx.trace_id, "032x"), "span_id": format(ctx.span_id, "016x"),
            "tool": tool, "start_ns": start_ns, "end_ns": end_ns,
            "duration_ms": max(0, (end_ns - start_ns) // 1_000_000),
            "success": not failed, "error_type": err, "nested": nested, "orphan": orphan,
            "phase": phase,
            # what the bridge should send (absent = None = not in the body)
            "agent": want["agent"], "job_id": want["job_id"], "organization": want["organization"],
            "product": want["product"], "own_agent": "gen_ai.agent.name" in attrs, "agent_ends": agent_ends,
        })
        return end_ns

    def _attribution(self, nested: bool) -> dict:
        """job/org/product for an invoke_agent span: always on a top-level agent; a sub-agent has none (40%),
        all of its own (30%) or some of its own (30%)."""
        ar = self.arng
        if not nested:
            return {JOB: "@SOAK@-job-%03d" % ar.randint(1, 40), ORG: ar.choice(ORGS), PRODUCT: ar.choice(PRODUCTS)}
        r = ar.random()
        if r < 0.4:
            return {}
        own = {JOB: "@SOAK@.sub-job-%02d" % ar.randint(1, 20), ORG: ar.choice(SUB_ORGS), PRODUCT: ar.choice(SUB_PRODUCTS)}
        if r < 0.7:
            return own
        keep = [k for k in (JOB, ORG, PRODUCT) if ar.random() < 0.5] or [ar.choice((JOB, ORG, PRODUCT))]
        return {k: own[k] for k in keep}

    def _agent(self, parent_ctx, agent: str, start_ns: int, budget_ns: int, phase: str, nested: bool = False,
               late: bool = False, flush_between: bool = False, chain=()) -> int:
        rng = self.rng
        attrs = {"gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": agent, "gen_ai.agent.id": agent + "-1"}
        attrs.update(self._attribution(nested))
        span = self.tracer.start_span("invoke_agent " + agent, context=parent_ctx, kind=SpanKind.INTERNAL,
                                      start_time=start_ns, attributes=attrs)
        ctx = trace.set_span_in_context(span)
        chain = [("invoke_agent", attrs)] + list(chain)
        ends = "late" if late else ("after_flush" if flush_between else "normal")
        t = start_ns + rng.randint(10_000, 2_000_000)
        n_tools = rng.randint(1, 4) if not nested else rng.randint(1, 3)
        for i in range(n_tools):
            if not self.budget_left():
                break
            if rng.random() < 0.6:  # an LLM call before the tool: must never become a tool event
                c = self.tracer.start_span("chat soak-model", context=ctx, start_time=t,
                                           attributes={"gen_ai.operation.name": "chat",
                                                       "gen_ai.request.model": "@SOAK@-model",
                                                       "gen_ai.usage.input_tokens": rng.randint(10, 900),
                                                       "gen_ai.usage.output_tokens": rng.randint(5, 300)})
                cd = rng.randint(1_000_000, 900_000_000)
                c.end(end_time=t + cd)
                t += cd + 1000
            pool = LEAF_TOOLS if nested else (TOOLS if rng.random() < 0.15 else LEAF_TOOLS)
            tool = rng.choice(pool)
            t = self._tool(ctx, tool, t, pick_duration_ns(rng), chain, phase, nested, False,
                           agent_ends=ends) + rng.randint(0, 500_000)
        end_ns = max(t, start_ns) + rng.randint(1000, 3_000_000)
        if flush_between:
            trace.get_tracer_provider().force_flush(5000)  # tools exported before the agent span exists
        if late:
            delay = rng.uniform(15, self.late_max_s)
            with self.late_lock:
                self.late.append((time.monotonic() + delay, span))  # ends (and exports) later, at real time
        else:
            span.end(end_time=end_ns)
        return end_ns

    def trace_now(self, phase: str) -> None:
        rng = self.rng
        with _lock:
            _counts["traces"] += 1
        r = rng.random()
        # lay the trace out ending about now
        start_ns = time.time_ns() - rng.randint(50_000_000, 4_000_000_000)
        root = otel_context.Context()  # new trace
        if r < 0.08:
            # orphan tool: a root execute_tool span with no agent anywhere above it
            self._tool(root, rng.choice(LEAF_TOOLS), start_ns, pick_duration_ns(rng), (), phase, False, True)
            return
        late = rng.random() < 0.10
        flush_between = (not late) and rng.random() < 0.25
        self._agent(root, rng.choice(AGENTS), start_ns, 0, phase, late=late, flush_between=flush_between)

    def end_due_late(self, force: bool = False) -> None:
        now = time.monotonic()
        with self.late_lock:
            due = [x for x in self.late if force or x[0] <= now]
            self.late = [x for x in self.late if not (force or x[0] <= now)]
        for _, span in due:
            span.end()  # real end time: the agent ran long; its tools went out exports ago


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--endpoint", default="http://127.0.0.1:14318/v1/traces")
    p.add_argument("--ledger", required=True)
    p.add_argument("--duration-s", type=float, required=True)
    p.add_argument("--seed", type=int, required=True)
    p.add_argument("--max-tools", type=int, required=True)
    p.add_argument("--late-max-s", type=float, default=300.0)
    p.add_argument("--steady-gap-s", type=float, default=20.0, help="mean gap between traces in steady phases")
    p.add_argument("--burst-traces", default="15,35")
    p.add_argument("--quiet-min-s", type=float, default=180.0)
    p.add_argument("--quiet-max-s", type=float, default=720.0)
    p.add_argument("--steady-min-s", type=float, default=300.0)
    p.add_argument("--steady-max-s", type=float, default=900.0)
    p.add_argument("--forced-quiet", default="", help="START,LEN seconds: emit nothing in that window (idle connection test)")
    p.add_argument("--rate", type=float, default=0.0, help="constant mode: tool spans per second (load test)")
    p.add_argument("--label", default="", help="constant mode: a label written to the ledger's rate_start/rate_end")
    p.add_argument("--export-batch-size", type=int, default=64, help="BatchSpanProcessor max_export_batch_size")
    a = p.parse_args()

    global _ledger
    _ledger = open(a.ledger, "a", buffering=1)
    rng = random.Random(a.seed)
    provider = TracerProvider(resource=Resource.create(dict(RESOURCE)))
    exp = LedgerExporter(OTLPSpanExporter(endpoint=a.endpoint, timeout=10))
    provider.add_span_processor(BatchSpanProcessor(exp, schedule_delay_millis=1000, max_export_batch_size=a.export_batch_size,
                                                   max_queue_size=20000))
    trace.set_tracer_provider(provider)
    tracer = trace.get_tracer("rteb-@SOAK@-generator", "1")
    g = Gen(tracer, rng, a.max_tools, a.late_max_s, arng=attribution_rng(a.seed))

    t0 = time.monotonic()
    t_end = t0 + a.duration_s
    fq = tuple(float(x) for x in a.forced_quiet.split(",")) if a.forced_quiet else None
    fq_done = [False]

    def hold():
        # Total silence inside the forced-quiet window: no new traces and no late ends.
        if fq and not fq_done[0] and t0 + fq[0] <= time.monotonic() < t0 + fq[0] + fq[1]:
            ledger({"kind": "phase", "phase": "forced_quiet", "counts": dict(_counts), "len_s": fq[1]})
            time.sleep(max(0.0, t0 + fq[0] + fq[1] - time.monotonic()))
            fq_done[0] = True

    ledger({"kind": "start", "seed": a.seed, "duration_s": a.duration_s, "max_tools": a.max_tools,
            "wall_ns": time.time_ns()})
    if a.rate > 0:
        # constant mode: emit whole traces so the tool-span count tracks rate * elapsed
        ledger({"kind": "rate_start", "label": a.label, "rate": a.rate, "wall": time.time()})
        r0 = time.monotonic()
        while time.monotonic() < t_end and g.budget_left():
            g.trace_now("rate")
            g.end_due_late()
            d = r0 + _counts["tool_spans"] / a.rate - time.monotonic()
            if d > 0:
                time.sleep(min(d, max(0.0, t_end - time.monotonic())))
        ledger({"kind": "rate_end", "label": a.label, "rate": a.rate, "wall": time.time(), "counts": dict(_counts)})
        t_end = time.monotonic()  # skip the phase loop below
    bmin, bmax = (int(x) for x in a.burst_traces.split(","))
    phases = ["steady", "burst", "quiet"]
    pi = 0
    while time.monotonic() < t_end and g.budget_left():
        phase = phases[pi % 3]
        pi += 1
        ledger({"kind": "phase", "phase": phase, "counts": dict(_counts)})
        if phase == "steady":
            ph_end = min(t_end, time.monotonic() + rng.uniform(a.steady_min_s, a.steady_max_s))
            while time.monotonic() < ph_end and g.budget_left():
                hold()
                g.trace_now(phase)
                g.end_due_late()
                time.sleep(min(rng.expovariate(1.0 / a.steady_gap_s), max(0.0, ph_end - time.monotonic())))
        elif phase == "burst":
            n = rng.randint(bmin, bmax)
            for _ in range(n):
                if not g.budget_left() or time.monotonic() >= t_end:
                    break
                hold()
                g.trace_now(phase)
                time.sleep(rng.uniform(0.0, 0.8))
            g.end_due_late()
        else:
            ph_end = min(t_end, time.monotonic() + rng.uniform(a.quiet_min_s, a.quiet_max_s))
            while time.monotonic() < ph_end:
                hold()
                g.end_due_late()
                time.sleep(1.0)
    # let outstanding late parents end at their time (bounded), then flush
    deadline = time.monotonic() + a.late_max_s + 5
    while g.late and time.monotonic() < deadline:
        g.end_due_late()
        time.sleep(1.0)
    g.end_due_late(force=True)
    provider.force_flush(30000)
    provider.shutdown()
    ledger({"kind": "end", "counts": dict(_counts), "wall_ns": time.time_ns()})
    _ledger.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
