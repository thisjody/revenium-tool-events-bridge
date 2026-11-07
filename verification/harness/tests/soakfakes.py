"""Offline stand-ins for the soak's live path, for the attribution tests.

- ``install_fake_otel()`` puts a minimal OpenTelemetry API/SDK into sys.modules: exactly the surface generator.py
  uses (start_span, set_span_in_context, force_flush, Status, SpanKind, the SDK class names it imports). Ended
  spans queue in the tracer; ``FakeTracer.export()`` closes one export batch, as BatchSpanProcessor would on its
  1 s schedule, and ``force_flush`` (the generator's flush_between path) does the same.
- ``collector_lines()`` turns those batches into the collector file exporter's OTLP/JSON lines, applying the
  recipe's own span and resource keep-lists (read from the rendered collector.tmpl.yaml, not copied here) and its
  gen_ai.agent.name -> revenium.agent.name copy.
- ``run_generator()`` drives the real generator.Gen through traces with the fake tracer.
- ``run_bridge()`` runs a bridge src/ tree (the repo's, or a mutated copy) over those lines in a subprocess, with a
  sender that answers 201 to everything, so its state.db holds the outbox bodies the reconcile reads.
- ``oracle()`` is the attribution rule written from the README, independent of the generator's own code.

No network, no keys, no OTel SDK.
"""
from __future__ import annotations

import importlib.util
import json
import os
import random
import re
import subprocess
import sys
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))


# ---------------------------------------------------------------- fake OpenTelemetry
class _Ctx:
    def __init__(self, trace_id, span_id):
        self.trace_id, self.span_id = trace_id, span_id


class FakeSpan:
    def __init__(self, tracer, name, parent, start_ns, attrs):
        self.tracer = tracer
        self.name = name
        self.parent = parent
        self.trace_id = parent.trace_id if parent is not None else tracer.rng.getrandbits(128) or 1
        self.span_id = tracer.rng.getrandbits(64) or 1
        self.start_ns = start_ns if start_ns is not None else time.time_ns()
        self.end_ns = None
        self.attributes = dict(attrs or {})
        self.events = []
        self.status_code = 0

    @property
    def context(self):
        return _Ctx(self.trace_id, self.span_id)

    def get_span_context(self):
        return self.context

    def add_event(self, name, attributes=None, timestamp=None):
        self.events.append((name, dict(attributes or {})))

    def set_status(self, status):
        self.status_code = status.status_code

    def end(self, end_time=None):
        assert self.end_ns is None, "span ended twice"
        self.end_ns = end_time if end_time is not None else time.time_ns()
        self.tracer.finished.append(self)


class FakeTracer:
    def __init__(self, seed=1):
        self.rng = random.Random(seed)
        self.finished = []
        self.batches = []
        self.all = []

    def start_span(self, name, context=None, kind=None, start_time=None, attributes=None):
        parent = (context or {}).get("span")
        s = FakeSpan(self, name, parent, start_time, attributes)
        self.all.append(s)
        return s

    def export(self):
        if self.finished:
            self.batches.append(self.finished)
            self.finished = []


class _Provider:
    tracer = None

    def force_flush(self, timeout_millis=30000):
        if self.tracer is not None:
            self.tracer.export()
        return True


PROVIDER = _Provider()


def install_fake_otel():
    def mod(name, **kw):
        m = types.ModuleType(name)
        m.__dict__.update(kw)
        sys.modules[name] = m
        return m

    class Context(dict):
        pass

    class Status:
        def __init__(self, status_code, description=None):
            self.status_code = status_code

    class StatusCode:
        UNSET, OK, ERROR = 0, 1, 2

    class SpanKind:
        INTERNAL = 1

    class SpanExportResult:
        SUCCESS, FAILURE = 0, 1

    class _Any:
        def __init__(self, *a, **k):
            pass

        @classmethod
        def create(cls, *a, **k):
            return cls()

    root = mod("opentelemetry")
    root.context = mod("opentelemetry.context", Context=Context)
    root.trace = mod("opentelemetry.trace", set_span_in_context=lambda span: {"span": span},
                     get_tracer_provider=lambda: PROVIDER, Status=Status, StatusCode=StatusCode, SpanKind=SpanKind)
    mod("opentelemetry.exporter")
    mod("opentelemetry.exporter.otlp")
    mod("opentelemetry.exporter.otlp.proto")
    mod("opentelemetry.exporter.otlp.proto.http")
    mod("opentelemetry.exporter.otlp.proto.http.trace_exporter", OTLPSpanExporter=_Any)
    mod("opentelemetry.sdk")
    mod("opentelemetry.sdk.resources", Resource=_Any)
    mod("opentelemetry.sdk.trace", TracerProvider=_Any)
    mod("opentelemetry.sdk.trace.export", BatchSpanProcessor=_Any, SpanExporter=_Any, SpanExportResult=SpanExportResult)


