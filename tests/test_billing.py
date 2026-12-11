"""Tests for Paddle MoR webhook verification & zero-chargeback subscription controls."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from pathlib import Path

from fastapi.testclient import TestClient

from citeradar.billing import build_renewal_notice, verify_paddle_signature
from citeradar.config import Settings
from citeradar.main import create_app


def _sign_paddle(body: bytes, secret: str, ts: int | None = None) -> str:
    stamp = str(ts if ts is not None else int(time.time()))
    mac = hmac.new(secret.encode("utf-8"), f"{stamp}:".encode("utf-8") + body, hashlib.sha256).hexdigest()
    return f"ts={stamp};h1={mac}"


def _test_settings(db_path: Path, webhook_key: str = "unit-test-hmac") -> Settings:
    return Settings(
        env="test",
        base_url="https://citeradar.com",
        db_path=db_path,
        secret_key="test-key",
        anthropic_api_key="",
        claude_model="claude-sonnet-4-5-20250929",
        openai_api_key="",
        openai_model="gpt-4o-mini",
        perplexity_api_key="",
        perplexity_model="sonar",
        paddle_env="sandbox",
        paddle_client_token="",
        paddle_api_key="",
        paddle_webhook_secret=webhook_key,
        paddle_price_ids={"starter": "pri_19", "growth": "pri_49", "agency": "pri_149"},
        posthog_public_key="",
        posthog_host="https://us.i.posthog.com",
        cloudflare_beacon_token="",
        allow_private_audit_urls=True,
    )


def test_paddle_signature_verification() -> None:
    payload = b'{"event_type":"subscription.activated"}'
    hmac_key = "unit-test-hmac"
    now = 1_760_000_000
    sig = _sign_paddle(payload, hmac_key, ts=now)
    assert verify_paddle_signature(payload, sig, hmac_key, now_ts=now) is True
    assert verify_paddle_signature(payload, sig, "wrong-value", now_ts=now) is False
    assert verify_paddle_signature(payload, sig, hmac_key, now_ts=now + 600) is False


def test_paddle_webhook_endpoint_and_self_serve_cancel(tmp_path: Path) -> None:
    db_path = tmp_path / "billing.db"
    hmac_key = "unit-test-hmac"
    app = create_app(_test_settings(db_path, webhook_key=hmac_key), seed_demo=True)
    client = TestClient(app)

    # Reject bad signature
    bad_resp = client.post(
        "/webhooks/paddle",
        content=b'{"event_type":"subscription.activated"}',
        headers={"Paddle-Signature": "ts=1;h1=deadbeef"},
    )
    assert bad_resp.status_code == 401

    # Valid webhook activates Agency plan on local subscription
    ev = {
        "event_type": "subscription.activated",
        "data": {
            "id": "sub_paddle_live_99",
            "customer_id": "ctm_99",
            "items": [{"price": {"id": "pri_149"}}],
            "custom_data": {"local_subscription_id": "sub_demo_growth"},
            "next_billed_at": "2027-01-10T00:00:00Z",
        },
    }
    raw = json.dumps(ev).encode("utf-8")
    ok_resp = client.post(
        "/webhooks/paddle",
        content=raw,
        headers={"Paddle-Signature": _sign_paddle(raw, hmac_key)},
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json()["plan_tier"] == "agency"

    # Self-serve 2-click cancel + reminder update via /billing/action
    rem_resp = client.post(
        "/billing/action",
        data={"subscription_id": "sub_demo_growth", "action": "update_reminder", "reminder_days": "5"},
        follow_redirects=True,
    )
    assert rem_resp.status_code == 200
    assert "5 days before billing" in rem_resp.text
    assert "CITERADAR.COM" in rem_resp.text

    cancel_resp = client.post(
        "/billing/action",
        data={"subscription_id": "sub_demo_growth", "action": "cancel"},
        follow_redirects=True,
    )
    assert cancel_resp.status_code == 200
    assert "CANCELED" in cancel_resp.text

    notice = build_renewal_notice(
        {"plan_tier": "agency", "amount_cents": 14900, "next_billed_at": "2027-01-10T00:00:00Z", "renewal_reminder_days": 5},
        "https://citeradar.com",
    )
    assert notice["amount_usd"] == "$149.00"
    assert notice["send_date"] == "2027-01-05"
    assert notice["descriptor"] == "CITERADAR.COM"
