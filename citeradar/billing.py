"""Paddle Merchant of Record billing & zero-chargeback subscription controls."""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from citeradar.config import PLAN_TIERS, STATEMENT_DESCRIPTOR
from citeradar.db import get_conn, utc_now_iso


def verify_paddle_signature(
    raw_body: bytes,
    signature_header: str,
    webhook_secret: str,
    *,
    max_age_seconds: int | None = 300,
    now_ts: int | None = None,
) -> bool:
    """Verify Paddle Billing 'Paddle-Signature: ts=...;h1=...' header via HMAC-SHA256."""
    if not webhook_secret or not signature_header:
        return False

    parts: dict[str, str] = {}
    for segment in signature_header.split(";"):
        if "=" in segment:
            k, v = segment.strip().split("=", 1)
            parts[k.strip()] = v.strip()

    ts_str = parts.get("ts", "")
    h1 = parts.get("h1", "")
    if not ts_str or not h1:
        return False

    if max_age_seconds is not None:
        try:
            ts_int = int(ts_str)
        except ValueError:
            return False
        current = now_ts if now_ts is not None else int(datetime.now(timezone.utc).timestamp())
        if abs(current - ts_int) > max_age_seconds:
            return False

    signed_payload = f"{ts_str}:".encode("utf-8") + raw_body
    expected = hmac.new(
        webhook_secret.encode("utf-8"),
        signed_payload,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, h1)


def get_primary_subscription(db_path: Path, subscription_id: str | None = None) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        if subscription_id:
            row = conn.execute("SELECT * FROM billing_subscriptions WHERE id = ?", (subscription_id,)).fetchone()
        else:
            row = conn.execute("SELECT * FROM billing_subscriptions ORDER BY updated_at DESC LIMIT 1").fetchone()
    return dict(row) if row else None


def list_billing_events(db_path: Path, subscription_id: str, limit: int = 12) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM billing_events WHERE subscription_id = ? ORDER BY id DESC LIMIT ?",
            (subscription_id, limit),
        ).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        item["payload"] = json.loads(item.pop("payload_json"))
        out.append(item)
    return out


def _record_event(conn: Any, subscription_id: str, event_type: str, payload: dict[str, Any]) -> None:
    conn.execute(
        """
        INSERT INTO billing_events (subscription_id, event_type, payload_json, created_at)
        VALUES (?, ?, ?, ?)
        """,
        (subscription_id, event_type, json.dumps(payload), utc_now_iso()),
    )


def switch_plan(db_path: Path, subscription_id: str | None, plan_slug: str, customer_email: str = "founder@citeradar.com") -> dict[str, Any]:
    if plan_slug not in PLAN_TIERS:
        raise ValueError(f"Unknown plan tier '{plan_slug}'.")
    plan = PLAN_TIERS[plan_slug]
    now = utc_now_iso()
    next_bill = (datetime.now(timezone.utc) + timedelta(days=30)).replace(microsecond=0).isoformat()

    with get_conn(db_path) as conn:
        existing = (
            conn.execute("SELECT * FROM billing_subscriptions WHERE id = ?", (subscription_id,)).fetchone()
            if subscription_id
            else conn.execute("SELECT * FROM billing_subscriptions ORDER BY updated_at DESC LIMIT 1").fetchone()
        )
        if existing:
            sub_id = existing["id"]
            conn.execute(
                """
                UPDATE billing_subscriptions
                SET plan_tier = ?, amount_cents = ?, status = 'active',
                    cancel_at_period_end = 0, updated_at = ?
                WHERE id = ?
                """,
                (plan.slug, plan.amount_cents, now, sub_id),
            )
            _record_event(
                conn,
                sub_id,
                "subscription.plan_changed",
                {"plan_tier": plan.slug, "amount_cents": plan.amount_cents, "descriptor": STATEMENT_DESCRIPTOR},
            )
        else:
            sub_id = f"sub_{uuid.uuid4().hex[:10]}"
            conn.execute(
                """
                INSERT INTO billing_subscriptions (
                    id, project_id, customer_email, plan_tier, status, billing_interval,
                    amount_cents, currency, next_billed_at, renewal_reminder_days,
                    cancel_at_period_end, created_at, updated_at
                )
                VALUES (?, NULL, ?, ?, 'active', 'month', ?, 'USD', ?, 4, 0, ?, ?)
                """,
                (sub_id, customer_email.strip() or "founder@citeradar.com", plan.slug, plan.amount_cents, next_bill, now, now),
            )
            _record_event(
                conn,
                sub_id,
                "subscription.created",
                {"plan_tier": plan.slug, "amount_cents": plan.amount_cents, "descriptor": STATEMENT_DESCRIPTOR},
            )

    return get_primary_subscription(db_path, sub_id)  # type: ignore[return-value]


