"""Anthropic Claude + Web Search adapter."""

from __future__ import annotations

import time
from typing import Any

import httpx

from citeradar.engines.base import EngineResult, dedupe_cited_urls


class ClaudeWebSearchAdapter:
    engine_id = "claude_web"
    endpoint = "https://api.anthropic.com/v1/messages"

    def __init__(self, api_key: str, model: str = "claude-sonnet-4-5-20250929") -> None:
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
                error="Missing ANTHROPIC_API_KEY in environment.",
            )

        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": 900,
            "system": (
                "You are answering a software buyer's research query. "
                "Use web search when helpful and name relevant products with pricing and URLs."
            ),
            "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": 3}],
            "messages": [{"role": "user", "content": prompt_text}],
        }
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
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
                    error=f"Anthropic HTTP {resp.status_code}: {resp.text[:240]}",
                )
            data = resp.json()
        except httpx.HTTPError as exc:
            return EngineResult(
                engine=self.engine_id,
                mode="live",
                answer_text="",
                latency_ms=int((time.perf_counter() - start) * 1000),
                error=f"Anthropic request error: {exc}",
            )
        finally:
            if owns_client:
                await http.aclose()

        text_parts: list[str] = []
        raw_citations: list[dict[str, str]] = []

        for block in data.get("content", []):
            btype = block.get("type")
            if btype == "text":
                txt = block.get("text", "")
                if txt:
                    text_parts.append(txt)
                for cite in block.get("citations") or []:
                    if cite.get("url"):
                        raw_citations.append({"url": cite["url"], "title": cite.get("title", "")})
            elif btype == "web_search_tool_result":
                for item in block.get("content") or []:
                    if isinstance(item, dict) and item.get("type") == "web_search_result" and item.get("url"):
                        raw_citations.append({"url": item["url"], "title": item.get("title", "")})

        usage = data.get("usage") or {}
        in_tok = float(usage.get("input_tokens") or 0)
        out_tok = float(usage.get("output_tokens") or 0)
        cost_usd = round((in_tok * 3.0 + out_tok * 15.0) / 1_000_000 + 0.01, 5)

        return EngineResult(
            engine=self.engine_id,
            mode="live",
            answer_text="\n\n".join(text_parts).strip(),
            cited_urls=dedupe_cited_urls(raw_citations),
            latency_ms=latency_ms,
            cost_usd=cost_usd,
        )
