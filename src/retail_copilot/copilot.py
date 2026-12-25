from __future__ import annotations

from pathlib import Path

from opentelemetry import trace
from pydantic import BaseModel

from .database import REGIONS, run
from .planner import Ask, plan
from .semantic import METRICS, Plan, compile_plan

tracer = trace.get_tracer("retail_copilot")


class Reply(BaseModel):
    status: str  # "answer" or "question"
    text: str
    rows: list[tuple] = []
    plan: Plan | None = None
    sql: str | None = None
    planned_by: str | None = None  # "rules", or the model that read the question


def describe(p: Plan) -> str:
    """State the reading back to the user, so that a wrong one is easy to notice."""
    parts = [f"{p.metric.replace('_', ' ')} ({METRICS[p.metric][1]})"]
    if p.by:
        parts.append("by " + " and ".join(p.by))
    places = p.regions + p.cities + p.categories
    if places:
        parts.append("for " + ", ".join(places))
    parts.append(f"from {p.start} up to but not including {p.end}" if p.start else "for all dates")
    if p.top:
        parts.append(f"{'lowest' if p.lowest_first else 'highest'} {p.top}")
    return ", ".join(parts)


def check_places(p: Plan, allowed: list[str] | None) -> None:
    home = {city: region for region, cities in REGIONS.items() for city in cities}
    if p.regions and p.cities:
        # "Delhi and the south" would become "in Delhi AND in the south", which matches nothing.
        raise Ask(f"Do you mean {', '.join(p.cities)} or all of {', '.join(p.regions)}?")
    if allowed is not None:
        hidden = [r for r in p.regions if r not in allowed]
        hidden += [c for c in p.cities if home[c] not in allowed]
        if hidden:
            raise Ask(f"You don't have access to: {', '.join(hidden)}.")


def check_period(db: Path, p: Plan) -> None:
    """An empty total for 2030 looks like "we sold nothing". Say that there is no data instead."""
    if p.start and p.end:
        first, last = run(db, "SELECT MIN(day), MAX(day) FROM sales")[0]
        if str(p.end) <= first or str(p.start) > last:
            raise Ask(f"The data covers {first} to {last}. Which period in that range do you want?")


def answer(db: Path, question: str, regions: list[str] | None = None, planner=plan) -> Reply:
    with tracer.start_as_current_span("copilot.answer") as span:  # never holds the question
        reply = _answer(db, question, regions, planner)
        span.set_attribute("copilot.status", reply.status)
        if reply.plan:
            span.set_attribute("copilot.metric", reply.plan.metric)
            span.set_attribute("copilot.rows", len(reply.rows))
        return reply


def _answer(db: Path, question: str, regions: list[str] | None, planner) -> Reply:
    try:
        p = planner(question)
    except Ask as e:
        return Reply(status="question", text=str(e))
    try:
        check_places(p, regions)
        check_period(db, p)
    except Ask as e:
        return Reply(status="question", text=str(e))
    sql, params = compile_plan(p, regions)
    rows = run(db, sql, params)
    if not rows or all(r[-1] is None for r in rows):
        return Reply(status="question", text=f"No sales match {describe(p)}. Try a wider question.")
    text = "Showing " + describe(p)
    if regions is not None:
        text += f". Limited to your regions: {', '.join(regions) or 'none'}"
    return Reply(status="answer", text=text, rows=rows, plan=p, sql=sql)
