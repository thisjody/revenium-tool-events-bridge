"""Read OTLP/JSON trace exports into small span records.

Input is one ``ExportTraceServiceRequest`` per line, the format the
OpenTelemetry Collector's ``file`` exporter writes. Only the attributes named
in ``_KEEP`` are read off a span. Everything else on the span (prompts, tool
arguments, tool results, exception events, status messages) is never copied
into a ``Span`` and so can never reach a tool event.
"""

from __future__ import annotations

import base64
import binascii
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Mapping, Optional

log = logging.getLogger("revenium_tool_events")

# Span and resource attributes the bridge is allowed to read. Nothing else is.
_KEEP = frozenset(
    {
        "gen_ai.operation.name",
        "gen_ai.tool.name",
        "gen_ai.tool.type",
        "gen_ai.tool.call.id",
        "gen_ai.agent.name",
        "gen_ai.agent.id",
        "error.type",
        "revenium.agent.name",
        "revenium.organization.name",
        "revenium.product.name",
        "revenium.job.id",
    }
)

# Values are filtered when they are read, so free text never reaches the state
# file either. Names may contain spaces; every other kept value must look like
# an identifier (a tool name, an id, an exception class).
_NAME_KEYS = frozenset(
    {"gen_ai.agent.name", "revenium.agent.name", "revenium.organization.name", "revenium.product.name"}
)
_IDENT = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.:/@+-]{0,127}$")
# A job id may be as long as Revenium's agenticJobId allows (255); events.py applies Revenium's own pattern.
_JOB_IDENT = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.:/@+-]{0,254}$")
_NAME = re.compile(r"^(?=.{1,128}$)(?!.*\d[\d -]{6,}\d)[A-Za-z0-9_][A-Za-z0-9_.:/@+-]*(?: [A-Za-z0-9_.:/@+-]+){0,3}$")
_SPAN_NAME = re.compile(r"^(execute_tool|invoke_agent) [A-Za-z0-9_][A-Za-z0-9_.:/@+-]{0,127}$")


def _clean(key: str, value: str) -> Optional[str]:
    value = value.strip()
    pattern = _NAME if key in _NAME_KEYS else _JOB_IDENT if key == "revenium.job.id" else _IDENT
    return value if pattern.match(value) else None

STATUS_ERROR = 2  # OTLP Status.StatusCode STATUS_CODE_ERROR


@dataclass(frozen=True)
class Span:
    trace_id: str
    span_id: str
    parent_span_id: str
    name: str
    start_ns: int
    end_ns: int
    status_code: int
    scope_name: str
    attrs: Mapping[str, str] = field(default_factory=dict)
    resource: Mapping[str, str] = field(default_factory=dict)

    @property
    def operation(self) -> str:
        """The span's ``gen_ai.operation.name``; empty when it has none.

        Selection is by this attribute alone. A span name such as
        "execute_tool x" without the attribute is not selected.
        """
        return self.attrs.get("gen_ai.operation.name", "")


def _scalar(value: Mapping[str, Any]) -> Optional[str]:
    """A string for a scalar AnyValue; None for arrays, maps and bytes."""
    for kind in ("stringValue", "intValue", "doubleValue"):
        if kind in value:
            return str(value[kind])
    if "boolValue" in value:
        return "true" if value["boolValue"] else "false"
    return None


def _attrs(items: Any) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not isinstance(items, list):
        return out
    for item in items:
        if not isinstance(item, Mapping):
            continue
        key = item.get("key")
        if key not in _KEEP:
            continue
        value = item.get("value")
        if isinstance(value, Mapping):
            scalar = _scalar(value)
            if scalar is not None:
                cleaned = _clean(key, scalar)
                if cleaned is not None:
                    out[key] = cleaned
                elif key == "error.type" and scalar.strip():
                    # Free text: the value is dropped, but an error was recorded. "" keeps that
                    # fact, so the run is billed as a failure, without any of the text.
                    out[key] = ""
    return out


def _span_name(raw: Any) -> str:
    """Keep "execute_tool <name>" / "invoke_agent <name>"; any other span name is dropped."""
    m = _SPAN_NAME.match(raw) if isinstance(raw, str) else None
    return m.group(0) if m else ""


def _exception_type(events: Any) -> Optional[str]:
    """``exception.type`` (a class name) from the first exception event.

    Only that one attribute is read; exception.message and
    exception.stacktrace are never touched.
    """
    if not isinstance(events, list):
        return None
    for ev in events:
        if not isinstance(ev, Mapping) or ev.get("name") != "exception":
            continue
        for item in ev.get("attributes") or []:
            if isinstance(item, Mapping) and item.get("key") == "exception.type":
                value = item.get("value")
                scalar = _scalar(value) if isinstance(value, Mapping) else None
                return _clean("error.type", scalar) if scalar else None
    return None


