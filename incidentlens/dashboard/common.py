"""Shared helpers for the Streamlit dashboard: theme, data-provenance badges, background jobs."""

from __future__ import annotations

import asyncio
import threading
import time
import traceback
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pandas as pd
import streamlit as st

from incidentlens.config import get_settings

PLOT_LAYOUT = dict(
    template="plotly_dark",
    paper_bgcolor="rgba(0,0,0,0)",
    plot_bgcolor="rgba(0,0,0,0)",
    margin=dict(l=10, r=10, t=50, b=10),
    font=dict(size=12),
    # legend below the plot: a legend on top wraps into the chart title when there are many series
    legend=dict(orientation="h", yanchor="top", y=-0.18, xanchor="left", x=0, title_text=""),
)
STATUS_COLORS = {"ok": "#22c55e", "warn": "#f59e0b", "bad": "#ef4444", "idle": "#64748b"}
CSS = """
<style>
.block-container {padding-top: 1.6rem; max-width: 1500px;}
.il-badge {display:inline-block;padding:2px 10px;border-radius:999px;font-size:0.72rem;font-weight:700;letter-spacing:.04em;margin-right:6px;vertical-align:middle}
.il-live {background:#064e3b;color:#6ee7b7;border:1px solid #10b981}
.il-hist {background:#1e3a8a;color:#bfdbfe;border:1px solid #3b82f6}
.il-illus {background:#4a2c05;color:#fcd34d;border:1px solid #f59e0b}
.il-card {background:#111827;border:1px solid #1f2937;border-radius:10px;padding:14px 16px;margin-bottom:10px}
.il-card h4 {margin:0 0 6px 0;font-size:0.95rem;color:#e5e7eb}
.il-kv {color:#9ca3af;font-size:0.82rem}
.il-dot {display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:6px}
div[data-testid="stMetricValue"] {font-size:1.6rem}
</style>
"""

BADGES = {
    "live": ("LIVE MEASUREMENT", "il-live"),
    "historical": ("HISTORICAL BENCHMARK", "il-hist"),
    "stored": ("STORED RESULT", "il-hist"),
    "illustrative": ("ILLUSTRATIVE EXAMPLE", "il-illus"),
}


def page_setup(title: str, subtitle: str | None = None, badge: str | None = None) -> None:
    st.markdown(CSS, unsafe_allow_html=True)
    b = ""
    if badge:
        text, cls = BADGES[badge]
        b = f'<span class="il-badge {cls}">{text}</span>'
    st.markdown(f"## {title} {b}", unsafe_allow_html=True)
    if subtitle:
        st.caption(subtitle)


def badge(kind: str, note: str = "") -> None:
    text, cls = BADGES[kind]
    st.markdown(f'<span class="il-badge {cls}">{text}</span><span class="il-kv">{note}</span>', unsafe_allow_html=True)


def dot(color_key: str) -> str:
    return f'<span class="il-dot" style="background:{STATUS_COLORS[color_key]}"></span>'


def utcnow() -> datetime:
    return datetime.now(UTC)


def fmt_ts(ts: str | None) -> str:
    if not ts:
        return "-"
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).strftime("%H:%M:%S")
    except ValueError:
        return ts


def prom_frame(result: list[dict], label_key: str | None = None, scale: float = 1.0) -> pd.DataFrame:
    rows = []
    for series in result:
        name = series["metric"].get(label_key, "value") if label_key else "value"
        if label_key and isinstance(label_key, str) and "," in label_key:
            name = " ".join(series["metric"].get(k.strip(), "") for k in label_key.split(","))
        for t, v in series.get("values", []):
            try:
                fv = float(v)
            except ValueError:
                continue
            if fv != fv:  # NaN
                continue
            rows.append({"time": datetime.fromtimestamp(float(t), tz=UTC), "series": name, "value": fv * scale})
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- jobs ----
@dataclass
class Job:
    id: str
    kind: str
    label: str
    started: float = field(default_factory=time.time)
    finished: float | None = None
    status: str = "running"
    events: list[dict] = field(default_factory=list)
    result: Any = None
    error: str | None = None
    meta: dict = field(default_factory=dict)
    cancel: threading.Event = field(default_factory=threading.Event)

    @property
    def running(self) -> bool:
        return self.status == "running"

    @property
    def elapsed(self) -> float:
        return (self.finished or time.time()) - self.started


class JobManager:
    """Process-wide registry of background work (traffic, investigations, fault actions).

    Streamlit reruns scripts on every interaction; work that takes minutes (an investigation on a
    CPU-only LLM) runs in a daemon thread and the pages poll the job state."""

    def __init__(self) -> None:
        self.jobs: dict[str, Job] = {}
        self.lock = threading.Lock()

    def submit(self, kind: str, label: str, fn: Callable[[Job], Any], meta: dict | None = None) -> Job:
        job = Job(id=f"{kind}-{uuid.uuid4().hex[:6]}", kind=kind, label=label, meta=meta or {})

        def runner():
            try:
                job.result = fn(job)
                job.status = "completed"
            except Exception as exc:
                job.error = f"{type(exc).__name__}: {exc}"
                job.events.append({"ts": time.time(), "agent": "system", "status": "failed", "detail": traceback.format_exc()[-1500:]})
                job.status = "failed"
            finally:
                job.finished = time.time()

        with self.lock:
            self.jobs[job.id] = job
        threading.Thread(target=runner, daemon=True, name=job.id).start()
        return job

    def list(self, kind: str | None = None) -> list[Job]:
        jobs = [j for j in self.jobs.values() if kind is None or j.kind == kind]
        return sorted(jobs, key=lambda j: j.started, reverse=True)

    def active(self, kind: str) -> Job | None:
        return next((j for j in self.list(kind) if j.running), None)


@st.cache_resource
def job_manager() -> JobManager:
    return JobManager()


def start_investigation(config: str, minutes: float, provider: str | None, model: str | None,
                        window_start: str | None = None, window_end: str | None = None) -> Job:
    from incidentlens.agents.investigator import investigate

    def work(job: Job):
        def cb(ev: dict):
            job.events.append({**ev, "ts": time.time()})

        return asyncio.run(
            investigate(config, window_start, window_end, minutes=minutes, provider=provider, model=model,
                        progress_cb=cb, save=True, source="dashboard")
        )

    label = f"{config} · last {minutes:g} min"
    return job_manager().submit("investigation", label, work, meta={"config": config, "minutes": minutes, "provider": provider, "model": model})


def start_traffic(level_rps: float, seconds: float, seed: int | None = None) -> Job:
    from incidentlens.environment.traffic import TrafficGenerator

    def work(job: Job):
        gen = TrafficGenerator(rps=level_rps, seed=seed)
        job.meta["generator"] = gen
        gen.start_background(seconds)
        while gen._thread and gen._thread.is_alive():
            if job.cancel.is_set():
                gen.stop()
                break
            job.meta["stats"] = gen.stats.summary()
            time.sleep(1)
        return gen.stats.summary()

    return job_manager().submit("traffic", f"{level_rps:g} req/s for {seconds:g}s", work, meta={"rps": level_rps, "seconds": seconds})


def ollama_models() -> list[str]:
    try:
        import httpx

        r = httpx.get(f"{get_settings().ollama_host}/api/tags", timeout=3)
        return sorted(m["name"].removesuffix(":latest") for m in r.json().get("models", []))
    except Exception:
        return []


def window(minutes: float) -> tuple[datetime, datetime]:
    end = utcnow()
    return end - timedelta(minutes=minutes), end
