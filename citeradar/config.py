"""Configuration and pricing tier definitions for CiteRadar."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class PlanTier:
    slug: str
    name: str
    price_usd: int
    amount_cents: int
    domains_limit: int
    prompts_limit: int
    cadence: str
    summary: str
    features: tuple[str, ...]
    highlighted: bool = False


PLAN_TIERS: dict[str, PlanTier] = {
    "starter": PlanTier(
        slug="starter",
        name="Starter",
        price_usd=19,
        amount_cents=1900,
        domains_limit=1,
        prompts_limit=15,
        cadence="Weekly panel runs",
        summary="For solo founders validating whether AI answer engines recommend their product.",
        features=(
            "1 tracked brand domain",
            "15 buyer prompts across Claude, ChatGPT & Perplexity",
            "Weekly citation diff & competitor Share-of-Voice",
            "Unlimited instant GEO Readiness Audits",
            "2-click pause or cancel anytime",
        ),
    ),
    "growth": PlanTier(
        slug="growth",
        name="Growth",
        price_usd=49,
        amount_cents=4900,
        domains_limit=3,
        prompts_limit=35,
        cadence="Daily or weekly runs",
        summary="For indie SaaS teams shipping content weekly and closing citation gaps.",
        features=(
            "3 tracked brand domains",
            "35 buyer prompts per domain across 3 AI engines",
            "Weekly & on-demand runs with rank diff history",
            "Competitor citation gap hints & CSV/JSON export",
            "14-day no-drama refund guarantee",
        ),
        highlighted=True,
    ),
    "agency": PlanTier(
        slug="agency",
        name="Agency",
        price_usd=149,
        amount_cents=14900,
        domains_limit=10,
        prompts_limit=50,
        cadence="Daily + batch panel runs",
        summary="For GEO/SEO consultants monitoring up to 10 client domains without enterprise lock-in.",
        features=(
            "10 client brand domains",
            "50 buyer prompts per domain (500 total)",
            "Shareable white-label audit & weekly diff reports",
            "Webhook alerts & full historical SQLite/JSON export",
            "Direct founder support, zero annual contract",
        ),
    ),
}

ENGINE_META: dict[str, dict[str, str]] = {
    "claude_web": {
        "label": "Claude + Web Search",
        "short": "Claude",
        "provider": "Anthropic",
        "env_key": "ANTHROPIC_API_KEY",
    },
    "openai_web": {
        "label": "ChatGPT Search",
        "short": "OpenAI",
        "provider": "OpenAI",
        "env_key": "OPENAI_API_KEY",
    },
    "perplexity": {
        "label": "Perplexity Sonar",
        "short": "Perplexity",
        "provider": "Perplexity",
        "env_key": "PERPLEXITY_API_KEY",
    },
}

STATEMENT_DESCRIPTOR = "CITERADAR.COM"


@dataclass
class Settings:
    env: str
    base_url: str
    db_path: Path
    secret_key: str
    anthropic_api_key: str
    claude_model: str
    openai_api_key: str
    openai_model: str
    perplexity_api_key: str
    perplexity_model: str
    paddle_env: str
    paddle_client_token: str
    paddle_api_key: str
    paddle_webhook_secret: str
    paddle_price_ids: dict[str, str]
    posthog_public_key: str
    posthog_host: str
    cloudflare_beacon_token: str
    allow_private_audit_urls: bool

    @classmethod
    def from_env(cls) -> "Settings":
        base_dir = Path(__file__).resolve().parent.parent
        default_db = base_dir / "data" / "citeradar.db"
        return cls(
            env=os.getenv("CITERADAR_ENV", "development"),
            base_url=os.getenv("CITERADAR_BASE_URL", "https://citeradar.com").rstrip("/"),
            db_path=Path(os.getenv("CITERADAR_DB_PATH", str(default_db))),
            secret_key=os.getenv("CITERADAR_SECRET_KEY", "citeradar-dev-secret-change-me"),
            anthropic_api_key=os.getenv("ANTHROPIC_API_KEY", "").strip(),
            claude_model=os.getenv("CITERADAR_CLAUDE_MODEL", "claude-sonnet-4-5-20250929"),
            openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
            openai_model=os.getenv("CITERADAR_OPENAI_MODEL", "gpt-4o-mini"),
            perplexity_api_key=os.getenv("PERPLEXITY_API_KEY", "").strip(),
            perplexity_model=os.getenv("CITERADAR_PERPLEXITY_MODEL", "sonar"),
            paddle_env=os.getenv("PADDLE_ENV", "sandbox"),
            paddle_client_token=os.getenv("PADDLE_CLIENT_TOKEN", "").strip(),
            paddle_api_key=os.getenv("PADDLE_API_KEY", "").strip(),
            paddle_webhook_secret=os.getenv("PADDLE_WEBHOOK_SECRET", "").strip(),
            paddle_price_ids={
                "starter": os.getenv("PADDLE_PRICE_STARTER", "pri_starter_19").strip(),
                "growth": os.getenv("PADDLE_PRICE_GROWTH", "pri_growth_49").strip(),
                "agency": os.getenv("PADDLE_PRICE_AGENCY", "pri_agency_149").strip(),
            },
            posthog_public_key=os.getenv("POSTHOG_PUBLIC_KEY", "").strip(),
            posthog_host=os.getenv("POSTHOG_HOST", "https://us.i.posthog.com").strip(),
            cloudflare_beacon_token=os.getenv("CLOUDFLARE_BEACON_TOKEN", "").strip(),
            allow_private_audit_urls=os.getenv("CITERADAR_ALLOW_PRIVATE_AUDIT_URLS", "0") == "1",
        )

    def configured_engines(self) -> dict[str, bool]:
        return {
            "claude_web": bool(self.anthropic_api_key),
            "openai_web": bool(self.openai_api_key),
            "perplexity": bool(self.perplexity_api_key),
        }

    def public_context(self) -> dict[str, Any]:
        return {
            "base_url": self.base_url,
            "statement_descriptor": STATEMENT_DESCRIPTOR,
            "paddle_env": self.paddle_env,
            "paddle_client_token": self.paddle_client_token,
            "posthog_public_key": self.posthog_public_key,
            "posthog_host": self.posthog_host,
            "cloudflare_beacon_token": self.cloudflare_beacon_token,
            "configured_engines": self.configured_engines(),
        }
