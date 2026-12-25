"""Execution accuracy, with silent errors counted separately from honest questions back."""

from __future__ import annotations

import json
import math
import tempfile
from datetime import timedelta
from functools import partial
from pathlib import Path

from .copilot import answer
from .database import REGIONS, create, run
from .guard import Blocked, check_sql
from .llm import ChatClient
from .model_planner import Draft, ModelPlanner, check, words
from .planner import Ask, plan
from .semantic import Plan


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
    out["checks_on_model_plans"] = evaluate_checks(questions)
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


def evaluate_model(chat: ChatClient, root: Path = Path("."), split: str = "test") -> dict:
    """The test questions with a live model, with and without the checks on its plans."""
    questions = [
        json.loads(x) for x in (root / "data/questions.jsonl").read_text("utf-8").splitlines() if x
    ]
    test, planner = [q for q in questions if q["split"] == split], ModelPlanner(chat)
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "r.db"
        create(db)
        checked, rows = score(db, test, planner)
        planner.strict = False
        unchecked, raw = score(db, test, planner)
    return {
        "test": checked,
        "test_without_checks": unchecked,
        "misses": [r for r in rows if r["verdict"] in ("needless_question", "silent_error")],
        "silent_errors_without_checks": [r for r in raw if r["verdict"] == "silent_error"],
    }


def corruptions(p: Plan) -> dict[str, Plan]:
    """Plausible mistakes a model could make on a plan that is right."""
    out: dict[str, dict] = {
        "wrong_metric": {"metric": "units" if p.metric != "units" else "net_revenue"},
        "extra_region": {"regions": p.regions + [r for r in REGIONS if r not in p.regions][:1]},
        "extra_category": {"categories": [*p.categories, "Home" if "Home" not in p.categories else "Grocery"]},
        "extra_split": {"by": [*p.by, "year"][:2] if "year" not in p.by and len(p.by) < 2 else ["product"]},
        "invented_ranking": {"top": (p.top or 0) + 1},
    }  # fmt: skip
    if p.start:
        out["ignored_dates"] = {"start": None, "end": None}
        out["wrong_year"] = {
            "start": p.start.replace(year=p.start.year - 1),
            "end": p.end.replace(year=p.end.year - 1),
        }
        out["last_day_left_out"] = {"end": p.end - timedelta(1)}
    for name, field in (("region", "regions"), ("city", "cities"), ("category", "categories")):
        if getattr(p, field):
            out[f"ignored_{name}"] = {field: []}
    if p.cities:
        out["wrong_city"] = {"cities": ["Pune" if p.cities != ["Pune"] else "Delhi"]}
    if p.by:
        out["ignored_split"] = {"by": []}
    if p.top:
        out["wrong_direction"] = {"lowest_first": not p.lowest_first}
    return {k: p.model_copy(update=v) for k, v in out.items()}


def evaluate_checks(questions: list[dict]) -> dict:
    """Corrupt correct plans on purpose and count how many still get through.

    The simulated model also lies: it claims that it used every word. This is the hardest case,
    because the quotes then prove nothing.
    """

    def accepted(question: str, p: Plan) -> bool:
        quotes = {"metric": words(question)}
        for key, value in (("by", p.by), ("regions", p.regions), ("cities", p.cities),
                           ("categories", p.categories), ("dates", p.start), ("top", p.top)):  # fmt: skip
            if value:
                quotes[key] = words(question)[:1]
        try:
            check(question, Draft(plan=p, quotes=quotes))
            return True
        except Ask:
            return False

    right, tried, missed, ignored = [], 0, [], []
    for q in questions:
        if q["gold_sql"]:
            try:
                p = plan(q["question"])
            except Ask:
                continue
            right.append(accepted(q["question"], p))
            for name, bad in corruptions(p).items():
                tried += 1
                if accepted(q["question"], bad):
                    missed.append({"question": q["question"], "mistake": name})
        else:
            try:  # the reading that ignores what it does not understand
                loose = plan(q["question"], strict=False)
            except Ask:
                continue
            ignored.append((q["question"], accepted(q["question"], loose)))
    return {
        "correct_plans_accepted": f"{sum(right)}/{len(right)}",
        "corrupted_plans": tried,
        "corrupted_plans_stopped": tried - len(missed),
        "missed": missed,
        "ignored_words_and_lied_about_it": len(ignored),
        "of_those_stopped": sum(not ok for _, ok in ignored),
        "of_those_missed": [q for q, ok in ignored if ok],
    }
