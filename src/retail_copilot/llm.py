"""One way to use any language model: on this computer or behind a hosted API.

A model is written as `provider/model`, such as `ollama/qwen3:8b` or `openai/gpt-4o-mini`.
Settings come from the environment, and keys are never accepted from a request:

LLM            the model to use. After commas: models to try, in order, if it fails
LLM_CHOICES    more models that a caller may pick by name
LLM_TIMEOUT    seconds to wait for one reply
LLM_MAX_TOKENS longest reply, which also limits what a runaway reply can cost
LLM_REASONING  how much a thinking model should think, such as none or low
"""

from __future__ import annotations

import json
import os
import random
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx

RETRY = {408, 429, 500, 502, 503, 504, 529}
STYLES = ("json_schema", "json_object", "none")
OFF = "off"  # a caller can also choose to use no model
_used: ContextVar[str | None] = ContextVar("llm_used", default=None)


class ModelError(ValueError):
    """The model could not be reached or did not return a usable reply."""


class Refused(ModelError):
    """The service understood us and said no, so the same request would fail again."""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


class Unusable(ModelError):
    """The service works, but this reply is no answer: declined, cut off or empty."""


class ConfigError(RuntimeError):
    """The settings name a model that cannot work. Meant to stop a start, not a request."""


@dataclass(frozen=True)
class Provider:
    url: str = ""
    key: str = ""  # the environment variable that holds the key
    kind: str = "chat"  # "chat" is the common chat-completions format
    local: bool = False
    limit: str = "max_tokens"  # what this service calls the longest reply


