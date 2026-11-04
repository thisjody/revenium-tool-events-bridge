"""Shared OTel setup for fixture generation.

Spans go to a local OTel Collector over OTLP/HTTP. The batch processor is set
to tiny batches so one agent run reaches the collector as several exports:
child spans end, and are exported, before the agent span that owns them.
"""

import os

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

# Planted secrets. None of these may appear in a tool event.
CANARY_API_KEY = "sk-live-CANARY-APIKEY-7f3a9c"
CANARY_ARG = "CANARY-ARG-acct-4417-ssn-123-45-6789"
CANARY_EXC = "CANARY-EXC-db-password=hunter2-CANARY"


def setup(service_name: str) -> TracerProvider:
    provider = TracerProvider(
        resource=Resource.create(
            {
                "service.name": service_name,
                # Revenium documents this resource attribute as a way to pass
                # the key; the bridge must never forward it.
                "revenium.api_key": CANARY_API_KEY,
                "revenium.organization.name": "fixture-org",
            }
        )
    )
    exporter = OTLPSpanExporter(endpoint=os.environ.get("OTLP_ENDPOINT", "http://127.0.0.1:4318/v1/traces"))
    provider.add_span_processor(
        BatchSpanProcessor(exporter, max_export_batch_size=3, schedule_delay_millis=20)
    )
    trace.set_tracer_provider(provider)
    return provider
