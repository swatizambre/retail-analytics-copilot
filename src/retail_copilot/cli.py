from __future__ import annotations

import argparse
import json
import re
import tempfile
from pathlib import Path

import httpx

from .copilot import answer
from .database import create
from .evaluate import evaluate, evaluate_model
from .llm import ChatClient

MAX_SILENT_ERRORS = 1  # on the test split
MIN_HANDLED = 0.75


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="retail-copilot")
    sub = p.add_subparsers(dest="cmd", required=True)
    ev = sub.add_parser("eval", help="write reports/results.json")
    ev.add_argument("--model-url", help="test a live model instead; the key is MODEL_API_KEY")
    ev.add_argument("--model")
    ev.add_argument("--input-price", type=float, help="per million tokens")
    ev.add_argument("--output-price", type=float, help="per million tokens")
    sub.add_parser("gate", help="fail if quality or safety drops")
    ask = sub.add_parser("ask", help="ask one question on demo data")
    ask.add_argument("question")
    a = p.parse_args(argv)
    if a.cmd == "ask":
        with tempfile.TemporaryDirectory() as tmp:
            create(Path(tmp) / "r.db")
            print(answer(Path(tmp) / "r.db", a.question).model_dump_json(indent=2))
        return 0
    name = "results.json"
    if a.cmd == "eval" and a.model_url:
        if not a.model:
            p.error("--model is required with --model-url")
        chat = ChatClient(a.model_url, a.model, httpx.Client(timeout=120))
        r = evaluate_model(chat)
        r["model"] = chat.summary(a.input_price, a.output_price)
        name = "live-" + re.sub(r"[^A-Za-z0-9.]+", "-", a.model) + ".json"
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
