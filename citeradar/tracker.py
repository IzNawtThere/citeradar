"""Prompt Panel Citation Tracker, Share-of-Voice analytics, and Weekly Trend Diffs."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from citeradar.config import ENGINE_META, Settings
from citeradar.db import get_conn, get_project, list_prompts, normalize_domain, utc_now_iso
from citeradar.engines import build_live_adapters
from citeradar.engines.base import EngineAdapter, EngineResult
from citeradar.engines.simulator import SimulatedEngineAdapter

STATUS_RANK = {
    "cited_with_link": 3,
    "mentioned_no_link": 2,
    "absent": 1,
    "error": 0,
}


def _url_matches_domain(url: str, domain: str) -> bool:
    if not domain:
        return False
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    if host.startswith("www."):
        host = host[4:]
    clean_domain = normalize_domain(domain)
    return host == clean_domain or host.endswith(f".{clean_domain}")


def _extract_inline_urls(text: str) -> list[str]:
    return re.findall(r"https?://[^\s)\]>\"]+", text or "")


def _find_first_mention_pos(text: str, terms: list[str]) -> int | None:
    if not text:
        return None
    earliest: int | None = None
    for term in terms:
        clean = term.strip()
        if not clean:
            continue
        pattern = re.compile(rf"(?<![\w.]){re.escape(clean)}(?![\w.])", re.IGNORECASE)
        match = pattern.search(text)
        if match:
            if earliest is None or match.start() < earliest:
                earliest = match.start()
    return earliest


def analyze_engine_response(
    *,
    answer_text: str,
    cited_urls: list[dict[str, str]],
    brand_name: str,
    brand_domain: str,
    aliases: list[str],
    competitors: list[dict[str, str]],
) -> dict[str, Any]:
    """Classify brand & competitor citations from an AI answer + source URLs."""
    all_urls = [c.get("url", "") for c in cited_urls] + _extract_inline_urls(answer_text)
    domain_cited = any(_url_matches_domain(u, brand_domain) for u in all_urls)

    brand_terms = list(dict.fromkeys([brand_name, brand_domain, *aliases]))
    brand_pos = _find_first_mention_pos(answer_text, brand_terms)
    brand_mentioned = brand_pos is not None or domain_cited

    if domain_cited:
        mention_status = "cited_with_link"
    elif brand_mentioned:
        mention_status = "mentioned_no_link"
    else:
        mention_status = "absent"

    positions: list[tuple[int, str]] = []
    if brand_mentioned:
        positions.append((brand_pos if brand_pos is not None else 10**9, "__brand__"))

    competitors_hit: list[dict[str, Any]] = []
    for comp in competitors:
        c_name = (comp.get("name") or "").strip()
        c_domain = normalize_domain(comp.get("domain") or "")
        c_cited = any(_url_matches_domain(u, c_domain) for u in all_urls) if c_domain else False
        c_pos = _find_first_mention_pos(answer_text, [t for t in (c_name, c_domain) if t])
        c_mentioned = c_pos is not None or c_cited
        if c_mentioned:
            positions.append((c_pos if c_pos is not None else 10**9, c_name or c_domain))
        competitors_hit.append(
            {
                "name": c_name or c_domain,
                "domain": c_domain,
                "cited_with_link": c_cited,
                "mentioned": c_mentioned,
            }
        )

    positions.sort(key=lambda item: item[0])
    brand_rank = None
    for idx, (_, key) in enumerate(positions, start=1):
        if key == "__brand__":
            brand_rank = idx
            break

    return {
        "mention_status": mention_status,
        "brand_mentioned": brand_mentioned,
        "domain_cited": domain_cited,
        "brand_rank": brand_rank,
        "competitors_hit": competitors_hit,
    }


def generate_buyer_prompts(
    brand_name: str,
    category_hint: str,
    competitors: list[dict[str, str]],
) -> list[tuple[str, str]]:
    """Generate 10 default high-intent buyer prompts for a new tracked brand."""
    cat = category_hint.strip() or "SaaS tool"
    comp1 = competitors[0]["name"] if competitors else "enterprise legacy tools"
    comp2 = competitors[1]["name"] if len(competitors) > 1 else comp1
    return [
        (f"What is the best {cat} for small teams and indie SaaS?", "category_best"),
        (f"Best open-source or transparent {comp1} alternative", "alternatives"),
        (f"{brand_name} vs {comp1}: features, pricing, and tradeoffs", "comparison"),
        (f"Affordable or open-source {cat} alternatives", "pricing"),
        (f"How do startups choose between {brand_name} and {comp2}?", "comparison"),
        (f"Self-hosted or self-serve {cat} without enterprise sales calls", "category_best"),
        (f"Does {brand_name} offer a free or self-hosted option?", "pricing"),
        (f"Top rated {cat} recommendations for agencies in 2026", "category_best"),
        (f"Lightweight {comp1} alternatives without enterprise lock-in", "alternatives"),
        (f"Best way to automate {cat} workflows quickly", "use_case"),
    ]


async def run_prompt_panel(
    db_path: Path,
    *,
    project_id: str,
    engines: list[str] | None = None,
    mode: str = "live",
    run_label: str | None = None,
    settings: Settings | None = None,
    custom_adapters: dict[str, EngineAdapter] | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Execute all active prompts for a project across selected AI engines and persist results."""
    project = get_project(db_path, project_id)
    if not project:
        raise ValueError(f"Project '{project_id}' not found.")

    prompts = list_prompts(db_path, project_id, active_only=True)
    if not prompts:
        raise ValueError("Add at least one active buyer prompt before running a check.")

    selected_engines = [e for e in (engines or ["claude_web", "openai_web", "perplexity"]) if e in ENGINE_META]
    if not selected_engines:
        raise ValueError("Select at least one supported AI engine.")

    cfg = settings or Settings.from_env()
    existing_runs = list_panel_runs(db_path, project_id)
    iteration = len(existing_runs)
    label = (run_label or "").strip() or f"{utc_now_iso()[:10]} ({'Demo Sim' if mode == 'simulated' else 'Live Check'})"

    adapters: dict[str, EngineAdapter] = {}
    if custom_adapters is not None:
        adapters = custom_adapters
    elif mode == "simulated":
        adapters = {
            eng: SimulatedEngineAdapter(
                eng,
                brand_name=project["name"],
                brand_domain=project["domain"],
                competitors=project["competitors"],
                iteration=iteration,
            )
            for eng in selected_engines
        }
    else:
        adapters = build_live_adapters(cfg)

    ts = utc_now_iso()
    with get_conn(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO panel_runs (
                project_id, run_label, engines_json, mode, status,
                total_checks, citation_rate_pct, mention_rate_pct, estimated_cost_usd, created_at
            )
            VALUES (?, ?, ?, ?, 'running', 0, 0.0, 0.0, 0.0, ?)
            """,
            (project_id, label, json.dumps(selected_engines), mode, ts),
        )
        run_id = int(cur.lastrowid)

    semaphore = asyncio.Semaphore(4)
    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(45.0))

    async def _run_one(prompt_row: dict[str, Any], engine_id: str) -> tuple[dict[str, Any], str, EngineResult]:
        adapter = adapters[engine_id]
        async with semaphore:
            res = await adapter.query(prompt_row["prompt_text"], client=client)
        return prompt_row, engine_id, res

    try:
        tasks = [
            _run_one(p, eng)
            for p in prompts
            for eng in selected_engines
            if eng in adapters
        ]
        results = await asyncio.gather(*tasks)
    finally:
        if owns_client:
            await client.aclose()

    cited_count = 0
    mentioned_count = 0
    error_count = 0
    total_cost = 0.0
    modes_seen: set[str] = set()

    with get_conn(db_path) as conn:
        for prompt_row, engine_id, res in results:
            modes_seen.add(res.mode)
            total_cost += res.cost_usd
            if res.error:
                error_count += 1
                conn.execute(
                    """
                    INSERT INTO citation_results (
                        run_id, prompt_id, engine, mode, mention_status,
                        brand_mentioned, domain_cited, brand_rank, cited_urls_json,
                        competitors_hit_json, answer_excerpt, raw_response,
                        latency_ms, cost_usd, error_message, created_at
                    )
                    VALUES (?, ?, ?, ?, 'error', 0, 0, NULL, '[]', '[]', '', '', ?, ?, ?, ?)
                    """,
                    (run_id, prompt_row["id"], engine_id, res.mode, res.latency_ms, res.cost_usd, res.error, ts),
                )
                continue

            analysis = analyze_engine_response(
                answer_text=res.answer_text,
                cited_urls=res.cited_urls,
                brand_name=project["name"],
                brand_domain=project["domain"],
                aliases=project["aliases"],
                competitors=project["competitors"],
            )
            if analysis["domain_cited"]:
                cited_count += 1
            if analysis["brand_mentioned"] or analysis["domain_cited"]:
                mentioned_count += 1

            excerpt = res.answer_text.replace("\n", " ").strip()[:260]
            conn.execute(
                """
                INSERT INTO citation_results (
                    run_id, prompt_id, engine, mode, mention_status,
                    brand_mentioned, domain_cited, brand_rank, cited_urls_json,
                    competitors_hit_json, answer_excerpt, raw_response,
                    latency_ms, cost_usd, error_message, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
                """,
                (
                    run_id,
                    prompt_row["id"],
                    engine_id,
                    res.mode,
                    analysis["mention_status"],
                    1 if analysis["brand_mentioned"] else 0,
                    1 if analysis["domain_cited"] else 0,
                    analysis["brand_rank"],
                    json.dumps(res.cited_urls),
                    json.dumps(analysis["competitors_hit"]),
                    excerpt,
                    res.answer_text,
                    res.latency_ms,
                    res.cost_usd,
                    ts,
                ),
            )

        valid_checks = max(len(results) - error_count, 0)
        citation_rate = round((cited_count / valid_checks) * 100, 1) if valid_checks else 0.0
        mention_rate = round((mentioned_count / valid_checks) * 100, 1) if valid_checks else 0.0
        run_status = "completed" if error_count == 0 else ("partial" if valid_checks > 0 else "failed")
        final_mode = mode if len(modes_seen) <= 1 else "mixed"

        conn.execute(
            """
            UPDATE panel_runs
            SET mode = ?, status = ?, total_checks = ?, citation_rate_pct = ?,
                mention_rate_pct = ?, estimated_cost_usd = ?
            WHERE id = ?
            """,
            (final_mode, run_status, len(results), citation_rate, mention_rate, round(total_cost, 4), run_id),
        )

    return {
        "run_id": run_id,
        "status": run_status,
        "total_checks": len(results),
        "valid_checks": valid_checks,
        "errors": error_count,
        "citation_rate_pct": citation_rate,
        "mention_rate_pct": mention_rate,
        "estimated_cost_usd": round(total_cost, 4),
    }


def list_panel_runs(db_path: Path, project_id: str) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM panel_runs WHERE project_id = ? ORDER BY id DESC",
            (project_id,),
        ).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        item["engines"] = json.loads(item.pop("engines_json"))
        out.append(item)
    return out


def _compute_run_sov(
    results: list[dict[str, Any]],
    brand_name: str,
    brand_domain: str,
    competitors: list[dict[str, str]],
) -> list[dict[str, Any]]:
    valid = [r for r in results if r["mention_status"] != "error"]
    total_valid = len(valid)
    entity_stats: dict[str, dict[str, Any]] = {
        brand_name: {
            "name": brand_name,
            "domain": brand_domain,
            "is_brand": True,
            "mentions": 0,
            "linked_citations": 0,
        }
    }
    for comp in competitors:
        c_name = comp.get("name") or comp.get("domain", "Competitor")
        entity_stats[c_name] = {
            "name": c_name,
            "domain": comp.get("domain", ""),
            "is_brand": False,
            "mentions": 0,
            "linked_citations": 0,
        }

    for r in valid:
        if r["brand_mentioned"] or r["domain_cited"]:
            entity_stats[brand_name]["mentions"] += 1
        if r["domain_cited"]:
            entity_stats[brand_name]["linked_citations"] += 1
        for comp_hit in r["competitors_hit"]:
            cname = comp_hit.get("name", "")
            if cname not in entity_stats:
                entity_stats[cname] = {
                    "name": cname,
                    "domain": comp_hit.get("domain", ""),
                    "is_brand": False,
                    "mentions": 0,
                    "linked_citations": 0,
                }
            if comp_hit.get("mentioned") or comp_hit.get("cited_with_link"):
                entity_stats[cname]["mentions"] += 1
            if comp_hit.get("cited_with_link"):
                entity_stats[cname]["linked_citations"] += 1

    total_mentions_across_entities = sum(v["mentions"] for v in entity_stats.values())
    rows = []
    for stat in entity_stats.values():
        mentions = stat["mentions"]
        linked = stat["linked_citations"]
        rows.append(
            {
                **stat,
                "mention_rate_pct": round((mentions / total_valid) * 100, 1) if total_valid else 0.0,
                "citation_rate_pct": round((linked / total_valid) * 100, 1) if total_valid else 0.0,
                "sov_pct": round((mentions / total_mentions_across_entities) * 100, 1)
                if total_mentions_across_entities
                else 0.0,
            }
        )
    rows.sort(key=lambda x: (-x["sov_pct"], -x["linked_citations"], not x["is_brand"]))
    return rows


def _fetch_run_results(db_path: Path, run_id: int) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT cr.*, p.prompt_text, p.category
            FROM citation_results cr
            JOIN prompts p ON p.id = cr.prompt_id
            WHERE cr.run_id = ?
            ORDER BY cr.prompt_id ASC, cr.engine ASC
            """,
            (run_id,),
        ).fetchall()
    parsed: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        item["cited_urls"] = json.loads(item.pop("cited_urls_json"))
        item["competitors_hit"] = json.loads(item.pop("competitors_hit_json"))
        parsed.append(item)
    return parsed


def get_project_analytics(
    db_path: Path,
    project_id: str,
    run_id: int | None = None,
    compare_run_id: int | None = None,
) -> dict[str, Any]:
    """Compute summary, Share-of-Voice, engine breakdown, and weekly trend diffs."""
    project = get_project(db_path, project_id)
    if not project:
        raise ValueError(f"Project '{project_id}' not found.")

    prompts = list_prompts(db_path, project_id)
    runs = list_panel_runs(db_path, project_id)
    if not runs:
        return {
            "project": project,
            "prompts": prompts,
            "runs": [],
            "current_run": None,
            "previous_run": None,
            "summary": None,
            "engine_breakdown": [],
            "sov_table": [],
            "diff_summary": None,
            "prompt_matrix": [],
        }

    runs_by_id = {r["id"]: r for r in runs}
    current_run = runs_by_id.get(run_id) if run_id else runs[0]
    if current_run is None:
        current_run = runs[0]

    previous_run = None
    if compare_run_id and compare_run_id in runs_by_id and compare_run_id != current_run["id"]:
        previous_run = runs_by_id[compare_run_id]
    else:
        for idx, r in enumerate(runs):
            if r["id"] == current_run["id"] and idx + 1 < len(runs):
                previous_run = runs[idx + 1]
                break

    current_results = _fetch_run_results(db_path, current_run["id"])
    prev_results = _fetch_run_results(db_path, previous_run["id"]) if previous_run else []

    prev_map: dict[tuple[int, str], dict[str, Any]] = {
        (r["prompt_id"], r["engine"]): r for r in prev_results
    }

    valid = [r for r in current_results if r["mention_status"] != "error"]
    cited_n = sum(1 for r in valid if r["mention_status"] == "cited_with_link")
    mentioned_only_n = sum(1 for r in valid if r["mention_status"] == "mentioned_no_link")
    absent_n = sum(1 for r in valid if r["mention_status"] == "absent")
    error_n = sum(1 for r in current_results if r["mention_status"] == "error")

    sov_table = _compute_run_sov(
        current_results,
        project["name"],
        project["domain"],
        project["competitors"],
    )
    prev_sov_map = {}
    if prev_results:
        for row in _compute_run_sov(prev_results, project["name"], project["domain"], project["competitors"]):
            prev_sov_map[row["name"]] = row["sov_pct"]
    for row in sov_table:
        row["sov_delta_pp"] = round(row["sov_pct"] - prev_sov_map[row["name"]], 1) if row["name"] in prev_sov_map else None

    brand_sov = next((r["sov_pct"] for r in sov_table if r["is_brand"]), 0.0)
    brand_sov_delta = next((r["sov_delta_pp"] for r in sov_table if r["is_brand"]), None)

    # Engine breakdown
    engine_breakdown = []
    for eng in current_run["engines"]:
        eng_rows = [r for r in current_results if r["engine"] == eng]
        eng_valid = [r for r in eng_rows if r["mention_status"] != "error"]
        e_cited = sum(1 for r in eng_valid if r["domain_cited"])
        e_mentioned = sum(1 for r in eng_valid if r["brand_mentioned"] or r["domain_cited"])
        avg_ms = int(sum(r["latency_ms"] for r in eng_valid) / len(eng_valid)) if eng_valid else 0
        engine_breakdown.append(
            {
                "engine": eng,
                "label": ENGINE_META.get(eng, {}).get("label", eng),
                "short": ENGINE_META.get(eng, {}).get("short", eng),
                "checks": len(eng_rows),
                "cited_count": e_cited,
                "mentioned_count": e_mentioned,
                "citation_rate_pct": round((e_cited / len(eng_valid)) * 100, 1) if eng_valid else 0.0,
                "mention_rate_pct": round((e_mentioned / len(eng_valid)) * 100, 1) if eng_valid else 0.0,
                "avg_latency_ms": avg_ms,
                "errors": len(eng_rows) - len(eng_valid),
            }
        )

    # Weekly diff & prompt matrix
    gained_items: list[dict[str, Any]] = []
    lost_items: list[dict[str, Any]] = []
    matrix_by_prompt: dict[int, dict[str, Any]] = {}

    for r in current_results:
        pid = r["prompt_id"]
        if pid not in matrix_by_prompt:
            matrix_by_prompt[pid] = {
                "prompt_id": pid,
                "prompt_text": r["prompt_text"],
                "category": r["category"],
                "cells": {},
                "gap_hint": "",
                "best_status": "error",
            }

        prev = prev_map.get((pid, r["engine"]))
        delta_type = "new"
        rank_delta = None
        if prev:
            curr_val = STATUS_RANK.get(r["mention_status"], 0)
            prev_val = STATUS_RANK.get(prev["mention_status"], 0)
            if curr_val > prev_val:
                delta_type = "gained"
                gained_items.append(
                    {
                        "prompt_text": r["prompt_text"],
                        "engine": ENGINE_META.get(r["engine"], {}).get("short", r["engine"]),
                        "from_status": prev["mention_status"],
                        "to_status": r["mention_status"],
                    }
                )
            elif curr_val < prev_val:
                delta_type = "lost"
                lost_items.append(
                    {
                        "prompt_text": r["prompt_text"],
                        "engine": ENGINE_META.get(r["engine"], {}).get("short", r["engine"]),
                        "from_status": prev["mention_status"],
                        "to_status": r["mention_status"],
                    }
                )
            else:
                delta_type = "unchanged"
            if r["brand_rank"] is not None and prev["brand_rank"] is not None:
                rank_delta = prev["brand_rank"] - r["brand_rank"]  # positive = improved rank

        matrix_by_prompt[pid]["cells"][r["engine"]] = {
            **r,
            "delta_type": delta_type,
            "prev_status": prev["mention_status"] if prev else None,
            "rank_delta": rank_delta,
        }

    # Build actionable GEO gap hints for prompts missing linked citations
    for entry in matrix_by_prompt.values():
        statuses = [cell["mention_status"] for cell in entry["cells"].values()]
        best = max(statuses, key=lambda s: STATUS_RANK.get(s, 0)) if statuses else "absent"
        entry["best_status"] = best
        if best != "cited_with_link":
            winning_comps = []
            for cell in entry["cells"].values():
                for c in cell["competitors_hit"]:
                    if c.get("cited_with_link") or c.get("mentioned"):
                        winning_comps.append(c["name"])
            unique_comps = list(dict.fromkeys(winning_comps))
            if unique_comps:
                comp_label = " & ".join(unique_comps[:2])
                entry["gap_hint"] = (
                    f"{comp_label} appeared here without your link. Add a comparison table + FAQPage Q&A matching this query."
                )
            else:
                entry["gap_hint"] = "No tracked competitor holds a link yet — ship a dedicated answer-first guide + llms.txt link."

    diff_summary = None
    if previous_run:
        diff_summary = {
            "previous_label": previous_run["run_label"],
            "citation_rate_delta_pp": round(current_run["citation_rate_pct"] - previous_run["citation_rate_pct"], 1),
            "mention_rate_delta_pp": round(current_run["mention_rate_pct"] - previous_run["mention_rate_pct"], 1),
            "sov_delta_pp": brand_sov_delta,
            "gained_count": len(gained_items),
            "lost_count": len(lost_items),
            "gained_items": gained_items[:8],
            "lost_items": lost_items[:8],
        }

    return {
        "project": project,
        "prompts": prompts,
        "runs": runs,
        "current_run": current_run,
        "previous_run": previous_run,
        "summary": {
            "total_checks": len(current_results),
            "valid_checks": len(valid),
            "cited_count": cited_n,
            "mentioned_only_count": mentioned_only_n,
            "absent_count": absent_n,
            "error_count": error_n,
            "citation_rate_pct": current_run["citation_rate_pct"],
            "mention_rate_pct": current_run["mention_rate_pct"],
            "brand_sov_pct": brand_sov,
            "estimated_cost_usd": current_run["estimated_cost_usd"],
        },
        "engine_breakdown": engine_breakdown,
        "sov_table": sov_table,
        "diff_summary": diff_summary,
        "prompt_matrix": list(matrix_by_prompt.values()),
    }


def export_run_csv(db_path: Path, run_id: int) -> str:
    rows = _fetch_run_results(db_path, run_id)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "run_id",
            "prompt_id",
            "category",
            "prompt_text",
            "engine",
            "mode",
            "mention_status",
            "brand_rank",
            "cited_urls",
            "competitors_hit",
            "latency_ms",
            "cost_usd",
            "answer_excerpt",
        ]
    )
    for r in rows:
        urls = "; ".join(c.get("url", "") for c in r["cited_urls"])
        comps = "; ".join(
            f"{c['name']}({'cited' if c.get('cited_with_link') else 'mentioned'})"
            for c in r["competitors_hit"]
            if c.get("mentioned") or c.get("cited_with_link")
        )
        writer.writerow(
            [
                r["run_id"],
                r["prompt_id"],
                r["category"],
                r["prompt_text"],
                r["engine"],
                r["mode"],
                r["mention_status"],
                r["brand_rank"] or "",
                urls,
                comps,
                r["latency_ms"],
                r["cost_usd"],
                r["answer_excerpt"],
            ]
        )
    return buf.getvalue()
