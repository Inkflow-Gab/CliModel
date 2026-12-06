"""OpenAI-compatible API client (works with https://bansos.gratis/v1 and any /v1 endpoint)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import AsyncIterator

import httpx


class APIError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


@dataclass
class StreamEvent:
    kind: str  # "text" | "tool_calls"
    text: str = ""
    tool_calls: list = field(default_factory=list)  # [{id, name, arguments(str)}]


class Client:
    def __init__(self, base_url: str, api_key: str, timeout: float = 180):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    async def list_models(self) -> list[str]:
        """Verify the API key and return available model ids."""
        try:
            async with httpx.AsyncClient(timeout=30) as c:
                r = await c.get(f"{self.base_url}/models", headers=self._headers())
        except httpx.HTTPError as e:
            raise APIError(f"could not reach {self.base_url}: {e}") from e
        if r.status_code in (401, 403):
            raise APIError("invalid API key (401/403)", status=r.status_code)
        if r.status_code != 200:
            raise APIError(f"GET /models failed: HTTP {r.status_code} — {r.text[:200]}", status=r.status_code)
        try:
            data = r.json()
        except ValueError as e:
            raise APIError(f"unexpected response from /models: {e}") from e
        items = data.get("data", data.get("models", [])) if isinstance(data, dict) else data
        models = []
        for m in items or []:
            if isinstance(m, dict) and m.get("id"):
                models.append(m["id"])
            elif isinstance(m, str):
                models.append(m)
        return models

    async def stream_chat(
        self, model: str, messages: list, tools: list | None = None
    ) -> AsyncIterator[StreamEvent]:
        """Stream a chat completion, yielding text deltas and a final tool_calls event."""
        payload: dict = {"model": model, "messages": messages, "stream": True}
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as c:
                async with c.stream(
                    "POST", f"{self.base_url}/chat/completions",
                    headers=self._headers(), json=payload,
                ) as r:
                    if r.status_code != 200:
                        body = (await r.aread()).decode(errors="replace")
                        # Some proxies don't support streaming — fall back once.
                        if r.status_code in (400, 404, 405, 501):
                            async for ev in self._non_streaming(model, messages, tools):
                                yield ev
                            return
                        raise APIError(
                            f"chat completion failed: HTTP {r.status_code} — {body[:300]}",
                            status=r.status_code,
                        )
                    tool_acc: dict[int, dict] = {}
                    async for line in r.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        chunk = line[5:].strip()
                        if chunk == "[DONE]":
                            break
                        try:
                            data = json.loads(chunk)
                        except ValueError:
                            continue
                        choice = (data.get("choices") or [{}])[0]
                        delta = choice.get("delta") or {}
                        text = delta.get("content") or ""
                        if text:
                            yield StreamEvent(kind="text", text=text)
                        reasoning = delta.get("reasoning_content") or delta.get("reasoning") or ""
                        if reasoning:
                            yield StreamEvent(kind="reasoning", text=reasoning)
                        for tc in delta.get("tool_calls") or []:
                            idx = tc.get("index", 0)
                            slot = tool_acc.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                            fn = tc.get("function") or {}
                            if tc.get("id"):
                                slot["id"] = tc["id"]
                            if fn.get("name"):
                                slot["name"] = fn["name"]
                            if fn.get("arguments"):
                                slot["arguments"] += fn["arguments"]
                    if tool_acc:
                        yield StreamEvent(
                            kind="tool_calls",
                            tool_calls=[tool_acc[i] for i in sorted(tool_acc)],
                        )
        except httpx.HTTPError as e:
            raise APIError(f"request failed: {e}") from e

    async def _non_streaming(
        self, model: str, messages: list, tools: list | None
    ) -> AsyncIterator[StreamEvent]:
        payload: dict = {"model": model, "messages": messages}
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        async with httpx.AsyncClient(timeout=self.timeout) as c:
            r = await c.post(
                f"{self.base_url}/chat/completions", headers=self._headers(), json=payload
            )
        if r.status_code != 200:
            raise APIError(
                f"chat completion failed: HTTP {r.status_code} — {r.text[:300]}",
                status=r.status_code,
            )
        msg = ((r.json().get("choices") or [{}])[0].get("message")) or {}
        if msg.get("content"):
            yield StreamEvent(kind="text", text=msg["content"])
        tcs = [
            {
                "id": tc.get("id", ""),
                "name": (tc.get("function") or {}).get("name", ""),
                "arguments": (tc.get("function") or {}).get("arguments", "{}"),
            }
            for tc in msg.get("tool_calls") or []
        ]
        if tcs:
            yield StreamEvent(kind="tool_calls", tool_calls=tcs)
