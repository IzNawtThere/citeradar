"""Tests for CiteRadar's Free Instant GEO Readiness Auditor."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from citeradar.auditor import (
    AuditInputError,
    audit_url,
    evaluate_bot_access,
    normalize_target_url,
    parse_robots_txt,
)


def _mock_client(routes: dict[str, tuple[int, str, dict[str, str]]]) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        key = str(request.url)
        if key in routes:
            status, body, headers = routes[key]
            return httpx.Response(status_code=status, text=body, headers=headers)
        return httpx.Response(status_code=404, text="Not Found", headers={"content-type": "text/plain"})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_perfect_site_scores_near_100() -> None:
    app_ld = json.dumps(
        {
            "@context": "https://schema.org",
            "@type": "SoftwareApplication",
            "name": "MetricPulse",
            "url": "https://metricpulse.dev",
            "applicationCategory": "DeveloperApplication",
            "operatingSystem": "Web",
            "featureList": ["10ms query latency", "SQLite WAL storage"],
            "offers": {"@type": "Offer", "price": "0", "priceCurrency": "USD"},
            "sameAs": ["https://github.com/metricpulse"],
        }
    )
    faq_ld = json.dumps(
        {
            "@context": "https://schema.org",
            "@type": "FAQPage",
            "mainEntity": [
                {
                    "@type": "Question",
                    "name": "How much does MetricPulse cost?",
                    "acceptedAnswer": {"@type": "Answer", "text": "Free ($0) and MIT-licensed for self-hosting."},
                },
                {
                    "@type": "Question",
                    "name": "How fast is query ingestion?",
                    "acceptedAnswer": {"@type": "Answer", "text": "Under 25ms p99 latency."},
                },
            ],
        }
    )
    org_ld = json.dumps(
        {
            "@context": "https://schema.org",
            "@type": "Organization",
            "name": "MetricPulse",
            "url": "https://metricpulse.dev",
            "sameAs": ["https://github.com/metricpulse"],
        }
    )

    prose = " ".join(
        [
            "MetricPulse gives indie teams real-time uptime and latency telemetry for $0 self-hosted with 99.95% uptime SLA and 12ms median ingest."
        ]
        * 24
    )
    html_body = f"""<!doctype html>
    <html lang="en">
      <head>
        <title>MetricPulse — Fast API Telemetry</title>
        <meta name="description" content="Real-time API telemetry, free and self-hosted with 12ms ingest.">
        <link rel="canonical" href="https://metricpulse.dev/">
        <meta property="og:title" content="MetricPulse">
        <meta property="og:description" content="Real-time API telemetry.">
        <script type="application/ld+json">{app_ld}</script>
        <script type="application/ld+json">{faq_ld}</script>
        <script type="application/ld+json">{org_ld}</script>
      </head>
      <body>
        <main>
          <h1>MetricPulse API Telemetry</h1>
          <p>{prose}</p>
          <h2>Core Benchmarks</h2>
          <p>Tracks 15 endpoints across 3 regions with 250ms alert checks and 100% deterministic audit logs.</p>
          <h2>MetricPulse vs Datadog</h2>
          <table>
            <thead><tr><th>Feature</th><th>MetricPulse</th><th>Datadog</th></tr></thead>
            <tbody>
              <tr><td>Entry price</td><td>$0 (MIT)</td><td>$150+/month</td></tr>
              <tr><td>Setup time</td><td>2 minutes</td><td>3 days</td></tr>
            </tbody>
          </table>
        </main>
      </body>
    </html>"""

    robots = "\n".join(
        [
            "User-agent: *",
            "Allow: /",
            "User-agent: OAI-SearchBot",
            "Allow: /",
            "User-agent: PerplexityBot",
            "Allow: /",
            "User-agent: ClaudeBot",
            "Allow: /",
            "Sitemap: https://metricpulse.dev/sitemap.xml",
        ]
    )
    llms = "\n".join(
        [
            "# MetricPulse",
            "",
            "> API telemetry for indie teams at $0 self-hosted with 12ms median ingest latency.",
            "",
            "## Core Capabilities",
            "- Sub-25ms ingestion and SQLite retention",
            "- MIT-licensed, $0 self-hosted deployment",
            "",
            "## Key Pages",
            "- https://metricpulse.dev/",
            "- https://metricpulse.dev/docs",
        ]
    )
    sitemap = """<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://metricpulse.dev/</loc></url>
      <url><loc>https://metricpulse.dev/docs</loc></url>
    </urlset>"""

    client = _mock_client(
        {
            "https://metricpulse.dev/": (200, html_body, {"content-type": "text/html"}),
            "https://metricpulse.dev/robots.txt": (200, robots, {"content-type": "text/plain"}),
            "https://metricpulse.dev/llms.txt": (200, llms, {"content-type": "text/plain"}),
            "https://metricpulse.dev/sitemap.xml": (200, sitemap, {"content-type": "application/xml"}),
        }
    )

    async def _run():
        async with client:
            return await audit_url("https://metricpulse.dev/", allow_private_urls=True, http_client=client)

    report = asyncio.run(_run())
    assert report.score == 100
    assert report.grade == "A"
    assert report.fixes == []
    assert report.metrics["bot_states"]["OAI-SearchBot"] == "explicit_allow"
    assert report.metrics["bot_states"]["ClaudeBot"] == "explicit_allow"
    assert report.metrics["jsonld"]["has_software_application"] is True
    assert report.metrics["jsonld"]["has_faq_page"] is True


def test_blocked_spa_site_scores_low_and_emits_tailored_fixes() -> None:
    spa_html = """<!doctype html>
    <html>
      <head><title>GhostApp | Modern Workflow</title></head>
      <body>
        <div id="root"></div>
        <script src="/bundle.js"></script>
        <script>console.log("heavy spa");</script>
      </body>
    </html>"""

    robots = "\n".join(
        [
            "User-agent: *",
            "Allow: /",
            "User-agent: ClaudeBot",
            "Disallow: /",
            "User-agent: OAI-SearchBot",
            "Disallow: /",
        ]
    )

    client = _mock_client(
        {
            "https://ghostapp.io": (200, spa_html, {"content-type": "text/html"}),
            "https://ghostapp.io/robots.txt": (200, robots, {"content-type": "text/plain"}),
            # SPA fallback serving HTML for /llms.txt!
            "https://ghostapp.io/llms.txt": (200, spa_html, {"content-type": "text/html"}),
        }
    )

    async def _run():
        async with client:
            return await audit_url("ghostapp.io", allow_private_urls=True, http_client=client)

    report = asyncio.run(_run())
    assert report.score < 25
    assert report.grade == "D"
    assert report.metrics["spa_shell_suspected"] is True
    assert report.metrics["bot_states"]["ClaudeBot"] == "blocked"
    assert report.metrics["bot_states"]["OAI-SearchBot"] == "blocked"
    assert report.metrics["llms"]["present"] is False

    fix_ids = {f.id for f in report.fixes}
    assert {"fix-robots", "fix-llms", "fix-jsonld", "fix-table", "fix-ssr"}.issubset(fix_ids)
    llms_fix = next(f for f in report.fixes if f.id == "fix-llms")
    assert "# GhostApp" in llms_fix.code
    assert "https://ghostapp.io/docs" in llms_fix.code
    for fix in report.fixes:
        assert "$19" not in fix.code
        assert "$499" not in fix.code


def test_robots_txt_wildcard_and_specific_override() -> None:
    content = """
    User-agent: *
    Disallow: /

    User-agent: PerplexityBot
    Allow: /
    """
    parsed = parse_robots_txt(content)
    assert evaluate_bot_access(parsed, "PerplexityBot", "/") == "explicit_allow"
    assert evaluate_bot_access(parsed, "ClaudeBot", "/") == "blocked"

    grouped = """
    User-agent: ClaudeBot
    User-agent: OAI-SearchBot
    Allow: /
    User-agent: *
    Disallow: /
    """
    parsed_grouped = parse_robots_txt(grouped)
    assert evaluate_bot_access(parsed_grouped, "ClaudeBot", "/") == "explicit_allow"
    assert evaluate_bot_access(parsed_grouped, "OAI-SearchBot", "/") == "explicit_allow"
    assert evaluate_bot_access(parsed_grouped, "PerplexityBot", "/") == "blocked"


def test_malformed_jsonld_handled_cleanly() -> None:
    html_bad = """<!doctype html>
    <html><head>
      <title>BrokenSchema</title>
      <script type="application/ld+json">{bad json here</script>
    </head><body><main><h1>Hello</h1><p>Short text.</p></main></body></html>"""
    client = _mock_client(
        {"https://broken.example/": (200, html_bad, {"content-type": "text/html"})}
    )

    async def _run():
        async with client:
            return await audit_url("https://broken.example/", allow_private_urls=True, http_client=client)

    report = asyncio.run(_run())
    assert report.metrics["jsonld"]["parse_errors"]
    jsonld_check = next(c for c in report.checks if c.key == "json_ld")
    assert jsonld_check.score == 0


def test_ssrf_blocks_private_and_invalid_urls() -> None:
    for bad in [
        "",
        "ftp://example.com",
        "http://localhost:8000",
        "http://127.0.0.1/admin",
        "http://169.254.169.254/latest/meta-data/",
        "https://10.0.0.12/",
    ]:
        with pytest.raises(AuditInputError):
            if bad in {"", "ftp://example.com"}:
                normalize_target_url(bad)
            else:
                asyncio.run(audit_url(bad, allow_private_urls=False))
