"""A small chat-completions client that records what each call costs in time and tokens."""

from __future__ import annotations

import json
import os
import random
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, field

import httpx

RETRY = {408, 429, 500, 502, 503, 504}


class ModelError(ValueError):
    """The model could not be reached or did not return a usable reply."""


STYLES = ("json_schema", "json_object", "none")


@dataclass
class ChatClient:
    base_url: str
    model: str
    client: httpx.Client = field(default_factory=lambda: httpx.Client(timeout=30))
    attempts: int = 3
    pause: float = 1.0
    calls: list[dict] = field(default_factory=list)
    failed: int = 0
    style: str | None = None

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
        messages = [{"role": "system", "content": system}]
        for question, reply in examples:
            messages += [
                {"role": "user", "content": question},
                {"role": "assistant", "content": reply},
            ]
        messages.append({"role": "user", "content": user})
        body = {"model": self.model, "messages": messages}
        if schema is None:
            return self._send(body)
        if self.style is None:
            self.style = self._best_style()
        return self._send(body | self._format(schema, self.style))

    def _best_style(self) -> str:
        """Try each way of asking on a tiny schema. Documentation and error codes are no help here:

        some servers answer 500 for an unknown option, and others accept it and ignore it.
        """
        schema = {
            "type": "object",
            "properties": {"blue": {"type": "string", "enum": ["azure"]}},
            "required": ["blue"],
            "additionalProperties": False,
        }
        ask = {"model": self.model, "messages": [{"role": "user", "content": "Say hello."}]}
        for style in STYLES[:-1]:
            try:
                reply = self._send(ask | self._format(schema, style), attempts=1, record=False)
                if json.loads(reply) == {"blue": "azure"}:
                    return style
            except ValueError:  # refused, unreachable or not JSON
                continue
        return "none"

    @staticmethod
    def _format(schema: dict, style: str) -> dict:
        if style == "json_schema":
            spec = {"name": "reply", "schema": schema, "strict": True}
            return {"response_format": {"type": "json_schema", "json_schema": spec}}
        if style == "json_object":
            return {"response_format": {"type": "json_object", "schema": schema}}
        return {}

    def _send(self, body: dict, attempts: int | None = None, record: bool = True) -> str:
        key = os.environ.get("MODEL_API_KEY", "")
        started, last = time.perf_counter(), "no attempt made"
        for n in range(attempts or self.attempts):
            if n:
                time.sleep(self.pause * 2 ** (n - 1) * random.uniform(0.5, 1.5))
            try:
                r = self.client.post(
                    self.base_url.rstrip("/") + "/chat/completions",
                    headers={"Authorization": f"Bearer {key}"} if key else {},
                    json=body,
                )
                if r.status_code in RETRY:
                    last = f"status {r.status_code}"
                    continue
                r.raise_for_status()
                data = r.json()
                text = data["choices"][0]["message"]["content"] or ""
            except httpx.HTTPStatusError as e:
                raise ModelError(f"model refused the request: {e.response.status_code}") from e
            except httpx.HTTPError as e:
                last = type(e).__name__
                continue
            except (KeyError, IndexError, TypeError, ValueError) as e:
                raise ModelError("unexpected reply format") from e
            if not record:
                return text
            usage = data.get("usage") or {}
            self.calls.append(
                {
                    "seconds": time.perf_counter() - started,
                    "input": usage.get("prompt_tokens", 0),
                    "output": usage.get("completion_tokens", 0),
                }
            )
            return re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text)
        self.failed += record
        raise ModelError(f"model unavailable: {last}")

    def summary(self, input_price: float | None = None, output_price: float | None = None) -> dict:
        """Prices are per million tokens. Without working calls there is no result to report."""
        if self.failed or not self.calls:
            raise ModelError(f"{self.failed} calls failed and {len(self.calls)} worked")
        times = sorted(c["seconds"] for c in self.calls)
        sent, received = (sum(c[k] for c in self.calls) for k in ("input", "output"))
        out = {
            "model": self.model,
            "calls": len(times),
            "input_tokens": sent,
            "output_tokens": received,
        }
        if times:
            out["seconds_p50"] = round(times[len(times) // 2], 3)
            out["seconds_p95"] = round(times[min(len(times) - 1, int(len(times) * 0.95))], 3)
        if input_price is not None and output_price is not None:
            out["cost"] = round((sent * input_price + received * output_price) / 1e6, 6)
        return out
