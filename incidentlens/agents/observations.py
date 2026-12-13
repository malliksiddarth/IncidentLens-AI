"""Helpers that turn raw tool outputs into compact text for small-context LLMs."""

from __future__ import annotations

import json
from typing import Any

_DROP_KEYS = {"window", "filters", "available_metrics", "promql", "example_trace_id", "trace_id", "checked_at",
              "last_scrape", "start_ns", "spans_scanned", "id", "status", "last_sample_at"}


def _trim(obj: Any, max_str: int, max_list: int, depth: int = 0) -> Any:
    if isinstance(obj, dict):
        return {k: _trim(v, max_str, max_list, depth + 1) for k, v in obj.items() if k not in _DROP_KEYS and v not in (None, "", [], {})}
    if isinstance(obj, list):
        return [_trim(x, max_str, max_list, depth + 1) for x in obj[:max_list]]
    if isinstance(obj, str):
        return obj if len(obj) <= max_str else obj[: max_str - 3] + "..."
    if isinstance(obj, float):
        return round(obj, 4)
    return obj


def compact(data: Any, max_chars: int = 3500, max_str: int = 220, max_list: int = 8) -> str:
    """Compact JSON rendering with progressive trimming until it fits ``max_chars``."""
    for ms, ml in ((max_str, max_list), (160, 6), (120, 4), (90, 3)):
        text = json.dumps(_trim(data, ms, ml), separators=(",", ":"), default=str)
        if len(text) <= max_chars:
            return text
    return text[:max_chars] + "...(truncated)"


def tool_block(name: str, result: dict, max_chars: int = 3500) -> str:
    if not result.get("ok"):
        return f"### {name}\nTOOL FAILED: {result.get('error')}"
    return f"### {name}\n{compact(result.get('data'), max_chars=max_chars)}"


def metric_overview_text(data: dict) -> str:
    """Render the metrics overview as one line per metric (cheaper than JSON for small models)."""
    lines = []
    for name, m in (data or {}).get("metrics", {}).items():
        if "error" in m:
            lines.append(f"- {name}: ERROR {m['error'][:80]}")
        elif "note" in m:
            lines.append(f"- {name}: {m['note']}")
        else:
            anom = f", first anomalous {m['first_anomalous_rel']}" if m.get("first_anomalous_rel") else ""
            lines.append(
                f"- {name} ({m.get('unit')}): baseline {m.get('baseline_avg')} -> recent {m.get('recent_avg')}, "
                f"max {m.get('max')}, last {m.get('last')} at {m.get('last_sample_rel')}{anom}"
            )
    return "\n".join(lines)
