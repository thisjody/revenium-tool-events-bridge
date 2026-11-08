"""MCP tool calls under an agent framework: what the bridge bills today.

The span shape is the one OpenTelemetry's MCP semantic conventions document
(open-telemetry/semantic-conventions-genai, docs/gen-ai/mcp.md and
model/mcp/spans.yaml, read at e6658f1; moved there from
open-telemetry/semantic-conventions docs/gen-ai/mcp.md in #3696):

- the MCP client span: kind CLIENT, named ``{mcp.method.name} {target}``
  ("tools/call lookup"), ``mcp.method.name`` required, ``gen_ai.tool.name``
  conditionally required for a tool, ``gen_ai.operation.name`` Recommended and
  "SHOULD be set to execute_tool when the operation describes a tool call";
- the MCP server span: kind SERVER, the same name and attributes, its parent
  the client span ("The MCP client span becomes a parent of the MCP server
  span regardless of transport used"), the context carried in
  ``params._meta.traceparent``;
- "If the MCP instrumentation can reliably detect that outer GenAI
  instrumentation is already tracing the tool execution, it SHOULD NOT create a
  separate span." That is a SHOULD, conditional on detection, so a framework
  ``execute_tool`` span over an MCP client span over an MCP server span is a
  conformant trace.

The bridge selects by ``gen_ai.operation.name == execute_tool`` and a usable
tool name, one event per qualifying span (transactionId = uuid5 of trace id and
span id). These tests document that behaviour; they do not change it.
"""

import json

import spans as S
from conftest import assert_valid_event, http_sender, run_lines
from revenium_tool_events.events import transaction_id

AGENT, TOOL, MCP_CLIENT, MCP_SERVER, LIST = "a" * 16, "b" * 16, "c" * 16, "d" * 16, "e" * 16
T0 = 1_762_000_000_000_000_000
SPAN_KIND_SERVER, SPAN_KIND_CLIENT = 2, 3  # OTLP SpanKind
ATTRIBUTION = {"revenium.job.id": "job-mcp-1", "revenium.organization.name": "Acme Corp",
               "revenium.product.name": "Support Desk"}
APP = {"service.name": "agent-app"}
SERVER = {"service.name": "mcp-weather-server"}


def _mcp(span_id, parent, kind, op=True, tool_name=True, method="tools/call", start=T0, dur_ms=20):
    """An MCP span as the conventions describe it; ``op``/``tool_name`` drop the Recommended/conditional attributes."""
    attrs = {"mcp.method.name": method, "jsonrpc.request.id": "7", "mcp.session.id": "sess-1",
             "mcp.protocol.version": "2025-11-25", "network.transport": "pipe"}
    if op:
        attrs["gen_ai.operation.name"] = "execute_tool"
    if tool_name:
        attrs["gen_ai.tool.name"] = "lookup"
    sp = S.span(span_id, parent, f"{method} lookup" if tool_name else method, attrs, start=start, dur_ms=dur_ms)
    sp["kind"] = kind
    return sp


def _line(resource, scope, *spans):
    req = {"resourceSpans": [{
        "resource": {"attributes": [S.attr(k, v) for k, v in resource.items()]},
        "scopeSpans": [{"scope": {"name": scope}, "spans": list(spans)}],
    }]}
    return (json.dumps(req) + "\n").encode()


def _trace(op=True, tool_name=True, framework_span=True):
    """One logical tool call, exported in the order the processes end their spans.

    The MCP server process exports first (its span ends first, from another
    service), then the app exports the client and framework tool spans, and
    the agent span, which ends last, comes in a later batch.
    """
    client_parent = TOOL if framework_span else AGENT
    server = _line(SERVER, "opentelemetry.instrumentation.mcp",
                   _mcp(MCP_SERVER, MCP_CLIENT, SPAN_KIND_SERVER, op, tool_name, start=T0 + 4_000_000, dur_ms=10))
    app_spans = [_mcp(MCP_CLIENT, client_parent, SPAN_KIND_CLIENT, op, tool_name, start=T0 + 2_000_000, dur_ms=16)]
    if framework_span:
        app_spans.append(S.tool(TOOL, AGENT, "lookup", start=T0, dur_ms=20))
    app = _line(APP, "opentelemetry.instrumentation.mcp", *app_spans)
    agent = _line(APP, "test.scope", S.agent(AGENT, "", "support_agent", attrs=ATTRIBUTION, start=T0 - 1_000_000,
                                             dur_ms=40))
    return [server, app, agent]


