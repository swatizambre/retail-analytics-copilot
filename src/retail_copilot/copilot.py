from __future__ import annotations

import json
from pathlib import Path

import httpx
from pydantic import BaseModel, ValidationError

from .database import run
from .planner import Ask, plan
from .semantic import METRICS, Plan, compile_plan


class Reply(BaseModel):
    status: str  # "answer" or "question"
    text: str
    rows: list[tuple] = []
    plan: Plan | None = None
    sql: str | None = None


class ModelPlanner:
    """Optional reader for wording the rules miss. It returns a plan, never SQL."""

    def __init__(self, base_url: str, model: str, client: httpx.Client | None = None) -> None:
        self.url, self.model = base_url.rstrip("/") + "/chat/completions", model
        self.client = client or httpx.Client(timeout=30)

    def __call__(self, question: str) -> Plan:
        system = (
            'Return only JSON matching this schema, or {"ask": "..."} if the question has more '
            f"than one reasonable meaning: {json.dumps(Plan.model_json_schema())}"
        )
        r = self.client.post(
            self.url,
            json={
                "model": self.model,
                "temperature": 0,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": question},
                ],
            },
        )
        r.raise_for_status()
        text = r.json()["choices"][0]["message"]["content"]
        try:
            data = json.loads(text)
            if isinstance(data, dict) and "ask" in data:
                raise Ask(str(data["ask"]))
            return Plan.model_validate(data)
        except (json.JSONDecodeError, ValidationError) as e:
            raise Ask("I couldn't turn that into a safe query. Can you rephrase?") from e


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
