"""Allow-list check for SQL written by a model or an analyst. Works on the syntax tree."""

from __future__ import annotations

import sqlglot
from sqlglot import exp

ALLOWED = {
    "stores": {"id", "city", "region"},
    "products": {"id", "name", "category", "cost"},
    "sales": {"id", "day", "store_id", "product_id", "quantity", "amount", "returned"},
}  # customers and sales.customer_id are absent on purpose
HIDDEN = {"customer_id", "phone"}  # never readable, even behind an alias of the same name
FUNCTIONS = {
    "sum",
    "count",
    "avg",
    "min",
    "max",
    "round",
    "substr",
    "substring",
    "case",
    "if",
    "cast",
    "coalesce",
    "abs",
    "and",
    "or",
}
MAX_ROWS = 1000


class Blocked(ValueError):
    pass


def check_sql(sql: str, allowed_regions: list[str] | None = None) -> str:
    """Return a rewritten, row-filtered query, or raise Blocked."""
    try:
        parsed = sqlglot.parse(sql, dialect="sqlite")
    except sqlglot.errors.SqlglotError as e:
        raise Blocked("could not parse the query") from e
    if len(parsed) != 1 or not isinstance(parsed[0], exp.Select):
        raise Blocked("only one SELECT statement is allowed")
    tree = parsed[0]
    if tree.find(exp.With, exp.Command, exp.SetOperation, exp.Into):
        raise Blocked("CTEs, set operations and commands are not allowed")

    names: dict[str, str] = {}
    for table in tree.find_all(exp.Table):
        name = table.name.lower()
        if name not in ALLOWED or table.db or table.catalog:
            raise Blocked(f"table not allowed: {table.sql()}")
        names[table.alias_or_name.lower()] = name
    if not names:
        raise Blocked("the query must read a table")
    for star in tree.find_all(exp.Star):
        if not isinstance(star.parent, exp.Count):
            raise Blocked("name the columns instead of using *")
    aliases = {a.alias.lower() for a in tree.find_all(exp.Alias)}
    everything = set().union(*(ALLOWED[t] for t in names.values()))
    for col in tree.find_all(exp.Column):
        name, table = col.name.lower(), col.table.lower()
        if name in HIDDEN:
            raise Blocked(f"column not allowed: {name}")
        if table:
            if table not in names or name not in ALLOWED[names[table]]:
                raise Blocked(f"column not allowed: {col.sql()}")
        elif name not in everything | aliases:
            raise Blocked(f"column not allowed: {name}")
    for fn in tree.find_all(exp.Func):
        name = (fn.name if isinstance(fn, exp.Anonymous) else fn.sql_name()).lower()
        if name not in FUNCTIONS:
            raise Blocked(f"function not allowed: {name}")

    if allowed_regions is not None:
        # Replace each table with a filtered copy, so no join or OR can reach other regions.
        inside = ",".join("'" + r.replace("'", "''") + "'" for r in allowed_regions) or "NULL"
        # `inside` holds only region names from the signed token, with quotes escaped.
        filters = {
            "stores": f"SELECT * FROM stores WHERE region IN ({inside})",  # nosec B608
            "sales": f"SELECT * FROM sales WHERE store_id IN (SELECT id FROM stores WHERE region IN ({inside}))",  # nosec B608
        }
        for table in list(tree.find_all(exp.Table)):
            if table.name.lower() in filters:
                sub = sqlglot.parse_one(filters[table.name.lower()], dialect="sqlite")
                table.replace(sub.subquery(alias=table.alias_or_name))
    current = tree.args.get("limit")
    n = current.expression if current else None
    if not (isinstance(n, exp.Literal) and n.is_int and int(n.this) <= MAX_ROWS):
        tree = tree.limit(MAX_ROWS)
    return tree.sql(dialect="sqlite")
