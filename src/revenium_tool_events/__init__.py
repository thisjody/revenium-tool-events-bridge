"""Bridge OpenTelemetry GenAI execute_tool spans to Revenium tool events."""

from .bridge import Bridge, Config
from .events import build_event, transaction_id
from .otlp import Span, iter_spans
from .sender import HttpSender, tool_events_url
from .store import Store

__all__ = [
    "Bridge", "Config", "HttpSender", "Span", "Store",
    "build_event", "iter_spans", "tool_events_url", "transaction_id",
]
__version__ = "0.2.0"
