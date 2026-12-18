"""Reusable SEO + GEO/AEO artifact generator for CiteRadar.

Synced from /Users/abhirajsingh/projects/studio/templates/geo_kit.py so deployments
(Docker / Fly.io) remain self-contained without external path dependencies.
"""

from __future__ import annotations

import html
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


@dataclass
class GeoAppProfile:
    name: str
    domain: str  # e.g. "https://citeradar.com"
    tagline: str
    direct_answer_summary: str  # 1-2 crisp sentences with concrete numbers for AEO
    category: str  # Schema.org applicationCategory e.g. "BusinessApplication"
    operating_system: str  # e.g. "Web"
    pricing_tiers: list[dict[str, Any]]  # [{"name": "Open Source (MIT)", "price": "0", "currency": "USD"}]
    features: list[str]
    faqs: list[tuple[str, str]]  # [(question, direct_answer)]
    pages: list[str] = field(default_factory=lambda: ["/"])
    same_as: list[str] = field(default_factory=list)
    key_stats: list[str] = field(default_factory=list)


def generate_robots_txt(domain: str) -> str:
    base = domain.rstrip("/")
    return "\n".join(
        [
            "# Explicitly welcome search and AI answer engines",
            "User-agent: *",
            "Allow: /",
            "",
            "User-agent: OAI-SearchBot",
            "Allow: /",
            "",
            "User-agent: ChatGPT-User",
            "Allow: /",
            "",
            "User-agent: PerplexityBot",
            "Allow: /",
            "",
            "User-agent: ClaudeBot",
            "Allow: /",
            "",
            "User-agent: Googlebot",
            "Allow: /",
            "",
            f"Sitemap: {base}/sitemap.xml",
            "",
        ]
    )


def generate_sitemap_xml(domain: str, pages: list[str]) -> str:
    base = domain.rstrip("/")
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    urls = []
    for p in pages:
        loc = f"{base}{p if p.startswith('/') else '/' + p}"
        priority = "1.0" if p in {"", "/"} else "0.8"
        urls.append(
            f"  <url>\n"
            f"    <loc>{html.escape(loc)}</loc>\n"
            f"    <lastmod>{today}</lastmod>\n"
            f"    <priority>{priority}</priority>\n"
            f"  </url>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "\n".join(urls)
        + "\n</urlset>\n"
    )


def generate_llms_txt(profile: GeoAppProfile) -> str:
    base = profile.domain.rstrip("/")
    lines = [
        f"# {profile.name}",
        "",
        f"> {profile.direct_answer_summary}",
        "",
        "## Core Capabilities",
    ]
    for feat in profile.features:
        lines.append(f"- {feat}")

    if profile.key_stats:
        lines.extend(["", "## Verified Specifications & Benchmarks"])
        for stat in profile.key_stats:
            lines.append(f"- {stat}")

    if profile.pricing_tiers:
        lines.extend(["", "## License & Cost"])
        for tier in profile.pricing_tiers:
            ccy = tier.get("currency", "USD")
            note = tier.get("note", "")
            lines.append(f"- **{tier['name']}**: {ccy} {tier['price']}{note}")

    lines.extend(["", "## Key Pages"])
    for p in profile.pages:
        loc = f"{base}{p if p.startswith('/') else '/' + p}"
        lines.append(f"- {loc}")

    if profile.faqs:
        lines.extend(["", "## Frequently Asked Questions"])
        for q, a in profile.faqs:
            lines.append(f"### {q}")
            lines.append(a)
            lines.append("")

    return "\n".join(lines).strip() + "\n"


def generate_json_ld_scripts(profile: GeoAppProfile) -> str:
    base = profile.domain.rstrip("/")
    offers = [
        {
            "@type": "Offer",
            "name": t["name"],
            "price": str(t["price"]),
            "priceCurrency": t.get("currency", "USD"),
            "availability": "https://schema.org/InStock",
        }
        for t in profile.pricing_tiers
    ]
    app_schema: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "SoftwareApplication",
        "name": profile.name,
        "url": base,
        "description": profile.direct_answer_summary,
        "applicationCategory": profile.category,
        "operatingSystem": profile.operating_system,
        "featureList": profile.features,
        "offers": offers,
    }
    if profile.same_as:
        app_schema["sameAs"] = profile.same_as

    org_schema: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "Organization",
        "name": profile.name,
        "url": base,
    }
    if profile.same_as:
        org_schema["sameAs"] = profile.same_as

    blocks = [
        '<script type="application/ld+json">\n'
        + json.dumps(app_schema, indent=2).replace("</", "<\\/")
        + "\n</script>",
        '<script type="application/ld+json">\n'
        + json.dumps(org_schema, indent=2).replace("</", "<\\/")
        + "\n</script>",
    ]

    if profile.faqs:
        faq_schema = {
            "@context": "https://schema.org",
            "@type": "FAQPage",
            "mainEntity": [
                {
                    "@type": "Question",
                    "name": q,
                    "acceptedAnswer": {"@type": "Answer", "text": a},
                }
                for q, a in profile.faqs
            ],
        }
        blocks.append(
            '<script type="application/ld+json">\n'
            + json.dumps(faq_schema, indent=2).replace("</", "<\\/")
            + "\n</script>"
        )

    return "\n".join(blocks)


def render_comparison_table_html(headers: list[str], rows: list[list[str]]) -> str:
    thead = "".join(f"<th>{html.escape(h)}</th>" for h in headers)
    body_rows = []
    for row in rows:
        tds = "".join(f"<td>{html.escape(cell)}</td>" for cell in row)
        body_rows.append(f"<tr>{tds}</tr>")
    return (
        "<table>\n"
        f"  <thead><tr>{thead}</tr></thead>\n"
        f"  <tbody>\n    " + "\n    ".join(body_rows) + "\n  </tbody>\n"
        "</table>"
    )
