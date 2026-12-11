"""End-to-end FastAPI SSR & GEO self-audit tests for CiteRadar."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from citeradar.auditor import audit_url
from citeradar.config import Settings
from citeradar.main import create_app


def _make_settings(db_path: Path) -> Settings:
    return Settings(
        env="test",
        base_url="https://citeradar.com",
        db_path=db_path,
        secret_key="test-secret",
        anthropic_api_key="",
        claude_model="claude-sonnet-4-5-20250929",
        openai_api_key="",
        openai_model="gpt-4o-mini",
        perplexity_api_key="",
        perplexity_model="sonar",
        paddle_env="sandbox",
        paddle_client_token="",
        paddle_api_key="",
        paddle_webhook_secret="",
        paddle_price_ids={"starter": "pri_19", "growth": "pri_49", "agency": "pri_149"},
        posthog_public_key="",
        posthog_host="https://us.i.posthog.com",
        cloudflare_beacon_token="",
        allow_private_audit_urls=True,
    )


def test_geo_kit_endpoints_and_marketing_pages(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path / "e2e.db"), seed_demo=True)
    client = TestClient(app)

    robots = client.get("/robots.txt")
    assert robots.status_code == 200
    assert "OAI-SearchBot" in robots.text
    assert "PerplexityBot" in robots.text
    assert "ClaudeBot" in robots.text
    assert "Sitemap: https://citeradar.com/sitemap.xml" in robots.text

    llms = client.get("/llms.txt")
    assert llms.status_code == 200
    assert "# CiteRadar" in llms.text
    assert "Open Source (MIT)" in llms.text

    sitemap = client.get("/sitemap.xml")
    assert sitemap.status_code == 200
    assert "<urlset" in sitemap.text
    assert "https://citeradar.com/compare" in sitemap.text

    health = client.get("/healthz")
    assert health.status_code == 200
    assert health.json()["db_journal_mode"].lower() == "wal"

    for path in ["/", "/tracker", "/compare", "/pricing", "/billing"]:
        resp = client.get(path)
        assert resp.status_code == 200, f"GET {path} returned {resp.status_code}"
        assert "application/ld+json" in resp.text
        assert "✨" not in resp.text


def test_citeradar_self_audit_scores_at_least_95(tmp_path: Path) -> None:
    """Dogfood check: CiteRadar's own homepage must score >= 95/100 on its own GEO auditor."""
    app = create_app(_make_settings(tmp_path / "self_audit.db"), seed_demo=True)

    async def _run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="https://citeradar.com") as asgi_client:
            return await audit_url("https://citeradar.com/", allow_private_urls=True, http_client=asgi_client)

    report = asyncio.run(_run())
    assert report.score >= 95, f"Self-audit scored {report.score}/100: {[c.__dict__ for c in report.checks]}"
    assert report.grade == "A"
    assert report.metrics["jsonld"]["has_software_application"] is True
    assert report.metrics["jsonld"]["has_faq_page"] is True
    assert report.metrics["tables"]["structured_table_count"] >= 1


def test_homepage_audit_form_and_api_roundtrip(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path / "audit_flow.db"), seed_demo=True)
    # Wire ASGITransport self-client so POST /audit crawls CiteRadar cleanly without external internet
    transport = httpx.ASGITransport(app=app)
    app.state.audit_http_client = httpx.AsyncClient(transport=transport, base_url="https://citeradar.com")

    client = TestClient(app)

    bad = client.post("/audit", data={"url": "ftp://invalid.local"})
    assert bad.status_code == 400
    assert "Only http:// and https:// URLs are supported." in bad.text

    good = client.post("/audit", data={"url": "https://citeradar.com/"}, follow_redirects=True)
    assert good.status_code == 200
    assert "OUT OF 100" in good.text

    api_res = client.post("/api/audit", json={"url": "https://citeradar.com/"})
    assert api_res.status_code == 200
    body = api_res.json()
    assert body["score"] >= 95
    fetched = client.get(f"/api/audit/{body['audit_id']}")
    assert fetched.status_code == 200
    assert fetched.json()["domain"] == "citeradar.com"


def test_tracker_workspace_creation_and_simulated_panel_run(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path / "tracker_e2e.db"), seed_demo=True)
    client = TestClient(app)

    create_resp = client.post(
        "/tracker/projects",
        data={
            "name": "ClauseProof",
            "domain": "clauseproof.com",
            "category_hint": "RFP security questionnaire software",
            "competitors_raw": "Loopio:loopio.com, Responsive:responsive.io",
            "seed_prompts": "1",
        },
        follow_redirects=True,
    )
    assert create_resp.status_code == 200
    assert "ClauseProof" in create_resp.text
    assert "Created workspace and starter prompt panel." in create_resp.text

    # Extract project id from URL query param ?project=...
    project_id = create_resp.url.params["project"]

    add_resp = client.post(
        f"/tracker/{project_id}/prompts",
        data={"prompt_text": "Zero hallucination RFP response software\nBest Loopio alternative", "category": "alternatives"},
        follow_redirects=True,
    )
    assert add_resp.status_code == 200
    assert "Added 2 prompt(s)" in add_resp.text

    run_resp = client.post(
        f"/tracker/{project_id}/run",
        data={"engines": ["claude_web", "openai_web", "perplexity"], "mode": "simulated", "run_label": "2026-W50"},
        follow_redirects=True,
    )
    assert run_resp.status_code == 200
    assert "Linked Citation Rate" in run_resp.text
    assert "ClauseProof" in run_resp.text
    assert "Loopio" in run_resp.text

    # Running live mode without keys must record explicit error states cleanly without crashing
    live_err_resp = client.post(
        f"/tracker/{project_id}/run",
        data={"engines": ["claude_web"], "mode": "live", "run_label": "Live No Keys"},
        follow_redirects=True,
    )
    assert live_err_resp.status_code == 200
    assert "Missing ANTHROPIC_API_KEY in environment." in live_err_resp.text