def load_generator(path, modname):
    install_fake_otel()
    spec = importlib.util.spec_from_file_location(modname, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def run_generator(gen, ledger_path, seed, n_traces, gen_kwargs=None):
    """Drive gen.Gen for n_traces with a fake tracer. Late parents end a few batches after their tools."""
    tracer = FakeTracer(seed)
    PROVIDER.tracer = tracer
    gen._ledger = open(ledger_path, "a")
    for k in gen._counts:
        gen._counts[k] = 0
    g = gen.Gen(tracer, random.Random(seed), 10 ** 9, 30.0, **(gen_kwargs or {}))
    phases = ("steady", "burst", "quiet")
    for i in range(n_traces):
        g.trace_now(phases[i % 3])
        tracer.export()
        if i % 4 == 3:
            g.end_due_late(force=True)  # late parents end now, several exports after their tools went out
            tracer.export()
    g.end_due_late(force=True)
    tracer.export()
    gen._ledger.close()
    return tracer


def ledger_emits(path):
    out = []
    with open(path) as f:
        for line in f:
            r = json.loads(line)
            if r["kind"] == "emit":
                out.append(r)
    return out


# ---------------------------------------------------------------- the collector recipe, from the rendered yaml
def _keep_regex(yaml_text, context):
    m = re.search(r'keep_matching_keys\(%s\.attributes, "(.*)"\)' % context, yaml_text)
    assert m, f"collector recipe has no {context} keep-list"
    return re.compile(m.group(1).replace("\\\\", "\\"))


def _attr(k, v):
    if isinstance(v, bool):
        return {"key": k, "value": {"boolValue": v}}
    if isinstance(v, int):
        return {"key": k, "value": {"intValue": str(v)}}
    return {"key": k, "value": {"stringValue": str(v)}}


def collector_lines(tracer, collector_yaml, resource):
    text = open(collector_yaml).read()
    keep_span, keep_res = _keep_regex(text, "span"), _keep_regex(text, "resource")
    res = [_attr(k, v) for k, v in resource.items() if keep_res.match(k)]
    lines = []
    for batch in tracer.batches:
        spans = []
        for s in batch:
            a = {k: v for k, v in s.attributes.items() if keep_span.match(k)}
            if a.get("gen_ai.agent.name") is not None and a.get("revenium.agent.name") is None:
                a["revenium.agent.name"] = a["gen_ai.agent.name"]  # transform/agent_name
            sp = {"traceId": format(s.trace_id, "032x"), "spanId": format(s.span_id, "016x"), "name": s.name,
                  "kind": 1, "startTimeUnixNano": str(s.start_ns), "endTimeUnixNano": str(s.end_ns),
                  "attributes": [_attr(k, v) for k, v in a.items()], "status": {"code": s.status_code}}
            if s.parent is not None:
                sp["parentSpanId"] = format(s.parent.span_id, "016x")
            ev = [{"name": n, "attributes": [_attr("exception.type", x["exception.type"])]}
                  for n, x in s.events if n == "exception"]
            if ev:
                sp["events"] = ev
            spans.append(sp)
        req = {"resourceSpans": [{"resource": {"attributes": res},
                                  "scopeSpans": [{"scope": {"name": "rteb-generator"}, "spans": spans}]}]}
        lines.append(json.dumps(req) + "\n")
    return lines


# ---------------------------------------------------------------- the attribution rule, from the README
JOB, ORG, PROD = "revenium.job.id", "revenium.organization.name", "revenium.product.name"


def _agent_name(a):
    return a.get("revenium.agent.name") or a.get("gen_ai.agent.name")


def oracle(tool_span, resource):
    """README 'What an event carries': agent = the span's own name, else the nearest invoke_agent ancestor's, else
    the resource's. Job/org/product = the first found on the span or its ancestors, up to and including the nearest
    invoke_agent span; otherwise the resource."""
    a = tool_span.attributes
    agent, job, org, prod = _agent_name(a), a.get(JOB), a.get(ORG), a.get(PROD)
    p = tool_span.parent
    while p is not None:
        job, org, prod = job or p.attributes.get(JOB), org or p.attributes.get(ORG), prod or p.attributes.get(PROD)
        if p.attributes.get("gen_ai.operation.name") == "invoke_agent":
            agent = agent or _agent_name(p.attributes)
            break
        p = p.parent
    return {"agent": agent or resource.get("revenium.agent.name"), "job_id": job or resource.get(JOB),
            "organization": org or resource.get(ORG), "product": prod or resource.get(PROD)}


def nearest_agent(span):
    p = span.parent
    while p is not None and p.attributes.get("gen_ai.operation.name") != "invoke_agent":
        p = p.parent
    return p


# ---------------------------------------------------------------- the bridge, from a src/ tree
DRIVER = r'''
import sys
src, lines, state = sys.argv[1:4]
sys.path.insert(0, src)
from revenium_tool_events.bridge import Bridge
from revenium_tool_events.sender import SENT, SendResult
from revenium_tool_events.store import Store

class Ok:
    def send(self, transaction_id, body):
        return SendResult(SENT, 201)

# Ingest and flush as tail mode does, without the CLI or any Config flag. Pacing sleeps are skipped; no
# tick(), so the wait-expiry path is not run here.
b = Bridge(Store(state), Ok(), sleep=lambda s: None)

def flush_all(b):
    while b.flush().get("more"):
        pass

off = 0
with open(lines, "rb") as f:
    for line in f:
        off += len(line)
        b.ingest_line(line, off)
        flush_all(b)
# No drain(): tail mode never calls it. Every parent is in the file, so nothing may still be pending.
left = b.store.pending()
assert not left, 'still pending after the whole file: %d' % len(left)
b.close()
'''


def run_bridge(src, lines_path, state_path, tmp):
    driver = os.path.join(tmp, "bridge_driver.py")
    with open(driver, "w") as f:
        f.write(DRIVER)
    os.makedirs(os.path.dirname(state_path), exist_ok=True)
    r = subprocess.run([sys.executable, "-I", driver, src, lines_path, state_path], capture_output=True, text=True,
                       timeout=300)
    assert r.returncode == 0, r.stderr[-3000:]
