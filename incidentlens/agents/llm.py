"""LLM provider abstraction: local Ollama (default, free) and optional Anthropic Claude.

Both providers support:
  * native tool calling (tool definitions come from the MCP server),
  * JSON-schema constrained output (Ollama ``format=``; Claude ``output_config.format``),
  * timeouts, bounded retries with backoff, and token accounting.

Messages use a small provider-neutral format::

    {"role": "user" | "assistant" | "tool", "content": str,
     "tool_calls": [{"id", "name", "arguments"}],        # assistant only
     "tool_call_id": str, "name": str}                    # tool only
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from incidentlens.config import Settings, get_settings

# USD per million tokens (input, output). Local models are free.
PRICING_PER_MTOK = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}


class LLMError(RuntimeError):
    pass


class LLMRefusal(LLMError):
    """The provider declined the request; retrying the identical request will not help."""


@dataclass
class LLMResponse:
    content: str
    tool_calls: list[dict] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    duration_s: float = 0.0
    attempts: int = 1
    truncated: bool = False  # generation stopped at max_tokens
    repaired: bool = False  # a second, corrective call was needed to get valid JSON
    raw_assistant: Any = None  # provider-native assistant message for continuing a conversation


@dataclass
class UsageTracker:
    calls: list[dict] = field(default_factory=list)

    def add(self, agent: str, purpose: str, resp: LLMResponse, model: str) -> None:
        self.calls.append(
            {
                "agent": agent,
                "purpose": purpose,
                "prompt_tokens": resp.prompt_tokens,
                "completion_tokens": resp.completion_tokens,
                "duration_s": round(resp.duration_s, 2),
                "attempts": resp.attempts,
                "truncated": resp.truncated,
                "repaired": resp.repaired,
                "model": model,
            }
        )

    def add_failure(self, agent: str, purpose: str, error: str, model: str) -> None:
        self.calls.append({"agent": agent, "purpose": purpose, "error": error[:300], "model": model,
                           "prompt_tokens": 0, "completion_tokens": 0, "duration_s": 0.0, "attempts": 0})

    def totals(self, model: str) -> dict:
        p = sum(c["prompt_tokens"] for c in self.calls)
        c_ = sum(c["completion_tokens"] for c in self.calls)
        price = PRICING_PER_MTOK.get(model, (0.0, 0.0))
        return {
            "llm_calls": len(self.calls),
            "failed_llm_calls": sum(1 for c in self.calls if c.get("error")),
            "prompt_tokens": p,
            "completion_tokens": c_,
            "total_tokens": p + c_,
            "llm_time_s": round(sum(c["duration_s"] for c in self.calls), 2),
            "cost_usd": round(p / 1e6 * price[0] + c_ / 1e6 * price[1], 6),
        }


# ---------------------------------------------------------------- schemas ----
def inline_schema(schema: dict) -> dict:
    """Resolve local $refs and drop titles so small models / grammars get a flat schema."""
    schema = copy.deepcopy(schema)
    defs = schema.pop("$defs", {})

    def walk(node):
        if isinstance(node, dict):
            if "$ref" in node:
                ref = node["$ref"].split("/")[-1]
                return walk(copy.deepcopy(defs[ref]))
            return {k: walk(v) for k, v in node.items() if k not in ("title",)}
        if isinstance(node, list):
            return [walk(x) for x in node]
        return node

    return walk(schema)


def strict_schema(schema: dict) -> dict:
    """Variant for Claude structured outputs: closed objects, every property required,
    and validation keywords that the constrained decoder may not support removed."""
    unsupported = {"maxItems", "minItems", "minimum", "maximum", "maxLength", "minLength", "default"}

    def walk(node):
        if isinstance(node, dict):
            out = {k: walk(v) for k, v in node.items() if k not in unsupported}
            if out.get("type") == "object" and "properties" in out:
                out["additionalProperties"] = False
                out["required"] = list(out["properties"].keys())
            return out
        if isinstance(node, list):
            return [walk(x) for x in node]
        return node

    return walk(inline_schema(schema))


_JSON_BLOCK = re.compile(r"\{.*\}", re.S)


def parse_json_lenient(text: str) -> dict:
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = _JSON_BLOCK.search(text)
        if not m:
            raise
        return json.loads(m.group(0))


# --------------------------------------------------------------- providers ----
class BaseLLM:
    provider = "base"

    def __init__(self, model: str, settings: Settings | None = None) -> None:
        self.s = settings or get_settings()
        self.model = model

    async def _chat_once(self, system: str, messages: list[dict], tools: list[dict] | None, schema: dict | None,
                         max_tokens: int) -> LLMResponse:
        raise NotImplementedError

    async def chat(
        self,
        system: str,
        messages: list[dict],
        tools: list[dict] | None = None,
        schema: dict | None = None,
        max_tokens: int = 1024,
    ) -> LLMResponse:
        """Call the model with timeout + bounded retries (exponential backoff)."""
        last: Exception | None = None
        for attempt in range(1 + self.s.llm_max_retries):
            t0 = time.perf_counter()
            try:
                resp = await asyncio.wait_for(
                    self._chat_once(system, messages, tools, schema, max_tokens), timeout=self.s.llm_timeout_s
                )
                resp.duration_s = time.perf_counter() - t0
                resp.attempts = attempt + 1
                return resp
            except LLMRefusal:
                raise
            except TimeoutError as exc:
                last = LLMError(f"LLM call timed out after {self.s.llm_timeout_s}s")
                last.__cause__ = exc
            except Exception as exc:  # connection errors, 5xx, rate limits
                last = exc
            await asyncio.sleep(min(2 ** attempt, 8))
        raise LLMError(f"{self.provider} call failed after retries: {type(last).__name__}: {last}") from last

    async def structured(
        self,
        system: str,
        messages: list[dict],
        model_cls,
        max_tokens: int = 1200,
        tools: list[dict] | None = None,
    ) -> tuple[Any, LLMResponse]:
        """Ask for JSON matching ``model_cls``; on validation failure, retry once with the error."""
        schema = inline_schema(model_cls.model_json_schema())
        resp = await self.chat(system, messages, tools=tools, schema=schema, max_tokens=max_tokens)
        try:
            return model_cls.model_validate(parse_json_lenient(resp.content)), resp
        except Exception as exc:
            if resp.truncated:
                # do not replay a cut-off answer; ask again for a much shorter one
                repair = messages + [
                    {
                        "role": "user",
                        "content": "Your previous answer was cut off because it was too long. Answer again with the same JSON "
                        "schema but much shorter: at most 2 items in every list and under 15 words per text field.",
                    }
                ]
            else:
                repair = messages + [
                    {"role": "assistant", "content": resp.content[:4000]},
                    {"role": "user", "content": f"That output was invalid ({str(exc)[:300]}). Return only valid JSON that matches the schema."},
                ]
            resp2 = await self.chat(system, repair, tools=tools, schema=schema, max_tokens=max_tokens)
            resp2.prompt_tokens += resp.prompt_tokens
            resp2.completion_tokens += resp.completion_tokens
            resp2.attempts += resp.attempts
            resp2.repaired = True
            try:
                return model_cls.model_validate(parse_json_lenient(resp2.content)), resp2
            except Exception as exc2:
                raise LLMError(
                    f"invalid structured output after repair ({type(exc2).__name__}: {str(exc2)[:160]}; "
                    f"truncated={resp2.truncated}, completion_tokens={resp2.completion_tokens}, "
                    f"tail={resp2.content[-160:]!r})"
                ) from exc2


class OllamaLLM(BaseLLM):
    provider = "ollama"

    def __init__(self, model: str | None = None, settings: Settings | None = None) -> None:
        super().__init__(model or (settings or get_settings()).ollama_model, settings)
        import ollama

        self._client = ollama.AsyncClient(host=self.s.ollama_host, timeout=self.s.llm_timeout_s)

    @staticmethod
    def _convert(system: str, messages: list[dict]) -> list[dict]:
        out = [{"role": "system", "content": system}]
        for m in messages:
            if m["role"] == "assistant" and m.get("tool_calls"):
                out.append(
                    {
                        "role": "assistant",
                        "content": m.get("content", ""),
                        "tool_calls": [{"function": {"name": tc["name"], "arguments": tc["arguments"]}} for tc in m["tool_calls"]],
                    }
                )
            elif m["role"] == "tool":
                out.append({"role": "tool", "content": m["content"], "tool_name": m.get("name", "")})
            else:
                out.append({"role": m["role"], "content": m["content"]})
        return out

    async def _chat_once(self, system, messages, tools, schema, max_tokens) -> LLMResponse:
        r = await self._client.chat(
            model=self.model,
            messages=self._convert(system, messages),
            tools=tools or None,
            format=schema if schema else None,
            options={"temperature": self.s.llm_temperature, "num_ctx": self.s.llm_num_ctx, "num_predict": max_tokens},
            keep_alive="24h",
        )
        calls = []
        for tc in r.message.tool_calls or []:
            args = tc.function.arguments
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            calls.append({"id": f"call_{uuid.uuid4().hex[:8]}", "name": tc.function.name, "arguments": dict(args or {})})
        return LLMResponse(
            content=r.message.content or "",
            tool_calls=calls,
            prompt_tokens=r.prompt_eval_count or 0,
            completion_tokens=r.eval_count or 0,
            truncated=getattr(r, "done_reason", None) == "length",
        )

    async def health(self) -> dict:
        try:
            listed = await self._client.list()
            names = [m.model for m in listed.models]
            return {"ok": any(n.split(":")[0] == self.model.split(":")[0] for n in names), "models": names}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


class AnthropicLLM(BaseLLM):
    """Optional Claude provider (requires ANTHROPIC_API_KEY or an `ant auth login` profile)."""

    provider = "anthropic"
    FALLBACK_BETA = "server-side-fallback-2026-07-01"

    def __init__(self, model: str | None = None, settings: Settings | None = None, client: Any = None) -> None:
        super().__init__(model or (settings or get_settings()).anthropic_model, settings)
        if client is None:
            import anthropic

            client = anthropic.AsyncAnthropic(timeout=self.s.llm_timeout_s, max_retries=0)
        self._client = client

    @staticmethod
    def _convert(messages: list[dict]) -> list[dict]:
        out: list[dict] = []
        for m in messages:
            if m["role"] == "assistant" and m.get("tool_calls"):
                blocks: list[dict] = []
                if m.get("content"):
                    blocks.append({"type": "text", "text": m["content"]})
                blocks += [{"type": "tool_use", "id": tc["id"], "name": tc["name"], "input": tc["arguments"]} for tc in m["tool_calls"]]
                out.append({"role": "assistant", "content": blocks})
            elif m["role"] == "tool":
                block = {"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m["content"]}
                if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                    out[-1]["content"].append(block)  # all results of one turn in one user message
                else:
                    out.append({"role": "user", "content": [block]})
            else:
                out.append({"role": m["role"], "content": m["content"]})
        return out

    @staticmethod
    def _tools(tools: list[dict] | None) -> list[dict]:
        return [
            {"name": t["function"]["name"], "description": t["function"]["description"], "input_schema": t["function"]["parameters"]}
            for t in tools or []
        ]

    async def _chat_once(self, system, messages, tools, schema, max_tokens) -> LLMResponse:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max(max_tokens, 4000),  # leave room for adaptive thinking
            "system": system,
            "messages": self._convert(messages),
            "output_config": {"effort": "low"},
        }
        has_tool_history = any(m.get("tool_calls") for m in messages)
        if tools or has_tool_history:
            kwargs["tools"] = self._tools(tools) if tools else []
        if schema:
            kwargs["output_config"]["format"] = {"type": "json_schema", "schema": strict_schema(schema)}
            if has_tool_history and kwargs.get("tools"):
                kwargs["tool_choice"] = {"type": "none"}
        # server-side fallback: if the requested model declines, the API retries on its default substitute
        resp = await self._client.beta.messages.create(**kwargs, betas=[self.FALLBACK_BETA], fallbacks="default")
        if getattr(resp, "stop_reason", None) == "refusal":
            raise LLMRefusal("model declined the request (stop_reason=refusal)")
        text, calls = "", []
        for b in resp.content:
            if b.type == "text":
                text += b.text
            elif b.type == "tool_use":
                calls.append({"id": b.id, "name": b.name, "arguments": dict(b.input or {})})
        return LLMResponse(
            content=text,
            tool_calls=calls,
            prompt_tokens=getattr(resp.usage, "input_tokens", 0) or 0,
            completion_tokens=getattr(resp.usage, "output_tokens", 0) or 0,
            truncated=getattr(resp, "stop_reason", None) == "max_tokens",
        )


def make_llm(provider: str | None = None, model: str | None = None) -> BaseLLM:
    s = get_settings()
    provider = (provider or s.llm_provider).lower()
    if provider == "ollama":
        return OllamaLLM(model)
    if provider in ("anthropic", "claude"):
        return AnthropicLLM(model)
    raise ValueError(f"unknown LLM provider '{provider}'")
