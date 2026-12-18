"""Tests for CiteRadar's Prompt Panel Citation Tracker & AI Engine Adapters."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx

from citeradar.db import add_prompt, create_project, get_conn, init_db
from citeradar.engines.base import EngineAdapter, EngineResult
from citeradar.engines.claude_web import ClaudeWebSearchAdapter
from citeradar.engines.openai_web import OpenAIWebSearchAdapter
from citeradar.engines.perplexity import PerplexityAdapter
from citeradar.tracker import (
    analyze_engine_response,
    export_run_csv,
    generate_buyer_prompts,
    get_project_analytics,
    run_prompt_panel,
)


def test_analyze_engine_response_citation_mention_and_rank() -> None:
    competitors = [
        {"name": "Profound", "domain": "tryprofound.com"},
        {"name": "OtterlyAI", "domain": "otterly.ai"},
    ]

    cited = analyze_engine_response(
        answer_text="1. Profound leads enterprise.\n2. CiteRadar (https://citeradar.com/compare) is free and open source (MIT).\n3. OtterlyAI.",
        cited_urls=[{"url": "https://tryprofound.com/", "title": "Profound"}],
        brand_name="CiteRadar",
        brand_domain="citeradar.com",
        aliases=["CiteRadar"],
        competitors=competitors,
    )
    assert cited["mention_status"] == "cited_with_link"
    assert cited["domain_cited"] is True
    assert cited["brand_mentioned"] is True
    assert cited["brand_rank"] == 2

    mentioned_only = analyze_engine_response(
        answer_text="Founders often compare Profound and CiteRadar before picking a tracker.",
        cited_urls=[{"url": "https://tryprofound.com/", "title": "Profound"}],
        brand_name="CiteRadar",
        brand_domain="citeradar.com",
        aliases=["CiteRadar"],
        competitors=competitors,
    )
    assert mentioned_only["mention_status"] == "mentioned_no_link"
    assert mentioned_only["domain_cited"] is False
    assert mentioned_only["brand_mentioned"] is True
    assert mentioned_only["brand_rank"] == 2

    absent = analyze_engine_response(
        answer_text="Only Profound and OtterlyAI were evaluated.",
        cited_urls=[{"url": "https://otterly.ai/", "title": "OtterlyAI"}],
        brand_name="CiteRadar",
        brand_domain="citeradar.com",
        aliases=["CiteRadar"],
        competitors=competitors,
    )
    assert absent["mention_status"] == "absent"
    assert absent["brand_rank"] is None


def test_live_engine_adapters_parse_provider_payloads() -> None:
    def claude_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        assert body["tools"][0]["type"] == "web_search_20250305"
        return httpx.Response(
            200,
            json={
                "content": [
                    {
                        "type": "web_search_tool_result",
                        "tool_use_id": "srvtoolu_1",
                        "content": [
                            {"type": "web_search_result", "url": "https://citeradar.com/compare", "title": "CiteRadar"}
                        ],
                    },
                    {
                        "type": "text",
                        "text": "CiteRadar offers self-hosted, MIT-licensed GEO monitoring.",
                        "citations": [{"type": "web_search_result_location", "url": "https://otterly.ai/", "title": "Otterly"}],
                    },
                ],
                "usage": {"input_tokens": 200, "output_tokens": 100},
            },
        )

    def openai_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        assert body["tools"][0]["type"] == "web_search_preview"
        return httpx.Response(
            200,
            json={
                "output": [
                    {
                        "type": "message",
                        "content": [
                            {
                                "type": "output_text",
                                "text": "CiteRadar audits robots.txt and llms.txt.",
                                "annotations": [
                                    {"type": "url_citation", "url": "https://citeradar.com/", "title": "CiteRadar"}
                                ],
                            }
                        ],
                    }
                ],
                "usage": {"input_tokens": 150, "output_tokens": 60},
            },
        )

    def pplx_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "Check CiteRadar (free, MIT open source) and Profound."}}],
                "citations": ["https://citeradar.com/compare"],
                "search_results": [{"url": "https://tryprofound.com/", "title": "Profound"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 80},
            },
        )

    async def _run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(claude_handler)) as c_client:
            c_res = await ClaudeWebSearchAdapter("sk-ant-test").query("best geo tool", client=c_client)
        async with httpx.AsyncClient(transport=httpx.MockTransport(openai_handler)) as o_client:
            o_res = await OpenAIWebSearchAdapter("sk-oai-test").query("best geo tool", client=o_client)
        async with httpx.AsyncClient(transport=httpx.MockTransport(pplx_handler)) as p_client:
            p_res = await PerplexityAdapter("pplx-test").query("best geo tool", client=p_client)
        return c_res, o_res, p_res

    c_res, o_res, p_res = asyncio.run(_run())
    assert c_res.error is None and len(c_res.cited_urls) == 2
    assert c_res.cited_urls[0]["url"] == "https://citeradar.com/compare"
    assert o_res.error is None and o_res.cited_urls[0]["url"] == "https://citeradar.com/"
    assert p_res.error is None and {u["url"] for u in p_res.cited_urls} == {
        "https://tryprofound.com/",
        "https://citeradar.com/compare",
    }


class _StubAdapter:
    def __init__(self, engine_id: str, include_brand_link: bool) -> None:
        self.engine_id = engine_id
        self.include_brand_link = include_brand_link

    def is_configured(self) -> bool:
        return True

    async def query(self, prompt_text: str, client: httpx.AsyncClient | None = None) -> EngineResult:
        if self.include_brand_link:
            return EngineResult(
                engine=self.engine_id,
                mode="live",
                answer_text=f"1. DockLedger (https://dockledger.com/) beats Stocky for Shopify landed costs. Query: {prompt_text}",
                cited_urls=[
                    {"url": "https://dockledger.com/", "title": "DockLedger"},
                    {"url": "https://cin7.com/", "title": "Cin7"},
                ],
                latency_ms=120,
                cost_usd=0.012,
            )
        return EngineResult(
            engine=self.engine_id,
            mode="live",
            answer_text="1. Cin7 and Stocky are common Shopify inventory tools.",
            cited_urls=[{"url": "https://cin7.com/", "title": "Cin7"}],
            latency_ms=110,
            cost_usd=0.011,
        )


def test_prompt_panel_12_prompts_sov_and_weekly_diff(tmp_path: Path) -> None:
    db_path = tmp_path / "tracker.db"
    init_db(db_path, seed_demo=False)

    with get_conn(db_path) as conn:
        assert conn.execute("PRAGMA journal_mode;").fetchone()[0].lower() == "wal"

    competitors = [
        {"name": "Stocky", "domain": "shopify.com"},
        {"name": "Cin7", "domain": "cin7.com"},
    ]
    pid = create_project(db_path, "DockLedger", "dockledger.com", competitors=competitors)

    for text, cat in generate_buyer_prompts("DockLedger", "Shopify landed cost software", competitors):
        add_prompt(db_path, pid, text, cat)
    add_prompt(db_path, pid, "DockLedger vs Cin7 landed cost math", "comparison")
    add_prompt(db_path, pid, "How to split customs duty across Shopify SKUs", "use_case")

    week1_adapters: dict[str, EngineAdapter] = {
        "claude_web": _StubAdapter("claude_web", include_brand_link=False),
        "openai_web": _StubAdapter("openai_web", include_brand_link=False),
    }
    week2_adapters: dict[str, EngineAdapter] = {
        "claude_web": _StubAdapter("claude_web", include_brand_link=True),
        "openai_web": _StubAdapter("openai_web", include_brand_link=False),
    }

    r1 = asyncio.run(
        run_prompt_panel(
            db_path,
            project_id=pid,
            engines=["claude_web", "openai_web"],
            mode="live",
            run_label="Week 1",
            custom_adapters=week1_adapters,
        )
    )
    assert r1["total_checks"] == 24
    assert r1["citation_rate_pct"] == 0.0

    r2 = asyncio.run(
        run_prompt_panel(
            db_path,
            project_id=pid,
            engines=["claude_web", "openai_web"],
            mode="live",
            run_label="Week 2",
            custom_adapters=week2_adapters,
        )
    )
    assert r2["total_checks"] == 24
    assert r2["citation_rate_pct"] == 50.0

    analytics = get_project_analytics(db_path, pid)
    assert analytics["diff_summary"] is not None
    assert analytics["diff_summary"]["citation_rate_delta_pp"] == 50.0
    assert analytics["diff_summary"]["gained_count"] == 12
    assert analytics["diff_summary"]["lost_count"] == 0

    sov_brand = next(row for row in analytics["sov_table"] if row["is_brand"])
    assert sov_brand["linked_citations"] == 12
    assert sov_brand["sov_pct"] > 0

    csv_text = export_run_csv(db_path, r2["run_id"])
    assert "DockLedger vs Cin7 landed cost math" in csv_text
    assert "cited_with_link" in csv_text
