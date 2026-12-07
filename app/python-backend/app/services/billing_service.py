"""Shopify Billing, Monthly Credits, and Pro Gemini BYOK Service.

Uses the existing `store_profiles` MongoDB collection (no extra collections)
and reuses `ai_usage_service` for masked BYOK credential status.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import os
import threading
import time
from typing import Any

from app.core.config import settings
from app.db.mongodb import store_profile_collection
from app.schemas.shopify_connection import normalize_shop_domain

logger = logging.getLogger(__name__)

_BILLING_CACHE: dict[tuple[str, str, str], tuple[float, dict[str, Any]]] = {}
_BILLING_CACHE_LOCK = threading.Lock()
_BILLING_CACHE_TTL_SECONDS = 20.0


def _billing_cache_enabled() -> bool:
    return "PYTEST_CURRENT_TEST" not in os.environ


def invalidate_billing_caches(*, shop_domain: str | None = None, application_id: str | None = None) -> None:
    """Invalidate cached billing/conversation summaries for a store (or all stores)."""
    norm_shop = (
        normalize_shop_domain(shop_domain)
        if shop_domain
        else settings.SHOPIFY_STORE_DOMAIN
    )
    app_id = str(application_id or getattr(settings, "DEFAULT_APPLICATION_ID", "default")).strip()
    with _BILLING_CACHE_LOCK:
        if shop_domain is None and application_id is None:
            _BILLING_CACHE.clear()
            return
        keys_to_delete = [
            k for k in _BILLING_CACHE
            if k[1] == app_id and k[2] == norm_shop
        ]
        for k in keys_to_delete:
            _BILLING_CACHE.pop(k, None)

BILLING_PLANS: dict[str, dict[str, Any]] = {
    "free": {
        "id": "free",
        "name": "Free",
        "shopify_name": None,
        "monthly_price_usd": 0.0,
        "monthly_credits": 200,
        "gemini_key_mode": "platform",
        "gemini_key_label": "Platform key",
        "byok_eligible": False,
        "interval_days": 30,
        "features": [
            "200 monthly AI credits",
            "Platform-managed Gemini key",
            "Product & Collection SEO previews",
        ],
    },
    "starter": {
        "id": "starter",
        "name": "Starter",
        "shopify_name": "ProductRank AI - Starter",
        "monthly_price_usd": 40.0,
        "monthly_credits": 10000,
        "gemini_key_mode": "platform",
        "gemini_key_label": "Platform key",
        "byok_eligible": False,
        "interval_days": 30,
        "features": [
            "10,000 monthly AI credits",
            "Platform-managed Gemini key",
            "Bulk catalog & collection optimization",
        ],
    },
    "growth": {
        "id": "growth",
        "name": "Growth",
        "shopify_name": "ProductRank AI - Growth",
        "monthly_price_usd": 60.0,
        "monthly_credits": 18000,
        "gemini_key_mode": "platform",
        "gemini_key_label": "Platform key",
        "byok_eligible": False,
        "interval_days": 30,
        "recommended": True,
        "features": [
            "18,000 monthly AI credits",
            "Platform-managed Gemini key",
            "High-volume store SEO & image workflows",
        ],
    },
    "pro": {
        "id": "pro",
        "name": "Pro",
        "shopify_name": "ProductRank AI - Pro",
        "monthly_price_usd": 90.0,
        "monthly_credits": 30000,
        "gemini_key_mode": "merchant",
        "gemini_key_label": "Merchant's own key",
        "byok_eligible": True,
        "interval_days": 30,
        "features": [
            "30,000 monthly AI credits",
            "Bring Your Own Gemini API Key (BYOK)",
            "Full catalog, collection & media automation",
        ],
    },
}

CREDIT_COSTS = {
    "normal_answer": 8,
    "search_answer": 22,
}

LOW_CREDIT_THRESHOLD_PERCENT = 20.0


class InsufficientCreditsError(ValueError):
    """Raised when a store does not have enough remaining credits."""


def _scope_filter(shop_domain: str | None, application_id: str | None) -> dict[str, Any]:
    norm_shop = normalize_shop_domain(shop_domain) if shop_domain else settings.SHOPIFY_STORE_DOMAIN
    app_id = str(application_id or getattr(settings, "DEFAULT_APPLICATION_ID", "default")).strip()
    return {"store": norm_shop, "application_id": app_id}


def _clamp_usage_percent(allowance: int, remaining: int) -> int:
    if allowance <= 0:
        return 0
    consumed = max(0, allowance - remaining)
    pct = round((consumed / allowance) * 100)
    return max(0, min(100, pct))


def _match_verified_shopify_plan(active_subscriptions: list[dict[str, Any]] | None) -> tuple[str, dict[str, Any] | None]:
    """Identify the highest verified ACTIVE Shopify subscription matching our server plan catalog."""
    if not isinstance(active_subscriptions, list):
        return "free", None

    matched: list[tuple[float, str, dict[str, Any]]] = []
    for sub in active_subscriptions:
        if not isinstance(sub, dict):
            continue
        status = str(sub.get("status") or "").upper()
        if status != "ACTIVE":
            continue

        sub_name = str(sub.get("name") or "").strip().lower()
        amount = None
        for item in sub.get("lineItems") or []:
            pricing = (item.get("plan") or {}).get("pricingDetails") or {}
            price_obj = pricing.get("price") or {}
            if price_obj.get("amount") is not None:
                try:
                    amount = float(price_obj["amount"])
                except (TypeError, ValueError):
                    amount = None
                break

        for plan_id, plan in BILLING_PLANS.items():
            if plan_id == "free":
                continue
            expected_shopify_name = str(plan["shopify_name"] or "").lower()
            if sub_name in {plan_id, expected_shopify_name}:
                if amount is not None and abs(amount - float(plan["monthly_price_usd"])) > 0.01:
                    continue
                matched.append((float(plan["monthly_price_usd"]), plan_id, sub))

    if not matched:
        return "free", None

    matched.sort(key=lambda entry: entry[0], reverse=True)
    _, best_plan_id, best_sub = matched[0]
    return best_plan_id, best_sub


def _ensure_billing_record(shop_domain: str | None, application_id: str | None) -> dict[str, Any]:
    filt = _scope_filter(shop_domain, application_id)
    doc = store_profile_collection.find_one(filt) or {}
    billing = doc.get("billing")
    now = datetime.now(timezone.utc)

    if not isinstance(billing, dict):
        plan = BILLING_PLANS["free"]
        billing = {
            "plan_id": "free",
            "subscription_id": None,
            "subscription_status": "ACTIVE",
            "is_test": False,
            "current_period_end": (now + timedelta(days=30)).isoformat(),
            "billing_period_start": now.isoformat(),
            "next_reset_at": (now + timedelta(days=30)).isoformat(),
            "credit_allowance": plan["monthly_credits"],
            "credits_remaining": plan["monthly_credits"],
            "last_verified_at": now.isoformat(),
            "processed_credit_requests": [],
            "processed_webhook_ids": [],
        }
        store_profile_collection.update_one(
            filt,
            {
                "$set": {
                    **filt,
                    "billing": billing,
                    "updated_at": now,
                },
                "$setOnInsert": {"created_at": now},
            },
            upsert=True,
        )
    return billing


def renew_credits_if_due(
    shop_domain: str | None,
    application_id: str | None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Reset monthly credits when the current 30-day billing period has elapsed."""
    current_time = now or datetime.now(timezone.utc)
    billing = _ensure_billing_record(shop_domain, application_id)
    next_reset_raw = billing.get("next_reset_at")
    try:
        next_reset = datetime.fromisoformat(str(next_reset_raw).replace("Z", "+00:00"))
    except Exception:
        return billing

    if current_time >= next_reset:
        plan_id = str(billing.get("plan_id") or "free")
        plan = BILLING_PLANS.get(plan_id, BILLING_PLANS["free"])
        new_reset = current_time + timedelta(days=30)
        filt = _scope_filter(shop_domain, application_id)
        store_profile_collection.update_one(
            filt,
            {
                "$set": {
                    "billing.billing_period_start": current_time.isoformat(),
                    "billing.next_reset_at": new_reset.isoformat(),
                    "billing.credit_allowance": plan["monthly_credits"],
                    "billing.credits_remaining": plan["monthly_credits"],
                    "billing.processed_credit_requests": [],
                    "updated_at": current_time,
                }
            },
        )
        billing = _ensure_billing_record(shop_domain, application_id)
    return billing


