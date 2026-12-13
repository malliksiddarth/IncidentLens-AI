"""Smoke test: every dashboard page renders without an exception when no service is reachable and the data
directory is empty (fresh clone), and the Evaluation page also renders the committed results."""

from __future__ import annotations

from pathlib import Path

import pytest

st_testing = pytest.importorskip("streamlit.testing.v1")

PAGES_DIR = Path(__file__).resolve().parents[1] / "incidentlens" / "dashboard" / "pages"
PAGES = sorted(p.name for p in PAGES_DIR.glob("*.py"))
RESULTS = Path(__file__).resolve().parents[1] / "results"


@pytest.fixture
def offline_settings(tmp_path, monkeypatch):
    from incidentlens import config

    closed = "1"  # nothing listens on port 1: connections are refused immediately
    env = {
        "IL_DATA_DIR": str(tmp_path / "data"),
        "IL_RESULTS_DIR": str(tmp_path / "results"),
        "IL_SHOP_API_PORT": closed,
        "IL_PAYMENT_GATEWAY_PORT": closed,
        "IL_WORKER_METRICS_PORT": closed,
        "IL_PROMETHEUS_URL": f"http://127.0.0.1:{closed}",
        "IL_OLLAMA_HOST": f"http://127.0.0.1:{closed}",
        "IL_MONITOR_DSN": f"host=127.0.0.1 port={closed} dbname=shop user=shop password=shop connect_timeout=1",
        "IL_DATABASE_URL": f"postgresql+psycopg2://shop:shop@127.0.0.1:{closed}/shop",
    }
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    (tmp_path / "data").mkdir()
    (tmp_path / "results").mkdir()
    config.get_settings.cache_clear()
    yield tmp_path
    config.get_settings.cache_clear()


def _run(page: str):
    at = st_testing.AppTest.from_file(str(PAGES_DIR / page), default_timeout=60)
    at.run()
    return at


@pytest.mark.parametrize("page", PAGES)
def test_page_renders_offline_with_empty_data(page, offline_settings):
    at = _run(page)
    assert not at.exception, [e.value for e in at.exception]


def test_evaluation_page_renders_committed_results(offline_settings, monkeypatch):
    from incidentlens import config

    if not (RESULTS / "benchmark_summary.json").exists():
        pytest.skip("no committed benchmark results")
    monkeypatch.setenv("IL_RESULTS_DIR", str(RESULTS))
    config.get_settings.cache_clear()
    at = _run("evaluation.py")
    assert not at.exception, [e.value for e in at.exception]
    assert at.dataframe or at.table or at.markdown
