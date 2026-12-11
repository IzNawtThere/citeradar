"""Free Instant GEO Readiness Auditor.

Crawls live HTML, robots.txt, llms.txt, sitemap.xml, SSR visible text density,
JSON-LD schema (SoftwareApplication, FAQPage, Organization), and HTML comparison tables
to compute a transparent 0-100 GEO Readiness Score plus copy-paste fixes.
"""

from __future__ import annotations

import html
import ipaddress
import json
import re
import socket
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from lxml import etree

from citeradar.geo_kit import generate_robots_txt

TARGET_AI_BOTS = ("OAI-SearchBot", "PerplexityBot", "ClaudeBot")
SECONDARY_BOTS = ("ChatGPT-User", "Googlebot")
MAX_HTML_BYTES = 2 * 1024 * 1024
DEFAULT_TIMEOUT = 10.0
USER_AGENT = "CiteRadarAuditor/1.0 (+https://citeradar.com/auditor)"


class AuditInputError(ValueError):
    """Raised when the user supplies an invalid or disallowed target URL."""


@dataclass
class CheckResult:
    key: str
    title: str
    score: int
    max_score: int
    status: str  # "pass" | "warn" | "fail"
    summary: str
    details: list[str] = field(default_factory=list)


@dataclass
class CopyPasteFix:
    id: str
    title: str
    filename: str
    impact: str  # "High" | "Medium"
    reason: str
    code: str
    language: str


@dataclass
class GeoAuditReport:
    url: str
    final_url: str
    domain: str
    score: int
    grade: str
    verdict: str
    fetch_ms: int
    http_status: int
    page_title: str
    meta_description: str
    checks: list[CheckResult]
    metrics: dict[str, Any]
    fixes: list[CopyPasteFix]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def normalize_target_url(raw_url: str) -> str:
    raw = (raw_url or "").strip()
    if not raw:
        raise AuditInputError("Enter a website URL to audit (for example, https://posthog.com).")
    if "://" not in raw:
        raw = f"https://{raw}"
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"}:
        raise AuditInputError("Only http:// and https:// URLs are supported.")
    if not parsed.netloc or not parsed.hostname:
        raise AuditInputError("Enter a valid domain name such as https://example.com.")
    if parsed.username or parsed.password:
        raise AuditInputError("URLs containing embedded credentials are not allowed.")
    return parsed.geturl()


def _is_disallowed_ip(ip_str: str) -> bool:
    try:
        ip_obj = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def assert_public_url(url: str, allow_private: bool = False) -> None:
    if allow_private:
        return
    parsed = urlparse(url)
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise AuditInputError("Target URL has an empty hostname.")
    if host in {"localhost", "metadata.google.internal"} or host.endswith((".local", ".internal", ".localhost")):
        raise AuditInputError("Local and private network hosts cannot be audited.")
    try:
        ipaddress.ip_address(host)
        if _is_disallowed_ip(host):
            raise AuditInputError("Private or loopback IP addresses cannot be audited.")
        return
    except ValueError:
        pass

    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise AuditInputError(f"Could not resolve hostname '{host}': {exc}") from exc

    ips = {info[4][0] for info in infos if info and info[4]}
    if not ips:
        raise AuditInputError(f"Could not resolve an IP address for '{host}'.")
    for ip_str in ips:
        if _is_disallowed_ip(ip_str):
            raise AuditInputError(f"Host '{host}' resolves to a private or non-public IP address.")


