"""Shop API — the sample e-commerce backend under investigation.

Run: ``uvicorn incidentlens.shop.app:app --host 0.0.0.0 --port 8000``

Telemetry produced (all genuine, emitted by this process):
  * JSON logs      -> data/telemetry/logs/shop-api.jsonl
  * OTel spans     -> data/telemetry/traces/shop-api.jsonl
  * Prometheus     -> GET /metrics (scraped by Prometheus)
"""

from __future__ import annotations

import logging
import threading
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest
from prometheus_client.core import REGISTRY, GaugeMetricFamily
from pydantic import BaseModel, Field
from sqlalchemy import exc as sa_exc
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from incidentlens.config import get_settings
from incidentlens.shop import inventory
from incidentlens.shop.db import Order, OrderItem, Product, make_engine, make_session_factory
from incidentlens.shop.runtime_config import RuntimeConfigStore
from incidentlens.telemetry.logging_setup import setup_logging
from incidentlens.telemetry.tracing import record_exception, setup_tracing

APP_VERSION = "1.8.2"
SERVICE = "shop-api"

settings = get_settings()
log = setup_logging(SERVICE)
tracer = setup_tracing(SERVICE)
engine = make_engine(SERVICE)
SQLAlchemyInstrumentor().instrument(engine=engine, enable_commenter=False)
HTTPXClientInstrumentor().instrument()
SessionLocal = make_session_factory(engine)
config_store = RuntimeConfigStore(settings.runtime_config_path)
payment_client = httpx.Client(base_url=settings.payment_gateway_url, timeout=10.0)

# ---------------------------------------------------------------- metrics ----
REQUESTS = Counter("shop_http_requests_total", "HTTP requests", ["method", "route", "status"])
LATENCY = Histogram(
    "shop_http_request_duration_seconds",
    "HTTP request latency",
    ["method", "route"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 3.0, 5.0, 8.0, 13.0),
)
IN_FLIGHT = Gauge("shop_http_requests_in_flight", "In-flight HTTP requests")
DB_UP = Gauge("shop_db_up", "1 if the last database health check succeeded")
DB_CHECK_SECONDS = Gauge("shop_db_health_check_duration_seconds", "Duration of last DB health check")
ORDERS_PENDING = Gauge("shop_orders_pending", "Orders waiting for the background worker")
OLDEST_PENDING = Gauge("shop_oldest_pending_order_age_seconds", "Age of the oldest pending order")
ORDERS_CREATED = Counter("shop_orders_created_total", "Orders accepted")
ORDER_FAILURES = Counter("shop_order_failures_total", "Checkout failures", ["reason"])
PAYMENT_LATENCY = Histogram(
    "shop_payment_gateway_duration_seconds",
    "Payment gateway authorization latency",
    buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 1.5, 2.0, 3.0, 4.0, 5.0, 8.0),
)
PAYMENT_ERRORS = Counter("shop_payment_gateway_errors_total", "Payment gateway errors", ["type"])
CONFIG_INFO = Gauge("shop_runtime_config_info", "Loaded runtime config version", ["version"])


class PoolCollector:
    """Expose live SQLAlchemy QueuePool statistics at scrape time."""

    def collect(self):
        pool = engine.pool
        yield GaugeMetricFamily("shop_db_pool_size", "Configured pool size", value=pool.size())
        yield GaugeMetricFamily("shop_db_pool_max_overflow", "Configured max overflow", value=settings.db_max_overflow)
        yield GaugeMetricFamily("shop_db_pool_checked_out", "Connections in use", value=pool.checkedout())
        yield GaugeMetricFamily("shop_db_pool_overflow", "Overflow connections", value=max(pool.overflow(), 0))


REGISTRY.register(PoolCollector())

# Paths that are not part of the observable business traffic.
_UNOBSERVED_PREFIXES = ("/metrics", "/internal")