def update_subscription_state(
    db_path: Path,
    subscription_id: str,
    action: str,
    reminder_days: int | None = None,
) -> dict[str, Any]:
    now = utc_now_iso()
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM billing_subscriptions WHERE id = ?", (subscription_id,)).fetchone()
        if not row:
            raise ValueError("Subscription not found.")

        if action == "cancel":
            conn.execute(
                """
                UPDATE billing_subscriptions
                SET status = 'canceled', cancel_at_period_end = 1, updated_at = ?
                WHERE id = ?
                """,
                (now, subscription_id),
            )
            _record_event(conn, subscription_id, "subscription.self_serve_canceled", {"immediate_access_until": row["next_billed_at"]})
        elif action == "pause":
            conn.execute(
                """
                UPDATE billing_subscriptions
                SET status = 'paused', updated_at = ?
                WHERE id = ?
                """,
                (now, subscription_id),
            )
            _record_event(conn, subscription_id, "subscription.self_serve_paused", {})
        elif action == "resume":
            conn.execute(
                """
                UPDATE billing_subscriptions
                SET status = 'active', cancel_at_period_end = 0, updated_at = ?
                WHERE id = ?
                """,
                (now, subscription_id),
            )
            _record_event(conn, subscription_id, "subscription.resumed", {})
        elif action == "update_reminder":
            days = max(3, min(7, int(reminder_days or 4)))
            conn.execute(
                "UPDATE billing_subscriptions SET renewal_reminder_days = ?, updated_at = ? WHERE id = ?",
                (days, now, subscription_id),
            )
            _record_event(conn, subscription_id, "billing.reminder_updated", {"days_before_renewal": days})
        else:
            raise ValueError(f"Unsupported billing action '{action}'.")

    return get_primary_subscription(db_path, subscription_id)  # type: ignore[return-value]


def process_paddle_webhook(db_path: Path, event: dict[str, Any], price_to_plan: dict[str, str]) -> dict[str, Any]:
    """Idempotently process Paddle Billing subscription/transaction webhook payloads."""
    event_type = str(event.get("event_type") or "")
    data = event.get("data") or {}
    paddle_sub_id = str(data.get("id") or data.get("subscription_id") or "")
    custom_data = data.get("custom_data") or {}
    local_sub_id = str(custom_data.get("local_subscription_id") or paddle_sub_id or f"sub_{uuid.uuid4().hex[:8]}")

    items = data.get("items") or []
    plan_slug = "starter"
    if items:
        price_id = str(((items[0] or {}).get("price") or {}).get("id") or "")
        for slug, pid in price_to_plan.items():
            if pid and pid == price_id:
                plan_slug = slug
                break
    if custom_data.get("plan_tier") in PLAN_TIERS:
        plan_slug = str(custom_data["plan_tier"])

    plan = PLAN_TIERS[plan_slug]
    now = utc_now_iso()
    next_billed_at = str(data.get("next_billed_at") or (datetime.now(timezone.utc) + timedelta(days=30)).replace(microsecond=0).isoformat())
    customer_email = str(custom_data.get("customer_email") or "customer@citeradar.com")

    mapped_status = {
        "subscription.activated": "active",
        "subscription.created": "active",
        "subscription.updated": str(data.get("status") or "active"),
        "subscription.paused": "paused",
        "subscription.canceled": "canceled",
        "subscription.resumed": "active",
        "transaction.completed": "active",
    }.get(event_type, "active")

    with get_conn(db_path) as conn:
        existing = conn.execute(
            "SELECT * FROM billing_subscriptions WHERE id = ? OR paddle_subscription_id = ?",
            (local_sub_id, paddle_sub_id or "__none__"),
        ).fetchone()
        if existing:
            target_id = existing["id"]
            conn.execute(
                """
                UPDATE billing_subscriptions
                SET plan_tier = ?, amount_cents = ?, status = ?, paddle_subscription_id = COALESCE(?, paddle_subscription_id),
                    next_billed_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (plan.slug, plan.amount_cents, mapped_status, paddle_sub_id or None, next_billed_at, now, target_id),
            )
        else:
            target_id = local_sub_id
            conn.execute(
                """
                INSERT INTO billing_subscriptions (
                    id, project_id, customer_email, plan_tier, status, billing_interval,
                    amount_cents, currency, paddle_subscription_id, paddle_customer_id,
                    next_billed_at, renewal_reminder_days, cancel_at_period_end, created_at, updated_at
                )
                VALUES (?, NULL, ?, ?, ?, 'month', ?, 'USD', ?, ?, ?, 4, ?, ?, ?)
                """,
                (
                    target_id,
                    customer_email,
                    plan.slug,
                    mapped_status,
                    plan.amount_cents,
                    paddle_sub_id or None,
                    str(data.get("customer_id") or "") or None,
                    next_billed_at,
                    1 if mapped_status == "canceled" else 0,
                    now,
                    now,
                ),
            )
        _record_event(conn, target_id, f"paddle.{event_type}", {"paddle_subscription_id": paddle_sub_id, "status": mapped_status})

    return {"subscription_id": target_id, "status": mapped_status, "plan_tier": plan.slug}


def build_renewal_notice(sub: dict[str, Any], base_url: str) -> dict[str, Any]:
    """Generate transparent 3-5 day pre-renewal email preview to prevent billing surprises."""
    amount_usd = f"${sub['amount_cents'] / 100:.2f}"
    next_date = (sub.get("next_billed_at") or "")[:10] or "N/A"
    reminder_days = int(sub.get("renewal_reminder_days") or 4)
    send_date = next_date
    if next_date != "N/A":
        try:
            dt = datetime.fromisoformat(next_date)
            send_date = (dt - timedelta(days=reminder_days)).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return {
        "subject": f"Heads-up: Your CiteRadar {sub['plan_tier'].title()} plan ({amount_usd}) renews on {next_date}",
        "send_date": send_date,
        "reminder_days": reminder_days,
        "amount_usd": amount_usd,
        "next_date": next_date,
        "descriptor": STATEMENT_DESCRIPTOR,
        "manage_url": f"{base_url.rstrip('/')}/billing",
    }