def sync_verified_subscription(
    *,
    shop_domain: str | None,
    application_id: str | None,
    active_subscriptions: list[dict[str, Any]] | None,
    webhook_event_id: str | None = None,
) -> dict[str, Any]:
    """Synchronize plan and credits strictly from verified Shopify activeSubscriptions."""
    filt = _scope_filter(shop_domain, application_id)
    current = _ensure_billing_record(shop_domain, application_id)

    if webhook_event_id:
        processed_hooks = list(current.get("processed_webhook_ids") or [])
        if webhook_event_id in processed_hooks:
            return get_billing_summary(shop_domain=shop_domain, application_id=application_id)

    plan_id, matched_sub = _match_verified_shopify_plan(active_subscriptions)
    plan = BILLING_PLANS[plan_id]
    now = datetime.now(timezone.utc)

    prev_plan_id = str(current.get("plan_id") or "free")
    prev_sub_id = current.get("subscription_id")
    new_sub_id = matched_sub.get("id") if matched_sub else None
    new_period_end = (
        matched_sub.get("currentPeriodEnd")
        if matched_sub and matched_sub.get("currentPeriodEnd")
        else (now + timedelta(days=30)).isoformat()
    )

    allowance = plan["monthly_credits"]
    if plan_id != prev_plan_id or (new_sub_id and new_sub_id != prev_sub_id):
        remaining = allowance
        period_start = now.isoformat()
    else:
        remaining = min(allowance, max(0, int(current.get("credits_remaining", allowance))))
        period_start = current.get("billing_period_start") or now.isoformat()

    update_fields: dict[str, Any] = {
        "billing.plan_id": plan_id,
        "billing.subscription_id": new_sub_id,
        "billing.subscription_status": str(matched_sub.get("status") or "ACTIVE") if matched_sub else "ACTIVE",
        "billing.is_test": bool(matched_sub.get("test")) if matched_sub else False,
        "billing.current_period_end": new_period_end,
        "billing.billing_period_start": period_start,
        "billing.next_reset_at": new_period_end,
        "billing.credit_allowance": allowance,
        "billing.credits_remaining": remaining,
        "billing.last_verified_at": now.isoformat(),
        "updated_at": now,
    }
    update_doc: dict[str, Any] = {"$set": update_fields}
    if webhook_event_id:
        update_doc["$addToSet"] = {"billing.processed_webhook_ids": str(webhook_event_id)}

    store_profile_collection.update_one(filt, update_doc, upsert=True)
    invalidate_billing_caches(shop_domain=shop_domain, application_id=application_id)
    return get_billing_summary(shop_domain=shop_domain, application_id=application_id)


