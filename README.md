# CiteRadar

**Open-source GEO / AEO Website Readiness Auditor & AI Search Citation Monitor (MIT License).**

Check whether ChatGPT Search, Perplexity, Claude, and Google AI Overviews can crawl, understand, and cite your site — without paying $500+/month for enterprise GEO suites. 100% free ($0, MIT-licensed, zero subscriptions or billing) and self-hosted; bring your own API keys (or run the URL auditor with zero keys).

## Core Features

1. **Instant GEO Readiness Auditor (`/`, `/audit/{id}`, `POST /api/audit`)**
   - Live HTTP crawl with SSRF protection and safe redirect tracking.
   - Scores 6 deterministic signals across 100 points:
     - `robots.txt` AI crawler access (`OAI-SearchBot`, `PerplexityBot`, `ClaudeBot`, `ChatGPT-User`, `Googlebot`) + `Sitemap:` directive (20 pts)
     - `/llms.txt` plain-text Markdown verification + HTML SPA fallback detection (15 pts)
     - SSR visible text density & empty SPA shell detection + heading hierarchy (25 pts)
     - JSON-LD graph (`SoftwareApplication`, `FAQPage`, `Organization`) validation (20 pts)
     - Semantic HTML `<table>` comparisons & verifiable numeric benchmark density (12 pts)
     - `/sitemap.xml` XML validity & canonical/OpenGraph metadata (8 pts)
   - Generates tailored copy-paste fixes (`robots.txt`, `llms.txt`, JSON-LD, comparison `<table>`, SSR scaffold) from the crawled domain.

2. **Prompt Panel Citation Tracker (`/tracker`, `/api/tracker/{project_id}`)**
   - Tracks unlimited buyer prompts across **Claude + Web Search**, **OpenAI ChatGPT Search**, and **Perplexity Sonar** (plus an explicitly labeled deterministic demo simulation mode for offline testing).
   - Stores runs, raw answers, linked citations, unlinked brand mentions, rank positions, and competitor hits in SQLite (WAL mode).
   - Computes **Competitor Share-of-Voice (SoV)**, **Weekly Trend Diffs**, actionable GEO gap hints, and CSV exports.

3. **Day-1 GEO Self-Optimization (`citeradar/geo_kit.py` & `citeradar/geo_profile.py`)**
   - Serves `/robots.txt`, `/llms.txt`, `/sitemap.xml`, `SoftwareApplication`/`Organization`/`FAQPage` JSON-LD, and `/compare` comparison tables natively (scores 95+/100 on its own auditor).

## Quick Start (Self-Hosted, Free Forever)

```bash
git clone https://github.com/iznawtthere/citeradar.git
cd citeradar
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
# Optional: add ANTHROPIC_API_KEY / OPENAI_API_KEY / PERPLEXITY_API_KEY to .env for live citation runs
uvicorn citeradar.main:app --reload --port 8000
```

Open **http://127.0.0.1:8000** to audit any URL immediately (no API key needed for the 0–100 GEO Auditor).

## Run Tests

```bash
pytest -v
```

## License

MIT License — see [LICENSE](LICENSE).
