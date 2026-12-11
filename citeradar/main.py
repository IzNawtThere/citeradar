"""FastAPI application entrypoint for CiteRadar."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

import httpx
from fastapi import FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from citeradar import __version__
from citeradar.auditor import AuditInputError, audit_url
from citeradar.billing import (
    build_renewal_notice,
    get_primary_subscription,
    list_billing_events,
    process_paddle_webhook,
    switch_plan,
    update_subscription_state,
    verify_paddle_signature,
)
from citeradar.config import ENGINE_META, PLAN_TIERS, Settings
from citeradar.db import (
    add_prompt,
    create_project,
    delete_prompt,
    get_audit,
    get_conn,
    get_project,
    init_db,
    list_projects,
    list_prompts,
    list_recent_audits,
    save_audit,
)
from citeradar.geo_profile import (
    build_citeradar_profile,
    render_citeradar_comparison_table,
    render_citeradar_geo_artifacts,
)
from citeradar.tracker import (
    export_run_csv,
    generate_buyer_prompts,
    get_project_analytics,
    run_prompt_panel,
)

BASE_DIR = Path(__file__).resolve().parent


def create_app(
    settings: Settings | None = None,
    *,
    seed_demo: bool = True,
    audit_http_client: httpx.AsyncClient | None = None,
) -> FastAPI:
    cfg = settings or Settings.from_env()
    init_db(cfg.db_path, seed_demo=seed_demo)

    app = FastAPI(title="CiteRadar", version=__version__, docs_url="/api/docs", redoc_url=None)
    app.state.settings = cfg
    app.state.audit_http_client = audit_http_client

    templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
    app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")

    def _base_context(
        request: Request,
        *,
        page_title: str,
        meta_description: str,
        active_nav: str,
        canonical_path: str = "/",
    ) -> dict[str, Any]:
        geo_artifacts = render_citeradar_geo_artifacts(cfg.base_url)
        profile = build_citeradar_profile(cfg.base_url)
        canonical_url = f"{cfg.base_url}{canonical_path if canonical_path.startswith('/') else '/' + canonical_path}"
        if canonical_path == "/":
            canonical_url = f"{cfg.base_url}/"
        return {
            "request": request,
            "page_title": page_title,
            "meta_description": meta_description,
            "active_nav": active_nav,
            "canonical_url": canonical_url,
            "json_ld_scripts": geo_artifacts["json_ld"],
            "public": cfg.public_context(),
            "plans": PLAN_TIERS,
            "faqs": profile.faqs,
            "engine_meta": ENGINE_META,
        }

    # --- GEO / SEO Machine Endpoints (powered by geo_kit.py) ---

    @app.get("/robots.txt", response_class=PlainTextResponse)
    def robots_txt() -> PlainTextResponse:
        artifacts = render_citeradar_geo_artifacts(cfg.base_url)
        return PlainTextResponse(artifacts["robots_txt"], media_type="text/plain; charset=utf-8")

    @app.get("/sitemap.xml")
    def sitemap_xml() -> Response:
        artifacts = render_citeradar_geo_artifacts(cfg.base_url)
        return Response(content=artifacts["sitemap_xml"], media_type="application/xml; charset=utf-8")

    @app.get("/llms.txt", response_class=PlainTextResponse)
    def llms_txt() -> PlainTextResponse:
        artifacts = render_citeradar_geo_artifacts(cfg.base_url)
        return PlainTextResponse(artifacts["llms_txt"], media_type="text/plain; charset=utf-8")

    @app.get("/healthz")
    def healthz() -> JSONResponse:
        with get_conn(cfg.db_path) as conn:
            journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        return JSONResponse({"status": "ok", "db_journal_mode": journal_mode, "version": __version__})

    # --- Marketing & Free Instant GEO Readiness Auditor ---

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request) -> HTMLResponse:
        ctx = _base_context(
            request,
            page_title="CiteRadar — Affordable GEO/AEO Citation Monitor & Instant Site Auditor",
            meta_description=(
                "Audit any website's AI search readiness across robots.txt, llms.txt, SSR density, and JSON-LD in seconds, "
                "and track 10-50 buyer prompts across Claude, ChatGPT Search, and Perplexity starting at $19/mo."
            ),
            active_nav="home",
            canonical_path="/",
        )
        ctx["comparison_table_html"] = render_citeradar_comparison_table()
        ctx["recent_audits"] = list_recent_audits(cfg.db_path, limit=6)
        ctx["error_message"] = None
        ctx["prefill_url"] = ""
        return templates.TemplateResponse(request, "home.html", ctx)

    @app.post("/audit", response_class=HTMLResponse)
    async def run_audit_form(request: Request, url: str = Form(...)) -> Response:
        try:
            report = await audit_url(
                url,
                allow_private_urls=cfg.allow_private_audit_urls,
                http_client=app.state.audit_http_client,
            )
        except AuditInputError as exc:
            ctx = _base_context(
                request,
                page_title="CiteRadar — Audit Error",
                meta_description="Instant GEO Readiness Auditor for indie SaaS and agencies.",
                active_nav="home",
                canonical_path="/",
            )
            ctx["comparison_table_html"] = render_citeradar_comparison_table()
            ctx["recent_audits"] = list_recent_audits(cfg.db_path, limit=6)
            ctx["error_message"] = str(exc)
            ctx["prefill_url"] = url
            return templates.TemplateResponse(request, "home.html", ctx, status_code=400)

        audit_id = save_audit(
            cfg.db_path,
            url=report.url,
            domain=report.domain,
            score=report.score,
            grade=report.grade,
            report=report.to_dict(),
        )
        return RedirectResponse(url=f"/audit/{audit_id}", status_code=303)

    @app.get("/audit/{audit_id}", response_class=HTMLResponse)
    def view_audit(request: Request, audit_id: str) -> HTMLResponse:
        record = get_audit(cfg.db_path, audit_id)
        if not record:
            raise HTTPException(status_code=404, detail="Audit report not found.")
        report = record["report"]
        ctx = _base_context(
            request,
            page_title=f"GEO Audit: {report['domain']} ({report['score']}/100) — CiteRadar",
            meta_description=f"GEO Readiness Score {report['score']}/100 for {report['domain']}. {report['verdict']}",
            active_nav="home",
            canonical_path=f"/audit/{audit_id}",
        )
        ctx["audit"] = record
        ctx["report"] = report
        return templates.TemplateResponse(request, "audit_report.html", ctx)

    @app.post("/api/audit")
    async def api_run_audit(payload: dict[str, Any]) -> JSONResponse:
        raw_url = str(payload.get("url") or "")
        try:
            report = await audit_url(
                raw_url,
                allow_private_urls=cfg.allow_private_audit_urls,
                http_client=app.state.audit_http_client,
            )
        except AuditInputError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

        audit_id = save_audit(
            cfg.db_path,
            url=report.url,
            domain=report.domain,
            score=report.score,
            grade=report.grade,
            report=report.to_dict(),
        )
        data = report.to_dict()
        data["audit_id"] = audit_id
        data["report_url"] = f"/audit/{audit_id}"
        return JSONResponse(data)

    @app.get("/api/audit/{audit_id}")
    def api_get_audit(audit_id: str) -> JSONResponse:
        record = get_audit(cfg.db_path, audit_id)
        if not record:
            raise HTTPException(status_code=404, detail="Audit report not found.")
        return JSONResponse(record)

    @app.get("/compare", response_class=HTMLResponse)
    def compare_page(request: Request) -> HTMLResponse:
        ctx = _base_context(
            request,
            page_title="CiteRadar vs Profound vs OtterlyAI vs Peec AI — Honest Comparison",
            meta_description=(
                "Compare CiteRadar ($19-$149/mo) with Profound ($499+/mo), OtterlyAI, and Peec AI across instant "
                "GEO technical auditing, prompt panels, engines tracked, and self-serve cancellation."
            ),
            active_nav="compare",
            canonical_path="/compare",
        )
        ctx["comparison_table_html"] = render_citeradar_comparison_table()
        return templates.TemplateResponse(request, "compare.html", ctx)

    @app.get("/pricing", response_class=HTMLResponse)
    def pricing_page(request: Request) -> HTMLResponse:
        ctx = _base_context(
            request,
            page_title="Pricing — CiteRadar ($19 / $49 / $149 per month)",
            meta_description=(
                "Transparent monthly pricing via Paddle Merchant of Record: Free instant GEO auditor, "
                "$19 Starter, $49 Growth, and $149 Agency with 2-click self-serve cancellation."
            ),
            active_nav="pricing",
            canonical_path="/pricing",
        )
        return templates.TemplateResponse(request, "pricing.html", ctx)

    # --- Prompt Panel Citation Tracker ---

    @app.get("/tracker", response_class=HTMLResponse)
    def tracker_dashboard(
        request: Request,
        project: str | None = Query(default=None),
        run_id: int | None = Query(default=None),
        compare_run_id: int | None = Query(default=None),
        notice: str | None = Query(default=None),
        error: str | None = Query(default=None),
    ) -> HTMLResponse:
        projects = list_projects(cfg.db_path)
        if not projects:
            pid = create_project(cfg.db_path, "CiteRadar", "citeradar.com", plan_tier="growth", is_demo=False)
            projects = list_projects(cfg.db_path)
            target_id = pid
        else:
            target_id = project if project and any(p["id"] == project for p in projects) else projects[0]["id"]

        analytics = get_project_analytics(
            cfg.db_path,
            target_id,
            run_id=run_id,
            compare_run_id=compare_run_id,
        )
        ctx = _base_context(
            request,
            page_title=f"Prompt Panel Tracker — {analytics['project']['name']} — CiteRadar",
            meta_description="Track 10 to 50 buyer prompts across Claude, ChatGPT Search, and Perplexity with Share-of-Voice and weekly diffs.",
            active_nav="tracker",
            canonical_path="/tracker",
        )
        ctx["projects"] = projects
        ctx["analytics"] = analytics
        ctx["flash_notice"] = notice
        ctx["flash_error"] = error
        return templates.TemplateResponse(request, "tracker.html", ctx)

    @app.post("/tracker/projects")
    def tracker_create_project(
        name: str = Form(...),
        domain: str = Form(...),
        category_hint: str = Form(""),
        competitors_raw: str = Form(""),
        seed_prompts: str | None = Form(None),
    ) -> RedirectResponse:
        if not name.strip() or not domain.strip():
            return RedirectResponse(url="/tracker?error=Brand+name+and+domain+are+required.", status_code=303)

        competitors: list[dict[str, str]] = []
        for entry in competitors_raw.split(","):
            piece = entry.strip()
            if not piece:
                continue
            if ":" in piece:
                c_name, c_domain = [x.strip() for x in piece.split(":", 1)]
                competitors.append({"name": c_name, "domain": c_domain})
            else:
                competitors.append({"name": piece, "domain": ""})

        project_id = create_project(
            cfg.db_path,
            name=name.strip(),
            domain=domain.strip(),
            competitors=competitors,
            plan_tier="growth",
            is_demo=False,
        )
        if seed_prompts == "1":
            for p_text, p_cat in generate_buyer_prompts(name.strip(), category_hint, competitors):
                add_prompt(cfg.db_path, project_id, p_text, p_cat)

        return RedirectResponse(
            url=f"/tracker?project={project_id}&notice={quote_plus('Created workspace and starter prompt panel.')}",
            status_code=303,
        )

    @app.post("/tracker/{project_id}/prompts")
    def tracker_add_prompts(
        project_id: str,
        prompt_text: str = Form(...),
        category: str = Form("category_best"),
    ) -> RedirectResponse:
        if not get_project(cfg.db_path, project_id):
            raise HTTPException(status_code=404, detail="Project not found.")

        existing = list_prompts(cfg.db_path, project_id)
        remaining = max(0, 50 - len(existing))
        lines = [ln.strip() for ln in prompt_text.splitlines() if ln.strip()]
        if not lines:
            return RedirectResponse(url=f"/tracker?project={project_id}&error=Enter+a+prompt.", status_code=303)
        if remaining == 0:
            return RedirectResponse(
                url=f"/tracker?project={project_id}&error=Prompt+panel+limit+(50)+reached.",
                status_code=303,
            )

        added = 0
        for line in lines[:remaining]:
            add_prompt(cfg.db_path, project_id, line, category=category)
            added += 1

        return RedirectResponse(
            url=f"/tracker?project={project_id}&notice={quote_plus(f'Added {added} prompt(s) to panel.')}",
            status_code=303,
        )

    @app.post("/tracker/{project_id}/prompts/{prompt_id}/delete")
    def tracker_delete_prompt(project_id: str, prompt_id: int) -> RedirectResponse:
        delete_prompt(cfg.db_path, project_id, prompt_id)
        return RedirectResponse(
            url=f"/tracker?project={project_id}&notice={quote_plus('Removed prompt from panel.')}",
            status_code=303,
        )

    @app.post("/tracker/{project_id}/run")
    async def tracker_run_panel(
        project_id: str,
        engines: list[str] = Form(default=[]),
        mode: str = Form("simulated"),
        run_label: str = Form(""),
    ) -> RedirectResponse:
        selected_mode = "live" if mode == "live" else "simulated"
        try:
            summary = await run_prompt_panel(
                cfg.db_path,
                project_id=project_id,
                engines=engines or ["claude_web", "openai_web", "perplexity"],
                mode=selected_mode,
                run_label=run_label,
                settings=cfg,
            )
        except ValueError as exc:
            return RedirectResponse(
                url=f"/tracker?project={project_id}&error={quote_plus(str(exc))}",
                status_code=303,
            )

        msg = (
            f"Run #{summary['run_id']} ({summary['status']}): "
            f"{summary['citation_rate_pct']}% linked citations across {summary['total_checks']} checks."
        )
        return RedirectResponse(
            url=f"/tracker?project={project_id}&run_id={summary['run_id']}&notice={quote_plus(msg)}",
            status_code=303,
        )

    @app.get("/tracker/{project_id}/export.csv")
    def tracker_export_csv(project_id: str, run_id: int | None = Query(default=None)) -> Response:
        analytics = get_project_analytics(cfg.db_path, project_id, run_id=run_id)
        if not analytics["current_run"]:
            raise HTTPException(status_code=404, detail="No run available to export.")
        csv_body = export_run_csv(cfg.db_path, analytics["current_run"]["id"])
        filename = f"citeradar-{analytics['project']['domain']}-run-{analytics['current_run']['id']}.csv"
        return Response(
            content=csv_body,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.get("/api/tracker/{project_id}")
    def api_tracker_analytics(
        project_id: str,
        run_id: int | None = Query(default=None),
        compare_run_id: int | None = Query(default=None),
    ) -> JSONResponse:
        try:
            data = get_project_analytics(cfg.db_path, project_id, run_id=run_id, compare_run_id=compare_run_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return JSONResponse(data)

    @app.post("/api/tracker/{project_id}/run")
    async def api_tracker_run(project_id: str, payload: dict[str, Any] | None = None) -> JSONResponse:
        body = payload or {}
        engines = body.get("engines") or ["claude_web", "openai_web", "perplexity"]
        mode = "live" if body.get("mode") == "live" else "simulated"
        run_label = str(body.get("run_label") or "")
        try:
            summary = await run_prompt_panel(
                cfg.db_path,
                project_id=project_id,
                engines=engines,
                mode=mode,
                run_label=run_label,
                settings=cfg,
            )
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse(summary)

    # --- Billing & Paddle Merchant of Record ---

    @app.get("/billing", response_class=HTMLResponse)
    def billing_console(
        request: Request,
        plan: str | None = Query(default=None),
        notice: str | None = Query(default=None),
        error: str | None = Query(default=None),
    ) -> HTMLResponse:
        sub = get_primary_subscription(cfg.db_path)
        events = list_billing_events(cfg.db_path, sub["id"]) if sub else []
        renewal_notice = build_renewal_notice(sub, cfg.base_url) if sub else None
        selected_plan = plan if plan in PLAN_TIERS else (sub["plan_tier"] if sub else "growth")

        ctx = _base_context(
            request,
            page_title="Billing & Subscription — CiteRadar",
            meta_description="Manage your CiteRadar Paddle subscription, renewal reminder emails, and 2-click self-serve cancellation.",
            active_nav="billing",
            canonical_path="/billing",
        )
        ctx["subscription"] = sub
        ctx["events"] = events
        ctx["renewal_notice"] = renewal_notice
        ctx["selected_plan"] = selected_plan
        ctx["flash_notice"] = notice
        ctx["flash_error"] = error
        return templates.TemplateResponse(request, "billing.html", ctx)

    @app.post("/billing/switch-plan")
    def billing_switch_plan(
        plan_tier: str = Form(...),
        subscription_id: str = Form(""),
    ) -> RedirectResponse:
        try:
            sub = switch_plan(cfg.db_path, subscription_id or None, plan_tier)
        except ValueError as exc:
            return RedirectResponse(url=f"/billing?error={quote_plus(str(exc))}", status_code=303)
        msg = f"Plan updated to {sub['plan_tier'].title()}."
        return RedirectResponse(
            url=f"/billing?notice={quote_plus(msg)}",
            status_code=303,
        )

    @app.post("/billing/action")
    def billing_action(
        subscription_id: str = Form(...),
        action: str = Form(...),
        reminder_days: int | None = Form(default=None),
    ) -> RedirectResponse:
        try:
            sub = update_subscription_state(cfg.db_path, subscription_id, action, reminder_days=reminder_days)
        except ValueError as exc:
            return RedirectResponse(url=f"/billing?error={quote_plus(str(exc))}", status_code=303)
        msg = f"Updated subscription status: {sub['status']}."
        return RedirectResponse(
            url=f"/billing?notice={quote_plus(msg)}",
            status_code=303,
        )

    @app.post("/webhooks/paddle")
    async def paddle_webhook(request: Request) -> JSONResponse:
        raw_body = await request.body()
        sig = request.headers.get("Paddle-Signature", "")
        if not cfg.paddle_webhook_secret:
            return JSONResponse({"error": "PADDLE_WEBHOOK_SECRET not configured."}, status_code=503)
        if not verify_paddle_signature(raw_body, sig, cfg.paddle_webhook_secret):
            return JSONResponse({"error": "Invalid Paddle-Signature."}, status_code=401)
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except json.JSONDecodeError:
            return JSONResponse({"error": "Malformed JSON payload."}, status_code=400)

        price_to_plan = {slug: pid for slug, pid in cfg.paddle_price_ids.items() if pid}
        result = process_paddle_webhook(cfg.db_path, payload, price_to_plan)
        return JSONResponse({"ok": True, **result})

    return app


app = create_app()
