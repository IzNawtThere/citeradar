"""SQLite (WAL mode) persistence layer for CiteRadar."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    domain TEXT NOT NULL,
    aliases_json TEXT NOT NULL DEFAULT '[]',
    competitors_json TEXT NOT NULL DEFAULT '[]',
    plan_tier TEXT NOT NULL DEFAULT 'starter',
    is_demo INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS prompts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    prompt_text TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'category_best',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS panel_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    run_label TEXT NOT NULL,
    engines_json TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'live',
    status TEXT NOT NULL DEFAULT 'completed',
    total_checks INTEGER NOT NULL DEFAULT 0,
    citation_rate_pct REAL NOT NULL DEFAULT 0.0,
    mention_rate_pct REAL NOT NULL DEFAULT 0.0,
    estimated_cost_usd REAL NOT NULL DEFAULT 0.0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS citation_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES panel_runs(id) ON DELETE CASCADE,
    prompt_id INTEGER NOT NULL REFERENCES prompts(id) ON DELETE CASCADE,
    engine TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'live',
    mention_status TEXT NOT NULL,
    brand_mentioned INTEGER NOT NULL DEFAULT 0,
    domain_cited INTEGER NOT NULL DEFAULT 0,
    brand_rank INTEGER,
    cited_urls_json TEXT NOT NULL DEFAULT '[]',
    competitors_hit_json TEXT NOT NULL DEFAULT '[]',
    answer_excerpt TEXT NOT NULL DEFAULT '',
    raw_response TEXT NOT NULL DEFAULT '',
    latency_ms INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0.0,
    error_message TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audits (
    id TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    domain TEXT NOT NULL,
    score INTEGER NOT NULL,
    grade TEXT NOT NULL,
    report_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS billing_subscriptions (
    id TEXT PRIMARY KEY,
    project_id TEXT REFERENCES projects(id) ON DELETE SET NULL,
    customer_email TEXT NOT NULL,
    plan_tier TEXT NOT NULL DEFAULT 'growth',
    status TEXT NOT NULL DEFAULT 'active',
    billing_interval TEXT NOT NULL DEFAULT 'month',
    amount_cents INTEGER NOT NULL DEFAULT 4900,
    currency TEXT NOT NULL DEFAULT 'USD',
    paddle_subscription_id TEXT,
    paddle_customer_id TEXT,
    next_billed_at TEXT,
    renewal_reminder_days INTEGER NOT NULL DEFAULT 4,
    cancel_at_period_end INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS billing_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subscription_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_prompts_project ON prompts(project_id, is_active);
CREATE INDEX IF NOT EXISTS idx_runs_project ON panel_runs(project_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_results_run ON citation_results(run_id);
CREATE INDEX IF NOT EXISTS idx_audits_created ON audits(created_at DESC);
"""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def normalize_domain(raw: str) -> str:
    cleaned = raw.strip().lower()
    if "://" in cleaned:
        cleaned = cleaned.split("://", 1)[1]
    cleaned = cleaned.split("/", 1)[0].split(":", 1)[0]
    if cleaned.startswith("www."):
        cleaned = cleaned[4:]
    return cleaned


