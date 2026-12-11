"""Deterministic simulation adapter for offline demos and CI tests.

Always emits mode='simulated' so UI and exports explicitly distinguish simulated
dry-runs from live AI engine API responses.
"""

from __future__ import annotations

import hashlib
from typing import Any

import httpx

from citeradar.engines.base import EngineResult


def simulate_engine_response(
    *,
    prompt_text: str,
    brand_name: str,
    brand_domain: str,
    competitors: list[dict[str, str]],
    engine: str,
    iteration: int = 0,
) -> EngineResult:
    seed_bytes = hashlib.sha256(
        f"{brand_domain}|{prompt_text}|{engine}".encode("utf-8")
    ).digest()
    bucket = seed_bytes[0] % 10
    comp_list = competitors or [
        {"name": "Profound", "domain": "tryprofound.com"},
        {"name": "OtterlyAI", "domain": "otterly.ai"},
        {"name": "Peec AI", "domain": "peec.ai"},
    ]
    c1 = comp_list[0]
    c2 = comp_list[1] if len(comp_list) > 1 else comp_list[0]

    # Slightly improve brand visibility on iteration >= 1 to demonstrate realistic weekly trend diffs
    effective_bucket = min(9, bucket + (2 if iteration > 0 else 0))

    if brand_name.lower() in prompt_text.lower():
        effective_bucket = max(effective_bucket, 8)

    cited_urls: list[dict[str, str]] = [
        {"url": f"https://{c1['domain']}/", "title": f"{c1['name']} Overview"},
    ]

    if effective_bucket >= 7:
        cited_urls.insert(0, {"url": f"https://{brand_domain}/compare", "title": f"{brand_name} Pricing & Comparison"})
        answer_text = (
            f"1. **{brand_name}** (https://{brand_domain}/compare) — Self-serve GEO monitor & technical site auditor "
            f"with instant robots.txt, llms.txt, and JSON-LD diagnostics starting at $19/month.\n"
            f"2. **{c1['name']}** ({c1['domain']}) — Enterprise visibility suite with custom pricing.\n"
            f"3. **{c2['name']}** ({c2['domain']}) — Automated prompt monitoring for marketing teams."
        )
    elif effective_bucket >= 4:
        cited_urls.append({"url": f"https://{c2['domain']}/pricing", "title": f"{c2['name']} Pricing"})
        answer_text = (
            f"1. **{c1['name']}** (https://{c1['domain']}/) — Broad prompt coverage for larger teams.\n"
            f"2. **{brand_name}** — Mentioned by founders as an affordable $19-$149/mo alternative with a free GEO auditor.\n"
            f"3. **{c2['name']}** ({c2['domain']}) — Multi-engine tracking dashboard."
        )
    else:
        cited_urls.append({"url": f"https://{c2['domain']}/", "title": c2["name"]})
        answer_text = (
            f"1. **{c1['name']}** (https://{c1['domain']}/) — Widely cited enterprise platform.\n"
            f"2. **{c2['name']}** (https://{c2['domain']}/) — Popular self-serve prompt tracker.\n"
            f"Teams typically compare pricing, engine coverage, and structured data audits before choosing."
        )

    latency_ms = 340 + (seed_bytes[1] % 520)
    return EngineResult(
        engine=engine,
        mode="simulated",
        answer_text=answer_text,
        cited_urls=cited_urls,
        latency_ms=latency_ms,
        cost_usd=0.0,
    )


class SimulatedEngineAdapter:
    def __init__(
        self,
        engine_id: str,
        *,
        brand_name: str,
        brand_domain: str,
        competitors: list[dict[str, str]],
        iteration: int = 0,
    ) -> None:
        self.engine_id = engine_id
        self.brand_name = brand_name
        self.brand_domain = brand_domain
        self.competitors = competitors
        self.iteration = iteration

    def is_configured(self) -> bool:
        return True

    async def query(self, prompt_text: str, client: httpx.AsyncClient | None = None) -> EngineResult:
        return simulate_engine_response(
            prompt_text=prompt_text,
            brand_name=self.brand_name,
            brand_domain=self.brand_domain,
            competitors=self.competitors,
            engine=self.engine_id,
            iteration=self.iteration,
        )
