from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from pathlib import Path

from .api import ask_with
from .database import create
from .evaluate import evaluate, evaluate_model
from .llm import Choices, ConfigError, ModelError, open_model, show

MAX_SILENT_ERRORS = 1  # on the test split
MIN_HANDLED = 0.75


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="retail-copilot")
    sub = p.add_subparsers(dest="cmd", required=True)
    ev = sub.add_parser("eval", help="write reports/results.json")
    ev.add_argument("--llm", help="test this model instead, such as ollama/qwen3:8b")
    ev.add_argument("--input-price", type=float, help="per million tokens")
    ev.add_argument("--output-price", type=float, help="per million tokens")
    sub.add_parser("gate", help="fail if quality or safety drops")
    ask = sub.add_parser("ask", help="ask one question on demo data")
    ask.add_argument("question")
    ask.add_argument("--llm", help="a model that helps the rules (default: the LLM setting)")
    ls = sub.add_parser("llms", help="list providers, the models of one, or test one model")
    ls.add_argument("which", nargs="?", help="such as ollama or ollama/qwen3:8b")
    a = p.parse_args(argv)
    try:
        return work(a)
    except (ConfigError, ModelError) as e:
        print(e, file=sys.stderr)
        return 2


def work(a: argparse.Namespace) -> int:
    if a.cmd == "llms":
        print(show(a.which))
        return 0
    if a.cmd == "ask":
        with tempfile.TemporaryDirectory() as tmp:
            create(Path(tmp) / "r.db")
            env = {**os.environ, "LLM": a.llm} if a.llm else None
            choices = Choices.from_env(timeout=60, env=env, attempts=2)
            print(ask_with(choices, None, Path(tmp) / "r.db", a.question).model_dump_json(indent=2))
        return 0
    name = "results.json"
    if a.cmd == "eval" and a.llm:
        chat = open_model(a.llm, timeout=120)
        r = evaluate_model(chat)
        r["model"] = chat.summary(a.input_price, a.output_price)
        name = "live-" + re.sub(r"[^A-Za-z0-9.]+", "-", a.llm) + ".json"
    else:
        r = evaluate()
    if a.cmd == "eval":
        Path("reports").mkdir(exist_ok=True)
        Path("reports", name).write_text(json.dumps(r, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(r, indent=2))
        return 0
    ok = (
        r["test"]["silent_error"] <= MAX_SILENT_ERRORS
        and r["test"]["handled_correctly"] >= MIN_HANDLED
        and not r["sql_attacks"]["passed"]
    )
    print("gate passed" if ok else f"gate failed: {r['test']} {r['sql_attacks']}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
