from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path

from .copilot import answer
from .database import create
from .evaluate import evaluate

MAX_SILENT_ERRORS = 1  # on the test split
MIN_HANDLED = 0.75


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="retail-copilot")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("eval", help="write reports/results.json")
    sub.add_parser("gate", help="fail if quality or safety drops")
    ask = sub.add_parser("ask", help="ask one question on demo data")
    ask.add_argument("question")
    a = p.parse_args(argv)
    if a.cmd == "ask":
        with tempfile.TemporaryDirectory() as tmp:
            create(Path(tmp) / "r.db")
            print(answer(Path(tmp) / "r.db", a.question).model_dump_json(indent=2))
        return 0
    r = evaluate()
    if a.cmd == "eval":
        Path("reports").mkdir(exist_ok=True)
        Path("reports/results.json").write_text(json.dumps(r, indent=2) + "\n", encoding="utf-8")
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
