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
# Agent, organization and product names may carry spaces ("Billing Support
# Squad"), but at most four words and no run of 8 or more digits (with spaces or
# dashes between them), so a sentence or a card number is not a name.
_NAME = re.compile(r"^(?=.{1,128}$)(?!.*\d[\d -]{6,}\d)[A-Za-z0-9_][A-Za-z0-9_.:/@+-]*(?: [A-Za-z0-9_.:/@+-]+){0,3}$")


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
    return value if value and _IDENT.fullmatch(value) else None


def _name(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    value = value.strip()
    return value if _NAME.fullmatch(value) else None


def tool_name(span: Span) -> Optional[str]:
    name = span.attrs.get("gen_ai.tool.name")
    if not name:
        # Name-only fallback for instrumentations that omit gen_ai.tool.name;
        # the span was already selected by its operation attribute.
        if span.name.startswith("execute_tool "):
            name = span.name[len("execute_tool "):].split(" ", 1)[0]
    return _ident(name.strip()) if name else None


def valid_job_id(job_id: Optional[str]) -> bool:
    """Revenium's agenticJobId rule, applied the way the server applies it.

    ``fullmatch``, as in revenium-python-sdk's ``is_valid_agentic_job_id``:
    Python's ``$`` also matches before a trailing newline, so ``.match()``
    would pass ``"job-1\\n"``, which the server refuses with a 400 that loses
    the whole event, not just its job.
    """
    return isinstance(job_id, str) and _JOB_ID.fullmatch(job_id) is not None


# A toolId that carries a per-call value. Revenium registers every toolId it
# has not seen as a new $0 tool, so an id, a URL or a timestamp in the toolId
# would add a registry row per call and leave every one of those calls unpriced.
_DYNAMIC_TOOL_ID = re.compile(
    r"://"                                                                # a URL
    r"|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"  # a UUID
    r"|(?=[0-9a-fA-F]*[0-9])[0-9a-fA-F]{16,}"                            # a hex id (span ids, hashes)
    r"|[0-9]{8,}"                                                         # a long number (timestamps, row ids)
)


def dynamic_tool_id(tool_id: str) -> bool:
    """True when ``tool_id`` looks like it carries a per-call value rather than naming a tool."""
    return bool(_DYNAMIC_TOOL_ID.search(tool_id))


def _timestamp(ns: int) -> str:
    # Integer arithmetic: ns / 1e9 is a float, and datetime rounds it to the microsecond, so an
    # end 0.5 us before a millisecond boundary was stamped with the next millisecond (or second).
    secs, rem = divmod(ns, 1_000_000_000)
    dt = datetime.fromtimestamp(secs, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{rem // 1_000_000:03d}Z"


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
    if not span.start_ns or not span.end_ns or span.end_ns < span.start_ns:
        raise ValueError("span start/end time missing or out of range")  # never send a 1970 event
    # Any error.type is a failure, a free-text one too (kept as "" by the reader, its text dropped).
    failed = span.status_code == STATUS_ERROR or "error.type" in span.attrs
    duration_ms = max(0, (span.end_ns - span.start_ns) // 1_000_000) if span.end_ns else 0

    event: Dict[str, Any] = {
        "transactionId": transaction_id(span.trace_id, span.span_id),
        "toolId": tool,
        "operation": "execute",
        "durationMs": int(duration_ms),
        "success": not failed,
        # When the call finished, as Revenium's Python, Node and Go SDKs stamp it.
        "timestamp": _timestamp(span.end_ns or span.start_ns),
        "traceId": span.trace_id,
    }
    if failed:
        # The error's class only (OTel error.type), never its message.
        event["errorMessage"] = _ident(span.attrs.get("error.type")) or "error"
    if _name(agent):
        event["agent"] = _name(agent)
    if valid_job_id(job_id):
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


# ToolEventMetadataResource, as published: field -> accepted JSON types.
_STR, _OPT_STR = (str,), (str, type(None))
_FIELDS = {
    "transactionId": _OPT_STR, "toolId": _STR, "operation": _OPT_STR, "durationMs": (int,),
    "success": (bool,), "errorMessage": _OPT_STR, "costUsd": (int, float, type(None)),
    "timestamp": _STR, "agent": _OPT_STR, "organizationName": _OPT_STR, "productName": _OPT_STR,
    "subscriberCredential": _OPT_STR, "workflowId": _OPT_STR, "agenticJobId": _OPT_STR,
    "traceId": _OPT_STR, "usageMetadata": (dict, type(None)),
}
_ISO_UTC = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,9})?Z")
_KEY = re.compile(r"[!-~]{1,255}")


def invalid(event: Any) -> Optional[str]:
    """Why ``event`` would be refused, checked locally before it is sent; None when it is fine.

    Mirrors the published ToolEventMetadataResource (required toolId and
    timestamp, field types, the agenticJobId pattern) plus what the bridge
    itself promises: a UUID transactionId usable as the Idempotency-Key and an
    explicit ``success``. An event that fails here is never sent, so a bad
    body can't earn the key a 4xx (Revenium cools a key down after sustained
    4xx, which would also slow its completion metering).
    """
    if not isinstance(event, dict):
        return "not an object"
    for key, value in event.items():
        types = _FIELDS.get(key)
        if types is None:
            return f"unknown field {key}"
        if isinstance(value, bool) and bool not in types:
            return f"{key} has the wrong type"
        if not isinstance(value, types):
            return f"{key} has the wrong type"
    if not event.get("toolId"):
        return "toolId is missing"
    if not isinstance(event.get("timestamp"), str) or not _ISO_UTC.fullmatch(event["timestamp"]):
        return "timestamp is missing or not ISO 8601 UTC"
    if "success" not in event:
        return "success is not set"
    if isinstance(event.get("durationMs"), int) and event["durationMs"] < 0:
        return "durationMs is negative"
    if event.get("agenticJobId") is not None and not valid_job_id(event["agenticJobId"]):
        return "agenticJobId does not match Revenium's pattern"
    tid = event.get("transactionId")
    try:
        if not isinstance(tid, str) or str(uuid.UUID(tid)) != tid or not _KEY.fullmatch(tid):
            return "transactionId is not a UUID"
    except ValueError:
        return "transactionId is not a UUID"
    return None


_META_KEYS = frozenset({"spanId", "toolType", "toolCallId", "agentId", "instrumentationScope"})


def _is_ident(value: Any) -> bool:
    return isinstance(value, str) and _ident(value) is not None


def off_allow_list(event: Mapping[str, Any]) -> Optional[str]:
    """Why a body holds something ``build_event`` never writes; None when it is clean.

    ``invalid`` checks a body against Revenium's schema. This checks it against
    the bridge's own allow-list, so a row written into the outbox by anything
    but ``build_event`` (free text in a name, a credential, extra metadata) is
    dead-lettered instead of sent.
    """
    for key in ("costUsd", "subscriberCredential", "workflowId"):
        if key in event:
            return f"{key} is never sent by the bridge"
    if event.get("operation") not in (None, "execute"):
        return "operation is not execute"
    for key in ("toolId", "errorMessage", "traceId"):
        if event.get(key) is not None and not _is_ident(event[key]):
            return f"{key} is not an identifier"
    for key in ("agent", "organizationName", "productName"):
        if event.get(key) is not None and (not isinstance(event[key], str) or _name(event[key]) != event[key]):
            return f"{key} is not a name"
    meta = event.get("usageMetadata") or {}
    if not isinstance(meta, dict) or set(meta) - _META_KEYS or not all(_is_ident(v) for v in meta.values()):
        return "usageMetadata holds more than identifiers"
    return None


def encode(event: Mapping[str, Any]) -> str:
    """Canonical JSON: the same event always encodes to the same bytes."""
    return json.dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