PROVIDERS = {
    "ollama": Provider("http://localhost:11434/v1", local=True),
    "lmstudio": Provider("http://localhost:1234/v1", local=True),
    "vllm": Provider("http://localhost:8000/v1", "VLLM_API_KEY", local=True),
    "ollama-cloud": Provider("https://ollama.com/v1", "OLLAMA_API_KEY"),
    "openai": Provider(
        "https://api.openai.com/v1", "OPENAI_API_KEY", limit="max_completion_tokens"
    ),
    "azure": Provider("", "AZURE_OPENAI_API_KEY", limit="max_completion_tokens"),
    "anthropic": Provider("https://api.anthropic.com/v1", "ANTHROPIC_API_KEY", kind="messages"),
    "gemini": Provider("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"),
    "groq": Provider("https://api.groq.com/openai/v1", "GROQ_API_KEY"),
    "mistral": Provider("https://api.mistral.ai/v1", "MISTRAL_API_KEY"),
    "deepseek": Provider("https://api.deepseek.com", "DEEPSEEK_API_KEY"),
    "openrouter": Provider("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    "custom": Provider("", "CUSTOM_API_KEY"),  # anything else that speaks chat completions
}


def url_variable(name: str) -> str:
    """Every address can be changed, for example when Ollama runs on another computer."""
    return name.upper().replace("-", "_") + "_BASE_URL"


def used_model() -> str | None:
    """The model that wrote the last reply in this request, if any."""
    return _used.get()


def forget_model() -> None:
    _used.set(None)


# What goes over the wire. Two formats cover every provider above.


def headers(kind: str, key: str) -> dict[str, str]:
    if kind == "messages":
        return {"x-api-key": key, "anthropic-version": "2023-06-01"}
    return {"Authorization": f"Bearer {key}"} if key else {}


def path(kind: str) -> str:
    return "/messages" if kind == "messages" else "/chat/completions"


def to_wire(kind: str, body: dict) -> dict:
    """Turn a chat-completions request into the format of this provider."""
    if kind != "messages":
        return body
    system = "\n\n".join(m["content"] for m in body["messages"] if m["role"] == "system")
    out = {
        "model": body["model"],
        "max_tokens": body.get("max_tokens", 4096),
        "messages": [m for m in body["messages"] if m["role"] != "system"],
    }
    if system:
        out["system"] = system
    if spec := body.get("response_format"):
        schema = spec["json_schema"]["schema"]
        out["output_config"] = {"format": {"type": "json_schema", "schema": schema}}
    return out


def from_wire(kind: str, data: dict) -> dict:
    """Read a reply into text, end and token counts. Raises if the reply has another shape.

    Counts are passed on as reported, right or wrong. A strange report must not lose the reply.
    """
    usage = data.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    if kind == "messages":
        text = "".join(b["text"] for b in data["content"] if b["type"] == "text")
        end = data.get("stop_reason")
        end = {"max_tokens": "length", "refusal": "refusal"}.get(end, "stop")
        sent, received = usage.get("input_tokens"), usage.get("output_tokens")
    else:
        choice = data["choices"][0]
        text = choice["message"].get("content") or ""
        end = choice.get("finish_reason") or "stop"
        if choice["message"].get("refusal") or end == "content_filter":
            end = "refusal"
        sent, received = usage.get("prompt_tokens"), usage.get("completion_tokens")
    return {"text": text + "", "end": end, "input": sent, "output": received}


def count(value: object) -> int:
    return value if type(value) is int and value > 0 else 0


@dataclass
class ChatClient:
    """One model at one address."""

    base_url: str
    model: str
    client: httpx.Client = field(default_factory=lambda: httpx.Client(timeout=30))
    attempts: int = 3
    pause: float = 1.0
    calls: deque = field(default_factory=lambda: deque(maxlen=10_000))
    failed: int = 0
    style: str | None = None
    provider: str = "custom"
    key: str = field(default="", repr=False)
    max_tokens: int = 4096
    reasoning: str = ""
    # After this many failures in a row, callers stop waiting for a model that is down.
    limit: int = 3
    cooldown: float = 30.0
    clock: Callable[[], float] = time.monotonic
    in_a_row: int = 0
    opened_at: float | None = None
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def name(self) -> str:
        return f"{self.provider}/{self.model}"

    @property
    def available(self) -> bool:
        return self.opened_at is None or self.clock() - self.opened_at >= self.cooldown

    @property
    def stays_here(self) -> bool:
        """False unless it is certain that the text does not leave this computer."""
        host = urlsplit(self.base_url).hostname or ""
        here = host in ("localhost", "127.0.0.1", "::1", "host.docker.internal")
        # Ollama passes models with this ending on to its own servers.
        return PROVIDERS[self.provider].local and here and not self.model.endswith("cloud")

    def complete(
        self,
        system: str,
        user: str,
        schema: dict | None = None,
        examples: Sequence[tuple[str, str]] = (),
    ) -> str:
        """Return the reply text, without the code fence that many models add around JSON.

        With a schema, the server is asked to allow only matching replies. Services support this
        in different ways, so the first one that works is used from then on.
        """
        with self.lock:
            if not self.available:
                raise ModelError(f"{self.name} failed repeatedly and is being left alone")
            if self.opened_at is not None:
                self.opened_at = self.clock()  # one caller tries it, the others keep skipping it
        messages = [{"role": "system", "content": system}]
        for question, reply in examples:
            messages += [
                {"role": "user", "content": question},
                {"role": "assistant", "content": reply},
            ]
        messages.append({"role": "user", "content": user})
        try:
            text = self._ask(messages, schema)
        except ModelError as e:
            with self.lock:
                self.failed += 1
                # Only the service's own trouble counts. Otherwise one person's odd prompts could
                # switch the model off for everybody. A refused key is such trouble.
                one_request = isinstance(e, Refused) and e.status not in (401, 403, 404)
                if one_request or isinstance(e, Unusable):
                    self.in_a_row, self.opened_at = 0, None
                else:
                    self.in_a_row += 1
                    if self.in_a_row >= self.limit:
                        self.opened_at = self.clock()
            raise
        self.in_a_row, self.opened_at = 0, None
        _used.set(self.name)
        return text

    def _ask(self, messages: list[dict], schema: dict | None) -> str:
        if schema is None:
            return self._send({"messages": messages})
        if self.style is None:
            self.style = self._best_style()
        styles = STYLES[STYLES.index(self.style or "none") :]
        first = None
        for style in styles:
            try:
                text = self._send(self._shaped(messages, schema, style))
            except Refused as e:
                if e.status not in (400, 422):
                    raise
                first = first or e  # this service may accept small schemas but not this one
                continue
            if self.style is not None:
                self.style = style
            return text
        raise first or ModelError("no way of asking worked")

    def _best_style(self) -> str | None:
        """Try each way of asking on a tiny schema. Documentation and error codes are no help here:

        some servers answer 500 for an unknown option, and others accept it and ignore it.
        None means that the service gave no clear answer, so it is asked again next time.
        """
        schema = {
            "type": "object",
            "properties": {"blue": {"type": "string", "enum": ["azure"]}},
            "required": ["blue"],
            "additionalProperties": False,
        }
        clear = False
        for style in STYLES[:-1]:
            if style == "json_object" and self._kind == "messages":
                continue
            ask = self._shaped([{"role": "user", "content": "Say hello."}], schema, style)
            try:
                if json.loads(self._send(ask, attempts=1, record=False)) == {"blue": "azure"}:
                    return style
                clear = True
            except Refused as e:
                if e.status in (401, 403, 404):
                    raise
                clear = True
            except json.JSONDecodeError:
                clear = True
            except ModelError:  # unreachable, busy, or a server error for an unknown option
                continue
        return "none" if clear else None

    @property
    def _kind(self) -> str:
        return PROVIDERS[self.provider].kind

    @staticmethod
    def _shaped(messages: list[dict], schema: dict, style: str) -> dict:
        if style == "json_schema":
            spec = {"name": "reply", "schema": schema, "strict": True}
            shape = {"response_format": {"type": "json_schema", "json_schema": spec}}
            return {"messages": messages} | shape
        # Without a guarantee from the server, the model has to be told.
        rule = "Reply with JSON only. It must match this schema: " + json.dumps(schema)
        messages = [{"role": "system", "content": rule}, *messages]
        if messages[1]["role"] == "system":  # some models accept only one system message
            both = messages[1]["content"] + "\n\n" + rule
            messages = [{"role": "system", "content": both}, *messages[2:]]
        if style == "json_object":
            shape = {"response_format": {"type": "json_object", "schema": schema}}
            return {"messages": messages} | shape
        return {"messages": messages}

    def _send(self, body: dict, attempts: int | None = None, record: bool = True) -> str:
        about = PROVIDERS[self.provider]
        body = {"model": self.model, about.limit: self.max_tokens, **body}
        if about.local:
            body["temperature"] = 0  # hosted thinking models refuse this setting
        if self.reasoning and about.kind == "chat":
            body["reasoning_effort"] = self.reasoning
        started, last, wait = time.perf_counter(), "no attempt made", 0.0
        for n in range(attempts or self.attempts):
            if n:
                time.sleep(max(wait, self.pause * 2 ** (n - 1) * random.uniform(0.5, 1.5)))
            try:
                r = self.client.post(
                    self.base_url.rstrip("/") + path(about.kind),
                    headers=headers(about.kind, self.key),
                    json=to_wire(about.kind, body),
                )
            except httpx.HTTPError as e:
                last = f"no reply from {self.base_url} ({type(e).__name__})"
                continue
            if r.status_code in RETRY:
                last = f"status {r.status_code}"
                asked = r.headers.get("retry-after", "0")
                wait = float(asked) if asked.isdigit() else 0.0
                if wait > 10:  # another model, or the rules, will be quicker
                    break
                continue
            if r.status_code != 200:
                raise Refused(f"{self.name}: {self._reason(r.status_code)}", r.status_code)
            try:
                reply = from_wire(about.kind, r.json())
            except (KeyError, IndexError, TypeError, ValueError, AttributeError) as e:
                raise ModelError(f"{self.name}: unexpected reply format") from e
            if record:
                self.calls.append(
                    {
                        "seconds": time.perf_counter() - started,
                        "input": count(reply["input"]),
                        "output": count(reply["output"]),
                    }
                )
            if reply["end"] == "refusal":
                raise Unusable(f"{self.name}: the model declined to answer")
            if reply["end"] == "length":  # half an answer can look complete
                raise Unusable(f"{self.name}: the reply was cut off, see LLM_MAX_TOKENS")
            text = re.sub(r"^\s*<think>.*?</think>", "", reply["text"], flags=re.S)
            text = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text)
            if not text.strip():
                raise Unusable(f"{self.name}: the reply was empty")
            return text
        raise ModelError(f"{self.name} is unavailable: {last}")

    def _reason(self, status: int) -> str:
        """Plain words for the person who set this up. The service's own text may repeat the
        prompt, so it is never shown or logged."""
        key = PROVIDERS[self.provider].key or "the key"
        pull = f", get it with: ollama pull {self.model}" if self.provider == "ollama" else ""
        return {
            401: f"the key was not accepted, check {key}",
            403: f"this key may not use this model, check {key}",
            404: "no such model here" + pull,
            413: "the text is too long",
        }.get(status, f"the request was refused with status {status}")

    def installed(self) -> list[str]:
        """The models that this address offers."""
        try:
            r = self.client.get(
                self.base_url.rstrip("/") + "/models", headers=headers(self._kind, self.key)
            )
            if r.status_code != 200:
                raise Refused(f"{self.name}: {self._reason(r.status_code)}", r.status_code)
            return sorted(m["id"] for m in r.json()["data"])
        except httpx.HTTPError as e:
            raise ModelError(f"no reply from {self.base_url} ({type(e).__name__})") from e
        except (KeyError, TypeError, ValueError) as e:
            if isinstance(e, ModelError):
                raise
            raise ModelError("unexpected reply format") from e

    def summary(self, input_price: float | None = None, output_price: float | None = None) -> dict:
        """Prices are per million tokens. Without working calls there is no result to report."""
        if self.failed or not self.calls:
            raise ModelError(f"{self.failed} calls failed and {len(self.calls)} worked")
        times = sorted(c["seconds"] for c in self.calls)
        sent, received = (sum(c[k] for c in self.calls) for k in ("input", "output"))
        out = {
            "model": self.name,
            "structured_output": self.style,
            "calls": len(times),
            "input_tokens": sent,
            "output_tokens": received,
            "seconds_p50": round(times[len(times) // 2], 3),
            "seconds_p95": round(times[min(len(times) - 1, int(len(times) * 0.95))], 3),
        }
        if input_price is not None and output_price is not None:
            out["cost"] = round((sent * input_price + received * output_price) / 1e6, 6)
        return out


@dataclass
class Chain:
    """Several models in order. The next one is asked if one fails."""

    models: list[ChatClient]

    @property
    def name(self) -> str:
        return self.models[0].name

    @property
    def available(self) -> bool:
        return any(m.available for m in self.models)

    def complete(self, system: str, user: str, schema: dict | None = None, examples=()) -> str:
        problems = []
        for m in self.models:
            try:
                return m.complete(system, user, schema, examples)
            except ModelError as e:
                problems.append(str(e))
        raise ModelError("; ".join(problems))


def _number(env: Mapping, name: str, default: float) -> float:
    try:
        value = float(env.get(name) or default)
    except ValueError:
        value = 0
    if not 0 < value < float("inf"):
        raise ConfigError(f"{name} must be a number above zero")
    return value


def open_model(spec: str, timeout: float = 60, env: Mapping | None = None, **options) -> ChatClient:
    """`ollama/qwen3:8b` becomes a client. Problems are reported here, before any request."""
    env = os.environ if env is None else env
    provider, _, model = spec.strip().partition("/")
    if provider not in PROVIDERS or not model:
        raise ConfigError(
            f"{spec!r} is not a model. Write provider/model, with one of: {', '.join(PROVIDERS)}"
        )
    about = PROVIDERS[provider]
    url = env.get(url_variable(provider)) or about.url
    if not re.match(r"https?://[^/\s]", url):
        raise ConfigError(f"set {url_variable(provider)} to the address of {provider}")
    key = (env.get(about.key) or "").strip() if about.key else ""
    if not key and about.key and not about.local and provider != "custom":
        raise ConfigError(f"set {about.key} to use {spec}")
    return ChatClient(
        url,
        model,
        options.pop("client", None) or httpx.Client(timeout=_number(env, "LLM_TIMEOUT", timeout)),
        provider=provider,
        key=key,
        max_tokens=int(_number(env, "LLM_MAX_TOKENS", 4096)),
        reasoning=env.get("LLM_REASONING", ""),
        **options,
    )


class UnknownModel(ValueError):
    pass


class Choices:
    """The models that this service offers. Callers pick by name and can never add an address."""

    def __init__(self, default: list[ChatClient], others: Sequence[ChatClient] = ()) -> None:
        self.default = Chain(default) if default else None
        self.by_name = {m.name: m for m in [*others, *default]}

    @classmethod
    def from_env(cls, timeout: float = 60, env: Mapping | None = None, **options) -> Choices:
        env = os.environ if env is None else env
        seen: dict[str, ChatClient] = {}

        def listed(variable: str) -> list[ChatClient]:
            specs = [s.strip() for s in (env.get(variable) or "").split(",") if s.strip()]
            for s in dict.fromkeys(specs):
                if s not in seen:  # one client for each model, so that failures are counted once
                    seen[s] = open_model(s, timeout, env, **options)
            return [seen[s] for s in dict.fromkeys(specs)]

        return cls(listed("LLM"), listed("LLM_CHOICES"))

    def pick(self, name: str | None = None) -> Chain | ChatClient | None:
        """No name: the default with its fallbacks. A name: exactly that model, and no other,

        because somebody who picks a local model may not want the text to go anywhere else.
        """
        if name is None:
            return self.default
        if name == OFF:
            return None
        if name not in self.by_name:
            raise UnknownModel(f"unknown model. Choose from: {', '.join([*self.by_name, OFF])}")
        return self.by_name[name]

    def describe(self) -> dict:
        return {
            "default": self.default.name if self.default else OFF,
            "fallbacks": [m.name for m in self.default.models[1:]] if self.default else [],
            "models": [
                {
                    "name": m.name,
                    "stays_on_this_computer": m.stays_here,
                    "available": m.available,
                }
                for m in self.by_name.values()
            ]
            + [{"name": OFF, "stays_on_this_computer": True, "available": True}],
        }


# The `llms` command


def show(spec: str | None, env: Mapping | None = None) -> str:
    """Nothing: every provider. A provider: its models. A model: a short test of it."""
    env = os.environ if env is None else env
    if not spec:
        lines = []
        for name, p in PROVIDERS.items():
            url = env.get(url_variable(name)) or p.url
            if not url:
                state = f"needs {url_variable(name)}"
            elif p.key and not p.local and name != "custom" and not env.get(p.key):
                state = f"needs {p.key}"
            else:
                state = "ready to try at " + url
            lines.append(f"{name:<13} {state}")
        return "\n".join(lines)
    provider, _, model = spec.partition("/")
    if not model:
        names = open_model(provider + "/any", 10, env, attempts=1).installed()
        return "\n".join(f"{provider}/{n}" for n in names) or "no models yet"
    chat = open_model(spec, 120, env, attempts=1)
    schema = {
        "type": "object",
        "properties": {"capital": {"type": "string"}},
        "required": ["capital"],
        "additionalProperties": False,
    }
    text = chat.complete("Return JSON.", "What is the capital of India?", schema)
    try:
        reply = json.loads(text)["capital"]
    except (ValueError, KeyError, TypeError) as e:
        raise ModelError(f"{spec} answers, but not in the format that was asked for") from e
    how = {"json_schema": "enforced by the server", "json_object": "enforced by the server"}
    return json.dumps(
        {
            "model": spec,
            "reply": reply,
            "seconds": round(chat.calls[-1]["seconds"], 2),
            "format": how.get(chat.style or "", "asked for, not enforced"),
        },
        indent=2,
        ensure_ascii=False,
    )
