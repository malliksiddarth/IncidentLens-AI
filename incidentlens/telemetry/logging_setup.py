"""Structured JSON logging shared by every service of the sample application.

Each service writes newline-delimited JSON to ``data/telemetry/logs/<service>.jsonl``
(rotated by size). Log records carry the active OpenTelemetry trace/span ids so
logs can be correlated with traces, exactly like a production log pipeline.
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import sys
import traceback
from datetime import UTC, datetime

from opentelemetry import trace

from incidentlens.config import get_settings

_RESERVED = set(vars(logging.LogRecord("", 0, "", 0, "", None, None)).keys()) | {"message", "asctime"}


def utc_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str):
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        payload: dict = {
            "ts": utc_iso(record.created),
            "level": record.levelname,
            "service": self.service,
            "logger": record.name,
            "message": record.getMessage(),
        }
        span_ctx = trace.get_current_span().get_span_context()
        if span_ctx and span_ctx.is_valid:
            payload["trace_id"] = format(span_ctx.trace_id, "032x")
            payload["span_id"] = format(span_ctx.span_id, "016x")
        for key, value in record.__dict__.items():
            if key not in _RESERVED and not key.startswith("_"):
                try:
                    json.dumps(value)
                    payload[key] = value
                except TypeError:
                    payload[key] = str(value)
        if record.exc_info and record.exc_info[0] is not None:
            exc_type, exc_value, exc_tb = record.exc_info
            payload["exc_type"] = f"{exc_type.__module__}.{exc_type.__name__}"
            payload["exc_message"] = str(exc_value)[:500]
            stack = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
            payload["stack"] = stack[-2500:]
        return json.dumps(payload, ensure_ascii=False)


def setup_logging(service: str, level: int = logging.INFO, console: bool = True) -> logging.Logger:
    """Configure the root logger for ``service`` and return a service logger."""
    settings = get_settings()
    settings.log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(level)
    for h in list(root.handlers):
        root.removeHandler(h)

    file_handler = logging.handlers.RotatingFileHandler(
        settings.log_dir / f"{service}.jsonl", maxBytes=25 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(JsonFormatter(service))
    root.addHandler(file_handler)
    if console:
        ch = logging.StreamHandler(sys.stderr)
        ch.setFormatter(logging.Formatter(f"%(asctime)s %(levelname)s [{service}] %(name)s: %(message)s"))
        ch.setLevel(logging.WARNING)
        root.addHandler(ch)

    # Keep third-party noise out of the application log stream.
    for noisy in ("uvicorn.access", "httpx", "httpcore", "urllib3", "opentelemetry"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    logging.getLogger("uvicorn.error").setLevel(logging.INFO)
    return logging.getLogger(service)
