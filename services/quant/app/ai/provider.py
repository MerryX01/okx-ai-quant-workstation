"""AI Provider abstraction. Providers only produce structured text from a data snapshot; they never touch orders or risk rules."""
from __future__ import annotations

import json
import logging
import re
from abc import ABC, abstractmethod
from decimal import Decimal

import httpx

from ..core.errors import AppError

log = logging.getLogger(__name__)

_INVALID_CONFIDENCE = {"low", "medium", "high"}


class AIProvider(ABC):
    name: str = ""
    model: str = ""

    @abstractmethod
    async def generate(self, system_prompt: str, user_prompt: str, max_tokens: int) -> dict:
        """Return {"text": str, "model": str, "usage": {"prompt_tokens": int, "completion_tokens": int}, "cost_usd": str}."""


def _strip_json(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
        t = re.sub(r"\s*```$", "", t)
    return t


class OpenAICompatibleProvider(AIProvider):
    name = "openai-compatible"

    def __init__(self, base_url: str, api_key: str, model: str, timeout: float = 30.0, max_output_tokens: int = 800,
                 price_in_per_1m: Decimal = Decimal(0), price_out_per_1m: Decimal = Decimal(0), transport=None):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.max_output_tokens = max_output_tokens
        self.price_in = price_in_per_1m
        self.price_out = price_out_per_1m
        self._transport = transport

    async def generate(self, system_prompt: str, user_prompt: str, max_tokens: int) -> dict:
        url = self.base_url if self.base_url.endswith("/chat/completions") else f"{self.base_url}/chat/completions"
        payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}],
            "temperature": 0.2,
            "max_tokens": min(max_tokens, self.max_output_tokens),
            "response_format": {"type": "json_object"},
        }
        try:
            async with httpx.AsyncClient(timeout=self.timeout, transport=self._transport) as client:
                resp = await client.post(url, json=payload, headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"})
        except httpx.TimeoutException as exc:
            raise AppError("AI_TIMEOUT", "AI Provider 请求超时，行情与风控主流程不受影响", 504) from exc
        except httpx.HTTPError as exc:
            raise AppError("AI_PROVIDER_ERROR", f"AI Provider 网络错误: {type(exc).__name__}", 502) from exc
        if resp.status_code >= 400:
            raise AppError("AI_PROVIDER_ERROR", f"AI Provider 返回 HTTP {resp.status_code}", 502, {"body": resp.text[:200]})
        body = resp.json()
        try:
            text = body["choices"][0]["message"]["content"]
        except Exception as exc:
            raise AppError("AI_OUTPUT_INVALID", "AI Provider 返回结构缺少 choices[0].message.content", 502) from exc
        usage = body.get("usage") or {}
        pt, ct = int(usage.get("prompt_tokens", 0) or 0), int(usage.get("completion_tokens", 0) or 0)
        cost = (Decimal(pt) * self.price_in + Decimal(ct) * self.price_out) / Decimal(1_000_000)
        return {"text": _strip_json(text), "model": body.get("model", self.model), "usage": {"prompt_tokens": pt, "completion_tokens": ct}, "cost_usd": str(cost.quantize(Decimal("0.000001")))}


class RuleBasedProvider(AIProvider):
    """Offline deterministic analyst. NOT an LLM: it turns the real data snapshot into a structured, explainable report.
    Clearly labelled as provider='rule-based' everywhere so it is never mistaken for an LLM output."""

    name = "rule-based"

    def __init__(self, model: str = "rule-based-v1"):
        self.model = model

    async def generate(self, system_prompt: str, user_prompt: str, max_tokens: int) -> dict:
        # The engine builds rule-based output directly from the data snapshot (see AIEngine._rule_based_output).
        raise RuntimeError("rule-based output is constructed by AIEngine, not by an external model")