def consume_credits(
    *,
    shop_domain: str | None,
    application_id: str | None,
    cost: int,
    request_id: str,
) -> dict[str, Any]:
    """Atomically deduct credits for an AI operation with request_id idempotency."""
    if not isinstance(cost, int) or cost <= 0:
        raise ValueError("Credit cost must be a positive integer.")
    clean_req_id = str(request_id or "").strip()
    if not clean_req_id:
        raise ValueError("A unique request_id is required for idempotent credit deduction.")

    billing = renew_credits_if_due(shop_domain, application_id)
    processed = list(billing.get("processed_credit_requests") or [])
    if clean_req_id in processed:
        return get_billing_summary(shop_domain=shop_domain, application_id=application_id)

    filt = _scope_filter(shop_domain, application_id)
    res = store_profile_collection.update_one(
        {
            **filt,
            "billing.credits_remaining": {"$gte": cost},
            "billing.processed_credit_requests": {"$ne": clean_req_id},
        },
        {
            "$inc": {"billing.credits_remaining": -cost},
            "$push": {"billing.processed_credit_requests": clean_req_id},
            "$set": {"updated_at": datetime.now(timezone.utc)},
        },
    )

    if getattr(res, "modified_count", 0) != 1:
        latest = _ensure_billing_record(shop_domain, application_id)
        if clean_req_id in (latest.get("processed_credit_requests") or []):
            return get_billing_summary(shop_domain=shop_domain, application_id=application_id)
        raise InsufficientCreditsError(
            "Insufficient monthly AI credits remaining for this operation."
        )

    invalidate_billing_caches(shop_domain=shop_domain, application_id=application_id)
    return get_billing_summary(shop_domain=shop_domain, application_id=application_id)


def refund_credits(
    *,
    shop_domain: str | None,
    application_id: str | None,
    cost: int,
    request_id: str,
) -> dict[str, Any]:
    """Idempotently refund credits for a failed or cancelled AI operation."""
    if not isinstance(cost, int) or cost <= 0:
        raise ValueError("Refund cost must be a positive integer.")
    clean_req_id = str(request_id or "").strip()
    if not clean_req_id:
        raise ValueError("A unique request_id is required for idempotent credit refund.")

    refund_key = f"refund:{clean_req_id}"
    billing = _ensure_billing_record(shop_domain, application_id)
    processed = list(billing.get("processed_credit_requests") or [])
    if refund_key in processed:
        return get_billing_summary(shop_domain=shop_domain, application_id=application_id)

    plan_id = str(billing.get("plan_id") or "free").lower()
    allowance = int(BILLING_PLANS.get(plan_id, BILLING_PLANS["free"])["monthly_credits"])
    current_rem = int(billing.get("credits_remaining") or 0)
    capped_inc = max(0, min(cost, allowance - current_rem))

    filt = _scope_filter(shop_domain, application_id)
    store_profile_collection.update_one(
        {
            **filt,
            "billing.processed_credit_requests": {"$ne": refund_key},
        },
        {
            "$inc": {"billing.credits_remaining": capped_inc},
            "$push": {"billing.processed_credit_requests": refund_key},
            "$set": {"updated_at": datetime.now(timezone.utc)},
        },
    )
    invalidate_billing_caches(shop_domain=shop_domain, application_id=application_id)
    return get_billing_summary(shop_domain=shop_domain, application_id=application_id)


def get_byok_status(*, shop_domain: str | None, application_id: str | None, plan_id: str) -> dict[str, Any]:
    """Return Pro Gemini BYOK eligibility and masked credential status without exposing keys."""
    eligible = plan_id == "pro"
    app_id = str(application_id or getattr(settings, "DEFAULT_APPLICATION_ID", "default")).strip()
    try:
        import inspect
        from app.services.ai_usage_service import get_provider_status
        from app.services.ai_provider_service import (
            get_merchant_gemini_overview,
            list_merchant_providers,
        )

        sig = inspect.signature(get_provider_status)
        if "shop_domain" in sig.parameters:
            providers = get_provider_status(application_id=app_id, shop_domain=shop_domain)
        else:
            providers = get_provider_status(application_id=app_id)
        gemini = next((p for p in providers if p.get("id") == "gemini"), None) or {}
        configured = gemini.get("credential_source") == "merchant"
        masked = str(gemini.get("masked_key") or "") if configured else ""
        active = bool(eligible and configured and gemini.get("status") == "healthy")
        provider_id = gemini.get("provider_id") if configured else None

        universal_list = []
        try:
            universal = list_merchant_providers(shop_domain=shop_domain, application_id=app_id)
            universal_list = universal.get("providers") or []
        except Exception:
            universal_list = []

        gemini_overview = None
        try:
            gemini_overview = get_merchant_gemini_overview(
                shop_domain=shop_domain,
                application_id=app_id,
            )
        except Exception:
            gemini_overview = None

        if gemini_overview:
            configured = True
            masked = str(gemini_overview.get("masked_key") or "")
            provider_id = gemini_overview.get("provider_id")
            active = bool(eligible and gemini_overview.get("active"))
        elif not configured and universal_list:
            active_prov = (
                next((p for p in universal_list if p.get("is_default") and p.get("enabled")), None)
                or universal_list[0]
            )
            configured = True
            masked = str(active_prov.get("masked_key") or "")
            provider_id = active_prov.get("provider_id")

        return {
            "available": True,
            "eligible": eligible,
            "configured": configured,
            "active": active,
            "provider_id": provider_id,
            "masked_key": masked,
            "provider_count": len(universal_list),
            "setup_route": "/app/billing",
        }
    except Exception as exc:
        logger.warning("BYOK status lookup unavailable: %s", type(exc).__name__)
        return {
            "available": False,
            "eligible": eligible,
            "configured": False,
            "masked_key": "",
            "setup_route": "/app/agent-chat",
        }


