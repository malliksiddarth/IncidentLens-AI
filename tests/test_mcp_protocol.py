"""Spawns the real MCP server over stdio and talks to it with the real MCP client (no mocks).
Tools that need Prometheus/PostgreSQL may report errors when the stack is down; the protocol must still work."""

import asyncio

import pytest

from incidentlens.agents.mcp_client import MCPToolbox

EXPECTED = {
    "get_application_logs", "query_metrics", "get_service_health", "get_database_status",
    "get_error_traces", "get_deployment_history", "search_incident_history",
}


@pytest.fixture(scope="module")
def session_results(tmp_path_factory):
    db = tmp_path_factory.mktemp("mcp") / "incidents.db"

    async def go():
        async with MCPToolbox("2026-12-01T11:00:00Z", "2026-12-01T12:00:00Z", env={"IL_INCIDENT_DB": str(db)}) as tb:
            raw = await tb._client.list_tools()
            out = {
                "server": tb.server_name,
                "tools": {t.name: t for t in raw.tools},
                "specs": tb.ollama_tool_specs(["get_application_logs", "query_metrics"]),
                "history": await tb.call("search_incident_history", {"query": "database pool", "limit": 3}),
                "deploys": await tb.call("get_deployment_history", {}),
                "unknown": await tb.call("drop_database", {}),
            }
            out["records"] = tb.history_dicts()
            return out

    return asyncio.run(go())


def test_server_identity_and_tools(session_results):
    assert session_results["server"] == "incidentlens-observability"
    assert set(session_results["tools"]) == EXPECTED


def test_tools_declare_read_only(session_results):
    for t in session_results["tools"].values():
        assert t.annotations is not None and t.annotations.read_only_hint is True, t.name
        assert t.description and t.input_schema["type"] == "object"


def test_tool_specs_hide_window_arguments(session_results):
    for spec in session_results["specs"]:
        props = spec["function"]["parameters"]["properties"]
        assert not {"start_time", "end_time", "minutes"} & set(props)
        assert all("default" not in v or v["default"] is not None for v in props.values())


def test_calls_round_trip(session_results):
    h = session_results["history"]
    assert h["ok"] and isinstance(h["data"], (dict, list))
    assert session_results["deploys"]["ok"]


def test_unknown_tool_is_rejected_client_side(session_results):
    u = session_results["unknown"]
    assert not u["ok"] and "unknown tool" in u["error"]
    rec = session_results["records"][-1]
    assert rec["tool"] == "drop_database" and rec["ok"] is False
