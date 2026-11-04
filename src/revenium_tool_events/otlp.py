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
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Mapping, Optional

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
        "service.name",
    }
)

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
                out[key] = scalar
    return out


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
                return _scalar(value) if isinstance(value, Mapping) else None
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


def _int(raw: Any) -> int:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


def iter_spans(request: Mapping[str, Any]) -> Iterator[Span]:
    """Yield every span in one ExportTraceServiceRequest (OTLP/JSON)."""
    for rs in request.get("resourceSpans") or []:
        if not isinstance(rs, Mapping):
            continue
        resource = _attrs((rs.get("resource") or {}).get("attributes"))
        for ss in rs.get("scopeSpans") or []:
            if not isinstance(ss, Mapping):
                continue
            scope_name = str((ss.get("scope") or {}).get("name") or "")
            for sp in ss.get("spans") or []:
                if not isinstance(sp, Mapping):
                    continue
                trace_id = _hex_id(sp.get("traceId"), 32)
                span_id = _hex_id(sp.get("spanId"), 16)
                if not trace_id or not span_id:
                    continue
                status = sp.get("status") or {}
                attrs = _attrs(sp.get("attributes"))
                if "error.type" not in attrs:
                    exc_type = _exception_type(sp.get("events"))
                    if exc_type:
                        attrs["error.type"] = exc_type
                yield Span(
                    trace_id=trace_id,
                    span_id=span_id,
                    parent_span_id=_hex_id(sp.get("parentSpanId"), 16),
                    name=str(sp.get("name") or ""),
                    start_ns=_int(sp.get("startTimeUnixNano")),
                    end_ns=_int(sp.get("endTimeUnixNano")),
                    status_code=_int(status.get("code")) if isinstance(status, Mapping) else 0,
                    scope_name=scope_name,
                    attrs=attrs,
                    resource=resource,
                )


def spans_from_requests(requests: List[Mapping[str, Any]]) -> List[Span]:
    return [s for r in requests for s in iter_spans(r)]
