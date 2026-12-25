"""A synthetic retail database, plus a runner that cannot write or run for long."""

from __future__ import annotations

import random
import sqlite3
import time
from datetime import date, timedelta
from pathlib import Path

REGIONS = {
    "North": ["Delhi", "Jaipur"],
    "South": ["Chennai", "Bengaluru"],
    "West": ["Mumbai", "Pune"],
}
CATEGORIES = {"Grocery": 120, "Electronics": 9000, "Clothing": 1400, "Home": 2200}
SCHEMA = """
CREATE TABLE stores(id INTEGER PRIMARY KEY, city TEXT, region TEXT);
CREATE TABLE products(id INTEGER PRIMARY KEY, name TEXT, category TEXT, cost REAL);
CREATE TABLE customers(id INTEGER PRIMARY KEY, name TEXT, phone TEXT);
CREATE TABLE sales(id INTEGER PRIMARY KEY, day TEXT, store_id INTEGER, product_id INTEGER,
                   customer_id INTEGER, quantity INTEGER, amount REAL, returned INTEGER);
"""


def create(path: Path, rows: int = 6000, seed: int = 1) -> None:
    r = random.Random(seed)
    path.unlink(missing_ok=True)
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    cities = [(c, region) for region, names in REGIONS.items() for c in names]
    db.executemany("INSERT INTO stores VALUES(?,?,?)", [(i, *c) for i, c in enumerate(cities, 1)])
    products = [
        (i, f"{cat} item {i}", cat, round(base * r.uniform(0.5, 1.5), 2))
        for i, (cat, base) in enumerate([x for x in CATEGORIES.items() for _ in range(6)], 1)
    ]
    db.executemany("INSERT INTO products VALUES(?,?,?,?)", products)
    people = [(i, f"Customer {i}", f"90000{i:05d}") for i in range(1, 401)]
    db.executemany("INSERT INTO customers VALUES(?,?,?)", people)
    start = date(2025, 1, 1)
    sales = []
    for i in range(1, rows + 1):
        p = r.choice(products)
        qty = r.randint(1, 5)
        sales.append(
            (i, str(start + timedelta(r.randrange(730))), r.randint(1, len(cities)), p[0],
             r.randint(1, 400), qty, round(p[3] * qty * r.uniform(1.1, 1.4), 2), int(r.random() < 0.06))
        )  # fmt: skip
    db.executemany("INSERT INTO sales VALUES(?,?,?,?,?,?,?,?)", sales)
    db.commit()
    db.close()


class QueryError(RuntimeError):
    """The query failed while it ran, for example because a number was too large."""


class QueryTimeout(QueryError):
    pass


def run(path: Path, sql: str, params: tuple = (), seconds: float = 2.0) -> list[tuple]:
    """Second line of defence: even an approved query runs read-only with a time limit."""
    db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    deadline = time.monotonic() + seconds
    db.set_progress_handler(lambda: int(time.monotonic() > deadline), 5000)
    try:
        return db.execute(sql, params).fetchall()
    except sqlite3.Error as e:
        if "interrupted" in str(e):
            raise QueryTimeout("query took too long") from e
        raise QueryError("the query could not be completed") from e
    finally:
        db.close()