# ------------------------------------------------------------- health loop ----
class HealthMonitor(threading.Thread):
    def __init__(self, interval: float = 5.0):
        super().__init__(daemon=True, name="db-health")
        self.interval = interval
        self.stop_event = threading.Event()
        self.db_ok: bool | None = None

    def run(self) -> None:
        self.check_once()
        while not self.stop_event.wait(self.interval):
            self.check_once()

    def check_once(self) -> None:
        t0 = time.perf_counter()
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
                pending, oldest = conn.execute(
                    text(
                        "SELECT count(*), COALESCE(EXTRACT(EPOCH FROM now() - min(created_at)), 0) "
                        "FROM orders WHERE status = 'pending'"
                    )
                ).one()
            DB_UP.set(1)
            ORDERS_PENDING.set(pending)
            OLDEST_PENDING.set(float(oldest))
            if self.db_ok is False:
                log.info("Database connectivity restored")
            self.db_ok = True
        except Exception as exc:
            DB_UP.set(0)
            self.db_ok = False
            log.error("Database health check failed: %s", type(exc).__name__, exc_info=True)
        finally:
            DB_CHECK_SECONDS.set(time.perf_counter() - t0)
        cfg_version = config_store.version
        CONFIG_INFO.clear()
        CONFIG_INFO.labels(version=cfg_version).set(1)


health_monitor = HealthMonitor()


@asynccontextmanager
async def lifespan(_: FastAPI):
    log.info("Shop API starting", extra={"version": APP_VERSION, "config_version": config_store.version})
    health_monitor.start()
    yield
    health_monitor.stop_event.set()
    log.info("Shop API shutting down")


app = FastAPI(title="Shop API", version=APP_VERSION, lifespan=lifespan)
FastAPIInstrumentor.instrument_app(app, excluded_urls="metrics,internal,health")


@app.middleware("http")
async def observe_requests(request: Request, call_next):
    path = request.url.path
    if path.startswith(_UNOBSERVED_PREFIXES):
        return await call_next(request)
    start = time.perf_counter()
    IN_FLIGHT.inc()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    except Exception:
        log.error(
            "Unhandled exception while processing request",
            exc_info=True,
            extra={"method": request.method, "path": path},
        )
        return JSONResponse({"detail": "internal server error"}, status_code=500)
    finally:
        IN_FLIGHT.dec()
        duration = time.perf_counter() - start
        route_obj = request.scope.get("route")
        route = getattr(route_obj, "path", "unmatched")
        REQUESTS.labels(request.method, route, str(status)).inc()
        LATENCY.labels(request.method, route).observe(duration)
        level = logging.ERROR if status >= 500 else (logging.WARNING if duration > 2.0 else logging.INFO)
        log.log(
            level,
            "%s %s -> %s in %.0f ms",
            request.method,
            route,
            status,
            duration * 1000,
            extra={"method": request.method, "route": route, "status": status, "duration_ms": round(duration * 1000, 1)},
        )


# ------------------------------------------------------------ dependencies ----
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _db_failure(operation: str, exc: Exception) -> HTTPException:
    pool_timeout = isinstance(exc, sa_exc.TimeoutError)
    if operation == "create_order":
        ORDER_FAILURES.labels("db_pool_timeout" if pool_timeout else "db_error").inc()
    if pool_timeout:
        log.error("Timed out acquiring database connection during %s", operation, exc_info=True)
        return HTTPException(status_code=503, detail="database busy")
    log.error("Database error during %s", operation, exc_info=True)
    return HTTPException(status_code=503, detail="database unavailable")


# --------------------------------------------------------------- schemas ----
class Address(BaseModel):
    street: str
    city: str
    postal_code: str
    country: str


class OrderLine(BaseModel):
    product_id: int
    quantity: int = Field(ge=1)


class CreateOrder(BaseModel):
    customer_id: int
    items: list[OrderLine] = Field(min_length=1)
    card_token: str
    shipping_address: Address


def _product_dict(p: Product) -> dict:
    return {"id": p.id, "sku": p.sku, "name": p.name, "category": p.category, "price": float(p.price), "stock": p.stock}