def _billed(revenium):
    """{transactionId: body} for every event the fake Revenium stored (billed)."""
    assert len(revenium.billed) == len(set(revenium.billed))  # no key stored twice
    return {k: json.loads(revenium.stored[k]) for k in revenium.billed}


def _tid(span_id):
    return transaction_id(S.TRACE, span_id)


def _assert_same_attribution(events):
    for e in events:
        assert_valid_event(e)
        assert e["toolId"] == "lookup"
        assert e["traceId"] == S.TRACE
        assert e["agent"] == "support_agent"
        assert e["agenticJobId"] == "job-mcp-1"
        assert e["organizationName"] == "Acme Corp"
        assert e["productName"] == "Support Desk"


def test_known_limit_mcp_instrumented_tool_call_bills_once_per_execute_tool_span(tmp_path, revenium):
    """KNOWN LIMIT: framework execute_tool -> MCP client tools/call -> MCP server tools/call is billed three times.

    All three spans carry gen_ai.operation.name=execute_tool and gen_ai.tool.name,
    as the MCP conventions recommend, so each is a tool run to the bridge. Each
    gets its own transactionId (from its own span id), so Revenium's
    idempotency does not fold them: three distinct events, same toolId, same
    trace, same agent/job/org/product (the server span walks up through the
    client and framework spans to the invoke_agent). --skip-tool does not help:
    it matches by tool name, and all three layers carry the same name, so it
    would drop all three. Only one span layer may mark the call execute_tool.
    """
    run_lines(_trace(), tmp_path, sender=http_sender(revenium))
    billed = _billed(revenium)
    assert set(billed) == {_tid(TOOL), _tid(MCP_CLIENT), _tid(MCP_SERVER)}
    assert len(revenium.requests) == 3
    _assert_same_attribution(billed.values())
    assert {e["usageMetadata"]["spanId"] for e in billed.values()} == {TOOL, MCP_CLIENT, MCP_SERVER}
    # one logical call, three line items: nothing in the bodies says which is the "real" one
    assert {e["durationMs"] for e in billed.values()} == {20, 16, 10}


def test_known_limit_mcp_client_and_server_spans_alone_bill_twice(tmp_path, revenium):
    """KNOWN LIMIT: with MCP instrumentation only (no framework tool span), client and server spans bill twice."""
    run_lines(_trace(framework_span=False), tmp_path, sender=http_sender(revenium))
    billed = _billed(revenium)
    assert set(billed) == {_tid(MCP_CLIENT), _tid(MCP_SERVER)}
    _assert_same_attribution(billed.values())


def test_mcp_spans_without_execute_tool_operation_are_not_billed(tmp_path, revenium):
    """gen_ai.operation.name is only Recommended on MCP spans; MCP spans without it are not billed.

    Only the framework's execute_tool span is billed, once, with the full
    attribution of its invoke_agent.
    """
    run_lines(_trace(op=False), tmp_path, sender=http_sender(revenium))
    billed = _billed(revenium)
    assert set(billed) == {_tid(TOOL)}
    _assert_same_attribution(billed.values())


def test_mcp_execute_tool_span_without_a_tool_name_is_not_billed(tmp_path, revenium):
    """An MCP span marked execute_tool but with no gen_ai.tool.name (which the conventions require for a tool call)
    names no usable tool: its span name "tools/call" is not the "execute_tool <name>" fallback. Not billed."""
    run_lines(_trace(tool_name=False), tmp_path, sender=http_sender(revenium))
    assert set(_billed(revenium)) == {_tid(TOOL)}


def test_mcp_non_tool_request_is_not_billed(tmp_path, revenium):
    """A tools/list span (no tool call: the conventions say SHOULD NOT set execute_tool) is not billed."""
    lines = [_line(APP, "opentelemetry.instrumentation.mcp",
                   _mcp(LIST, AGENT, SPAN_KIND_CLIENT, op=False, tool_name=False, method="tools/list")),
             _line(APP, "test.scope", S.agent(AGENT, "", "support_agent", attrs=ATTRIBUTION))]
    run_lines(lines, tmp_path, sender=http_sender(revenium))
    assert revenium.billed == [] and revenium.requests == []
