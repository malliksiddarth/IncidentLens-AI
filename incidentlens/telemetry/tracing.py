"""OpenTelemetry tracing setup.

Spans are exported with a real OpenTelemetry ``SpanExporter`` implementation that
writes JSON lines to ``data/telemetry/traces/<service>.jsonl`` (a local stand-in
for a trace backend such as Jaeger/Tempo). If ``OTEL_EXPORTER_OTLP_ENDPOINT`` is
set, spans are additionally exported over OTLP/HTTP.
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import os
from collections.abc import Sequence

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.trace import StatusCode

from incidentlens.config import get_settings
from incidentlens.telemetry.logging_setup import utc_iso

_SKIP_SPAN_SUFFIXES = (" http send", " http receive")


class JsonlSpanExporter(SpanExporter):
    """Write finished spans as JSON lines using a size-rotated file."""

    def __init__(self, service: str):
        settings = get_settings()
        settings.trace_dir.mkdir(parents=True, exist_ok=True)
        self._logger = logging.getLogger(f"incidentlens.spans.{service}")
        self._logger.propagate = False
        self._logger.setLevel(logging.INFO)
        if not self._logger.handlers:
            h = logging.handlers.RotatingFileHandler(
                settings.trace_dir / f"{service}.jsonl", maxBytes=40 * 1024 * 1024, backupCount=2, encoding="utf-8"
            )
            h.setFormatter(logging.Formatter("%(message)s"))
            self._logger.addHandler(h)

    @staticmethod
    def _to_dict(span: ReadableSpan) -> dict:
        ctx = span.get_span_context()
        attrs = {}
        for k, v in (span.attributes or {}).items():
            if isinstance(v, (str, int, float, bool)):
                attrs[k] = v if not isinstance(v, str) else v[:300]
        events = []
        for ev in span.events or []:
            if ev.name == "exception":
                a = ev.attributes or {}
                events.append(
                    {
                        "name": "exception",
                        "type": a.get("exception.type"),
                        "message": str(a.get("exception.message", ""))[:400],
                    }
                )
        start, end = span.start_time or 0, span.end_time or 0
        return {
            "trace_id": format(ctx.trace_id, "032x"),
            "span_id": format(ctx.span_id, "016x"),
            "parent_span_id": format(span.parent.span_id, "016x") if span.parent else None,
            "name": span.name,
            "service": span.resource.attributes.get("service.name", "unknown"),
            "kind": span.kind.name,
            "start": utc_iso(start / 1e9),
            "end": utc_iso(end / 1e9),
            "start_ns": start,
            "duration_ms": round((end - start) / 1e6, 2),
            "status": span.status.status_code.name,
            "status_description": span.status.description,
            "attributes": attrs,
            "events": events,
        }

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        try:
            for span in spans:
                if span.name.endswith(_SKIP_SPAN_SUFFIXES):
                    continue
                self._logger.info(json.dumps(self._to_dict(span), ensure_ascii=False))
            return SpanExportResult.SUCCESS
        except Exception:  # pragma: no cover - exporter must never crash the app
            return SpanExportResult.FAILURE

    def shutdown(self) -> None:
        for h in self._logger.handlers:
            h.flush()


def setup_tracing(service: str) -> trace.Tracer:
    provider = TracerProvider(resource=Resource.create({"service.name": service}))
    provider.add_span_processor(BatchSpanProcessor(JsonlSpanExporter(service), schedule_delay_millis=1000))
    if os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    return trace.get_tracer(service)


def record_exception(span: trace.Span, exc: BaseException) -> None:
    span.record_exception(exc)
    span.set_status(StatusCode.ERROR, f"{type(exc).__name__}: {exc}"[:200])
