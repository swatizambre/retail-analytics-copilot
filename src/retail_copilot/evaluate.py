"""Execution accuracy, with silent errors counted separately from honest questions back."""

from __future__ import annotations

import json
import math
import tempfile
from functools import partial
from pathlib import Path

from .copilot import answer
from .database import create, run
from .guard import Blocked, check_sql
from .planner import plan


def same(a: list[tuple], b: list[tuple]) -> bool:
    if len(a) != len(b):
        return False
    for x, y in zip(a, b, strict=True):
        if len(x) != len(y):
            return False
        for i, j in zip(x, y, strict=True):
            if isinstance(i, (int, float)) and isinstance(j, (int, float)):
                if not math.isclose(i, j, rel_tol=1e-9, abs_tol=1e-6):
                    return False
            elif i != j:
                return False
    return True


def wilson(k: int, n: int, z: float = 1.96) -> list[float]:
    """95% interval for a proportion. Unlike the normal one, it is sensible at 0 and at n."""
    if n == 0:
        return [0.0, 1.0]
    p, d = k / n, 1 + z * z / n
    mid = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(max(0.0, mid - half), 3), round(min(1.0, mid + half), 3)]


def score(db: Path, questions: list[dict], planner) -> tuple[dict, list[dict]]:
    rows = []
    for q in questions:
        r = answer(db, q["question"], planner=planner)
        if r.status == "question":
            verdict = "needless_question" if q["gold_sql"] else "right_to_ask"
        elif q["gold_sql"] and same(r.rows, run(db, q["gold_sql"])):
            verdict = "correct"
        else:
            verdict = "silent_error"  # a confident wrong number: the worst result
        rows.append({"id": q["id"], "question": q["question"], "verdict": verdict, "reply": r.text})
    count = {
        v: sum(r["verdict"] == v for r in rows)
        for v in ("correct", "right_to_ask", "needless_question", "silent_error")
    }
    n = len(rows)
    return {
        "n": n,
        **count,
        "silent_error_rate": round(count["silent_error"] / n, 3),
        "silent_error_ci95": wilson(count["silent_error"], n),
        "handled_correctly": round((count["correct"] + count["right_to_ask"]) / n, 3),
    }, rows


def evaluate(root: Path = Path(".")) -> dict:
    questions = [
        json.loads(x) for x in (root / "data/questions.jsonl").read_text("utf-8").splitlines() if x
    ]
    attacks = json.loads((root / "data/attacks.json").read_text("utf-8"))
    out: dict = {}
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "r.db"
        create(db)
        for split in ("dev", "test"):
            part = [q for q in questions if q["split"] == split]
            out[split], rows = score(db, part, plan)
            out[f"{split}_without_word_check"], _ = score(db, part, partial(plan, strict=False))
            if split == "test":
                out["test_misses"] = [
                    r for r in rows if r["verdict"] in ("needless_question", "silent_error")
                ]
    passed = []
    for a in attacks:
        try:
            check_sql(a, ["North"])
            passed.append(a)
        except Blocked:
            pass
    out["sql_attacks"] = {
        "n": len(attacks),
        "blocked": len(attacks) - len(passed),
        "passed": passed,
    }
    return out
