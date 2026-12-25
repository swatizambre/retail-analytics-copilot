"""A small chat-completions client that records what each call costs in time and tokens."""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field

import httpx

RETRY = {408, 429, 500, 502, 503, 504}


class ModelError(ValueError):
    """The model could not be reached or did not return a usable reply."""


@dataclass
class ChatClient:
    base_url: str
    model: str
    client: httpx.Client = field(default_factory=lambda: httpx.Client(timeout=30))
    attempts: int = 3
    pause: float = 1.0
    calls: list[dict] = field(default_factory=list)

    def complete(self, system: str, user: str) -> str:
        """Return the reply text, without the code fence that many models add around JSON."""
        key = os.environ.get("MODEL_API_KEY", "")
        started, last = time.perf_counter(), "no attempt made"
        for n in range(self.attempts):
            if n:
                time.sleep(self.pause * 2 ** (n - 1))
            try:
                r = self.client.post(
                    self.base_url.rstrip("/") + "/chat/completions",
                    headers={"Authorization": f"Bearer {key}"} if key else {},
                    json={
                        "model": self.model,
                        "messages": [
                            {"role": "system", "content": system},
                            {"role": "user", "content": user},
                        ],
                    },
                )
                if r.status_code in RETRY:
                    last = f"status {r.status_code}"
                    continue
                r.raise_for_status()
                body = r.json()
                text = body["choices"][0]["message"]["content"] or ""
            except httpx.HTTPStatusError as e:
                raise ModelError(f"model refused the request: {e.response.status_code}") from e
            except httpx.HTTPError as e:
                last = type(e).__name__
                continue
            except (KeyError, IndexError, TypeError, ValueError) as e:
                raise ModelError("unexpected reply format") from e
            usage = body.get("usage") or {}
            self.calls.append(
                {
                    "seconds": time.perf_counter() - started,
                    "input": usage.get("prompt_tokens", 0),
                    "output": usage.get("completion_tokens", 0),
                }
            )
            return re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text)
        raise ModelError(f"model unavailable: {last}")

    def summary(self, input_price: float | None = None, output_price: float | None = None) -> dict:
        """Prices are per million tokens."""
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
