"""Build small OTLP/JSON export lines by hand for targeted tests."""

import json

TRACE = "0af7651916cd43dd8448eb211c80319c"


def attr(key, value):
    if isinstance(value, bool):
        v = {"boolValue": value}
    elif isinstance(value, int):
        v = {"intValue": str(value)}
    else:
        v = {"stringValue": value}
    return {"key": key, "value": v}


def span(span_id, parent="", name="", attrs=None, status=0, status_message="", events=None,
         start=1_762_000_000_000_000_000, dur_ms=25, trace=TRACE):
    sp = {
        "traceId": trace,
        "spanId": span_id,
        "name": name,
        "kind": 1,
        "startTimeUnixNano": str(start),
        "endTimeUnixNano": str(start + dur_ms * 1_000_000),
        "attributes": [attr(k, v) for k, v in (attrs or {}).items()],
        "status": {"code": status, **({"message": status_message} if status_message else {})},
    }
    if parent:
        sp["parentSpanId"] = parent
    if events:
        sp["events"] = events
    return sp


def tool(span_id, parent, name, **extra):
    return span(span_id, parent, f"execute_tool {name}",
                {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": name, **extra.pop("attrs", {})}, **extra)


def agent(span_id, parent, name="agent_a", **extra):
    return span(span_id, parent, f"invoke_agent {name}",
                {"gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": name, **extra.pop("attrs", {})}, **extra)


def line(*spans, resource=None):
    req = {"resourceSpans": [{
        "resource": {"attributes": [attr(k, v) for k, v in (resource or {"service.name": "t"}).items()]},
        "scopeSpans": [{"scope": {"name": "test.scope"}, "spans": list(spans)}],
    }]}
    return (json.dumps(req) + "\n").encode()
