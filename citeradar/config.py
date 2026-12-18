"""Configuration for CiteRadar."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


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
            "posthog_public_key": self.posthog_public_key,
            "posthog_host": self.posthog_host,
            "cloudflare_beacon_token": self.cloudflare_beacon_token,
            "configured_engines": self.configured_engines(),
        }
