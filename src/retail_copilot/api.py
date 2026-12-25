"""The API. A signed token says who is asking and which regions they may see.

Claims: `regions` (a list) limits every answer. The role `sql_analyst` may send SQL.
RETAIL_DB is the path of a SQLite file with the tables in database.py. Without it, demo data is used.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable
from functools import partial
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from .copilot import Reply, answer
from .database import REGIONS, QueryError, create, run
from .guard import Blocked, check_sql
from .llm import ChatClient
from .model_planner import ModelPlanner
from .planner import plan, plan_with_help
from .semantic import Plan
from .service import Auth, Caller, protect
from .tracing import setup


class Question(BaseModel):
    question: str = Field(min_length=3, max_length=300)


class Sql(BaseModel):
    sql: str = Field(min_length=8, max_length=4000)


def planner_from_env() -> Callable[[str], Plan]:
    """MODEL_URL and MODEL_NAME let a language model help when the rules give up."""
    url, name = os.environ.get("MODEL_URL"), os.environ.get("MODEL_NAME")
    if not (url and name):
        return plan
    chat = ChatClient(url, name, httpx.Client(timeout=15), attempts=2, pause=0.3)
    return partial(plan_with_help, model=ModelPlanner(chat, remember=False))


def create_app() -> FastAPI:
    setup()
    user = Depends(Auth())
    if configured := os.environ.get("RETAIL_DB"):
        path = Path(configured)
    else:
        path = Path(tempfile.mkdtemp()) / "retail.db"
        create(path)
    planner = planner_from_env()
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
        return answer(path, body.question, scope(caller), planner)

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
