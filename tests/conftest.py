"""Shared pytest fixtures. Unit tests need no running services; tests marked `integration` need the
local stack (`make up`), tests marked `llm` additionally need Ollama with the configured model."""

from __future__ import annotations

import os
import socket

import pytest


def _port_open(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


@pytest.fixture(scope="session")
def live_stack():
    if not (_port_open(8000) and _port_open(9090) and _port_open(5432)):
        pytest.skip("local stack not running (shop-api :8000, Prometheus :9090, PostgreSQL :5432)")


@pytest.fixture(scope="session")
def live_llm(live_stack):
    if not _port_open(11434) or os.environ.get("IL_SKIP_LLM_TESTS"):
        pytest.skip("Ollama not reachable on :11434")
