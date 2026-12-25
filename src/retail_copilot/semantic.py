"""One agreed definition per business metric, and a plan that compiles to SQL."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

Metric = Literal[
    "net_revenue", "gross_revenue", "units", "orders", "return_rate", "gross_margin", "average_sale"
]
Dimension = Literal["region", "city", "category", "product", "month", "year"]

METRICS: dict[str, tuple[str, str]] = {
    "net_revenue": (
        "SUM(CASE WHEN s.returned=0 THEN s.amount ELSE 0 END)",
        "sales value excluding returned orders",
    ),
    "gross_revenue": ("SUM(s.amount)", "sales value including returned orders"),
    "units": (
        "SUM(CASE WHEN s.returned=0 THEN s.quantity ELSE 0 END)",
        "items sold excluding returns",
    ),
    "orders": ("COUNT(*)", "number of sales, including returned ones"),
    "return_rate": ("AVG(s.returned * 1.0)", "share of sales that were returned"),
    "gross_margin": (
        "SUM(CASE WHEN s.returned=0 THEN s.amount - p.cost * s.quantity ELSE 0 END)",
        "net sales value minus product cost",
    ),
    "average_sale": ("AVG(s.amount)", "average value of one sale, including returned ones"),
}
DIMENSIONS = {
    "region": "t.region",
    "city": "t.city",
    "category": "p.category",
    "product": "p.name",
    "month": "substr(s.day,1,7)",
    "year": "substr(s.day,1,4)",
}


class Plan(BaseModel):
    metric: Metric
    by: list[Dimension] = Field(default_factory=list, max_length=2)
    regions: list[str] = Field(default_factory=list)
    cities: list[str] = Field(default_factory=list)
    categories: list[str] = Field(default_factory=list)
    start: date | None = None  # inclusive
    end: date | None = None  # exclusive
    top: int | None = Field(default=None, ge=1, le=100)
    lowest_first: bool = False


def compile_plan(plan: Plan, allowed_regions: list[str] | None) -> tuple[str, tuple]:
    """The user's permitted regions are added here, after any model has finished."""
    where, params = [], []

    def among(column: str, values: list[str]) -> None:
        where.append(f"{column} IN ({','.join('?' * len(values))})")
        params.extend(values)

    if allowed_regions is not None:
        among("t.region", allowed_regions or ["<none>"])
    for column, values in (
        ("t.region", plan.regions),
        ("t.city", plan.cities),
        ("p.category", plan.categories),
    ):
        if values:
            among(column, values)
    if plan.start:
        where.append("s.day >= ?")
        params.append(str(plan.start))
    if plan.end:
        where.append("s.day < ?")
        params.append(str(plan.end))
    dims = [DIMENSIONS[d] for d in plan.by]
    # Only fixed text from this file is joined here. Every value is a bound parameter.
    sql = (
        f"SELECT {', '.join([*dims, METRICS[plan.metric][0] + ' AS value'])} FROM sales s "
        "JOIN stores t ON t.id=s.store_id JOIN products p ON p.id=s.product_id"  # nosec B608
    )
    if where:
        sql += " WHERE " + " AND ".join(where)
    if dims:
        sql += " GROUP BY " + ", ".join(dims)
        if plan.top:
            sql += f" ORDER BY value {'ASC' if plan.lowest_first else 'DESC'}, {dims[0]} LIMIT {plan.top}"
        else:
            sql += " ORDER BY " + ", ".join(dims)
    return sql, tuple(params)