def get_billing_summary(*, shop_domain: str | None, application_id: str | None) -> dict[str, Any]:
    """Return verified plan, credit allowance/consumption, and BYOK status."""
    billing = renew_credits_if_due(shop_domain, application_id)
    plan_id = str(billing.get("plan_id") or "free")
    plan = BILLING_PLANS.get(plan_id, BILLING_PLANS["free"])

    allowance = int(billing.get("credit_allowance") or plan["monthly_credits"])
    remaining = max(0, min(allowance, int(billing.get("credits_remaining", allowance))))
    consumed = max(0, allowance - remaining)
    usage_percent = _clamp_usage_percent(allowance, remaining)
    remaining_percent = round((remaining / allowance) * 100.0, 1) if allowance > 0 else 0.0
    low_threshold = float(getattr(settings, "LOW_CREDIT_THRESHOLD_PERCENT", LOW_CREDIT_THRESHOLD_PERCENT))
    if remaining <= 0:
        alert_state = "exhausted"
    elif remaining_percent <= low_threshold:
        alert_state = "low"
    else:
        alert_state = "ok"

    return {
        "plan": {
            **plan,
            "subscription_id": billing.get("subscription_id"),
            "subscription_status": billing.get("subscription_status") or "ACTIVE",
            "is_test": bool(billing.get("is_test")),
            "billing_period_start": billing.get("billing_period_start"),
            "current_period_end": billing.get("current_period_end"),
            "last_verified_at": billing.get("last_verified_at"),
        },
        "credits": {
            "allowance": allowance,
            "consumed": consumed,
            "remaining": remaining,
            "usage_percent": usage_percent,
            "remaining_percent": remaining_percent,
            "low_credit_threshold_percent": low_threshold,
            "alert_state": alert_state,
            "billing_period_start": billing.get("billing_period_start"),
            "next_reset_at": billing.get("next_reset_at"),
            "operation_costs": dict(CREDIT_COSTS),
            "enforcement_active": True,
        },
        "byok": get_byok_status(
            shop_domain=shop_domain,
            application_id=application_id,
            plan_id=plan_id,
        ),
        "plans": list(BILLING_PLANS.values()),
        "last_updated": datetime.now(timezone.utc).isoformat(),
    }


def require_available_credits(
    *,
    shop_domain: str | None,
    application_id: str | None,
    cost: int = 1,
) -> dict[str, Any]:
    """Validate that the store has enough remaining credits before executing an AI operation."""
    billing = renew_credits_if_due(shop_domain, application_id)
    remaining = max(0, int(billing.get("credits_remaining", 0)))
    if remaining < max(1, int(cost)):
        raise InsufficientCreditsError(
            "Your monthly AI credits are exhausted. Upgrade your plan to continue."
        )
    return billing


_FAILURE_CATEGORY_META: dict[str, tuple[str, str]] = {
    "model_not_found": (
        "Model Not Found / Unavailable (404)",
        "Update the configured Gemini model in Agent Chat Provider Settings to an active supported model.",
    ),
    "quota_exhausted": (
        "Provider Quota Exceeded (429)",
        "Wait for provider quota reset, switch models, or configure a Pro BYOK Gemini API key with higher quota.",
    ),
    "quota": (
        "Provider Quota Exceeded (429)",
        "Wait for provider quota reset, switch models, or configure a Pro BYOK Gemini API key with higher quota.",
    ),
    "rate_limited": (
        "Rate Limit Reached (429)",
        "Reduce concurrent AI request volume or retry after a brief cooldown.",
    ),
    "temporarily_unavailable": (
        "Provider Timeout / Temporary Outage (503)",
        "Transient upstream timeout or 503 unavailability. Retry the operation.",
    ),
    "timeout": (
        "Provider Request Timeout",
        "Upstream AI provider timed out. Retry the request or check provider latency.",
    ),
    "auth_error": (
        "Authentication / API Key Error",
        "Verify your AI provider API key in Agent Chat Provider Settings.",
    ),
    "authentication": (
        "Authentication / API Key Error",
        "Verify your AI provider API key in Agent Chat Provider Settings.",
    ),
    "invalid_request": (
        "Invalid Request Payload",
        "Review product fields or prompt instructions and retry.",
    ),
}


def _classify_failure_record(record: dict[str, Any]) -> tuple[str, str, str]:
    raw_cat = str(record.get("error_category") or "").strip().lower()
    if raw_cat == "quota":
        raw_cat = "quota_exhausted"
    raw_msg = str(record.get("error_message") or "").strip()
    if raw_cat in _FAILURE_CATEGORY_META:
        label, action = _FAILURE_CATEGORY_META[raw_cat]
        return raw_cat, label, action
    lower_msg = raw_msg.lower()
    if "404" in lower_msg or "not_found" in lower_msg or "not found" in lower_msg:
        label, action = _FAILURE_CATEGORY_META["model_not_found"]
        return "model_not_found", label, action
    if "429" in lower_msg and ("quota" in lower_msg or "resource_exhausted" in lower_msg):
        label, action = _FAILURE_CATEGORY_META["quota_exhausted"]
        return "quota_exhausted", label, action
    if "429" in lower_msg or "rate limit" in lower_msg or "too many requests" in lower_msg:
        label, action = _FAILURE_CATEGORY_META["rate_limited"]
        return "rate_limited", label, action
    if "timed out" in lower_msg or "timeout" in lower_msg or "503" in lower_msg or "unavailable" in lower_msg:
        label, action = _FAILURE_CATEGORY_META["temporarily_unavailable"]
        return "temporarily_unavailable", label, action
    if "401" in lower_msg or "403" in lower_msg or "api key" in lower_msg or "unauthorized" in lower_msg:
        label, action = _FAILURE_CATEGORY_META["auth_error"]
        return "auth_error", label, action
    if raw_cat:
        return raw_cat, raw_cat.replace("_", " ").title(), "Inspect backend AI request logs for details and retry."
    return "unknown", "Uncategorized Provider Error", "Inspect backend AI request logs for details and retry."


