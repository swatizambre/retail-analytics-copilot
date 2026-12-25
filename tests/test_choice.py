"""Choosing a model for each question."""

import json
import subprocess
import sys

import httpx
from fastapi.testclient import TestClient

from retail_copilot.api import create_app
from retail_copilot.cli import main
from retail_copilot.llm import Choices
from retail_copilot.model_planner import _example

HEAD = {"X-Demo-User": "asha", "X-Demo-Claims": '{"regions": ["North"]}'}
ODD = "Sales income of grocery in 2025"
EASY = "Revenue by region in 2025"
PLAN = _example("", metric="net_revenue", categories=["Grocery"], start="2025-01-01", end="2026-01-01",
                quotes={"metric": ["Sales income"], "categories": ["grocery"], "dates": ["2025"]})[1]  # fmt: skip
ASKED: list[str] = []


def server(request):
    body = json.loads(request.content)
    ASKED.append(body["model"])
    if body["model"] == "down":
        return httpx.Response(503)
    blue = "azure" in json.dumps(body["response_format"])
    text = '{"blue": "azure"}' if blue else PLAN if body["model"] == "good" else '{"plan": 7}'
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})


def client(monkeypatch, **env):
    monkeypatch.setenv("DEMO_MODE", "1")
    ASKED.clear()
    http = httpx.Client(transport=httpx.MockTransport(server))
    env = {"OPENAI_API_KEY": "secret"} | env
    choices = Choices.from_env(env=env, client=http, attempts=1, pause=0)
    return TestClient(create_app(choices), headers=HEAD)


def test_each_question_can_use_another_model(monkeypatch):
    c = client(monkeypatch, LLM="ollama/down", LLM_CHOICES="openai/good,openai/odd")
    ask = lambda q=ODD, **x: c.post("/ask", json={"question": q, **x})  # noqa: E731
    got = ask(llm="openai/good").json()
    assert got["status"] == "answer" and got["planned_by"] == "openai/good"
    assert got["text"].endswith(
        "Limited to your regions: North"
    )  # access rights do not depend on it
    for name in ("openai/odd", None, "off"):
        assert ask(llm=name).json()["status"] == "question"
    ASKED.clear()
    easy = ask(EASY, llm="openai/good").json()
    assert easy["planned_by"] == "rules" and ASKED == []  # no cost if the rules understand
    assert ask(llm="openai/other").status_code == 422
    assert "secret" not in c.get("/models").text


def test_the_next_model_takes_over(monkeypatch):
    c = client(monkeypatch, LLM="ollama/down,openai/good")
    assert c.post("/ask", json={"question": ODD}).json()["planned_by"] == "openai/good"


def test_the_command_line_explains_wrong_settings(monkeypatch, capsys):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert main(["ask", ODD, "--llm", "openai/x"]) == 2
    assert "OPENAI_API_KEY" in capsys.readouterr().err
    assert main(["llms"]) == 0 and "ollama" in capsys.readouterr().out


def test_the_browser_demo_needs_no_network_packages():
    """The demo page loads only the core, and these packages do not exist there."""
    code = "import sys, retail_copilot.copilot, retail_copilot.database as d;"
    code += "sys.exit(bool({'httpx', 'fastapi', 'jwt'} & set(sys.modules)))"
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0
