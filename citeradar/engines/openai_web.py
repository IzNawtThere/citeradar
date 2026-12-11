"""OpenAI Responses API + Web Search adapter."""

from __future__ import annotations

import time
from typing import Any

import httpx

from citeradar.engines.base import EngineResult, dedupe_cited_urls


class OpenAIWebSearchAdapter:
    engine_id = "openai_web"
    endpoint = "https://api.openai.com/v1/responses"

    def __init__(self, api_key: str, model: str = "gpt-4o-mini") -> None:
        self.api_key = api_key.strip()
        self.model = model

    def is_configured(self) -> bool:
        return bool(self.api_key)

    async def query(self, prompt_text: str, client: httpx.AsyncClient | None = None) -> EngineResult:
        if not self.is_configured():
            return EngineResult(
                engine=self.engine_id,
                mode="live",
                answer_text="",
                error="Missing OPENAI_API_KEY in environment.",
            )

        payload: dict[str, Any] = {
            "model": self.model,
            "tools": [{"type": "web_search_preview"}],
            "input": prompt_text,
        }
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        start = time.perf_counter()
        owns_client = client is None
        http = client or httpx.AsyncClient(timeout=httpx.Timeout(45.0))
        try:
            resp = await http.post(self.endpoint, json=payload, headers=headers)
            latency_ms = int((time.perf_counter() - start) * 1000)
            if resp.status_code >= 400:
                return EngineResult(
                    engine=self.engine_id,
                    mode="live",
                    answer_text="",
                    latency_ms=latency_ms,
                    error=f"OpenAI HTTP {resp.status_code}: {resp.text[:240]}",
                )
            data = resp.json()
        except httpx.HTTPError as exc:
            return EngineResult(
                engine=self.engine_id,
                mode="live",
                answer_text="",
                latency_ms=int((time.perf_counter() - start) * 1000),
                error=f"OpenAI request error: {exc}",
            )
        finally:
            if owns_client:
                await http.aclose()

        text_parts: list[str] = []
        raw_citations: list[dict[str, str]] = []

        for item in data.get("output", []):
            if item.get("type") == "message":
                for part in item.get("content") or []:
                    if part.get("type") in {"output_text", "text"}:
                        if part.get("text"):
                            text_parts.append(part["text"])
                        for ann in part.get("annotations") or []:
                            if ann.get("type") == "url_citation" and ann.get("url"):
                                raw_citations.append({"url": ann["url"], "title": ann.get("title", "")})

        if not text_parts and data.get("output_text"):
            text_parts.append(str(data["output_text"]))

        usage = data.get("usage") or {}
        in_tok = float(usage.get("input_tokens") or 0)
        out_tok = float(usage.get("output_tokens") or 0)
        cost_usd = round((in_tok * 0.15 + out_tok * 0.60) / 1_000_000 + 0.01, 5)

        return EngineResult(
            engine=self.engine_id,
            mode="live",
            answer_text="\n\n".join(text_parts).strip(),
            cited_urls=dedupe_cited_urls(raw_citations),
            latency_ms=latency_ms,
            cost_usd=cost_usd,
        )
