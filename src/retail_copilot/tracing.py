"""OpenTelemetry export. Spans hold the metric and row counts, never the question or the result."""

from __future__ import annotations

import os

from opentelemetry import trace


def setup() -> None:
    """Export spans if OTEL_EXPORTER_OTLP_ENDPOINT is set. Needs the `tracing` extra."""
    if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(
        resource=Resource.create({"service.name": "retail-analytics-copilot"})
    )
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