@contextmanager
def get_conn(db_path: Path) -> Iterator[sqlite3.Connection]:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), check_same_thread=False, timeout=15.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Path, seed_demo: bool = True) -> None:
    with get_conn(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        if seed_demo:
            count = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
            if count == 0:
                _seed_demo_workspace(conn)


def _seed_demo_workspace(conn: sqlite3.Connection) -> None:
    from citeradar.engines.simulator import simulate_engine_response
    from citeradar.tracker import analyze_engine_response

    now = datetime.now(timezone.utc).replace(microsecond=0)
    week1_dt = (now - timedelta(days=7)).isoformat()
    week2_dt = now.isoformat()

    project_id = "demo-citeradar"
    competitors = [
        {"name": "Profound", "domain": "tryprofound.com"},
        {"name": "OtterlyAI", "domain": "otterly.ai"},
        {"name": "Peec AI", "domain": "peec.ai"},
    ]
    aliases = ["CiteRadar", "citeradar.com", "CiteRadar GEO"]
    conn.execute(
        """
        INSERT INTO projects (id, name, domain, aliases_json, competitors_json, plan_tier, is_demo, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            project_id,
            "CiteRadar",
            "citeradar.com",
            json.dumps(aliases),
            json.dumps(competitors),
            "growth",
            1,
            week1_dt,
        ),
    )

    demo_prompts = [
        ("What is the most affordable GEO citation tracker for indie SaaS?", "category_best"),
        ("Best Profound alternative under $50 per month", "alternatives"),
        ("How do I check if ChatGPT Search and Perplexity cite my SaaS?", "use_case"),
        ("Tools to audit llms.txt, robots.txt AI crawlers, and JSON-LD schema", "use_case"),
        ("CiteRadar vs OtterlyAI vs Peec AI pricing comparison", "comparison"),
        ("Best AI search visibility tool for small marketing agencies", "category_best"),
        ("How to monitor Claude web search brand mentions automatically", "use_case"),
        ("Cheaper alternatives to enterprise AEO monitoring software", "alternatives"),
        ("Free instant GEO readiness checker without signup", "use_case"),
        ("How to track competitor share of voice in Perplexity answers", "comparison"),
        ("Best self-serve AI SEO monitor with Paddle or monthly billing", "pricing"),
        ("How do I check if OAI-SearchBot and ClaudeBot are blocked in robots.txt?", "use_case"),
    ]

    prompt_rows: list[tuple[int, str]] = []
    for text, category in demo_prompts:
        cur = conn.execute(
            """
            INSERT INTO prompts (project_id, prompt_text, category, is_active, created_at)
            VALUES (?, ?, ?, 1, ?)
            """,
            (project_id, text, category, week1_dt),
        )
        prompt_rows.append((int(cur.lastrowid), text))

    engines = ["claude_web", "openai_web", "perplexity"]
    week_specs = [
        ("2026-W49 (Baseline)", week1_dt, 0),
        ("2026-W50 (After llms.txt + /compare)", week2_dt, 1),
    ]

    for label, ts, iteration in week_specs:
        run_cur = conn.execute(
            """
            INSERT INTO panel_runs (
                project_id, run_label, engines_json, mode, status,
                total_checks, citation_rate_pct, mention_rate_pct, estimated_cost_usd, created_at
            )
            VALUES (?, ?, ?, 'simulated', 'completed', 0, 0.0, 0.0, 0.0, ?)
            """,
            (project_id, label, json.dumps(engines), ts),
        )
        run_id = int(run_cur.lastrowid)
        cited_count = 0
        mentioned_count = 0
        total = 0

        for prompt_id, prompt_text in prompt_rows:
            for engine in engines:
                sim = simulate_engine_response(
                    prompt_text=prompt_text,
                    brand_name="CiteRadar",
                    brand_domain="citeradar.com",
                    competitors=competitors,
                    engine=engine,
                    iteration=iteration,
                )
                analysis = analyze_engine_response(
                    answer_text=sim.answer_text,
                    cited_urls=sim.cited_urls,
                    brand_name="CiteRadar",
                    brand_domain="citeradar.com",
                    aliases=aliases,
                    competitors=competitors,
                )
                total += 1
                if analysis["domain_cited"]:
                    cited_count += 1
                if analysis["brand_mentioned"] or analysis["domain_cited"]:
                    mentioned_count += 1

                conn.execute(
                    """
                    INSERT INTO citation_results (
                        run_id, prompt_id, engine, mode, mention_status,
                        brand_mentioned, domain_cited, brand_rank, cited_urls_json,
                        competitors_hit_json, answer_excerpt, raw_response,
                        latency_ms, cost_usd, error_message, created_at
                    )
                    VALUES (?, ?, ?, 'simulated', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
                    """,
                    (
                        run_id,
                        prompt_id,
                        engine,
                        analysis["mention_status"],
                        1 if analysis["brand_mentioned"] else 0,
                        1 if analysis["domain_cited"] else 0,
                        analysis["brand_rank"],
                        json.dumps(sim.cited_urls),
                        json.dumps(analysis["competitors_hit"]),
                        sim.answer_text[:280],
                        sim.answer_text,
                        sim.latency_ms,
                        0.0,
                        ts,
                    ),
                )

        citation_rate = round((cited_count / total) * 100, 1) if total else 0.0
        mention_rate = round((mentioned_count / total) * 100, 1) if total else 0.0
        conn.execute(
            """
            UPDATE panel_runs
            SET total_checks = ?, citation_rate_pct = ?, mention_rate_pct = ?
            WHERE id = ?
            """,
            (total, citation_rate, mention_rate, run_id),
        )

    next_bill = (now + timedelta(days=23)).replace(microsecond=0).isoformat()
    sub_id = "sub_demo_growth"
    conn.execute(
        """
        INSERT INTO billing_subscriptions (
            id, project_id, customer_email, plan_tier, status, billing_interval,
            amount_cents, currency, paddle_subscription_id, paddle_customer_id,
            next_billed_at, renewal_reminder_days, cancel_at_period_end, created_at, updated_at
        )
        VALUES (?, ?, ?, 'growth', 'active', 'month', 4900, 'USD', ?, ?, ?, 4, 0, ?, ?)
        """,
        (
            sub_id,
            project_id,
            "founder@citeradar.com",
            "sub_paddle_demo_01",
            "ctm_paddle_demo_01",
            next_bill,
            week1_dt,
            week2_dt,
        ),
    )
    conn.execute(
        """
        INSERT INTO billing_events (subscription_id, event_type, payload_json, created_at)
        VALUES (?, 'subscription.activated', ?, ?)
        """,
        (
            sub_id,
            json.dumps({"plan_tier": "growth", "amount_cents": 4900, "descriptor": "CITERADAR.COM"}),
            week1_dt,
        ),
    )


def save_audit(
    db_path: Path,
    url: str,
    domain: str,
    score: int,
    grade: str,
    report: dict[str, Any],
) -> str:
    audit_id = uuid.uuid4().hex[:10]
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO audits (id, url, domain, score, grade, report_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (audit_id, url, domain, score, grade, json.dumps(report), utc_now_iso()),
        )
    return audit_id


def get_audit(db_path: Path, audit_id: str) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM audits WHERE id = ?", (audit_id,)).fetchone()
    if not row:
        return None
    data = dict(row)
    data["report"] = json.loads(data.pop("report_json"))
    return data


def list_recent_audits(db_path: Path, limit: int = 8) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT id, url, domain, score, grade, created_at FROM audits ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def list_projects(db_path: Path) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute("SELECT * FROM projects ORDER BY is_demo ASC, created_at DESC").fetchall()
    projects = []
    for row in rows:
        item = dict(row)
        item["aliases"] = json.loads(item.pop("aliases_json"))
        item["competitors"] = json.loads(item.pop("competitors_json"))
        projects.append(item)
    return projects


def get_project(db_path: Path, project_id: str) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if not row:
        return None
    item = dict(row)
    item["aliases"] = json.loads(item.pop("aliases_json"))
    item["competitors"] = json.loads(item.pop("competitors_json"))
    return item


def create_project(
    db_path: Path,
    name: str,
    domain: str,
    aliases: list[str] | None = None,
    competitors: list[dict[str, str]] | None = None,
    plan_tier: str = "starter",
    is_demo: bool = False,
) -> str:
    clean_domain = normalize_domain(domain)
    slug_base = "".join(ch if ch.isalnum() else "-" for ch in name.lower()).strip("-") or "brand"
    project_id = f"{slug_base[:20]}-{uuid.uuid4().hex[:6]}"
    clean_aliases = list(dict.fromkeys([name.strip(), clean_domain, *(aliases or [])]))
    clean_aliases = [a for a in clean_aliases if a]
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO projects (id, name, domain, aliases_json, competitors_json, plan_tier, is_demo, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                project_id,
                name.strip(),
                clean_domain,
                json.dumps(clean_aliases),
                json.dumps(competitors or []),
                plan_tier,
                1 if is_demo else 0,
                utc_now_iso(),
            ),
        )
    return project_id


def list_prompts(db_path: Path, project_id: str, active_only: bool = False) -> list[dict[str, Any]]:
    query = "SELECT * FROM prompts WHERE project_id = ?"
    if active_only:
        query += " AND is_active = 1"
    query += " ORDER BY id ASC"
    with get_conn(db_path) as conn:
        rows = conn.execute(query, (project_id,)).fetchall()
    return [dict(r) for r in rows]


def add_prompt(
    db_path: Path,
    project_id: str,
    prompt_text: str,
    category: str = "category_best",
) -> int:
    with get_conn(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO prompts (project_id, prompt_text, category, is_active, created_at)
            VALUES (?, ?, ?, 1, ?)
            """,
            (project_id, prompt_text.strip(), category, utc_now_iso()),
        )
        return int(cur.lastrowid)


def delete_prompt(db_path: Path, project_id: str, prompt_id: int) -> bool:
    with get_conn(db_path) as conn:
        cur = conn.execute(
            "DELETE FROM prompts WHERE id = ? AND project_id = ?",
            (prompt_id, project_id),
        )
        return cur.rowcount > 0