# -------------------------------------------------------------- endpoints ----
@app.get("/health")
def health():
    db_status = {"status": "up" if health_monitor.db_ok else ("down" if health_monitor.db_ok is False else "unknown")}
    try:
        r = payment_client.get("/healthz", timeout=2.0)
        gw = {"status": "up" if r.status_code == 200 else f"http_{r.status_code}"}
    except httpx.HTTPError as exc:
        gw = {"status": "down", "error": type(exc).__name__}
    overall = "ok" if db_status["status"] == "up" and gw["status"] == "up" else "degraded"
    return {
        "status": overall,
        "version": APP_VERSION,
        "config_version": config_store.version,
        "checks": {"database": db_status, "payment_gateway": gw},
    }


@app.get("/metrics")
def metrics():
    return Response(generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)


@app.get("/products")
def list_products(category: str | None = None, limit: int | None = None, db: Session = Depends(get_db)):
    page = limit or int(config_store.get().get("catalog", {}).get("page_size", 24))
    try:
        q = select(Product).order_by(Product.id).limit(min(page, 200))
        if category:
            q = q.where(Product.category == category)
        return [_product_dict(p) for p in db.scalars(q)]
    except (sa_exc.OperationalError, sa_exc.TimeoutError, sa_exc.DBAPIError) as exc:
        raise _db_failure("list_products", exc) from exc


@app.get("/products/{product_id}")
def get_product(product_id: int, db: Session = Depends(get_db)):
    try:
        p = db.get(Product, product_id)
    except (sa_exc.OperationalError, sa_exc.TimeoutError, sa_exc.DBAPIError) as exc:
        raise _db_failure("get_product", exc) from exc
    if p is None:
        raise HTTPException(status_code=404, detail="product not found")
    return _product_dict(p)


def _compute_totals(subtotal: float, cfg: dict) -> tuple[float, float]:
    pricing = cfg["pricing"]
    tax_rate = float(pricing["tax_rate"])
    shipping = 0.0 if subtotal >= float(pricing["free_shipping_threshold"]) else float(pricing["shipping_flat_fee"])
    return round(subtotal * tax_rate, 2), shipping


def _authorize_payment(amount: float, currency: str, card_token: str, cfg: dict) -> dict:
    timeout = float(cfg.get("payment", {}).get("timeout_seconds", 5.0))
    slow_ms = float(cfg.get("payment", {}).get("slow_call_threshold_ms", 1000))
    with tracer.start_as_current_span("payment.authorize", attributes={"payment.amount": amount}) as span:
        t0 = time.perf_counter()
        try:
            r = payment_client.post(
                "/v1/authorizations",
                json={"amount": amount, "currency": currency, "card_token": card_token},
                timeout=timeout,
            )
        except httpx.TimeoutException as exc:
            PAYMENT_ERRORS.labels("timeout").inc()
            record_exception(span, exc)
            log.error("Payment gateway request timed out after %.1fs", timeout, exc_info=True)
            raise HTTPException(status_code=504, detail="payment gateway timeout") from exc
        except httpx.HTTPError as exc:
            PAYMENT_ERRORS.labels("connection").inc()
            record_exception(span, exc)
            log.error("Payment gateway connection error", exc_info=True)
            raise HTTPException(status_code=502, detail="payment gateway unavailable") from exc
        finally:
            elapsed = time.perf_counter() - t0
            PAYMENT_LATENCY.observe(elapsed)
        span.set_attribute("payment.gateway_ms", round(elapsed * 1000, 1))
        if elapsed * 1000 > slow_ms:
            log.warning(
                "Slow payment gateway response: %.0f ms (threshold %.0f ms)",
                elapsed * 1000,
                slow_ms,
                extra={"dependency": "payment-gateway", "latency_ms": round(elapsed * 1000, 1)},
            )
        if r.status_code == 402:
            return {"status": "declined"}
        if r.status_code >= 500:
            PAYMENT_ERRORS.labels("http_5xx").inc()
            log.error("Payment gateway returned HTTP %s", r.status_code)
            raise HTTPException(status_code=502, detail="payment gateway error")
        return r.json()


