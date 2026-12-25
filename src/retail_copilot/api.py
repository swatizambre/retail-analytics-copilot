"""Demo API. Replace the region header with real sign-in before any real use."""

from __future__ import annotations

import tempfile
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from .copilot import Reply, answer
from .database import REGIONS, QueryError, create, run
from .guard import Blocked, check_sql
from .tracing import setup


class Question(BaseModel):
    question: str = Field(min_length=3, max_length=300)


class Sql(BaseModel):
    sql: str = Field(min_length=8, max_length=4000)


def create_app() -> FastAPI:
    setup()
    path = Path(tempfile.mkdtemp()) / "retail.db"
    create(path)
    app = FastAPI(title="Retail analytics copilot")

    def scope(header: str) -> list[str]:
        regions = [r.strip() for r in header.split(",")]
        if not set(regions) <= set(REGIONS):
            raise HTTPException(403, "unknown region")
        return regions

    @app.post("/ask")
    def ask(body: Question, x_regions: str = Header()) -> Reply:
        return answer(path, body.question, scope(x_regions))

    @app.post("/sql")
    def sql(body: Sql, x_regions: str = Header()) -> dict:
        try:
            safe = check_sql(body.sql, scope(x_regions))
        except Blocked as e:
            raise HTTPException(400, str(e)) from e
        try:
            return {"sql": safe, "rows": run(path, safe)}
        except QueryError as e:
            raise HTTPException(422, str(e)) from e

    return app
