"""AI search engine adapter factory."""

from __future__ import annotations

from citeradar.config import Settings
from citeradar.engines.base import EngineAdapter
from citeradar.engines.claude_web import ClaudeWebSearchAdapter
from citeradar.engines.openai_web import OpenAIWebSearchAdapter
from citeradar.engines.perplexity import PerplexityAdapter

__all__ = [
    "EngineAdapter",
    "ClaudeWebSearchAdapter",
    "OpenAIWebSearchAdapter",
    "PerplexityAdapter",
    "build_live_adapters",
]


def build_live_adapters(settings: Settings) -> dict[str, EngineAdapter]:
    return {
        "claude_web": ClaudeWebSearchAdapter(
            api_key=settings.anthropic_api_key,
            model=settings.claude_model,
        ),
        "openai_web": OpenAIWebSearchAdapter(
            api_key=settings.openai_api_key,
            model=settings.openai_model,
        ),
        "perplexity": PerplexityAdapter(
            api_key=settings.perplexity_api_key,
            model=settings.perplexity_model,
        ),
    }
