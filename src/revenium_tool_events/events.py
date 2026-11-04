"""Turn one ``execute_tool`` span into one Revenium tool event.

The event is built from an allow-list. A field is set only from a span value
that is an identifier (a tool name, an agent name, an id), never from free
text. Tool arguments, tool results, prompts, exception messages and span
status messages are not read by ``otlp.py`` at all, and nothing here could
forward them if they were.

The body is built only from the span, its ancestors and its resource, and
encoded canonically, so a replay of the same spans builds the same bytes. That
is what lets the ``Idempotency-Key`` be the ``transactionId``: Revenium replays
an identical request instead of storing it twice. (A replay that resolves
differently, for example one sent unattributed after a timeout and later
replayed with its agent, gets a 409 mismatch; the bridge counts that as
delivered, because Revenium already holds an event for that tool run.)
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Mapping, Optional

from .otlp import STATUS_ERROR, Span

# Fixed namespace: transactionId = uuid5(NS, "<trace_id>:<span_id>"). One tool
# span -> one id, on every replay, on every bridge instance.
TOOL_EVENT_NAMESPACE = uuid.UUID("6f1f3c0e-5b7a-4d1e-9a52-3e0b8c6d2a41")

# Revenium's published pattern for agenticJobId.
_JOB_ID = re.compile(r"^(?!types$|conversion-funnel$)[a-zA-Z0-9][a-zA-Z0-9._-]{0,254}$")
# An identifier-shaped value: what tool names, agent names, ids and error
# classes look like. Anything else (spaces, quotes, braces, newlines) is free
# text and is dropped.
_IDENT = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.:/@+-]{0,127}$")
# Agent and organization names may carry spaces ("Billing Support Squad").
_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_ .:/@+-]{0,127}$")


# The only GenAI operation that becomes a tool event. Selection is a positive
# allow-list: chat, embeddings, invoke_agent, create_agent and any operation
# not named here are never emitted. LLM spans are already metered as
# completions; agent spans are read only to learn the agent's name.
EMIT_OPERATIONS = frozenset({"execute_tool"})



def is_tool_run(span: Span) -> bool:
    """An ``execute_tool`` span that names a real tool.

    A tool name must be an identifier. That also rules out ADK's placeholder
    "(merged tools)" span, which wraps parallel calls that each have their own
    span: counting the wrapper would double-bill.
    """
    return span.operation in EMIT_OPERATIONS and tool_name(span) is not None


def transaction_id(trace_id: str, span_id: str) -> str:
    return str(uuid.uuid5(TOOL_EVENT_NAMESPACE, f"{trace_id}:{span_id}"))


def _ident(value: Optional[str]) -> Optional[str]:
    return value if value and _IDENT.match(value) else None


def _name(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    value = value.strip()
    return value if _NAME.match(value) else None


def tool_name(span: Span) -> Optional[str]:
    name = span.attrs.get("gen_ai.tool.name")
    if not name:
        # Name-only fallback for instrumentations that omit gen_ai.tool.name;
        # the span was already selected by its operation attribute.
        if span.name.startswith("execute_tool "):
            name = span.name[len("execute_tool "):].split(" ", 1)[0]
    return _ident(name.strip()) if name else None


def _timestamp(ns: int) -> str:
    dt = datetime.fromtimestamp(ns / 1e9, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def build_event(
    span: Span,
    *,
    agent: Optional[str],
    job_id: Optional[str],
    organization: Optional[str],
    product: Optional[str],
) -> Optional[Dict[str, Any]]:
    """The tool event for ``span``, or None when it is not a tool run or names no usable tool.

    The event never carries tokens or ``costUsd``: model calls under a tool are
    metered on their own as completions, and the tool's price comes from the
    Revenium tool registry.
    """
    if not is_tool_run(span):
        return None
    tool = tool_name(span)
    if tool is None:
        return None
    failed = span.status_code == STATUS_ERROR or bool(span.attrs.get("error.type"))
    duration_ms = max(0, (span.end_ns - span.start_ns) // 1_000_000) if span.end_ns else 0

    event: Dict[str, Any] = {
        "transactionId": transaction_id(span.trace_id, span.span_id),
        "toolId": tool,
        "operation": "execute",
        "durationMs": int(duration_ms),
        "success": not failed,
        "timestamp": _timestamp(span.start_ns),
        "traceId": span.trace_id,
    }
    if failed:
        # The error's class only (OTel error.type), never its message.
        event["errorMessage"] = _ident(span.attrs.get("error.type")) or "error"
    if _name(agent):
        event["agent"] = _name(agent)
    if job_id and _JOB_ID.match(job_id):
        event["agenticJobId"] = job_id
    if _name(organization):
        event["organizationName"] = _name(organization)
    if _name(product):
        event["productName"] = _name(product)

    meta: Dict[str, str] = {"spanId": span.span_id}
    for key, attr in (
        ("toolType", "gen_ai.tool.type"),
        ("toolCallId", "gen_ai.tool.call.id"),
        ("agentId", "gen_ai.agent.id"),
    ):
        value = _ident(span.attrs.get(attr))
        if value:
            meta[key] = value
    scope = _ident(span.scope_name)
    if scope:
        meta["instrumentationScope"] = scope
    event["usageMetadata"] = meta
    return event


def encode(event: Mapping[str, Any]) -> str:
    """Canonical JSON: the same event always encodes to the same bytes."""
    return json.dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
