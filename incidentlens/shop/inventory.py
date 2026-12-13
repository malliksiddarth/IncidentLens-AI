"""Inventory helpers used during checkout.

``check_stock`` has two implementations. The default one reuses the request's
session. The *legacy* path opens a dedicated connection for a snapshot read and
— like a real-world connection-leak bug — never returns it to the pool. The
legacy path is only switched on by the chaos-engineering control plane
(``/internal/...`` endpoints, which are excluded from logs, metrics and traces) to
reproduce connection-pool exhaustion with genuine side effects.
"""

from __future__ import annotations

import threading

from sqlalchemy import select, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session

from incidentlens.shop.db import Product


class InsufficientStockError(Exception):
    pass


class _StockSnapshotPath:
    def __init__(self) -> None:
        self.legacy_enabled = False
        self._held: list[Connection] = []
        self._lock = threading.Lock()

    def open_snapshot(self, engine: Engine) -> None:
        conn = engine.connect()
        conn.begin()
        conn.execute(text("SELECT count(*) FROM products WHERE stock > 0"))
        with self._lock:
            self._held.append(conn)  # never closed -> leaked, "idle in transaction"

    def release_all(self) -> int:
        with self._lock:
            held, self._held = self._held, []
        for c in held:
            try:
                c.rollback()
                c.close()
            except Exception:
                pass
        return len(held)

    @property
    def held_count(self) -> int:
        return len(self._held)


snapshot_path = _StockSnapshotPath()


def check_stock(db: Session, engine: Engine, items: list[tuple[int, int]]) -> dict[int, Product]:
    if snapshot_path.legacy_enabled:
        snapshot_path.open_snapshot(engine)
    ids = [pid for pid, _ in items]
    products = {p.id: p for p in db.scalars(select(Product).where(Product.id.in_(ids)))}
    for pid, qty in items:
        p = products.get(pid)
        if p is None:
            raise KeyError(pid)
        if p.stock < qty:
            raise InsufficientStockError(f"product {pid} has {p.stock} units, requested {qty}")
    return products
