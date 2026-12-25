"""The model switcher, against simulated services that behave as their documentation says."""

import json
import threading

import httpx
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from retail_copilot import llm
from retail_copilot.llm import (
    OFF,
    ChatClient,
    Choices,
    ConfigError,
    ModelError,
    Refused,
    UnknownModel,
)

SCHEMA = {
    "type": "object",
    "properties": {"n": {"type": "integer"}},
    "required": ["n"],
    "additionalProperties": False,
}
KEYS = {p.key: "secret-" + name for name, p in llm.PROVIDERS.items() if p.key} | {
    "AZURE_BASE_URL": "https://mine.openai.azure.com/openai/v1/",
    "CUSTOM_BASE_URL": "http://gateway:8000/v1",
}


def wants_blue(body: dict) -> bool:
    return "azure" in json.dumps(body.get("response_format") or body.get("output_config") or {})


def chat_reply(text, end="stop", **message):
    choice = {"message": {"content": text, **message}, "finish_reason": end}
    usage = {"prompt_tokens": 7, "completion_tokens": 3}
    return httpx.Response(200, json={"choices": [choice], "usage": usage})


def http(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def client(handler, **options) -> ChatClient:
    return ChatClient("http://m.test/v1", "demo", http(handler), pause=0, **options)


@pytest.mark.parametrize("provider", list(llm.PROVIDERS))
def test_every_provider_gets_its_own_address_key_and_format(provider):
    seen = []

    def server(request):
        body = json.loads(request.content)
        seen.append((request, body))
        text = '{"blue": "azure"}' if wants_blue(body) else '{"n": 4}'
        if provider == "anthropic":
            content = [{"type": "thinking", "thinking": "hm"}, {"type": "text", "text": text}]
            usage = {"input_tokens": 7, "output_tokens": 3}
            reply = {"content": content, "stop_reason": "end_turn", "usage": usage}
            return httpx.Response(200, json=reply)
        return chat_reply(text)

    m = llm.open_model(f"{provider}/org/some:model", env=KEYS, client=http(server))
    assert m.complete("Be brief.", "How many?", SCHEMA, [("a", "{}")]) == '{"n": 4}'
    request, body = seen[-1]
    about = llm.PROVIDERS[provider]
    assert body["model"] == "org/some:model" and m.style == "json_schema"
    assert m.calls[-1]["input"] == 7 and m.calls[-1]["output"] == 3
    assert ("temperature" in body) == about.local
    expected = KEYS.get(about.key, "")
    if provider == "anthropic":
        assert str(request.url) == "https://api.anthropic.com/v1/messages"
        assert request.headers["x-api-key"] == expected and "authorization" not in request.headers
        assert request.headers["anthropic-version"]
        assert body["system"] == "Be brief." and body["max_tokens"] == 4096
        assert [x["role"] for x in body["messages"]] == ["user", "assistant", "user"]
        assert body["output_config"]["format"] == {"type": "json_schema", "schema": SCHEMA}
        assert "response_format" not in body
    else:
        base = KEYS.get(llm.url_variable(provider)) or about.url
        assert str(request.url) == base.rstrip("/") + "/chat/completions"
        assert request.headers.get("authorization", "") == (
            f"Bearer {expected}" if expected else ""
        )
        assert body[about.limit] == 4096
        assert body["response_format"]["json_schema"]["schema"] == SCHEMA
    assert "secret" not in repr(m)


@pytest.mark.parametrize(
    "spec, env",
    [
        ("openai/gpt", {}),
        ("openai/gpt", {"OPENAI_API_KEY": "  "}),
        ("azure/gpt", {"AZURE_OPENAI_API_KEY": "k"}),
        ("custom/x", {"CUSTOM_BASE_URL": "file:///etc/passwd"}),
        ("nobody/x", {}),
        ("ollama", {}),
        ("ollama/", {}),
        ("", {}),
        ("ollama/x", {"LLM_TIMEOUT": "soon"}),
        ("ollama/x", {"LLM_TIMEOUT": "-1"}),
        ("ollama/x", {"LLM_MAX_TOKENS": "nan"}),
    ],
)
def test_wrong_settings_stop_the_start_with_a_clear_message(spec, env):
    with pytest.raises(ConfigError) as e:
        llm.open_model(spec, env=env)
    assert str(e.value)


def test_the_way_of_asking_is_found_by_trying():
    def server_with(accepts, refuse=400):
        def server(request):
            body = json.loads(request.content)
            kind = (body.get("response_format") or {}).get("type", "none")
            if kind not in accepts and kind != "none":
                return refuse if isinstance(refuse, httpx.Response) else httpx.Response(refuse)
            return chat_reply('{"blue": "azure"}' if wants_blue(body) else '{"n": 1}')

        return server

    for accepts, refuse, style in (
        (["json_schema"], 400, "json_schema"),
        (["json_object"], 500, "json_object"),
        ([], 422, "none"),
        ([], chat_reply("Hello!"), "none"),  # accepts the option and ignores it
    ):
        m = client(server_with(accepts, refuse))
        assert m.complete("s", "u", SCHEMA) == '{"n": 1}'
        assert m.style == style


def test_without_a_guarantee_the_model_is_told_the_format():
    seen = []

    def server(request):
        seen.append(json.loads(request.content))
        return httpx.Response(400) if "response_format" in seen[-1] else chat_reply("{}")

    client(server).complete("Rules.", "u", SCHEMA)
    system = [m["content"] for m in seen[-1]["messages"] if m["role"] == "system"]
    assert len(system) == 1 and "Rules." in system[0] and '"required": ["n"]' in system[0]


def test_a_schema_that_is_too_complex_falls_back_to_the_next_way():
    def server(request):
        body = json.loads(request.content)
        if wants_blue(body):
            return chat_reply('{"blue": "azure"}')
        return httpx.Response(400) if "response_format" in body else chat_reply('{"n": 2}')

    assert client(server).complete("s", "u", SCHEMA) == '{"n": 2}'


def test_a_short_outage_does_not_lower_the_guarantee_for_good():
    up = []

    def server(request):
        if not up:
            raise httpx.ConnectError("down")
        return chat_reply('{"blue": "azure"}' if wants_blue(json.loads(request.content)) else "{}")

    m = client(server)
    with pytest.raises(ModelError):
        m.complete("s", "u", SCHEMA)
    assert m.style is None
    up.append(1)
    m.complete("s", "u", SCHEMA)
    assert m.style == "json_schema"


@pytest.mark.parametrize(
    "reply",
    [
        chat_reply('{"n": 1', end="length"),
        chat_reply("", end="stop"),
        chat_reply(None),
        chat_reply("<think>only thoughts</think>"),
        chat_reply("no", refusal="I can't help with that"),
        chat_reply("x", end="content_filter"),
        httpx.Response(200, text="<html>login</html>"),
        httpx.Response(200, json={"error": "busy"}),
        httpx.Response(200, json=[]),
        httpx.Response(302, headers={"location": "http://evil.test"}),
    ],
)
def test_unusable_replies_are_errors_and_never_answers(reply):
    with pytest.raises(ModelError):
        client(lambda _: reply).complete("s", "u")


def test_thoughts_and_code_fences_are_removed():
    text = '<think>\nlet me see {"n": 9}\n</think>\n\n```json\n{"n": 1}\n```'
    assert client(lambda _: chat_reply(text)).complete("s", "u") == '{"n": 1}'


@pytest.mark.parametrize("status, words", [(401, "OPENAI_API_KEY"), (404, "no such model")])
def test_errors_explain_what_to_do_and_leak_nothing(status, words):
    asked = []

    def server(request):
        asked.append(1)
        return httpx.Response(status, text="your prompt was: PRIVATE, your key was secret-openai")

    m = llm.open_model("openai/x", env=KEYS, client=http(server))
    with pytest.raises(Refused) as e:
        m.complete("s", "PRIVATE", SCHEMA)
    assert words in str(e.value) and "PRIVATE" not in str(e.value) and "secret" not in str(e.value)
    assert len(asked) == 1  # trying again cannot help


def test_a_long_requested_wait_moves_on_at_once(monkeypatch):
    slept, asked = [], []
    monkeypatch.setattr(llm.time, "sleep", slept.append)

    def server(request):
        asked.append(1)
        return httpx.Response(429, headers={"retry-after": "2" if len(asked) == 1 else "3600"})

    with pytest.raises(ModelError):
        client(server).complete("s", "u")
    assert slept == [2.0] and len(asked) == 2


def test_a_model_that_is_down_is_left_alone_and_tried_again_later():
    now, asked, up = [0.0], [], []

    def server(request):
        asked.append(1)
        return chat_reply("ok") if up else httpx.Response(503)

    m = client(server, attempts=1, clock=lambda: now[0])
    for _ in range(5):
        with pytest.raises(ModelError):
            m.complete("s", "u")
    assert len(asked) == 3 and not m.available
    now[0] = 31
    with pytest.raises(ModelError):
        m.complete("s", "u")
    assert len(asked) == 4 and not m.available  # one trial, then left alone again
    up.append(1)
    now[0] = 62
    assert m.complete("s", "u") == "ok" and m.available


def test_only_one_caller_tests_a_model_that_was_down():
    now, asked, gate = [0.0], [], threading.Event()

    def server(request):
        asked.append(1)
        gate.wait(5)
        return chat_reply("ok")

    m = client(server, attempts=1, clock=lambda: now[0], in_a_row=3, opened_at=-31.0)
    results = []

    def call():
        try:
            results.append(m.complete("s", "u"))
        except ModelError:
            results.append("skipped")
            if len(results) == 7:  # the first caller is still waiting for its reply
                gate.set()

    threads = [threading.Thread(target=call) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(asked) == 1 and results.count("ok") == 1


@pytest.mark.parametrize("reply", [httpx.Response(400), chat_reply("no", refusal="no")])
def test_one_persons_odd_prompts_do_not_block_the_model_for_others(reply):
    m = client(lambda _: reply)
    for _ in range(5):
        with pytest.raises(ModelError):
            m.complete("s", "u")
    assert m.available


def service(up: dict):
    def server(request):
        model = json.loads(request.content)["model"]
        return chat_reply("from " + model) if up[model] else httpx.Response(503)

    return server


def test_the_next_model_takes_over_but_a_named_one_stands_alone():
    env = KEYS | {"LLM": "ollama/a, openai/b", "LLM_CHOICES": "gemini/c,ollama/a"}
    up = {"a": False, "b": True, "c": True}
    choices = Choices.from_env(env=env, client=http(service(up)), pause=0, attempts=1)
    llm.forget_model()
    assert llm.used_model() is None
    assert choices.pick().complete("s", "u") == "from b" and llm.used_model() == "openai/b"
    with pytest.raises(ModelError):  # somebody who picks a local model gets only that
        choices.pick("ollama/a").complete("s", "u")
    assert choices.pick("gemini/c").complete("s", "u") == "from c"
    assert choices.pick(OFF) is None
    for wrong in ("openai/other", "", "http://evil.test/x", "a"):
        with pytest.raises(UnknownModel):
            choices.pick(wrong)
    up["b"] = False
    with pytest.raises(ModelError, match="ollama/a.*openai/b"):
        choices.pick().complete("s", "u")
    listed = choices.describe()
    assert listed["default"] == "ollama/a" and listed["fallbacks"] == ["openai/b"]
    assert {m["name"] for m in listed["models"]} == {"ollama/a", "openai/b", "gemini/c", OFF}
    assert "secret" not in json.dumps(listed) and "http" not in json.dumps(listed)


def test_without_settings_no_model_is_used():
    choices = Choices.from_env(env={"LLM": " , "})
    assert choices.pick() is None and choices.describe()["default"] == OFF


@pytest.mark.parametrize(
    "spec, env, here",
    [
        ("ollama/qwen3:8b", {}, True),
        ("ollama/gpt-oss:120b-cloud", {}, False),
        ("ollama/qwen3:8b", {"OLLAMA_BASE_URL": "http://10.0.0.5:11434/v1"}, False),
        ("ollama/qwen3:8b", {"OLLAMA_BASE_URL": "http://localhost.evil.test/v1"}, False),
        ("openai/x", {"OPENAI_BASE_URL": "http://localhost:9/v1"}, False),
    ],
)
def test_text_is_called_local_only_if_that_is_certain(spec, env, here):
    assert llm.open_model(spec, env=KEYS | env).stays_here is here


JSON = st.recursive(
    st.none() | st.booleans() | st.integers() | st.text(max_size=8),
    lambda x: (
        st.lists(x, max_size=3)
        | st.dictionaries(
            st.sampled_from(["choices", "message", "content", "usage", "text", "type"]), x
        )
    ),
    max_leaves=12,
)


@settings(max_examples=300, deadline=None)
@given(JSON, st.sampled_from(["custom", "anthropic"]))
def test_any_reply_gives_text_or_a_model_error(reply, provider):
    m = client(lambda _: httpx.Response(200, json=reply), provider=provider)
    try:
        assert isinstance(m.complete("s", "u"), str)
    except ModelError:
        pass


def test_the_llms_command_shows_what_is_missing():
    text = llm.show(None, env={"OPENAI_API_KEY": "secret-1"})
    assert "secret" not in text and "GEMINI_API_KEY" in text
    assert "ready to try at https://api.openai.com/v1" in text
