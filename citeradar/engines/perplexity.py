"""Perplexity Sonar API adapter."""

from __future__ import annotations

import time
from typing import Any

import httpx

from citeradar.engines.base import EngineResult, dedupe_cited_urls


class PerplexityAdapter:
    engine_id = "perplexity"
    endpoint = "https://api.perplexity.ai/chat/completions"

    def __init__(self, api_key: str, model: str = "sonar") -> None:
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
                error="Missing PERPLEXITY_API_KEY in environment.",
            )

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {
                    "role": "system",
                    "content": "Give a concise, factual software comparison naming tools, prices, and source links.",
                },
                {"role": "user", "content": prompt_text},
            ],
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
                    error=f"Perplexity HTTP {resp.status_code}: {resp.text[:240]}",
                )
            data = resp.json()
        except httpx.HTTPError as exc:
            return EngineResult(
                engine=self.engine_id,
                mode="live",
                answer_text="",
                latency_ms=int((time.perf_counter() - start) * 1000),
                error=f"Perplexity request error: {exc}",
            )
        finally:
            if owns_client:
                await http.aclose()

        choices = data.get("choices") or []
        answer_text = ""
        if choices:
            answer_text = ((choices[0].get("message") or {}).get("content") or "").strip()

        raw_citations: list[dict[str, str]] = []
        for sr in data.get("search_results") or []:
            if isinstance(sr, dict) and sr.get("url"):
                raw_citations.append({"url": sr["url"], "title": sr.get("title", "")})
        for url in data.get("citations") or []:
            if isinstance(url, str) and url:
                raw_citations.append({"url": url, "title": ""})

        usage = data.get("usage") or {}
        in_tok = float(usage.get("prompt_tokens") or 0)
        out_tok = float(usage.get("completion_tokens") or 0)
        cost_usd = round((in_tok * 1.0 + out_tok * 1.0) / 1_000_000 + 0.005, 5)

        return EngineResult(
            engine=self.engine_id,
            mode="live",
            answer_text=answer_text,
            cited_urls=dedupe_cited_urls(raw_citations),
            latency_ms=latency_ms,
            cost_usd=cost_usd,
        )