@app.post("/orders", status_code=201)
def create_order(req: CreateOrder, db: Session = Depends(get_db)):
    cfg = config_store.get()
    limits = cfg.get("orders", {})
    if len(req.items) > int(limits.get("max_items_per_order", 10)):
        ORDER_FAILURES.labels("validation").inc()
        raise HTTPException(status_code=422, detail="too many items")
    lines = [(i.product_id, i.quantity) for i in req.items]
    try:
        products = inventory.check_stock(db, engine, lines)
    except KeyError as exc:
        ORDER_FAILURES.labels("validation").inc()
        raise HTTPException(status_code=404, detail=f"unknown product {exc}") from exc
    except inventory.InsufficientStockError as exc:
        ORDER_FAILURES.labels("out_of_stock").inc()
        log.warning("Checkout rejected: %s", exc)
        raise HTTPException(status_code=409, detail="insufficient stock") from exc
    except (sa_exc.OperationalError, sa_exc.TimeoutError, sa_exc.DBAPIError) as exc:
        raise _db_failure("create_order", exc) from exc

    subtotal = round(sum(float(products[pid].price) * q for pid, q in lines), 2)
    tax, shipping = _compute_totals(subtotal, cfg)
    total = round(subtotal + tax + shipping, 2)
    currency = str(cfg["pricing"].get("currency", "USD"))

    auth = _authorize_payment(total, currency, req.card_token, cfg)
    status = "pending" if auth.get("status") == "approved" else "payment_declined"
    order = Order(
        customer_id=req.customer_id,
        status=status,
        subtotal=subtotal,
        tax=tax,
        shipping=shipping,
        total=total,
        currency=currency,
        shipping_address=req.shipping_address.model_dump(),
        payment_auth_id=auth.get("authorization_id"),
        items=[OrderItem(product_id=pid, quantity=q, unit_price=products[pid].price) for pid, q in lines],
    )
    try:
        db.add(order)
        db.commit()
    except (sa_exc.OperationalError, sa_exc.TimeoutError, sa_exc.DBAPIError) as exc:
        db.rollback()
        raise _db_failure("create_order", exc) from exc
    if status == "payment_declined":
        ORDER_FAILURES.labels("payment_declined").inc()
        log.warning("Payment declined for order %s", order.id, extra={"order_id": order.id})
        raise HTTPException(status_code=402, detail="payment declined")
    ORDERS_CREATED.inc()
    return {"order_id": order.id, "status": order.status, "total": total, "currency": currency}


@app.get("/orders/{order_id}")
def get_order(order_id: int, db: Session = Depends(get_db)):
    try:
        o = db.get(Order, order_id)
    except (sa_exc.OperationalError, sa_exc.TimeoutError, sa_exc.DBAPIError) as exc:
        raise _db_failure("get_order", exc) from exc
    if o is None:
        raise HTTPException(status_code=404, detail="order not found")
    return {"order_id": o.id, "status": o.status, "total": float(o.total), "created_at": o.created_at.isoformat()}


# ------------------------------------------------ chaos control plane ----
# Out-of-band endpoints used only by the fault injector. They are excluded from
# logs, metrics and traces so investigation agents cannot read the injected label.
class ChaosRequest(BaseModel):
    stock_snapshot_legacy: bool


@app.post("/internal/chaos")
def chaos(req: ChaosRequest, x_chaos_token: str | None = Header(default=None)):
    if x_chaos_token != settings.chaos_token:
        raise HTTPException(status_code=403, detail="forbidden")
    inventory.snapshot_path.legacy_enabled = req.stock_snapshot_legacy
    released = 0 if req.stock_snapshot_legacy else inventory.snapshot_path.release_all()
    return {"ok": True, "released": released}


@app.get("/internal/chaos")
def chaos_state(x_chaos_token: str | None = Header(default=None)):
    if x_chaos_token != settings.chaos_token:
        raise HTTPException(status_code=403, detail="forbidden")
    return {"stock_snapshot_legacy": inventory.snapshot_path.legacy_enabled, "held": inventory.snapshot_path.held_count}