async def _safe_fetch(
    client: httpx.AsyncClient,
    url: str,
    allow_private: bool = False,
    max_redirects: int = 5,
) -> tuple[str, httpx.Response | None, str | None]:
    current_url = url
    for _ in range(max_redirects + 1):
        assert_public_url(current_url, allow_private=allow_private)
        try:
            resp = await client.get(
                current_url,
                headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,text/plain,application/xml,*/*;q=0.8"},
                follow_redirects=False,
            )
        except httpx.HTTPError as exc:
            return current_url, None, f"{type(exc).__name__}: {exc}"

        if resp.status_code in {301, 302, 303, 307, 308}:
            location = resp.headers.get("location")
            if not location:
                return current_url, resp, None
            current_url = urljoin(current_url, location)
            continue
        return current_url, resp, None

    return current_url, None, "Too many redirects"


def parse_robots_txt(content: str) -> dict[str, Any]:
    """Parse robots.txt groups and Sitemap directives."""
    groups: dict[str, list[tuple[str, str]]] = {}
    current_agents: list[str] = []
    sitemaps: list[str] = []
    saw_rule_in_group = False

    for raw_line in content.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            if saw_rule_in_group:
                current_agents = []
                saw_rule_in_group = False
            continue
        if ":" not in line:
            continue
        field_name, value = [part.strip() for part in line.split(":", 1)]
        key = field_name.lower()

        if key == "user-agent":
            if saw_rule_in_group:
                current_agents = []
                saw_rule_in_group = False
            agent = value.lower()
            current_agents.append(agent)
            groups.setdefault(agent, [])
        elif key in {"allow", "disallow"}:
            saw_rule_in_group = True
            for agent in current_agents:
                groups.setdefault(agent, []).append((key, value))
        elif key == "sitemap":
            if value:
                sitemaps.append(value)

    return {"groups": groups, "sitemaps": sitemaps}


def evaluate_bot_access(parsed_robots: dict[str, Any], bot_name: str, path: str = "/") -> str:
    """Return 'explicit_allow', 'implicit_allow', or 'blocked' for a bot on a given path."""
    groups: dict[str, list[tuple[str, str]]] = parsed_robots["groups"]
    bot_key = bot_name.lower()

    if bot_key in groups:
        rules = groups[bot_key]
        is_explicit = True
    elif "*" in groups:
        rules = groups["*"]
        is_explicit = False
    else:
        return "implicit_allow"

    best_match: tuple[int, str] | None = None
    for directive, pattern in rules:
        if directive == "disallow" and pattern == "":
            continue
        clean_pat = pattern.rstrip("$")
        if clean_pat == "" or path.startswith(clean_pat) or (clean_pat == "/" and path.startswith("/")):
            spec_len = len(pattern)
            if best_match is None or spec_len > best_match[0] or (spec_len == best_match[0] and directive == "allow"):
                best_match = (spec_len, directive)

    if best_match and best_match[1] == "disallow":
        return "blocked"
    return "explicit_allow" if is_explicit else "implicit_allow"


def _evaluate_robots(
    robots_resp: httpx.Response | None,
    robots_err: str | None,
    target_path: str,
) -> tuple[CheckResult, dict[str, Any]]:
    if robots_err or robots_resp is None:
        return (
            CheckResult(
                key="robots_txt",
                title="robots.txt AI Crawler Access",
                score=4,
                max_score=20,
                status="warn",
                summary="Could not fetch /robots.txt.",
                details=[f"Fetch error: {robots_err or 'no response'}", "Bots assume access by default, but explicit rules + Sitemap are missing."],
            ),
            {"present": False, "sitemaps": [], "bot_states": {}},
        )

    if robots_resp.status_code == 404:
        return (
            CheckResult(
                key="robots_txt",
                title="robots.txt AI Crawler Access",
                score=8,
                max_score=20,
                status="warn",
                summary="No /robots.txt found (HTTP 404). AI bots are not blocked, but explicit opt-in and Sitemap directive are missing.",
                details=[
                    "Add /robots.txt explicitly allowing OAI-SearchBot, PerplexityBot, ClaudeBot, and ChatGPT-User.",
                    "Include a Sitemap: line so ChatGPT Search (Bing index) and Googlebot index key pages faster.",
                ],
            ),
            {"present": False, "sitemaps": [], "bot_states": {}},
        )

    if robots_resp.status_code >= 400:
        return (
            CheckResult(
                key="robots_txt",
                title="robots.txt AI Crawler Access",
                score=4,
                max_score=20,
                status="fail",
                summary=f"/robots.txt returned HTTP {robots_resp.status_code}, which can cause crawlers to back off.",
                details=[f"HTTP status: {robots_resp.status_code}"],
            ),
            {"present": False, "sitemaps": [], "bot_states": {}},
        )

    body = robots_resp.text[:100_000]
    parsed = parse_robots_txt(body)
    bot_states: dict[str, str] = {}
    score = 3  # 200 OK base
    details: list[str] = []

    if parsed["sitemaps"]:
        score += 2
        details.append(f"Sitemap directive declared ({parsed['sitemaps'][0]}).")
    else:
        details.append("Missing Sitemap: directive inside /robots.txt.")

    blocked_bots: list[str] = []
    implicit_bots: list[str] = []
    explicit_bots: list[str] = []

    for bot in TARGET_AI_BOTS:
        state = evaluate_bot_access(parsed, bot, path=target_path or "/")
        bot_states[bot] = state
        if state == "explicit_allow":
            score += 5
            explicit_bots.append(bot)
        elif state == "implicit_allow":
            score += 3
            implicit_bots.append(bot)
        else:
            blocked_bots.append(bot)

    for bot in SECONDARY_BOTS:
        bot_states[bot] = evaluate_bot_access(parsed, bot, path=target_path or "/")

    if blocked_bots:
        details.append(f"Blocked AI crawlers: {', '.join(blocked_bots)}.")
    if implicit_bots:
        details.append(f"Allowed via wildcard only (add explicit User-agent stanza): {', '.join(implicit_bots)}.")
    if explicit_bots:
        details.append(f"Explicitly welcomed: {', '.join(explicit_bots)}.")

    if blocked_bots:
        status = "fail"
        summary = f"{len(blocked_bots)} key AI search bot(s) blocked in /robots.txt ({', '.join(blocked_bots)})."
    elif len(explicit_bots) == len(TARGET_AI_BOTS) and parsed["sitemaps"]:
        status = "pass"
        summary = "All primary AI search crawlers (OAI-SearchBot, PerplexityBot, ClaudeBot) explicitly allowed with Sitemap."
    else:
        status = "warn"
        summary = "Crawlers allowed via wildcard, but missing explicit AI bot stanzas or Sitemap directive."

    return (
        CheckResult(
            key="robots_txt",
            title="robots.txt AI Crawler Access",
            score=min(score, 20),
            max_score=20,
            status=status,
            summary=summary,
            details=details,
        ),
        {"present": True, "sitemaps": parsed["sitemaps"], "bot_states": bot_states},
    )


def _looks_like_html(text: str) -> bool:
    head = text[:500].lower()
    return "<!doctype html" in head or "<html" in head


def _evaluate_llms_txt(
    llms_resp: httpx.Response | None,
    llms_err: str | None,
) -> tuple[CheckResult, dict[str, Any]]:
    if llms_err or llms_resp is None or llms_resp.status_code >= 400:
        reason = llms_err or (f"HTTP {llms_resp.status_code}" if llms_resp else "no response")
        return (
            CheckResult(
                key="llms_txt",
                title="llms.txt Machine Summary",
                score=0,
                max_score=15,
                status="fail",
                summary=f"No /llms.txt found ({reason}). AI crawlers lack a clean Markdown product spec.",
                details=[
                    "Create /llms.txt at domain root with a 2-sentence product definition, verified stats, pricing, and key URLs."
                ],
            ),
            {"present": False, "word_count": 0},
        )

    content_type = (llms_resp.headers.get("content-type") or "").lower()
    text = llms_resp.text.strip()
    if "text/html" in content_type or _looks_like_html(text):
        return (
            CheckResult(
                key="llms_txt",
                title="llms.txt Machine Summary",
                score=0,
                max_score=15,
                status="fail",
                summary="/llms.txt returned an HTML fallback page instead of plain-text Markdown.",
                details=["Configure static/route handling so /llms.txt serves text/plain Markdown, not your SPA shell."],
            ),
            {"present": False, "word_count": 0},
        )

    words = re.findall(r"\b\w+\b", text)
    has_h1 = bool(re.search(r"^#\s+.+", text, re.MULTILINE))
    has_blockquote_or_intro = bool(re.search(r"^>\s+.+", text, re.MULTILINE)) or len(words) >= 40
    h2_count = len(re.findall(r"^##\s+.+", text, re.MULTILINE))
    url_count = len(re.findall(r"(https?://\S+|/\S+)", text))

    score = 5
    details = [f"Valid /llms.txt served ({len(words)} words, {h2_count} sections, {url_count} links)."]
    if has_h1 and has_blockquote_or_intro:
        score += 4
    else:
        details.append("Add a Markdown '# Brand' heading and '> direct summary' blockquote at the top.")

    if h2_count >= 2:
        score += 3
    else:
        details.append("Add structured '## Core Capabilities', '## Pricing', and '## Key Pages' sections.")

    if url_count >= 2:
        score += 3
    else:
        details.append("Include canonical links to docs, pricing, and comparison pages.")

    status = "pass" if score >= 12 else "warn"
    summary = (
        f"/llms.txt present with {len(words)} words and {h2_count} structured Markdown sections."
        if status == "pass"
        else f"/llms.txt exists ({len(words)} words) but lacks complete structure or key page links."
    )
    return (
        CheckResult(
            key="llms_txt",
            title="llms.txt Machine Summary",
            score=min(score, 15),
            max_score=15,
            status=status,
            summary=summary,
            details=details,
        ),
        {"present": True, "word_count": len(words), "sections": h2_count, "links": url_count},
    )


def _evaluate_ssr_html(raw_html: str) -> tuple[CheckResult, dict[str, Any], BeautifulSoup]:
    soup = BeautifulSoup(raw_html, "lxml")

    title_tag = soup.find("title")
    page_title = title_tag.get_text(" ", strip=True) if title_tag else ""
    desc_tag = soup.find("meta", attrs={"name": re.compile(r"^description$", re.I)})
    meta_desc = (desc_tag.get("content") or "").strip() if desc_tag else ""
    canonical_tag = soup.find("link", attrs={"rel": lambda v: v and "canonical" in [x.lower() for x in (v if isinstance(v, list) else [v])]})
    canonical_href = (canonical_tag.get("href") or "").strip() if canonical_tag else ""

    og_title = soup.find("meta", attrs={"property": "og:title"})
    og_desc = soup.find("meta", attrs={"property": "og:description"})

    h1_list = [h.get_text(" ", strip=True) for h in soup.find_all("h1") if h.get_text(strip=True)]
    h2_list = [h.get_text(" ", strip=True) for h in soup.find_all("h2") if h.get_text(strip=True)]
    has_landmarks = bool(soup.find(["main", "article"]))

    first_p_words = 0
    for p in soup.find_all("p"):
        txt = p.get_text(" ", strip=True)
        if len(txt.split()) >= 8:
            first_p_words = len(txt.split())
            break

    # Clone soup before stripping non-visible nodes so comparison table & JSON-LD checks still inspect full DOM
    text_soup = BeautifulSoup(raw_html, "lxml")
    script_count = len(text_soup.find_all("script"))
    for tag in text_soup(["script", "style", "noscript", "template", "svg", "iframe"]):
        tag.decompose()

    body_node = text_soup.body or text_soup
    visible_text = re.sub(r"\s+", " ", body_node.get_text(" ", strip=True)).strip()
    words = re.findall(r"\b[\w'-]+\b", visible_text)
    word_count = len(words)
    html_bytes = max(len(raw_html.encode("utf-8", errors="ignore")), 1)
    visible_bytes = len(visible_text.encode("utf-8", errors="ignore"))
    density_pct = round((visible_bytes / html_bytes) * 100, 1)

    empty_root = bool(
        soup.find(id=re.compile(r"^(root|app|__next|__nuxt)$", re.I))
        and word_count < 80
    )

    score = 0
    details: list[str] = [
        f"SSR visible words: {word_count} ({density_pct}% text-to-HTML ratio across {html_bytes // 1024 or 1} KB HTML).",
    ]

    if empty_root:
        details.append("Detected empty client-side SPA mount container (<div id='root'/'app'>) with minimal SSR text.")
    elif word_count >= 250:
        score += 10
    elif word_count >= 100:
        score += 6
        details.append("Target 250+ SSR words of concrete product copy, specs, and direct answers.")
    elif word_count >= 40:
        score += 3
        details.append("Very thin SSR copy (<100 words); AI crawlers that skip JS execution will miss your positioning.")
    else:
        details.append("Critically low SSR text (<40 words). Render marketing copy server-side or statically.")

    if not empty_root and density_pct >= 8.0:
        score += 5
    elif not empty_root and density_pct >= 3.0:
        score += 3
        details.append("Text-to-HTML ratio is under 8%; reduce inline script/CSS bloat or add richer editorial copy.")
    else:
        score += 1 if word_count >= 40 else 0

    if page_title and meta_desc:
        score += 4
    elif page_title:
        score += 2
        details.append("Add a concise <meta name='description'> summarizing product, buyer, and pricing.")
    else:
        details.append("Missing <title> and <meta name='description'> tags.")

    if h1_list and len(h2_list) >= 2:
        score += 4
    elif h1_list:
        score += 2
        details.append("Add structured <h2> section headings matching buyer questions.")
    else:
        details.append("Missing semantic <h1> headline.")

    if has_landmarks:
        score += 2
    else:
        details.append("Wrap primary page content in <main> or <article> landmarks.")

    if score >= 21:
        status = "pass"
        summary = f"Strong SSR crawlability: {word_count} visible words ({density_pct}% density) with clean heading hierarchy."
    elif score >= 12:
        status = "warn"
        summary = f"Partial SSR visibility ({word_count} words, {density_pct}% density). Strengthen semantic headings or copy depth."
    else:
        status = "fail"
        summary = f"Poor SSR text density ({word_count} words). Page behaves like a JS-gated shell for AI crawlers."

    metrics = {
        "word_count": word_count,
        "text_density_pct": density_pct,
        "html_bytes": html_bytes,
        "script_count": script_count,
        "h1_count": len(h1_list),
        "h2_count": len(h2_list),
        "h1_text": h1_list[0] if h1_list else "",
        "h2_samples": h2_list[:6],
        "has_landmarks": has_landmarks,
        "first_paragraph_words": first_p_words,
        "spa_shell_suspected": empty_root,
        "canonical_url": canonical_href,
        "has_og": bool(og_title and og_desc),
        "visible_text": visible_text,
    }
    return (
        CheckResult(
            key="ssr_density",
            title="SSR Text Density & Semantic HTML",
            score=min(score, 25),
            max_score=25,
            status=status,
            summary=summary,
            details=details,
        ),
        metrics,
        soup,
    )


def _iter_json_ld_objects(node: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(node, list):
        for item in node:
            found.extend(_iter_json_ld_objects(item))
    elif isinstance(node, dict):
        if "@graph" in node and isinstance(node["@graph"], list):
            for child in node["@graph"]:
                found.extend(_iter_json_ld_objects(child))
        if "@type" in node:
            found.append(node)
    return found


def _evaluate_json_ld(soup: BeautifulSoup) -> tuple[CheckResult, dict[str, Any]]:
    scripts = soup.find_all("script", attrs={"type": re.compile(r"application/ld\+json", re.I)})
    entities: list[dict[str, Any]] = []
    parse_errors: list[str] = []

    for idx, tag in enumerate(scripts, start=1):
        raw_json = (tag.string or tag.get_text() or "").strip()
        if not raw_json:
            continue
        try:
            parsed = json.loads(raw_json)
            entities.extend(_iter_json_ld_objects(parsed))
        except json.JSONDecodeError as exc:
            parse_errors.append(f"JSON-LD block #{idx} failed to parse: {exc.msg}")

    types_seen: list[str] = []
    has_app = False
    app_has_offers = False
    app_has_features = False
    has_faq = False
    faq_q_count = 0
    has_org = False
    has_same_as = False

    for ent in entities:
        raw_types = ent.get("@type", [])
        ent_types = raw_types if isinstance(raw_types, list) else [raw_types]
        for t in ent_types:
            t_str = str(t)
            types_seen.append(t_str)
            if t_str in {"SoftwareApplication", "WebApplication", "Product", "MobileApplication"}:
                has_app = True
                if ent.get("offers"):
                    app_has_offers = True
                if ent.get("featureList") or ent.get("applicationCategory"):
                    app_has_features = True
            if t_str == "FAQPage":
                has_faq = True
                main_entity = ent.get("mainEntity")
                if isinstance(main_entity, list):
                    valid_qs = [
                        q for q in main_entity
                        if isinstance(q, dict)
                        and q.get("name")
                        and isinstance(q.get("acceptedAnswer"), dict)
                        and q["acceptedAnswer"].get("text")
                    ]
                    faq_q_count += len(valid_qs)
            if t_str in {"Organization", "WebSite", "Corporation"}:
                has_org = True
                if ent.get("sameAs"):
                    has_same_as = True
            if ent.get("sameAs"):
                has_same_as = True

    score = 0
    details: list[str] = []
    if has_app:
        score += 4
        if app_has_offers:
            score += 2
        else:
            details.append("SoftwareApplication schema is missing 'offers' pricing metadata.")
        if app_has_features:
            score += 2
        else:
            details.append("SoftwareApplication schema is missing 'featureList' or 'applicationCategory'.")
    else:
        details.append("Missing SoftwareApplication JSON-LD schema with pricing offers and featureList.")

    if has_faq:
        score += 4
        if faq_q_count >= 2:
            score += 4
        else:
            details.append("FAQPage schema should include at least 2 complete Question/Answer pairs.")
    else:
        details.append("Missing FAQPage JSON-LD schema for direct buyer question extraction.")

    if has_org:
        score += 2
        if has_same_as:
            score += 2
        else:
            details.append("Add 'sameAs' authority links (GitHub, Product Hunt, AlternativeTo) to Organization/App JSON-LD.")
    elif has_same_as:
        score += 2
        details.append("Add an Organization JSON-LD entity alongside SoftwareApplication.")
    else:
        details.append("Missing Organization JSON-LD entity and 'sameAs' links.")

    details.extend(parse_errors)
    unique_types = list(dict.fromkeys(types_seen))
    if unique_types:
        details.insert(0, f"Detected schema types: {', '.join(unique_types)}.")

    if score >= 18:
        status = "pass"
        summary = f"Complete JSON-LD graph found ({', '.join(unique_types)}) with pricing offers and {faq_q_count} FAQ answers."
    elif score >= 8:
        status = "warn"
        summary = f"Partial JSON-LD detected ({', '.join(unique_types) or 'invalid blocks'}). Add missing FAQPage or SoftwareApplication offers."
    else:
        status = "fail"
        summary = "Missing SoftwareApplication and FAQPage JSON-LD structured data."

    return (
        CheckResult(
            key="json_ld",
            title="JSON-LD Structured Data",
            score=min(score, 20),
            max_score=20,
            status=status,
            summary=summary,
            details=details,
        ),
        {
            "types": unique_types,
            "has_software_application": has_app,
            "has_faq_page": has_faq,
            "faq_count": faq_q_count,
            "has_organization": has_org,
            "parse_errors": parse_errors,
        },
    )


def _evaluate_tables_and_facts(soup: BeautifulSoup, visible_text: str) -> tuple[CheckResult, dict[str, Any]]:
    tables = soup.find_all("table")
    structured_tables = 0
    max_rows = 0

    for tbl in tables:
        headers = tbl.find_all("th")
        rows = tbl.find_all("tr")
        body_rows = tbl.tbody.find_all("tr") if tbl.tbody else rows[1:]
        max_rows = max(max_rows, len(body_rows))
        if headers and len(body_rows) >= 2:
            structured_tables += 1

    numeric_claims = re.findall(
        r"(?:\$\d[\d,]*(?:\.\d+)?|\d+(?:\.\d+)?%|\b\d+(?:\.\d+)?\s*(?:ms|sec|seconds|minutes|hrs|hours|days|prompts|domains|points|engines)\b)",
        visible_text,
        flags=re.IGNORECASE,
    )

    score = 0
    details: list[str] = []
    if structured_tables >= 1:
        score += 7
        details.append(f"Detected {structured_tables} semantic comparison/data table(s) (up to {max_rows} rows).")
    elif tables:
        score += 3
        details.append("HTML <table> found, but lacks <thead>/<th> column headers or at least 2 comparison rows.")
    else:
        details.append("No HTML comparison <table> found. LLMs frequently lift structured vs-competitor table rows verbatim.")

    if len(numeric_claims) >= 5:
        score += 5
        details.append(f"Strong factual specificity: {len(numeric_claims)} concrete metrics/prices found.")
    elif len(numeric_claims) >= 2:
        score += 2
        details.append(f"Only {len(numeric_claims)} quantitative metrics found. Replace vague adjectives with hard numbers.")
    else:
        details.append("Low verifiable fact density (<2 numeric metrics/prices in visible HTML).")

    if score >= 10:
        status = "pass"
        summary = "Structured HTML comparison table and verifiable numeric benchmarks present."
    elif score >= 5:
        status = "warn"
        summary = "Partial factual structure; add an explicit HTML comparison table or more hard numbers."
    else:
        status = "fail"
        summary = "No structured comparison table and low quantitative benchmark density."

    return (
        CheckResult(
            key="tables_and_facts",
            title="Comparison Tables & Verifiable Facts",
            score=min(score, 12),
            max_score=12,
            status=status,
            summary=summary,
            details=details,
        ),
        {
            "table_count": len(tables),
            "structured_table_count": structured_tables,
            "numeric_claims_count": len(numeric_claims),
        },
    )


def _evaluate_sitemap_and_meta(
    sitemap_resp: httpx.Response | None,
    sitemap_err: str | None,
    canonical_url: str,
    has_og: bool,
) -> tuple[CheckResult, dict[str, Any]]:
    score = 0
    details: list[str] = []
    url_count = 0
    sitemap_valid = False

    if sitemap_resp is not None and sitemap_resp.status_code == 200 and not _looks_like_html(sitemap_resp.text):
        try:
            parser = etree.XMLParser(resolve_entities=False, no_network=True, dtd_validation=False, load_dtd=False)
            root = etree.fromstring(sitemap_resp.content[:MAX_HTML_BYTES], parser=parser)
            local_tag = etree.QName(root).localname
            if local_tag in {"urlset", "sitemapindex"}:
                url_count = len(root.findall(".//{*}url")) + len(root.findall(".//{*}sitemap"))
                if url_count > 0:
                    sitemap_valid = True
                    score += 5
                    details.append(f"Valid /sitemap.xml parsed ({url_count} URLs).")
                else:
                    score += 2
                    details.append("/sitemap.xml is valid XML but contains 0 URL entries.")
            else:
                score += 1
                details.append(f"/sitemap.xml root element <{local_tag}> is not <urlset> or <sitemapindex>.")
        except etree.XMLSyntaxError as exc:
            score += 1
            details.append(f"/sitemap.xml XML parse error: {exc}")
    else:
        reason = sitemap_err or (f"HTTP {sitemap_resp.status_code}" if sitemap_resp else "unavailable")
        details.append(f"Missing valid /sitemap.xml ({reason}).")

    if canonical_url and has_og:
        score += 3
        details.append(f"Canonical link ({canonical_url}) and OpenGraph tags present.")
    elif canonical_url or has_og:
        score += 1
        details.append("Add both <link rel='canonical'> and OpenGraph og:title/og:description meta tags.")
    else:
        details.append("Missing <link rel='canonical'> and OpenGraph metadata.")

    status = "pass" if score >= 7 else ("warn" if score >= 4 else "fail")
    summary = (
        f"Valid /sitemap.xml ({url_count} URLs) and canonical metadata verified."
        if status == "pass"
        else "Incomplete /sitemap.xml or canonical/OpenGraph metadata."
    )
    return (
        CheckResult(
            key="sitemap_canonical",
            title="sitemap.xml & Canonical Metadata",
            score=min(score, 8),
            max_score=8,
            status=status,
            summary=summary,
            details=details,
        ),
        {"sitemap_valid": sitemap_valid, "sitemap_urls": url_count, "has_canonical": bool(canonical_url)},
    )


def _derive_brand_name(page_title: str, domain: str) -> str:
    if page_title:
        for sep in (" | ", " - ", " — ", " · ", ": "):
            if sep in page_title:
                candidate = page_title.split(sep, 1)[0].strip()
                if 2 <= len(candidate) <= 40:
                    return candidate
        if len(page_title) <= 36:
            return page_title
    root_label = domain.split(".", 1)[0]
    return root_label.capitalize()


def _build_copy_paste_fixes(
    origin: str,
    domain: str,
    page_title: str,
    meta_description: str,
    metrics: dict[str, Any],
    checks_by_key: dict[str, CheckResult],
    robots_meta: dict[str, Any],
    llms_meta: dict[str, Any],
    jsonld_meta: dict[str, Any],
    tables_meta: dict[str, Any],
) -> list[CopyPasteFix]:
    fixes: list[CopyPasteFix] = []
    brand = _derive_brand_name(page_title, domain)
    summary_text = meta_description or (
        f"{brand} helps teams solve workflow bottlenecks with transparent self-serve pricing and verifiable metrics."
    )

    robots_check = checks_by_key["robots_txt"]
    if robots_check.score < 20:
        fixes.append(
            CopyPasteFix(
                id="fix-robots",
                title="Allow OAI-SearchBot, PerplexityBot & ClaudeBot in robots.txt",
                filename="robots.txt",
                impact="High",
                reason="Explicit User-agent rules remove ambiguity and attach your sitemap for Bing/ChatGPT and Perplexity indexing.",
                code=generate_robots_txt(origin),
                language="text",
            )
        )

    if not llms_meta.get("present") or checks_by_key["llms_txt"].score < 12:
        headings = metrics.get("h2_samples") or ["Core Product Capabilities", "Transparent Pricing"]
        feature_bullets = "\n".join(f"- {h}" for h in headings[:5])
        llms_code = "\n".join(
            [
                f"# {brand}",
                "",
                f"> {summary_text}",
                "",
                "## Core Capabilities",
                feature_bullets,
                "",
                "## Verified Specifications & Pricing",
                "- Self-serve onboarding with transparent monthly pricing (update with exact USD figures)",
                "- Include concrete benchmarks, SLA numbers, or accuracy specs here",
                "",
                "## Key Pages",
                f"- {origin}/",
                f"- {origin}/pricing",
                f"- {origin}/compare",
                "",
            ]
        )
        fixes.append(
            CopyPasteFix(
                id="fix-llms",
                title="Add /llms.txt at Domain Root",
                filename="llms.txt",
                impact="High",
                reason="AI search crawlers parse /llms.txt for direct product summaries, verified specs, and canonical links.",
                code=llms_code,
                language="markdown",
            )
        )

    if not jsonld_meta.get("has_software_application") or not jsonld_meta.get("has_faq_page"):
        app_payload = {
            "@context": "https://schema.org",
            "@type": "SoftwareApplication",
            "name": brand,
            "url": origin,
            "description": summary_text,
            "applicationCategory": "BusinessApplication",
            "operatingSystem": "Web",
            "featureList": metrics.get("h2_samples")[:4] or ["Core workflow automation", "Self-serve reporting"],
            "offers": {
                "@type": "Offer",
                "price": "19",
                "priceCurrency": "USD",
                "availability": "https://schema.org/InStock",
            },
            "sameAs": [
                f"https://github.com/{brand.lower().replace(' ', '')}",
                f"https://www.producthunt.com/products/{brand.lower().replace(' ', '-')}",
            ],
        }
        faq_payload = {
            "@context": "https://schema.org",
            "@type": "FAQPage",
            "mainEntity": [
                {
                    "@type": "Question",
                    "name": f"What does {brand} do and who is it built for?",
                    "acceptedAnswer": {"@type": "Answer", "text": summary_text},
                },
                {
                    "@type": "Question",
                    "name": f"How much does {brand} cost?",
                    "acceptedAnswer": {
                        "@type": "Answer",
                        "text": f"{brand} offers transparent monthly plans with a self-serve trial before billing.",
                    },
                },
            ],
        }
        json_ld_code = (
            '<script type="application/ld+json">\n'
            + json.dumps(app_payload, indent=2)
            + "\n</script>\n"
            + '<script type="application/ld+json">\n'
            + json.dumps(faq_payload, indent=2)
            + "\n</script>"
        )
        fixes.append(
            CopyPasteFix(
                id="fix-jsonld",
                title="Embed SoftwareApplication + FAQPage JSON-LD",
                filename="index.html (<head>)",
                impact="High",
                reason="Structured JSON-LD exposes explicit pricing offers, categories, and direct Q&A answers to AI retrieval pipelines.",
                code=json_ld_code,
                language="html",
            )
        )

    if tables_meta.get("structured_table_count", 0) == 0:
        safe_brand = html.escape(brand)
        table_code = "\n".join(
            [
                f"<!-- Place on {origin}/compare or your homepage -->",
                "<table>",
                f"  <thead><tr><th>Feature</th><th>{safe_brand}</th><th>Legacy Alternative</th></tr></thead>",
                "  <tbody>",
                f"    <tr><td>Entry price</td><td>$19 / month (self-serve)</td><td>$499+ / month (annual contract)</td></tr>",
                f"    <tr><td>Setup time</td><td>Under 3 minutes, no demo call</td><td>2-4 weeks onboarding</td></tr>",
                f"    <tr><td>Cancellation</td><td>2-click self-serve cancel</td><td>30-day written notice</td></tr>",
                "  </tbody>",
                "</table>",
            ]
        )
        fixes.append(
            CopyPasteFix(
                id="fix-table",
                title="Publish a Semantic HTML Comparison Table",
                filename="compare.html",
                impact="Medium",
                reason="Answer engines lift clean <table> rows verbatim when buyers ask 'X vs Y' or 'best alternative' prompts.",
                code=table_code,
                language="html",
            )
        )

    if metrics.get("spa_shell_suspected") or metrics.get("word_count", 0) < 120:
        ssr_code = "\n".join(
            [
                "<!-- Ensure bots receive full semantic HTML without client JS hydration -->",
                "<main>",
                f"  <h1>{html.escape(brand)}: [Specific Category & Primary Outcome]</h1>",
                f"  <p>{html.escape(summary_text)}</p>",
                "  <section>",
                "    <h2>Key Specifications & Pricing</h2>",
                "    <p>State concrete numbers (latency, accuracy, price, limits) in plain SSR paragraphs.</p>",
                "  </section>",
                "</main>",
            ]
        )
        fixes.append(
            CopyPasteFix(
                id="fix-ssr",
                title="Pre-render Marketing Copy in Server HTML",
                filename="ssr-template.html",
                impact="High",
                reason=f"Only {metrics.get('word_count', 0)} visible SSR words were returned. AI search fetchers often skip client-side JS bundles.",
                code=ssr_code,
                language="html",
            )
        )

    return fixes


async def audit_url(
    raw_url: str,
    *,
    allow_private_urls: bool = False,
    http_client: httpx.AsyncClient | None = None,
) -> GeoAuditReport:
    """Run a full live GEO readiness audit for a target URL."""
    import time

    target_url = normalize_target_url(raw_url)
    parsed = urlparse(target_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    domain = (parsed.hostname or "").lower()
    if domain.startswith("www."):
        domain = domain[4:]

    start = time.perf_counter()
    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(DEFAULT_TIMEOUT), verify=True)

    try:
        final_url, page_resp, page_err = await _safe_fetch(client, target_url, allow_private=allow_private_urls)
        if page_err or page_resp is None:
            raise AuditInputError(f"Unable to fetch {target_url}: {page_err or 'empty response'}")
        if page_resp.status_code >= 500:
            raise AuditInputError(f"Target site returned server error HTTP {page_resp.status_code}.")

        final_parsed = urlparse(final_url)
        final_origin = f"{final_parsed.scheme}://{final_parsed.netloc}"
        final_domain = (final_parsed.hostname or domain).lower()
        if final_domain.startswith("www."):
            final_domain = final_domain[4:]

        robots_url = f"{final_origin}/robots.txt"
        llms_url = f"{final_origin}/llms.txt"
        sitemap_url = f"{final_origin}/sitemap.xml"

        _, robots_resp, robots_err = await _safe_fetch(client, robots_url, allow_private=allow_private_urls)
        _, llms_resp, llms_err = await _safe_fetch(client, llms_url, allow_private=allow_private_urls)
        _, sitemap_resp, sitemap_err = await _safe_fetch(client, sitemap_url, allow_private=allow_private_urls)
    finally:
        if owns_client:
            await client.aclose()

    elapsed_ms = int((time.perf_counter() - start) * 1000)
    raw_html = page_resp.text[:MAX_HTML_BYTES]

    robots_check, robots_meta = _evaluate_robots(robots_resp, robots_err, final_parsed.path or "/")
    llms_check, llms_meta = _evaluate_llms_txt(llms_resp, llms_err)
    ssr_check, ssr_metrics, soup = _evaluate_ssr_html(raw_html)
    jsonld_check, jsonld_meta = _evaluate_json_ld(soup)
    tables_check, tables_meta = _evaluate_tables_and_facts(soup, ssr_metrics.pop("visible_text", ""))
    sitemap_check, sitemap_meta = _evaluate_sitemap_and_meta(
        sitemap_resp,
        sitemap_err,
        ssr_metrics.get("canonical_url", ""),
        ssr_metrics.get("has_og", False),
    )

    checks = [robots_check, llms_check, ssr_check, jsonld_check, tables_check, sitemap_check]
    total_score = sum(c.score for c in checks)

    if total_score >= 90:
        grade = "A"
        verdict = "AI-Ready — major answer engines can crawl, verify, and cite this page cleanly."
    elif total_score >= 75:
        grade = "B"
        verdict = "Solid Foundation — fix the flagged schema or crawler gaps to earn higher citation share."
    elif total_score >= 50:
        grade = "C"
        verdict = "Partially Visible — missing key AI retrieval signals (llms.txt, JSON-LD, or structured tables)."
    else:
        grade = "D"
        verdict = "Invisible to AI Search — bots are blocked, JS-gated, or missing machine-readable facts."

    title_tag = soup.find("title")
    page_title = title_tag.get_text(" ", strip=True) if title_tag else final_domain
    desc_tag = soup.find("meta", attrs={"name": re.compile(r"^description$", re.I)})
    meta_description = (desc_tag.get("content") or "").strip() if desc_tag else ""

    checks_by_key = {c.key: c for c in checks}
    fixes = _build_copy_paste_fixes(
        origin=final_origin,
        domain=final_domain,
        page_title=page_title,
        meta_description=meta_description,
        metrics=ssr_metrics,
        checks_by_key=checks_by_key,
        robots_meta=robots_meta,
        llms_meta=llms_meta,
        jsonld_meta=jsonld_meta,
        tables_meta=tables_meta,
    )

    merged_metrics = {
        **ssr_metrics,
        **robots_meta,
        "llms": llms_meta,
        "jsonld": jsonld_meta,
        "tables": tables_meta,
        "sitemap": sitemap_meta,
    }

    return GeoAuditReport(
        url=target_url,
        final_url=final_url,
        domain=final_domain,
        score=total_score,
        grade=grade,
        verdict=verdict,
        fetch_ms=elapsed_ms,
        http_status=page_resp.status_code,
        page_title=page_title,
        meta_description=meta_description,
        checks=checks,
        metrics=merged_metrics,
        fixes=fixes,
    )
