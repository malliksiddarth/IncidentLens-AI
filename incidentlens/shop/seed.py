"""Create the schema and generate synthetic business data with Faker.

Usage: ``python -m incidentlens.shop.seed [--reset]``
"""

from __future__ import annotations

import argparse
import random
from datetime import timedelta

from faker import Faker
from sqlalchemy import func, select, text

from incidentlens.config import get_settings
from incidentlens.shop.db import Base, Customer, Order, OrderItem, Product, make_engine, make_session_factory, utcnow

CATEGORIES = ["electronics", "home", "outdoors", "books", "toys", "fashion", "beauty", "grocery"]
COUNTRIES = ["US", "CA", "GB", "DE", "FR", "NL", "IN", "AU"]


def seed(reset: bool = False, seed_value: int = 42) -> dict:
    s = get_settings()
    fake = Faker()
    Faker.seed(seed_value)
    rng = random.Random(seed_value)
    engine = make_engine("shop-seed", pool_size=2, max_overflow=0)
    if reset:
        Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    Session = make_session_factory(engine)
    with Session() as db:
        existing = db.scalar(select(func.count()).select_from(Product))
        if existing:
            counts = {
                "products": existing,
                "customers": db.scalar(select(func.count()).select_from(Customer)),
                "orders": db.scalar(select(func.count()).select_from(Order)),
            }
            engine.dispose()
            return {"status": "already_seeded", **counts}

        products = [
            Product(
                id=i,
                sku=f"SKU-{i:05d}",
                name=f"{fake.color_name()} {fake.word().title()} {rng.choice(['Pro', 'Lite', 'Max', 'Mini', 'Classic', ''])}".strip(),
                category=rng.choice(CATEGORIES),
                price=round(rng.uniform(4.99, 349.0), 2),
                stock=rng.randint(200, 5000),
            )
            for i in range(1, s.seed_products + 1)
        ]
        customers = [
            Customer(id=i, name=fake.name(), email=f"user{i}@{fake.free_email_domain()}", country=rng.choice(COUNTRIES))
            for i in range(1, s.seed_customers + 1)
        ]
        db.add_all(products + customers)
        db.flush()
        now = utcnow()
        for oid in range(1, s.seed_orders + 1):
            items = []
            subtotal = 0.0
            for p in rng.sample(products, rng.randint(1, 4)):
                q = rng.randint(1, 3)
                items.append(OrderItem(product_id=p.id, quantity=q, unit_price=p.price))
                subtotal += float(p.price) * q
            tax = round(subtotal * 0.08, 2)
            shipping = 0.0 if subtotal >= 75 else 6.99
            created = now - timedelta(days=rng.uniform(1, 90))
            db.add(
                Order(
                    id=oid,
                    customer_id=rng.randint(1, s.seed_customers),
                    status=rng.choices(["fulfilled", "payment_declined", "failed"], [0.95, 0.04, 0.01])[0],
                    subtotal=round(subtotal, 2),
                    tax=tax,
                    shipping=shipping,
                    total=round(subtotal + tax + shipping, 2),
                    currency="USD",
                    shipping_address={
                        "street": fake.street_address(),
                        "city": fake.city(),
                        "postal_code": fake.postcode(),
                        "country": rng.choice(COUNTRIES),
                    },
                    payment_auth_id=f"auth_{fake.uuid4()[:12]}",
                    created_at=created,
                    processed_at=created + timedelta(seconds=rng.uniform(2, 30)),
                    items=items,
                )
            )
        db.commit()
        # keep sequences in sync after explicit ids
        for table in ("products", "customers", "orders", "order_items"):
            db.execute(text(f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), (SELECT MAX(id) FROM {table}))"))
        db.commit()
    engine.dispose()
    return {"status": "seeded", "products": s.seed_products, "customers": s.seed_customers, "orders": s.seed_orders}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reset", action="store_true")
    args = ap.parse_args()
    print(seed(reset=args.reset))


if __name__ == "__main__":
    main()
