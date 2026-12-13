"""Mock third-party payment gateway ("PayFlow").

It represents an *external* dependency: the shop only observes it through its own
client-side telemetry (latency histograms, spans, error logs), so the gateway does
not write into the shop's telemetry store. A token-protected admin endpoint lets
the fault injector degrade its latency, the way a provider incident would.

Run: ``uvicorn incidentlens.shop.payment_gateway:app --port 8001``
"""

from __future__ import annotations

import asyncio
import random
import uuid

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from incidentlens.config import get_settings

app = FastAPI(title="PayFlow mock payment gateway", version="3.2.0")

_state = {"extra_latency_ms": 0.0, "jitter_ms": 0.0, "decline_rate": 0.03}


class AuthorizationRequest(BaseModel):
    amount: float = Field(gt=0)
    currency: str = "USD"
    card_token: str
    merchant_reference: str | None = None


class LatencySetting(BaseModel):
    extra_latency_ms: float = Field(ge=0, le=30000)
    jitter_ms: float = Field(default=0, ge=0, le=10000)


@app.post("/v1/authorizations")
async def authorize(req: AuthorizationRequest):
    delay_ms = random.uniform(20, 80)
    if _state["extra_latency_ms"] > 0:
        delay_ms += max(0.0, _state["extra_latency_ms"] + random.uniform(-_state["jitter_ms"], _state["jitter_ms"]))
    await asyncio.sleep(delay_ms / 1000)
    if random.random() < _state["decline_rate"] or req.card_token.startswith("tok_decline"):
        return JSONResponse(status_code=402, content={"status": "declined", "reason": "insufficient_funds"})
    return {
        "authorization_id": f"auth_{uuid.uuid4().hex[:12]}",
        "status": "approved",
        "amount": req.amount,
        "currency": req.currency,
    }


@app.get("/healthz")
async def healthz():
    return {"status": "ok"}


def _check_token(token: str | None) -> None:
    if token != get_settings().chaos_token:
        raise HTTPException(status_code=403, detail="forbidden")


@app.post("/__admin/latency")
async def set_latency(setting: LatencySetting, x_admin_token: str | None = Header(default=None)):
    _check_token(x_admin_token)
    _state["extra_latency_ms"] = setting.extra_latency_ms
    _state["jitter_ms"] = setting.jitter_ms
    return {"ok": True}


@app.get("/__admin/state")
async def get_state(x_admin_token: str | None = Header(default=None)):
    _check_token(x_admin_token)
    return dict(_state)
