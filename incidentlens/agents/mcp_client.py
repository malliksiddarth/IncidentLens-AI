"""MCP client used by the agents.

Spawns the observability MCP server as a subprocess and talks to it over stdio
with the official SDK ``Client``. Adds per-call timeouts, retries, default time
window injection and a full call history (for the dashboard and evaluation).
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from dataclasses import asdict, dataclass, field

from mcp import Client
from mcp.client.stdio import StdioServerParameters

from incidentlens.config import get_settings

WINDOWED_TOOLS = {"get_application_logs", "query_metrics", "get_error_traces", "get_deployment_history"}


@dataclass
class ToolCallRecord:
    agent: str
    tool: str
    arguments: dict
    ok: bool
    duration_ms: float
    attempts: int
    error: str | None = None
    result_chars: int = 0
    started_at: float = field(default_factory=time.time)
    llm_selected: bool = False


class MCPToolbox:
    """Async context manager wrapping one MCP server session."""

    def __init__(self, window_start: str | None = None, window_end: str | None = None, env: dict | None = None) -> None:
        self.s = get_settings()
        self.window_start = window_start
        self.window_end = window_end
        self.history: list[ToolCallRecord] = []
        self.tools: list[dict] = []
        server_env = {k: v for k, v in os.environ.items() if k.startswith(("IL_", "PYTHON", "HOME", "PATH", "LANG"))}
        server_env.update(env or {})
        self.params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "incidentlens.mcp_server"],
            env=server_env,
            cwd=str(self.s.project_root),
        )
        self._client: Client | None = None
        self._lock = asyncio.Lock()

    async def __aenter__(self) -> MCPToolbox:
        self._client = Client(self.params, read_timeout_seconds=self.s.mcp_tool_timeout_s)
        await self._client.__aenter__()
        listed = await self._client.list_tools()
        self.tools = [
            {"name": t.name, "description": t.description or "", "input_schema": t.input_schema} for t in listed.tools
        ]
        return self

    async def __aexit__(self, *exc) -> None:
        if self._client is not None:
            await self._client.__aexit__(*exc)
            self._client = None

    @property
    def server_name(self) -> str | None:
        info = self._client.server_info if self._client else None
        return getattr(info, "name", None)

    def tool_names(self) -> list[str]:
        return [t["name"] for t in self.tools]

    def ollama_tool_specs(self, names: list[str]) -> list[dict]:
        """Convert MCP tool definitions into the function-calling schema used by Ollama/OpenAI-style APIs."""
        specs = []
        for t in self.tools:
            if t["name"] not in names:
                continue
            schema = dict(t["input_schema"] or {"type": "object", "properties": {}})
            props = {k: v for k, v in schema.get("properties", {}).items() if k not in ("start_time", "end_time", "minutes")}
            for v in props.values():
                v.pop("title", None)
                if v.get("default") is None:
                    v.pop("default", None)
                if "anyOf" in v:  # Optional[str] -> plain type for small models
                    types = [x.get("type") for x in v.pop("anyOf") if x.get("type") != "null"]
                    v["type"] = types[0] if types else "string"
            specs.append(
                {
                    "type": "function",
                    "function": {
                        "name": t["name"],
                        "description": t["description"].split("\n\n")[0][:300],
                        "parameters": {"type": "object", "properties": props, "required": schema.get("required", [])},
                    },
                }
            )
        return specs

    def _with_window(self, name: str, args: dict) -> dict:
        args = {k: v for k, v in (args or {}).items() if v is not None}
        if name in WINDOWED_TOOLS:
            if self.window_end and "end_time" not in args:
                args["end_time"] = self.window_end
            if self.window_start and "start_time" not in args and name != "get_deployment_history":
                args["start_time"] = self.window_start
        return args

    async def call(self, name: str, arguments: dict | None = None, agent: str = "system", llm_selected: bool = False) -> dict:
        """Call an MCP tool. Returns ``{"ok": bool, "data": ..., "error": ...}``; never raises."""
        args = self._with_window(name, arguments or {})
        t0 = time.perf_counter()
        attempts, err, data = 0, None, None
        if name not in self.tool_names():
            err = f"unknown tool '{name}'"
        else:
            for attempt in range(1 + self.s.mcp_tool_retries):
                attempts = attempt + 1
                try:
                    res = await asyncio.wait_for(self._client.call_tool(name, args), timeout=self.s.mcp_tool_timeout_s)
                    if res.is_error:
                        err = " ".join(getattr(c, "text", "") for c in res.content)[:400] or "tool returned an error"
                        break  # deterministic tool error: do not retry
                    if res.structured_content is not None:
                        data = res.structured_content
                        if isinstance(data, dict) and set(data) == {"result"}:
                            data = data["result"]
                    else:
                        text = "".join(getattr(c, "text", "") for c in res.content)
                        data = json.loads(text) if text.strip().startswith(("{", "[")) else text
                    err = None
                    break
                except TimeoutError:
                    err = f"timeout after {self.s.mcp_tool_timeout_s}s"
                except Exception as exc:  # transport-level failure: retry
                    err = f"{type(exc).__name__}: {exc}"[:300]
                await asyncio.sleep(0.5 * (attempt + 1))
        rec = ToolCallRecord(
            agent=agent,
            tool=name,
            arguments={k: v for k, v in args.items() if k not in ("start_time", "end_time")},
            ok=err is None,
            duration_ms=round((time.perf_counter() - t0) * 1000, 1),
            attempts=attempts,
            error=err,
            result_chars=len(json.dumps(data, default=str)) if data is not None else 0,
            llm_selected=llm_selected,
        )
        self.history.append(rec)
        return {"ok": err is None, "data": data, "error": err}

    def history_dicts(self) -> list[dict]:
        return [asdict(r) for r in self.history]