def _hex_id(raw: Any, length: int) -> str:
    """OTLP/JSON ids are hex; tolerate base64 from protobuf->JSON converters."""
    if not isinstance(raw, str) or not raw:
        return ""
    text = raw.lower()
    if len(text) == length and all(c in "0123456789abcdef" for c in text):
        return text
    try:
        decoded = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        return ""
    return decoded.hex() if len(decoded) * 2 == length else ""


_MAX_NS = 4_102_444_800 * 10**9  # 2100-01-01: later times are not real span times


def _int(raw: Any) -> int:
    try:
        value = int(raw)
    except (TypeError, ValueError, OverflowError):
        return 0
    return value if 0 <= value <= _MAX_NS else 0


# Protobuf->JSON converters write enums by name; any case, with or without the STATUS_CODE_ prefix.
_STATUS_NAMES = {"UNSET": 0, "OK": 1, "ERROR": STATUS_ERROR}


def _status_code(status: Any) -> Optional[int]:
    """Span status code: the integer (or its decimal string) or the enum name; None if unrecognised.

    A missing status or code is UNSET. A value that is there but can't be read is
    None, which the caller reads as ERROR: an unreadable status never bills as a success.
    """
    if not status:
        return 0
    if not isinstance(status, Mapping):
        return None
    code = status.get("code")
    if code is None or code == "":
        return 0
    if isinstance(code, str):
        name = code.strip().upper()
        name = name[len("STATUS_CODE_"):] if name.startswith("STATUS_CODE_") else name
        if name in _STATUS_NAMES:
            return _STATUS_NAMES[name]
        return _STATUS_NAMES.get({"0": "UNSET", "1": "OK", "2": "ERROR"}.get(name, ""))
    if isinstance(code, bool) or not isinstance(code, (int, float)):
        return None
    # Compared, never converted: int() raises on NaN, infinity and huge values, which would drop the line.
    return next((v for v in (0, 1, STATUS_ERROR) if code == v), None)


def iter_spans(request: Mapping[str, Any]) -> Iterator[Span]:
    """Yield every span in one ExportTraceServiceRequest (OTLP/JSON)."""
    for rs in request.get("resourceSpans") or []:
        if not isinstance(rs, Mapping):
            continue
        res = rs.get("resource")
        resource = _attrs(res.get("attributes")) if isinstance(res, Mapping) else {}
        for ss in rs.get("scopeSpans") or []:
            if not isinstance(ss, Mapping):
                continue
            scope = ss.get("scope")
            scope_name = str(scope.get("name") or "") if isinstance(scope, Mapping) else ""
            for sp in ss.get("spans") or []:
                if not isinstance(sp, Mapping):
                    continue
                trace_id = _hex_id(sp.get("traceId"), 32)
                span_id = _hex_id(sp.get("spanId"), 16)
                if not trace_id or not span_id:
                    # Ids only: a value that can't be read is never logged, it may be anything.
                    log.warning("skipping a span whose %s can't be read (traceId %s, spanId %s)",
                                " and ".join(n for n, v in (("traceId", trace_id), ("spanId", span_id)) if not v),
                                trace_id or "unreadable", span_id or "unreadable")
                    continue
                attrs = _attrs(sp.get("attributes"))
                status_code = _status_code(sp.get("status"))
                if status_code is None:
                    log.warning("span %s: status code not recognised; read as ERROR", span_id)
                    status_code = STATUS_ERROR
                # A recorded exception marks a failure only on a span that failed.
                if not attrs.get("error.type") and status_code == STATUS_ERROR:
                    exc_type = _exception_type(sp.get("events"))
                    if exc_type:
                        attrs["error.type"] = exc_type
                yield Span(
                    trace_id=trace_id,
                    span_id=span_id,
                    parent_span_id=_hex_id(sp.get("parentSpanId"), 16),
                    name=_span_name(sp.get("name")),
                    start_ns=_int(sp.get("startTimeUnixNano")),
                    end_ns=_int(sp.get("endTimeUnixNano")),
                    status_code=status_code,
                    scope_name=scope_name if _IDENT.match(scope_name) else "",
                    attrs=attrs,
                    resource=resource,
                )


def spans_from_requests(requests: List[Mapping[str, Any]]) -> List[Span]:
    return [s for r in requests for s in iter_spans(r)]
