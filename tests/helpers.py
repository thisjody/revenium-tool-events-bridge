"""Small builders shared by the test_gaps_* files."""

from __future__ import annotations

import spans as S
from conftest import run_lines
from revenium_tool_events.events import transaction_id
from revenium_tool_events.otlp import Span

DAY = 86400.0
T0 = 1_762_000_000_000_000_000
A, B, C = "a" * 16, "b" * 16, "c" * 16


def one_event(lines, tmp_path, **kw):
    """Run the bridge over ``lines`` and return the one event it sent."""
    _, sender = run_lines(lines, tmp_path, **kw)
    (event,) = sender.events()
    return event


def span_obj(**kw):
    """A parsed tool span, as the bridge's OTLP reader returns it."""
    base = dict(trace_id=S.TRACE, span_id=B, parent_span_id="", name="execute_tool lookup",
                start_ns=T0, end_ns=T0 + 25_000_000, status_code=0, scope_name="test.scope",
                attrs={"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "lookup"}, resource={})
    base.update(kw)
    return Span(**base)


def good_body(**over):
    """A tool event body that passes local validation."""
    body = {"transactionId": transaction_id(S.TRACE, B), "toolId": "lookup", "operation": "execute",
            "durationMs": 1, "success": True, "timestamp": "2025-11-01T12:00:00.000Z"}
    body.update(over)
    return body


def tool_line(i):
    """One input line: an agent span and its tool span, with ids and start time from ``i``."""
    a, t = f"{i:x}".rjust(16, "a"), f"{i:x}".rjust(16, "b")
    return S.line(S.agent(a, ""), S.tool(t, a, "lookup", start=T0 + i))
