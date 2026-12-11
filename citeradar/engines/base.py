"""Base types and protocol for AI search engine adapters."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

import httpx


@dataclass
class EngineResult:
    engine: str
    mode: str  # "live" | "simulated"
    answer_text: str
    cited_urls: list[dict[str, str]] = field(default_factory=list)
    latency_ms: int = 0
    cost_usd: float = 0.0
    error: str | None = None


class EngineAdapter(Protocol):
    engine_id: str

    def is_configured(self) -> bool:
        ...

    async def query(self, prompt_text: str, client: httpx.AsyncClient | None = None) -> EngineResult:
        ...


def dedupe_cited_urls(items: list[dict[str, str]]) -> list[dict[str, str]]:
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for item in items:
        url = (item.get("url") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        out.append({"url": url, "title": (item.get("title") or "").strip()})
    return out
