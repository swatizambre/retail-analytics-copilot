"""The API. A signed token says who is asking and which regions they may see.

Claims: `regions` (a list) limits every answer. The role `sql_analyst` may send SQL.
RETAIL_DB is the path of a SQLite file with the tables in database.py. Without it, demo data is used.
LLM adds a language model for questions that the rules do not understand, see llm.py.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable
from functools import partial
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from .copilot import Reply, answer
from .database import REGIONS, QueryError, create, run
from .guard import Blocked, check_sql
from .llm import Choices, UnknownModel, forget_model, used_model
from .model_planner import ModelPlanner
from .planner import plan, plan_with_help
from .semantic import Plan
from .service import Auth, Caller, protect
from .tracing import setup


class Question(BaseModel):
    question: str = Field(min_length=3, max_length=300)
    llm: str | None = Field(default=None, max_length=200)  # one of GET /models


class Sql(BaseModel):
    sql: str = Field(min_length=8, max_length=4000)


def planner_for(choices: Choices, name: str | None = None) -> Callable[[str], Plan]:
    """A language model helps only when the rules give up."""
    chat = choices.pick(name)
    return partial(plan_with_help, model=ModelPlanner(chat, remember=False)) if chat else plan


def ask_with(
    choices: Choices, llm: str | None, db: Path, question: str, regions: list[str] | None = None
) -> Reply:
    planner = planner_for(choices, llm)
    forget_model()
    reply = answer(db, question, regions, planner)
    if reply.status == "answer":
        reply.planned_by = used_model() or "rules"
    return reply


def create_app(choices: Choices | None = None) -> FastAPI:
    setup()
    user = Depends(Auth())
    if configured := os.environ.get("RETAIL_DB"):
        path = Path(configured)
    else:
        path = Path(tempfile.mkdtemp()) / "retail.db"
        create(path)
    choices = choices or Choices.from_env(timeout=15, attempts=2, pause=0.3)
    app = FastAPI(title="Retail analytics copilot")

    def scope(caller: Caller) -> list[str]:
        regions = caller.claims.get("regions")
        # No claim means no access. "All regions" must be granted by name.
        if (
            not isinstance(regions, list)
            or not regions
            or any(r not in list(REGIONS) for r in regions)
        ):
            raise HTTPException(403, "your account has no valid regions")
        return regions

    @app.post("/ask")
    def ask(body: Question, caller: Caller = user) -> Reply:
        try:
            return ask_with(choices, body.llm, path, body.question, scope(caller))
        except UnknownModel as e:
            raise HTTPException(422, str(e)) from e

    @app.get("/models")
    def models(_: Caller = user) -> dict:
        return choices.describe()

    @app.post("/sql")
    def sql(body: Sql, caller: Caller = user) -> dict:
        caller.need("sql_analyst")
        try:
            safe = check_sql(body.sql, scope(caller))
        except Blocked as e:
            raise HTTPException(400, str(e)) from e
        try:
            return {"sql": safe, "rows": run(path, safe)}
        except QueryError as e:
            raise HTTPException(422, str(e)) from e

    protect(
        app,
        ready=lambda: run(path, "SELECT 1 FROM sales LIMIT 1"),
        max_body=20_000,
        max_in_flight=32,
    )
    return app
