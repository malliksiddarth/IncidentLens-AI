"""Per-investigation runtime context shared by agents and baselines."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from incidentlens.agents.llm import BaseLLM, UsageTracker
from incidentlens.agents.mcp_client import MCPToolbox
from incidentlens.agents.observations import tool_block


@dataclass
class RunContext:
    investigation_id: str
    window_start: str
    window_end: str
    trigger: str
    llm: BaseLLM
    toolbox: MCPToolbox | None = None
    retriever: Any = None
    usage: UsageTracker = field(default_factory=UsageTracker)
    observations: list[dict] = field(default_factory=list)  # everything the LLMs were shown (for grounding checks)
    steps: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    rag_documents: list[dict] = field(default_factory=list)
    progress_cb: Callable[[dict], None] | None = None

    # ------------------------------------------------------------ events ----
    def emit(self, agent: str, status: str, detail: str = "", **extra) -> None:
        ev = {"t": time.time(), "agent": agent, "status": status, "detail": detail, **extra}
        self.steps.append(ev)
        if self.progress_cb:
            try:
                self.progress_cb(ev)
            except Exception:
                pass

    def add_observation(self, agent: str, source: str, rendered: str, data: Any = None) -> None:
        full = json.dumps(data, default=str)[:30000] if data is not None else ""
        self.observations.append({"agent": agent, "source": source, "rendered": rendered, "full": full})

    # ------------------------------------------------------------- tools ----
    async def call_tool(self, agent: str, name: str, args: dict | None = None, llm_selected: bool = False,
                        max_chars: int = 3500) -> tuple[dict, str]:
        if self.toolbox is None:
            raise RuntimeError("no MCP toolbox in this configuration")
        res = await self.toolbox.call(name, args or {}, agent=agent, llm_selected=llm_selected)
        rendered = tool_block(name, res, max_chars=max_chars)
        self.add_observation(agent, name, rendered, res.get("data"))
        if not res["ok"]:
            self.errors.append(f"{agent}: tool {name} failed: {res['error']}")
        self.emit(agent, "tool_call", f"{name} {'ok' if res['ok'] else 'FAILED'}", tool=name, llm_selected=llm_selected)
        return res, rendered

    def header(self) -> str:
        return f"Investigation window: {self.window_start} to {self.window_end} (UTC).\nTrigger: {self.trigger}"
