"""Background order-processing worker.

Polls ``orders`` for ``pending`` rows, builds a shipping label, reserves stock and
marks orders ``fulfilled``. Exposes Prometheus metrics on ``:9101/metrics``.

The per-order error handling only covers *expected* failures (insufficient stock).
Any other exception escapes the batch, is logged as CRITICAL by the top-level
crash handler and terminates the process with exit code 1 — leaving the order in
``pending`` so that a restart hits the same record again (a classic poison message).

Run: ``python -m incidentlens.shop.worker``
"""

from __future__ import annotations

import os
import signal
import sys
import time

from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from prometheus_client import Counter, Gauge, Histogram, start_http_server
from sqlalchemy import exc as sa_exc
from sqlalchemy import select, update

from incidentlens.config import get_settings
from incidentlens.shop.db import Order, OrderItem, Product, make_engine, make_session_factory, utcnow
from incidentlens.shop.inventory import InsufficientStockError
from incidentlens.telemetry.logging_setup import setup_logging
from incidentlens.telemetry.tracing import record_exception, setup_tracing

SERVICE = "order-worker"
BATCH_SIZE = 20

PROCESSED = Counter("worker_orders_processed_total", "Orders fulfilled by the worker")
FAILED = Counter("worker_order_failures_total", "Orders that failed processing", ["reason"])
BATCH_SECONDS = Histogram("worker_batch_duration_seconds", "Batch processing time")
HEARTBEAT = Gauge("worker_last_heartbeat_timestamp_seconds", "Unix time of the last worker loop iteration")
POLL_ERRORS = Counter("worker_poll_errors_total", "Errors while polling the order queue")
LAST_BATCH = Gauge("worker_last_batch_size", "Orders in the last processed batch")


class Worker:
    def __init__(self) -> None:
        self.settings = get_settings()
        self.log = setup_logging(SERVICE)
        self.tracer = setup_tracing(SERVICE)
        self.engine = make_engine(SERVICE, pool_size=2, max_overflow=0)
        SQLAlchemyInstrumentor().instrument(engine=self.engine, enable_commenter=False)
        self.Session = make_session_factory(self.engine)
        self.running = True

    # -- domain logic --------------------------------------------------------
    @staticmethod
    def build_shipping_label(order: Order) -> str:
        addr = order.shipping_address
        return f"{addr['street']}, {addr['city']} {addr['postal_code'].upper()} {addr['country']}"

    @staticmethod
    def reserve_stock(db, order: Order) -> None:
        items = db.scalars(select(OrderItem).where(OrderItem.order_id == order.id)).all()
        for it in items:
            res = db.execute(
                update(Product)
                .where(Product.id == it.product_id, Product.stock >= it.quantity)
                .values(stock=Product.stock - it.quantity)
            )
            if res.rowcount == 0:
                raise InsufficientStockError(f"product {it.product_id}")

    def process_batch(self) -> int:
        with self.tracer.start_as_current_span("worker.process_batch") as batch_span:
            t0 = time.perf_counter()
            with self.Session() as db, db.begin():
                orders = db.scalars(
                    select(Order)
                    .where(Order.status == "pending")
                    .order_by(Order.id)
                    .limit(BATCH_SIZE)
                    .with_for_update(skip_locked=True)
                ).all()
                for order in orders:
                    with self.tracer.start_as_current_span("worker.process_order", attributes={"order.id": order.id}) as span:
                        order.attempts = (order.attempts or 0) + 1
                        try:
                            label = self.build_shipping_label(order)
                            self.reserve_stock(db, order)
                            order.status = "fulfilled"
                            order.processed_at = utcnow()
                            PROCESSED.inc()
                            span.set_attribute("shipping.label_len", len(label))
                        except InsufficientStockError as exc:
                            order.status = "failed"
                            FAILED.labels("out_of_stock").inc()
                            self.log.warning("Order %s failed: insufficient stock (%s)", order.id, exc)
                        except Exception as exc:
                            record_exception(span, exc)
                            raise
            n = len(orders)
            batch_span.set_attribute("batch.size", n)
            LAST_BATCH.set(n)
            if n:
                BATCH_SECONDS.observe(time.perf_counter() - t0)
                self.log.info("Processed order batch", extra={"batch_size": n, "duration_ms": round((time.perf_counter() - t0) * 1000, 1)})
            return n

    # -- main loop ---------------------------------------------------------------
    def run(self) -> None:
        start_http_server(self.settings.worker_metrics_port, addr="0.0.0.0")
        self.log.info("Order worker started", extra={"pid": os.getpid(), "batch_size": BATCH_SIZE})
        backoff = 1.0
        while self.running:
            HEARTBEAT.set_to_current_time()
            try:
                n = self.process_batch()
                backoff = 1.0
                time.sleep(0.2 if n else 1.0)
            except (sa_exc.OperationalError, sa_exc.DBAPIError, sa_exc.TimeoutError) as exc:
                POLL_ERRORS.inc()
                self.log.error("Failed to poll order queue: %s", type(exc).__name__, exc_info=True)
                time.sleep(backoff)
                backoff = min(backoff * 2, 5.0)
        self.log.info("Order worker stopped")


def main() -> None:
    worker = Worker()

    def _stop(signum, _frame):
        worker.running = False

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    try:
        worker.run()
    except Exception:
        worker.log.critical("Order worker crashed with unhandled exception; exiting", exc_info=True)
        # give the span/log exporters a moment to flush before dying
        from opentelemetry import trace

        provider = trace.get_tracer_provider()
        if hasattr(provider, "force_flush"):
            provider.force_flush(2000)
        sys.exit(1)


if __name__ == "__main__":
    main()
