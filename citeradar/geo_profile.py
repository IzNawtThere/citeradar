"""CiteRadar's own GEO/AEO profile powered by geo_kit.py."""

from __future__ import annotations

from citeradar.geo_kit import (
    GeoAppProfile,
    generate_json_ld_scripts,
    generate_llms_txt,
    generate_robots_txt,
    generate_sitemap_xml,
    render_comparison_table_html,
)


def build_citeradar_profile(base_url: str = "https://citeradar.com") -> GeoAppProfile:
    domain = base_url.rstrip("/")
    return GeoAppProfile(
        name="CiteRadar",
        domain=domain,
        tagline="Open-source GEO & AEO Citation Monitor and Instant Website Auditor",
        direct_answer_summary=(
            "CiteRadar is a free, MIT-licensed open-source GEO and AEO citation monitor and technical website auditor. "
            "It audits robots.txt, llms.txt, SSR text density, JSON-LD schema, and comparison tables "
            "in under 3 seconds while tracking unlimited buyer prompts across Claude, ChatGPT Search, and Perplexity."
        ),
        category="DeveloperApplication",
        operating_system="Web, Self-Hosted (Python)",
        pricing_tiers=[
            {"name": "Open Source (MIT)", "price": "0", "currency": "USD", "note": " (self-hosted, zero subscriptions, BYO API keys)"},
        ],
        features=[
            "Instant 0-100 GEO Readiness Auditor inspecting OAI-SearchBot, PerplexityBot, and ClaudeBot access",
            "Live llms.txt, sitemap.xml, SSR word density, and SoftwareApplication/FAQPage JSON-LD verification",
            "Copy-paste tailored fixes generated directly from the crawled page metadata",
            "Unlimited buyer prompt citation tracker across Claude Web Search, OpenAI ChatGPT Search, and Perplexity Sonar (BYO API keys)",
            "Competitor Share-of-Voice ranking and week-over-week citation diff alerts stored in local SQLite (WAL)",
            "100% open source under the MIT License with zero vendor lock-in",
        ],
        key_stats=[
            "Cost: $0 (MIT open-source self-hosted vs $500+/month enterprise GEO suites)",
            "Instant GEO audit requires 0 signup and scores 6 technical signals across 100 points",
            "Tracks 10 to 50+ buyer prompts per domain across 3 AI search engines",
            "Zero external database required: single SQLite WAL file + FastAPI SSR",
        ],
        faqs=[
            (
                "Is CiteRadar free and open source?",
                "Yes. CiteRadar is 100% free and open source under the MIT License. You can run the 0-100 GEO Readiness "
                "Auditor with zero API keys, and supply your own Anthropic, OpenAI, or Perplexity API keys for live prompt tracking.",
            ),
            (
                "What does CiteRadar's GEO Readiness Auditor check?",
                "The instant auditor crawls live HTML and scores 6 technical factors across 100 points: robots.txt rules for "
                "OAI-SearchBot, PerplexityBot, and ClaudeBot; llms.txt Markdown structure; SSR visible text density; "
                "SoftwareApplication, Organization, and FAQPage JSON-LD; HTML comparison tables; and sitemap.xml validity.",
            ),
            (
                "Which AI search engines does the Prompt Panel Citation Tracker monitor?",
                "CiteRadar queries Anthropic Claude with web search, OpenAI ChatGPT Search, and Perplexity Sonar on an "
                "on-demand or scheduled cadence, logging linked citations, unlinked brand mentions, rank position, and competitor Share-of-Voice.",
            ),
            (
                "How does CiteRadar compare to enterprise GEO suites like Profound or Peec AI?",
                "Enterprise GEO suites typically charge $400 to $1,500+ per month on annual contracts. CiteRadar is $0, self-hosted, "
                "transparent, MIT-licensed with zero subscriptions, and pairs deterministic HTML/schema diagnostics with copy-paste fixes.",
            ),
        ],
        pages=["/", "/tracker", "/compare"],
        same_as=[
            "https://github.com/iznawtthere/citeradar",
        ],
    )


COMPARISON_HEADERS = [
    "Capability",
    "CiteRadar (MIT Open Source)",
    "Profound",
    "OtterlyAI",
    "Peec AI",
]

COMPARISON_ROWS = [
    ["Entry price", "$0 (MIT self-hosted)", "$499+ / mo (custom)", "$29 - $189 / mo", "~$95 - $499 / mo"],
    ["Instant technical GEO auditor", "Yes (no signup, 0-100 score)", "No (sales demo)", "Limited audit", "No"],
    ["Copy-paste robots.txt, llms.txt & JSON-LD fixes", "Yes, tailored to URL", "Advisory only", "No", "No"],
    ["AI engines tracked", "Claude Web, ChatGPT Search, Perplexity", "ChatGPT, Perplexity, AI Overviews", "ChatGPT, Perplexity, AI Overviews", "ChatGPT, Perplexity, Claude"],
    ["Prompt panel size", "Unlimited (BYO API keys)", "Enterprise custom", "15 - 100 prompts", "25 - 150 prompts"],
    ["Weekly trend diffs & competitor SoV", "Included (local SQLite + CSV)", "Included", "Included", "Included"],
    ["Data ownership & lock-in", "100% local SQLite · MIT License", "Annual enterprise contract", "Cloud SaaS", "Cloud SaaS"],
]


def render_citeradar_comparison_table() -> str:
    return render_comparison_table_html(COMPARISON_HEADERS, COMPARISON_ROWS)


def render_citeradar_geo_artifacts(base_url: str = "https://citeradar.com") -> dict[str, str]:
    profile = build_citeradar_profile(base_url)
    return {
        "robots_txt": generate_robots_txt(profile.domain),
        "sitemap_xml": generate_sitemap_xml(profile.domain, profile.pages),
        "llms_txt": generate_llms_txt(profile),
        "json_ld": generate_json_ld_scripts(profile),
    }
