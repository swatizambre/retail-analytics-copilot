from __future__ import annotations

from pathlib import Path

from opentelemetry import trace
from pydantic import BaseModel

from .database import run
from .planner import Ask, plan
from .semantic import METRICS, Plan, compile_plan

tracer = trace.get_tracer("retail_copilot")


class Reply(BaseModel):
    status: str  # "answer" or "question"
    text: str
    rows: list[tuple] = []
    plan: Plan | None = None
    sql: str | None = None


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
    if regions is not None and (hidden := set(p.regions) - set(regions)):
        return Reply(
            status="question", text=f"You don't have access to: {', '.join(sorted(hidden))}."
        )
    sql, params = compile_plan(p, regions)
    rows = run(db, sql, params)
    text = "Showing " + describe(p)
    if regions is not None:
        text += f". Limited to your regions: {', '.join(regions) or 'none'}"
    return Reply(status="answer", text=text, rows=rows, plan=p, sql=sql)