def get_billing_transparency_summary(
    *,
    shop_domain: str | None,
    application_id: str | None,
    range_key: str = "this_period",
    start_date: str | None = None,
    end_date: str | None = None,
    tz_offset_minutes: int | None = None,
    feature: str | None = None,
    search: str | None = None,
    page: int = 1,
    limit: int = 15,
    include_conversations: bool = False,
) -> dict[str, Any]:
    """Return backend-verified credits, token usage, spending breakdown, trends, and history."""
    from app.db.mongodb import ai_usage_collection
    from app.services.ai_provider_service import get_cost_settings
    from app.services.ai_usage_service import resolve_date_range

    norm_shop = normalize_shop_domain(shop_domain) if shop_domain else settings.SHOPIFY_STORE_DOMAIN
    app_id = str(application_id or getattr(settings, "DEFAULT_APPLICATION_ID", "default")).strip()
    is_cacheable_query = (
        not feature
        and not search
        and int(page or 1) == 1
        and int(limit or 15) == 15
        and not include_conversations
    )
    cache_key = (
        "transparency",
        app_id,
        norm_shop,
        f"{range_key}:{start_date or ''}:{end_date or ''}:{tz_offset_minutes if tz_offset_minutes is not None else ''}",
    )
    if is_cacheable_query and _billing_cache_enabled():
        now_mono = time.monotonic()
        with _BILLING_CACHE_LOCK:
            cached = _BILLING_CACHE.get(cache_key)
            if cached and cached[0] > now_mono:
                return cached[1]

    summary = get_billing_summary(shop_domain=shop_domain, application_id=application_id)
    plan = summary["plan"]
    credits = summary["credits"]

    query: dict[str, Any] = {
        "application_id": app_id,
        "shop_domain": norm_shop,
    }

    if range_key == "this_period":
        start_raw = credits.get("billing_period_start")
        if start_raw:
            try:
                start_dt = datetime.fromisoformat(str(start_raw).replace("Z", "+00:00"))
                if start_dt.tzinfo is None:
                    start_dt = start_dt.replace(tzinfo=timezone.utc)
                query["created_at"] = {"$gte": start_dt}
            except Exception:
                pass
    else:
        start_dt, end_dt, _, _ = resolve_date_range(
            range_key,
            start_date=start_date,
            end_date=end_date,
            tz_offset_minutes=tz_offset_minutes,
        )
        if start_dt or end_dt:
            ts_filter: dict[str, Any] = {}
            if start_dt:
                ts_filter["$gte"] = start_dt
            if end_dt:
                ts_filter["$lt"] = end_dt
            query["created_at"] = ts_filter

    try:
        records = list(
            ai_usage_collection.find(
                query,
                {
                    "_id": 1,
                    "request_id": 1,
                    "success": 1,
                    "prompt_tokens": 1,
                    "completion_tokens": 1,
                    "total_tokens": 1,
                    "usage_available": 1,
                    "pricing_available": 1,
                    "total_estimated_cost": 1,
                    "credential_source": 1,
                    "credits_consumed": 1,
                    "feature": 1,
                    "created_at": 1,
                    "provider": 1,
                    "error_category": 1,
                    "error_message": 1,
                },
            )
            .sort("created_at", -1)
            .limit(5000)
        )
    except Exception as exc:
        logger.warning("Could not read AI usage records for billing transparency: %s", type(exc).__name__)
        records = []

    total_input_tokens = 0
    total_output_tokens = 0
    total_tokens = 0
    total_requests = 0
    successful_requests = 0
    failed_requests = 0
    usage_unavailable_count = 0
    successful_without_usage_count = 0
    failed_without_usage_count = 0
    failed_credits_charged = 0

    platform_ai_cost = 0.0
    byok_ai_cost = 0.0
    byok_requests = 0
    byok_tokens = 0
    byok_credits_consumed = 0
    platform_requests = 0
    platform_tokens = 0
    platform_credits_consumed = 0
    total_recorded_credits = 0
    pricing_available_any = False

    by_feature: dict[str, dict[str, Any]] = {}
    failure_buckets: dict[str, dict[str, Any]] = {}
    daily_trends: dict[str, dict[str, Any]] = {}
    filtered_history: list[dict[str, Any]] = []

    feat_filter = str(feature or "").strip().lower()
    search_term = str(search or "").strip().lower()

    for r in records:
        total_requests += 1
        ok = bool(r.get("success", True))
        if ok:
            successful_requests += 1
        else:
            failed_requests += 1

        p_tok = r.get("prompt_tokens")
        c_tok = r.get("completion_tokens")
        t_tok = r.get("total_tokens")
        has_usage = bool(r.get("usage_available", p_tok is not None or c_tok is not None or t_tok is not None))
        if has_usage:
            in_val = int(p_tok or 0)
            out_val = int(c_tok or 0)
            tot_val = int(t_tok if t_tok is not None else (in_val + out_val))
            total_input_tokens += in_val
            total_output_tokens += out_val
            total_tokens += tot_val
        else:
            in_val = 0
            out_val = 0
            tot_val = 0
            usage_unavailable_count += 1
            if ok:
                successful_without_usage_count += 1
            else:
                failed_without_usage_count += 1

        has_pricing = bool(r.get("pricing_available", False)) and r.get("total_estimated_cost") is not None
        est_cost = float(r.get("total_estimated_cost") or 0.0) if has_pricing else 0.0
        if has_pricing:
            pricing_available_any = True

        cred_src = str(r.get("credential_source") or "platform").lower()
        if cred_src == "merchant":
            byok_requests += 1
            byok_tokens += tot_val
            byok_ai_cost += est_cost
        else:
            platform_requests += 1
            platform_tokens += tot_val
            platform_ai_cost += est_cost

        rec_credits = int(r.get("credits_consumed") or 0)
        total_recorded_credits += rec_credits
        if not ok:
            failed_credits_charged += rec_credits
            cat_key, cat_label, rec_action = _classify_failure_record(r)
            if cat_key not in failure_buckets:
                failure_buckets[cat_key] = {
                    "category": cat_key,
                    "label": cat_label,
                    "failed_requests": 0,
                    "credits_charged": 0,
                    "recommended_action": rec_action,
                    "sample_error": str(r.get("error_message") or "")[:180] or None,
                }
            failure_buckets[cat_key]["failed_requests"] += 1
            failure_buckets[cat_key]["credits_charged"] += rec_credits

        if cred_src == "merchant":
            byok_credits_consumed += rec_credits
        else:
            platform_credits_consumed += rec_credits

        feat_name = str(r.get("feature") or "Other").strip() or "Other"
        if feat_name not in by_feature:
            by_feature[feat_name] = {
                "feature": feat_name,
                "requests": 0,
                "successful_requests": 0,
                "failed_requests": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
                "credits_consumed": 0,
                "estimated_cost_usd": 0.0,
                "pricing_available": False,
                "usage_available": False,
            }
        f_bucket = by_feature[feat_name]
        f_bucket["requests"] += 1
        if ok:
            f_bucket["successful_requests"] += 1
        else:
            f_bucket["failed_requests"] += 1
        if has_usage:
            f_bucket["usage_available"] = True
            f_bucket["input_tokens"] += in_val
            f_bucket["output_tokens"] += out_val
            f_bucket["total_tokens"] += tot_val
        f_bucket["credits_consumed"] += rec_credits
        if has_pricing:
            f_bucket["pricing_available"] = True
            f_bucket["estimated_cost_usd"] += est_cost

        ts = r.get("created_at")
        day_key = ts.strftime("%Y-%m-%d") if isinstance(ts, datetime) else str(ts or "")[:10]
        if day_key:
            if day_key not in daily_trends:
                daily_trends[day_key] = {
                    "date": day_key,
                    "requests": 0,
                    "total_tokens": 0,
                    "credits_consumed": 0,
                    "estimated_cost_usd": 0.0,
                }
            dt_bucket = daily_trends[day_key]
            dt_bucket["requests"] += 1
            dt_bucket["total_tokens"] += tot_val
            dt_bucket["credits_consumed"] += rec_credits
            dt_bucket["estimated_cost_usd"] += est_cost

        # Filter for usage history table
        if feat_filter and feat_filter != "all" and feat_name.lower() != feat_filter:
            continue
        provider_name = str(r.get("provider") or "unknown")
        if search_term and search_term not in feat_name.lower() and search_term not in provider_name.lower():
            continue

        filtered_history.append({
            "id": str(r.get("_id") or r.get("request_id") or ""),
            "timestamp": ts.isoformat() if isinstance(ts, datetime) else str(ts or ""),
            "feature": feat_name,
            "provider": provider_name,
            "credential_source": cred_src,
            "input_tokens": in_val if has_usage else None,
            "output_tokens": out_val if has_usage else None,
            "total_tokens": tot_val if has_usage else None,
            "usage_available": has_usage,
            "credits_consumed": rec_credits if r.get("credits_consumed") is not None else None,
            "estimated_cost_usd": round(est_cost, 6) if has_pricing else None,
            "pricing_available": has_pricing,
            "status": "success" if ok else "failed",
        })

    feature_rows = sorted(
        [
            {
                **v,
                "estimated_cost_usd": round(v["estimated_cost_usd"], 6) if v["pricing_available"] else None,
            }
            for v in by_feature.values()
        ],
        key=lambda x: (x["credits_consumed"], x["total_tokens"], x["requests"]),
        reverse=True,
    )

    credit_den = total_recorded_credits if total_recorded_credits > 0 else total_requests
    most_expensive = []
    for row in feature_rows:
        num = row["credits_consumed"] if total_recorded_credits > 0 else row["requests"]
        share = round((num / credit_den) * 100.0, 1) if credit_den > 0 else 0.0
        most_expensive.append({
            "feature": row["feature"],
            "credits_consumed": row["credits_consumed"],
            "requests": row["requests"],
            "share_percent": share,
        })

    try:
        cost_settings = get_cost_settings(shop_domain=shop_domain, application_id=application_id)
    except Exception:
        cost_settings = {}
    purchased_amount = cost_settings.get("purchase_amount")

    avg_credits_per_op = (
        (total_recorded_credits / total_requests)
        if (total_requests >= 3 and total_recorded_credits > 0)
        else None
    )
    est_remaining_ops = (
        int(credits["remaining"] // avg_credits_per_op)
        if avg_credits_per_op and avg_credits_per_op > 0
        else None
    )

    safe_limit = max(1, min(int(limit or 15), 100))
    safe_page = max(1, int(page or 1))
    total_hist = len(filtered_history)
    total_pages = max(1, (total_hist + safe_limit - 1) // safe_limit)
    start_idx = (safe_page - 1) * safe_limit

    from app.services.billing_finops import compute_finops_intelligence

    failure_rows = sorted(
        [
            {
                **b,
                "percentage": round((b["failed_requests"] / failed_requests) * 100.0, 1) if failed_requests > 0 else 0.0,
            }
            for b in failure_buckets.values()
        ],
        key=lambda x: x["failed_requests"],
        reverse=True,
    )

    finops_payload = compute_finops_intelligence(
        summary=summary,
        records=records,
        by_feature=feature_rows,
        total_requests=total_requests,
        successful_requests=successful_requests,
        failed_requests=failed_requests,
        usage_unavailable_count=usage_unavailable_count,
        successful_without_usage_count=successful_without_usage_count,
        failed_without_usage_count=failed_without_usage_count,
        failed_credits_charged=failed_credits_charged,
    )

    result_payload = {
        **summary,
        "range": range_key,
        "credit_summary": {
            "monthly_allowance": int(credits.get("allowance") or 0),
            "consumed": int(credits.get("consumed") or 0),
            "remaining": int(credits.get("remaining") or 0),
        },
        "credit_reconciliation": {
            "ledger_allowance": int(credits.get("allowance") or 0),
            "ledger_consumed": int(credits.get("consumed") or 0),
            "ledger_remaining": int(credits.get("remaining") or 0),
            "recorded_usage_credits": total_recorded_credits,
            "failed_credits_charged": failed_credits_charged,
            "successful_without_usage_count": successful_without_usage_count,
            "failed_without_usage_count": failed_without_usage_count,
        },
        "provider_breakdown": {
            "platform_managed": {
                "requests": platform_requests,
                "credits_consumed": platform_credits_consumed,
                "pricing_available": pricing_available_any,
                "estimated_provider_cost": round(platform_ai_cost, 6) if pricing_available_any else None,
            },
            "merchant_byok": {
                "requests": byok_requests,
                "credits_consumed": byok_credits_consumed,
                "provider_cost_billed_by_productrank": 0,
                "pricing_available": bool(pricing_available_any and byok_requests > 0),
                "merchant_provider_cost": round(byok_ai_cost, 6) if (pricing_available_any and byok_requests > 0) else None,
            },
        },
        "failure_analysis": {
            "total_requests": total_requests,
            "successful_requests": successful_requests,
            "failed_requests": failed_requests,
            "failure_rate_percent": round((failed_requests / total_requests) * 100.0, 1) if total_requests > 0 else 0.0,
            "success_rate_percent": round((successful_requests / total_requests) * 100.0, 1) if total_requests > 0 else 0.0,
            "failed_credits_charged": failed_credits_charged,
            "categories": failure_rows,
        },
        "finops": finops_payload,
        "token_consumption": {
            "total_input_tokens": total_input_tokens,
            "total_output_tokens": total_output_tokens,
            "total_tokens": total_tokens,
            "total_requests": total_requests,
            "successful_requests": successful_requests,
            "failed_requests": failed_requests,
            "usage_unavailable_count": usage_unavailable_count,
            "successful_without_usage_count": successful_without_usage_count,
            "failed_without_usage_count": failed_without_usage_count,
            "by_feature": feature_rows,
        },
        "spending_breakdown": {
            "currency": "USD",
            "subscription_price_usd": float(plan.get("monthly_price_usd") or 0.0),
            "platform_ai_cost_usd": round(platform_ai_cost, 6) if pricing_available_any else None,
            "byok_ai_cost_usd": round(byok_ai_cost, 6) if (pricing_available_any and byok_requests > 0) else None,
            "total_estimated_ai_cost_usd": round(platform_ai_cost + byok_ai_cost, 6) if pricing_available_any else None,
            "pricing_available": pricing_available_any,
            "platform_requests": platform_requests,
            "platform_tokens": platform_tokens,
            "byok_requests": byok_requests,
            "byok_tokens": byok_tokens,
            "purchased_api_credits": float(purchased_amount) if purchased_amount is not None else None,
            "by_feature": feature_rows,
        },
        "most_expensive_features": most_expensive,
        "usage_trends": sorted(
            [
                {**t, "estimated_cost_usd": round(t["estimated_cost_usd"], 6)}
                for t in daily_trends.values()
            ],
            key=lambda x: x["date"],
        )[-31:],
        "estimated_remaining_operations": est_remaining_ops,
        "usage_history": {
            "items": filtered_history[start_idx : start_idx + safe_limit],
            "total": total_hist,
            "page": safe_page,
            "limit": safe_limit,
            "total_pages": total_pages,
            "available_features": sorted(by_feature.keys()),
        },
        "conversation_usage": (
            get_conversation_usage_summary(
                shop_domain=shop_domain,
                application_id=application_id,
                records=records,
            )
            if include_conversations
            else None
        ),
    }
    if is_cacheable_query and _billing_cache_enabled():
        with _BILLING_CACHE_LOCK:
            _BILLING_CACHE[cache_key] = (
                time.monotonic() + _BILLING_CACHE_TTL_SECONDS,
                result_payload,
            )
    return result_payload


def get_conversation_usage_summary(
    *,
    shop_domain: str | None,
    application_id: str | None,
    records: list[dict[str, Any]] | None = None,
    limit: int = 25,
) -> dict[str, Any]:
    """Aggregate live AI Agent conversation usage without exposing private transcripts."""
    from app.db.mongodb import ai_usage_collection
    from app.repositories.workflow_state import conversation_collection, message_collection

    norm_shop = normalize_shop_domain(shop_domain) if shop_domain else settings.SHOPIFY_STORE_DOMAIN
    app_id = str(application_id or getattr(settings, "DEFAULT_APPLICATION_ID", "default")).strip()
    use_cache = records is None and int(limit or 25) == 25 and _billing_cache_enabled()
    cache_key = ("conversations", app_id, norm_shop)
    if use_cache:
        now_mono = time.monotonic()
        with _BILLING_CACHE_LOCK:
            cached = _BILLING_CACHE.get(cache_key)
            if cached and cached[0] > now_mono:
                return cached[1]

    conv_query = {"store": norm_shop, "application_id": app_id}
    try:
        convs = list(
            conversation_collection.find(conv_query)
            .sort([("updated_at", -1), ("_id", -1)])
            .limit(max(1, min(int(limit or 25), 100)))
        )
    except Exception:
        convs = []

    if records is None:
        try:
            records = list(
                ai_usage_collection.find(
                    {"application_id": app_id, "shop_domain": norm_shop}
                )
                .sort("created_at", -1)
                .limit(5000)
            )
        except Exception:
            records = []

    usage_by_cid: dict[str, list[dict[str, Any]]] = {}
    for r in records:
        cid = str(r.get("conversation_id") or "").strip()
        if cid:
            usage_by_cid.setdefault(cid, []).append(r)

    all_cids = list(
        dict.fromkeys(
            [str(c.get("_id")) for c in convs if c.get("_id")] + list(usage_by_cid.keys())
        )
    )[: max(1, min(int(limit or 25), 100))]

    msg_counts: dict[str, dict[str, int]] = {}
    if all_cids:
        try:
            msgs = list(
                message_collection.find(
                    {"conversation_id": {"$in": all_cids}, "store": norm_shop},
                    {"conversation_id": 1, "role": 1, "created_at": 1},
                ).limit(5000)
            )
            for m in msgs:
                cid = str(m.get("conversation_id") or "")
                role = str(m.get("role") or "").lower()
                bucket = msg_counts.setdefault(cid, {"merchant": 0, "agent": 0})
                if role == "merchant":
                    bucket["merchant"] += 1
                elif role == "agent":
                    bucket["agent"] += 1
        except Exception:
            pass

    now = datetime.now(timezone.utc)
    active_cutoff = now - timedelta(hours=24)

    conv_by_id = {str(c.get("_id")): c for c in convs if c.get("_id")}

    total_merchant_msgs = 0
    total_ai_responses = 0
    total_input_tokens = 0
    total_output_tokens = 0
    total_tokens = 0
    total_credits = 0
    platform_cost = 0.0
    byok_cost = 0.0
    pricing_any = False
    any_usage_available = False
    successful_ai = 0
    failed_ai = 0
    active_count = 0

    rows: list[dict[str, Any]] = []
    for cid in all_cids:
        c_doc = conv_by_id.get(cid) or {}
        c_recs = usage_by_cid.get(cid) or []
        m_cnt = msg_counts.get(cid, {"merchant": 0, "agent": 0})

        in_tok = 0
        out_tok = 0
        tot_tok = 0
        has_usage = False
        creds = 0
        cost = 0.0
        has_price = False
        ok_cnt = 0
        fail_cnt = 0
        latest_prov = None
        latest_model = None
        latest_ts = c_doc.get("updated_at") or c_doc.get("created_at")
        started_ts = c_doc.get("created_at")

        for r in c_recs:
            ok = bool(r.get("success", True))
            if ok:
                ok_cnt += 1
                successful_ai += 1
            else:
                fail_cnt += 1
                failed_ai += 1

            p_tok = r.get("prompt_tokens")
            c_tok = r.get("completion_tokens")
            t_tok = r.get("total_tokens")
            if r.get("usage_available", p_tok is not None or c_tok is not None or t_tok is not None):
                has_usage = True
                any_usage_available = True
                iv = int(p_tok or 0)
                ov = int(c_tok or 0)
                tv = int(t_tok if t_tok is not None else (iv + ov))
                in_tok += iv
                out_tok += ov
                tot_tok += tv

            rc = int(r.get("credits_consumed") or 0)
            creds += rc
            if r.get("pricing_available") and r.get("total_estimated_cost") is not None:
                has_price = True
                pricing_any = True
                ec = float(r.get("total_estimated_cost") or 0.0)
                cost += ec
                if str(r.get("credential_source") or "platform").lower() == "merchant":
                    byok_cost += ec
                else:
                    platform_cost += ec

            if not latest_prov:
                latest_prov = r.get("provider")
            if not latest_model:
                latest_model = r.get("actual_model") or r.get("model")

            r_ts = r.get("created_at")
            if isinstance(r_ts, datetime):
                r_dt = r_ts if r_ts.tzinfo else r_ts.replace(tzinfo=timezone.utc)
                if latest_ts is None or (isinstance(latest_ts, datetime) and r_dt > (latest_ts if latest_ts.tzinfo else latest_ts.replace(tzinfo=timezone.utc))):
                    latest_ts = r_dt
                if started_ts is None or (isinstance(started_ts, datetime) and r_dt < (started_ts if started_ts.tzinfo else started_ts.replace(tzinfo=timezone.utc))):
                    started_ts = r_dt

        merchant_msgs = m_cnt["merchant"]
        ai_resps = m_cnt["agent"] if m_cnt["agent"] > 0 else len(c_recs)
        total_merchant_msgs += merchant_msgs
        total_ai_responses += ai_resps
        total_input_tokens += in_tok
        total_output_tokens += out_tok
        total_tokens += tot_tok
        total_credits += creds

        is_recent = False
        if isinstance(latest_ts, datetime):
            cmp_dt = latest_ts if latest_ts.tzinfo else latest_ts.replace(tzinfo=timezone.utc)
            is_recent = cmp_dt >= active_cutoff

        if fail_cnt > 0 and ok_cnt == 0:
            status = "Failed"
        elif is_recent:
            status = "Active"
            active_count += 1
        else:
            status = "Completed"

        rows.append({
            "conversation_id": cid,
            "started_at": started_ts.isoformat() if isinstance(started_ts, datetime) else str(started_ts or ""),
            "last_activity": latest_ts.isoformat() if isinstance(latest_ts, datetime) else str(latest_ts or ""),
            "merchant_messages": merchant_msgs,
            "ai_responses": ai_resps,
            "input_tokens": in_tok if has_usage else None,
            "output_tokens": out_tok if has_usage else None,
            "total_tokens": tot_tok if has_usage else None,
            "usage_available": has_usage,
            "credits_consumed": creds,
            "provider": latest_prov or "—",
            "model": latest_model or "Model information unavailable.",
            "estimated_cost_usd": round(cost, 6) if has_price else None,
            "pricing_available": has_price,
            "successful_requests": ok_cnt,
            "failed_requests": fail_cnt,
            "status": status,
        })

    payload = {
        "summary": {
            "total_conversations": len(rows),
            "active_conversations": active_count,
            "total_merchant_messages": total_merchant_msgs,
            "total_ai_responses": total_ai_responses,
            "total_input_tokens": total_input_tokens if any_usage_available else None,
            "total_output_tokens": total_output_tokens if any_usage_available else None,
            "total_tokens": total_tokens if any_usage_available else None,
            "usage_available": any_usage_available,
            "total_credits_consumed": total_credits,
            "estimated_ai_cost_usd": round(platform_cost + byok_cost, 6) if pricing_any else None,
            "platform_ai_cost_usd": round(platform_cost, 6) if pricing_any else None,
            "byok_ai_cost_usd": round(byok_cost, 6) if (pricing_any and byok_cost > 0) else None,
            "pricing_available": pricing_any,
            "successful_ai_responses": successful_ai,
            "failed_ai_responses": failed_ai,
        },
        "conversations": rows,
    }
    if use_cache:
        with _BILLING_CACHE_LOCK:
            _BILLING_CACHE[cache_key] = (
                time.monotonic() + _BILLING_CACHE_TTL_SECONDS,
                payload,
            )
    return payload
