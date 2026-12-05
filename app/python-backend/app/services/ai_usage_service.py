"""
AI Credentials and Usage Management Service.

Responsibilities:
- Per-store and per-merchant token and request usage tracking.
- Separate local Ollama tracking from cloud API usage.
- Cost estimation based on provider pricing tiers.
- Provider health, connection status, and error history reporting.
- Secure merchant-owned credential storage and masked key presentation.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
import logging
from typing import Any

from app.agent.ai_providers.provider_manager import get_provider_manager
from app.agent.ai_providers.universal_adapters import (
    calculate_usage_cost,
    sanitize_error_message,
)
from app.core.config import settings
from app.db.mongodb import ai_credentials_collection, ai_usage_collection
from app.schemas.shopify_connection import normalize_shop_domain

logger = logging.getLogger(__name__)

_ai_usage_ctx: ContextVar[dict[str, Any] | None] = ContextVar("ai_usage_ctx", default=None)


def get_ai_usage_context() -> dict[str, Any]:
    """Return the active request-scoped AI usage metadata (store, feature, conversation)."""
    return dict(_ai_usage_ctx.get() or {})


@contextmanager
def ai_usage_scope(**kwargs: Any):
    """Scoped context manager that merges merchant/feature metadata for nested AI calls."""
    current = get_ai_usage_context()
    merged = dict(current)
    for k, v in kwargs.items():
        if v is not None:
            merged[k] = v
    token = _ai_usage_ctx.set(merged)
    try:
        yield merged
    finally:
        _ai_usage_ctx.reset(token)

# Standard public API pricing estimates (USD per 1M tokens)
PROVIDER_COST_PER_1M = {
    "gemini": 0.20,
    "groq": 0.15,
    "grok": 2.00,
    "ollama": 0.00,  # Local Ollama is always free
}


def mask_key(key: str | None) -> str:
    """Mask API keys for safe UI display (e.g. AIza...4a2b)."""
    if not key or not isinstance(key, str):
        return ""
    stripped = key.strip()
    if len(stripped) <= 8:
        return "••••••••"
    return f"{stripped[:4]}...{stripped[-4:]}"


def estimate_tokens(text: str | None) -> int:
    """Rough estimation of tokens based on character count (~4 chars per token)."""
    if not text:
        return 0
    return max(1, len(str(text)) // 4)


def record_ai_usage(
    *,
    application_id: str | None = None,
    shop_domain: str | None = None,
    conversation_id: str | None = None,
    message_id: str | None = None,
    provider: str,
    provider_id: str | None = None,
    model: str | None = "default",
    feature: str | None = None,
    sub_feature: str | None = None,
    request_id: str | None = None,
    prompt: str | None = None,
    completion: str | None = None,
    prompt_tokens: int | None = None,
    completion_tokens: int | None = None,
    total_tokens: int | None = None,
    cached_input_tokens: int | None = None,
    latency_ms: int = 0,
    success: bool = True,
    error_category: str | None = None,
    error_message: str | None = None,
    rate_limited: bool = False,
    credential_source: str = "platform",
    credits_consumed: int | None = None,
    billing_period_start: str | None = None,
    usage_source: str | None = None,
    fallback_used: bool = False,
    fallback_from_provider_id: str | None = None,
    fallback_reason: str | None = None,
) -> dict[str, Any]:
    """Record an AI provider interaction in MongoDB without fabricating unavailable metrics."""
    ctx = get_ai_usage_context()
    p_lower = str(provider).lower()
    is_local = p_lower == "ollama"
    app_id = application_id or ctx.get("application_id") or getattr(settings, "DEFAULT_APPLICATION_ID", "default")
    resolved_shop = shop_domain or ctx.get("shop_domain")
    resolved_conv_id = conversation_id or ctx.get("conversation_id")
    resolved_msg_id = message_id or ctx.get("message_id")
    resolved_feature = str(feature or ctx.get("feature") or "Agent Chat").strip() or "Agent Chat"
    resolved_sub_feature = sub_feature or ctx.get("sub_feature")

    normalized_store = None
    if resolved_shop:
        try:
            normalized_store = normalize_shop_domain(resolved_shop)
        except Exception:
            normalized_store = str(resolved_shop).strip().lower()
    store_key = normalized_store or getattr(settings, "SHOPIFY_STORE_DOMAIN", "global")

    if request_id:
        try:
            existing = ai_usage_collection.find_one(
                {
                    "application_id": app_id,
                    "shop_domain": store_key,
                    "request_id": str(request_id),
                }
            )
            if existing:
                return existing
        except Exception:
            pass

    usage_available = True
    resolved_usage_source = usage_source
    if prompt_tokens is not None or completion_tokens is not None:
        p_tokens = int(prompt_tokens) if prompt_tokens is not None else 0
        c_tokens = int(completion_tokens) if completion_tokens is not None else 0
        resolved_usage_source = resolved_usage_source or "provider_metadata"
    elif prompt or completion:
        p_tokens = estimate_tokens(prompt)
        c_tokens = estimate_tokens(completion)
        resolved_usage_source = resolved_usage_source or "estimated"
    else:
        p_tokens = None
        c_tokens = None
        usage_available = False
        resolved_usage_source = "unavailable"

    if not success and not usage_available:
        resolved_total_tokens = None
    elif total_tokens is not None:
        resolved_total_tokens = int(total_tokens)
        usage_available = True
        resolved_usage_source = resolved_usage_source or "provider_metadata"
    elif p_tokens is not None or c_tokens is not None:
        resolved_total_tokens = (p_tokens or 0) + (c_tokens or 0)
    else:
        resolved_total_tokens = None

    actual_model = str(model).strip() if model and str(model).strip() not in {"", "default"} else None
    if is_local:
        cost_info = {
            "pricing_available": True,
            "input_cost": 0.0,
            "output_cost": 0.0,
            "cached_cost": 0.0,
            "total_estimated_cost": 0.0,
            "currency": "USD",
        }
    elif actual_model and usage_available and (success or resolved_total_tokens):
        cost_info = calculate_usage_cost(
            model=actual_model,
            input_tokens=p_tokens,
            output_tokens=c_tokens,
            cached_input_tokens=cached_input_tokens,
        )
    else:
        cost_info = {
            "pricing_available": False,
            "input_cost": None,
            "output_cost": None,
            "cached_cost": None,
            "total_estimated_cost": None,
            "currency": "USD",
        }

    legacy_cost = cost_info["total_estimated_cost"] if cost_info["total_estimated_cost"] is not None else 0.0

    record = {
        "application_id": app_id,
        "shop_domain": store_key,
        "conversation_id": resolved_conv_id,
        "message_id": resolved_msg_id,
        "request_id": str(request_id) if request_id else None,
        "feature": resolved_feature,
        "sub_feature": resolved_sub_feature,
        "provider": p_lower,
        "provider_id": provider_id,
        "model": actual_model or "Model information unavailable.",
        "actual_model": actual_model,
        "is_local": is_local,
        "credential_source": credential_source,
        "prompt_tokens": p_tokens,
        "completion_tokens": c_tokens,
        "cached_input_tokens": int(cached_input_tokens) if cached_input_tokens is not None else None,
        "total_tokens": resolved_total_tokens,
        "usage_available": usage_available,
        "usage_source": resolved_usage_source,
        "input_cost": cost_info["input_cost"],
        "output_cost": cost_info["output_cost"],
        "cached_cost": cost_info["cached_cost"],
        "total_estimated_cost": cost_info["total_estimated_cost"],
        "pricing_available": bool(cost_info["pricing_available"]),
        "currency": cost_info["currency"],
        "estimated_cost_usd": round(float(legacy_cost), 6),
        "latency_ms": int(latency_ms or 0),
        "success": bool(success),
        "request_status": "success" if success else "failed",
        "error_category": error_category,
        "error_message": sanitize_error_message(error_message) if error_message else None,
        "rate_limited": bool(rate_limited),
        "credits_consumed": int(credits_consumed) if credits_consumed is not None else None,
        "billing_period_start": billing_period_start,
        "fallback_used": bool(fallback_used),
        "fallback_from_provider_id": fallback_from_provider_id,
        "fallback_reason": fallback_reason,
        "created_at": datetime.now(timezone.utc),
    }

    try:
        ai_usage_collection.insert_one(record)
        from app.services.billing_service import invalidate_billing_caches
        invalidate_billing_caches(shop_domain=store_key, application_id=app_id)
    except Exception as exc:
        logger.warning(f"Could not record AI usage: {exc}")

    return record


def get_ai_usage_summary(
    application_id: str | None = None,
    shop_domain: str | None = None,
) -> dict[str, Any]:
    """Compute aggregate AI usage metrics broken down by provider, store, and cloud vs local."""
    query = {}
    if application_id:
        query["application_id"] = application_id
    if shop_domain:
        try:
            query["shop_domain"] = normalize_shop_domain(shop_domain)
        except Exception:
            query["shop_domain"] = str(shop_domain).strip().lower()

    total_requests = 0
    cloud_requests = 0
    local_requests = 0
    total_tokens = 0
    cloud_tokens = 0
    local_tokens = 0
    total_cost = 0.0

    by_provider: dict[str, dict[str, Any]] = {}
    by_store: dict[str, dict[str, Any]] = {}

    try:
        records = list(ai_usage_collection.find(query).sort("created_at", -1).limit(5000))
    except Exception as exc:
        logger.warning(f"Could not read AI usage records: {exc}")
        records = []

    for r in records:
        total_requests += 1
        t_tokens = r.get("total_tokens") or 0
        total_tokens += t_tokens
        cost = r.get("estimated_cost_usd") or 0.0
        total_cost += cost

        p = r.get("provider", "unknown")
        store = r.get("shop_domain", "unknown")
        is_local = r.get("is_local", False)

        if is_local:
            local_requests += 1
            local_tokens += t_tokens
        else:
            cloud_requests += 1
            cloud_tokens += t_tokens

        # By provider aggregation
        if p not in by_provider:
            by_provider[p] = {
                "requests": 0,
                "tokens": 0,
                "cost_usd": 0.0,
                "is_local": is_local,
            }
        by_provider[p]["requests"] += 1
        by_provider[p]["tokens"] += t_tokens
        by_provider[p]["cost_usd"] += cost

        # By store aggregation
        if store not in by_store:
            by_store[store] = {
                "requests": 0,
                "tokens": 0,
                "cost_usd": 0.0,
            }
        by_store[store]["requests"] += 1
        by_store[store]["tokens"] += t_tokens
        by_store[store]["cost_usd"] += cost

    # Round costs
    total_cost = round(total_cost, 4)
    for p_info in by_provider.values():
        p_info["cost_usd"] = round(p_info["cost_usd"], 4)
    for s_info in by_store.values():
        s_info["cost_usd"] = round(s_info["cost_usd"], 4)

    return {
        "total_requests": total_requests,
        "cloud_requests": cloud_requests,
        "local_requests": local_requests,
        "total_tokens": resolved_total_tokens,
        "cloud_tokens": cloud_tokens,
        "local_tokens": local_tokens,
        "estimated_cost_usd": total_cost,
        "by_provider": by_provider,
        "by_store": by_store,
    }


def get_provider_status(
    application_id: str | None = None,
    shop_domain: str | None = None,
) -> list[dict[str, Any]]:
    """Return health, configuration, and credentials status for all supported AI providers."""
    manager = get_provider_manager()
    health = manager.health
    config = manager.config

    app_id = str(application_id or getattr(settings, "DEFAULT_APPLICATION_ID", "default")).strip()
    norm_shop = None
    if shop_domain:
        try:
            norm_shop = normalize_shop_domain(shop_domain)
        except Exception:
            norm_shop = str(shop_domain).strip().lower()
    merchant_scope = f"merchant:{app_id}:{norm_shop}" if norm_shop else None

    universal_gemini = None
    if norm_shop:
        try:
            from app.services.ai_provider_service import get_merchant_gemini_overview
            universal_gemini = get_merchant_gemini_overview(
                shop_domain=norm_shop,
                application_id=app_id,
            )
        except Exception:
            universal_gemini = None

    # Read legacy merchant-owned credentials only when universal BYOK is absent
    merchant_creds = {}
    if application_id and not universal_gemini:
        try:
            query = {"application_id": app_id}
            if norm_shop:
                query["shop_domain"] = norm_shop
            record = ai_credentials_collection.find_one(query)
            if record:
                merchant_creds = record.get("credentials") or {}
        except Exception:
            merchant_creds = {}

    providers_info = []

    # 1. Gemini (Cloud)
    has_universal_gemini = bool(universal_gemini)
    has_legacy_gemini = bool(merchant_creds.get("gemini_key"))
    has_merchant_gemini = (
        bool(universal_gemini.get("active"))
        if has_universal_gemini
        else has_legacy_gemini
    )
    has_platform_gemini = bool(config.gemini_keys)
    gemini_scope = merchant_scope if (has_merchant_gemini and merchant_scope) else "platform"
    gemini_healthy = health.provider_available("gemini", scope=gemini_scope)

    if has_universal_gemini:
        u_status = str(universal_gemini.get("last_verification_status") or "").lower()
        if not universal_gemini.get("enabled", True):
            gemini_status_label = "disabled"
        elif u_status != "success":
            gemini_status_label = "unverified"
        elif not universal_gemini.get("eligible", False):
            gemini_status_label = "plan_required"
        elif not gemini_healthy:
            gemini_status_label = "cooldown"
        else:
            gemini_status_label = "healthy"
        gemini_models = list(universal_gemini.get("available_models") or []) or (
            [universal_gemini["detected_model"]]
            if universal_gemini.get("detected_model")
            else (list(config.gemini_models) or ["gemini-3.5-flash-lite"])
        )
        providers_info.append({
            "id": "gemini",
            "provider_id": universal_gemini.get("provider_id"),
            "name": "Google Gemini",
            "type": "cloud",
            "status": gemini_status_label,
            "is_configured": True,
            "enabled": bool(universal_gemini.get("enabled", True)),
            "verification_status": universal_gemini.get("last_verification_status") or "untested",
            "detected_model": universal_gemini.get("detected_model"),
            "credential_source": "merchant" if universal_gemini.get("active") else ("platform" if has_platform_gemini else "merchant"),
            "masked_key": universal_gemini.get("masked_key") or "",
            "models": gemini_models,
            "supports_grounded_research": True,
        })
    else:
        providers_info.append({
            "id": "gemini",
            "name": "Google Gemini",
            "type": "cloud",
            "status": "healthy" if (has_merchant_gemini or has_platform_gemini) and gemini_healthy else ("cooldown" if not gemini_healthy else "unconfigured"),
            "is_configured": has_merchant_gemini or has_platform_gemini,
            "credential_source": "merchant" if has_merchant_gemini else ("platform" if has_platform_gemini else "none"),
            "masked_key": mask_key(merchant_creds.get("gemini_key")) if has_merchant_gemini else (mask_key(config.gemini_keys[0]) if has_platform_gemini else ""),
            "models": list(config.gemini_models) or ["gemini-3.5-flash-lite"],
            "supports_grounded_research": True,
        })

    # 2. Groq (Cloud Fast Fallback)
    has_merchant_groq = bool(merchant_creds.get("groq_key"))
    has_platform_groq = bool(config.groq_keys)
    groq_healthy = health.provider_available("groq")
    providers_info.append({
        "id": "groq",
        "name": "Groq LPU",
        "type": "cloud",
        "status": "healthy" if (has_merchant_groq or has_platform_groq) and groq_healthy else ("cooldown" if not groq_healthy else "unconfigured"),
        "is_configured": has_merchant_groq or has_platform_groq,
        "credential_source": "merchant" if has_merchant_groq else ("platform" if has_platform_groq else "none"),
        "masked_key": mask_key(merchant_creds.get("groq_key")) if has_merchant_groq else (mask_key(config.groq_keys[0]) if has_platform_groq else ""),
        "models": list(config.groq_models) or ["llama-3.3-70b-versatile"],
        "supports_grounded_research": False,
    })

    # 3. Ollama (Local LLM)
    ollama_healthy = health.provider_available("ollama")
    has_ollama_models = bool(config.ollama_models)
    providers_info.append({
        "id": "ollama",
        "name": "Ollama (Local)",
        "type": "local",
        "status": "healthy" if ollama_healthy and has_ollama_models else "standby",
        "is_configured": True,
        "credential_source": "local",
        "base_url": config.ollama_base_url,
        "models": list(config.ollama_models) or ["llama3.2:latest"],
        "cost": "Free (Local hardware)",
        "supports_grounded_research": False,
    })

    # 4. Grok / xAI (Cloud Fallback)
    has_merchant_grok = bool(merchant_creds.get("grok_key"))
    has_platform_grok = bool(config.grok_keys)
    grok_healthy = health.provider_available("grok")
    providers_info.append({
        "id": "grok",
        "name": "Grok (xAI)",
        "type": "cloud",
        "status": "healthy" if (has_merchant_grok or has_platform_grok) and grok_healthy else ("cooldown" if not grok_healthy else "unconfigured"),
        "is_configured": has_merchant_grok or has_platform_grok,
        "credential_source": "merchant" if has_merchant_grok else ("platform" if has_platform_grok else "none"),
        "masked_key": mask_key(merchant_creds.get("grok_key")) if has_merchant_grok else (mask_key(config.grok_keys[0]) if has_platform_grok else ""),
        "models": list(config.grok_models) or ["grok-2-latest"],
        "supports_grounded_research": False,
    })

    return providers_info


def save_merchant_credentials(application_id: str, credentials: dict[str, Any]) -> dict[str, Any]:
    """Securely store merchant-owned API credentials isolated by application_id."""
    clean_creds = {}
    for key, val in credentials.items():
        if val and isinstance(val, str) and not val.startswith("••"):
            clean_creds[key] = val.strip()

    ai_credentials_collection.update_one(
        {"application_id": application_id},
        {
            "$set": {
                "application_id": application_id,
                "credentials": clean_creds,
                "updated_at": datetime.now(timezone.utc),
            }
        },
        upsert=True,
    )
    return {"message": "Credentials saved securely.", "success": True}


def resolve_date_range(
    range_key: str = "30d",
    start_date: str | None = None,
    end_date: str | None = None,
    tz_offset_minutes: int | None = None,
) -> tuple[datetime | None, datetime | None, datetime | None, datetime | None]:
    """Return (start_dt, end_dt, prev_start_dt, prev_end_dt) in UTC for a filter key."""
    now = datetime.now(timezone.utc)
    offset = timedelta(minutes=int(tz_offset_minutes)) if tz_offset_minutes is not None else timedelta(0)
    local_now = now - offset
    local_today_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    today_start = local_today_start + offset
    key = str(range_key or "30d").strip().lower()

    if key == "all":
        return None, None, None, None
    if key == "today":
        start_dt = today_start
        end_dt = now
        prev_start = today_start - timedelta(days=1)
        prev_end = today_start
        return start_dt, end_dt, prev_start, prev_end
    if key == "yesterday":
        start_dt = today_start - timedelta(days=1)
        end_dt = today_start
        prev_start = today_start - timedelta(days=2)
        prev_end = start_dt
        return start_dt, end_dt, prev_start, prev_end
    if key == "7d":
        start_dt = now - timedelta(days=7)
        return start_dt, now, start_dt - timedelta(days=7), start_dt
    if key == "this_month":
        start_dt = today_start.replace(day=1)
        prev_end = start_dt
        prev_start = (start_dt - timedelta(days=1)).replace(day=1)
        return start_dt, now, prev_start, prev_end
    if key == "last_month":
        this_month_start = today_start.replace(day=1)
        end_dt = this_month_start
        start_dt = (this_month_start - timedelta(days=1)).replace(day=1)
        prev_end = start_dt
        prev_start = (start_dt - timedelta(days=1)).replace(day=1)
        return start_dt, end_dt, prev_start, prev_end
    if key == "custom" and start_date:
        try:
            s_dt = datetime.fromisoformat(str(start_date).replace("Z", "+00:00"))
            if s_dt.tzinfo is None:
                s_dt = s_dt.replace(tzinfo=timezone.utc)
            e_dt = (
                datetime.fromisoformat(str(end_date).replace("Z", "+00:00"))
                if end_date
                else now
            )
            if e_dt.tzinfo is None:
                e_dt = e_dt.replace(tzinfo=timezone.utc)
            if e_dt.hour == 0 and e_dt.minute == 0 and len(str(end_date or "")) <= 10:
                e_dt = e_dt + timedelta(days=1)
            span = e_dt - s_dt
            return s_dt, e_dt, s_dt - span, s_dt
        except Exception:
            pass

    # Default: 30d
    start_dt = now - timedelta(days=30)
    return start_dt, now, start_dt - timedelta(days=30), start_dt


def _pct_change(current: float, previous: float) -> float | None:
    if previous <= 0:
        return None
    return round(((current - previous) / previous) * 100.0, 1)


def _aggregate_usage_period(records: list[dict[str, Any]]) -> dict[str, Any]:
    in_tokens = 0
    out_tokens = 0
    cached_tokens = 0
    total_tokens = 0
    total_requests = 0
    successful_requests = 0
    failed_requests = 0
    usage_unavailable_count = 0
    pricing_available_count = 0
    pricing_unavailable_count = 0
    total_cost = 0.0
    input_cost = 0.0
    output_cost = 0.0
    cached_cost = 0.0
    latency_sum = 0
    latency_count = 0

    by_provider_model: dict[tuple[str, str], dict[str, Any]] = {}
    by_feature: dict[str, dict[str, Any]] = {}
    health_by_provider: dict[str, dict[str, Any]] = {}

    for r in records:
        total_requests += 1
        ok = bool(r.get("success", True))
        if ok:
            successful_requests += 1
        else:
            failed_requests += 1

        lat = int(r.get("latency_ms") or 0)
        if lat > 0:
            latency_sum += lat
            latency_count += 1

        p_tok = r.get("prompt_tokens")
        c_tok = r.get("completion_tokens")
        ca_tok = r.get("cached_input_tokens")
        t_tok = r.get("total_tokens")
        has_usage = bool(r.get("usage_available", p_tok is not None or c_tok is not None or t_tok is not None))

        if has_usage:
            in_val = int(p_tok or 0)
            out_val = int(c_tok or 0)
            ca_val = int(ca_tok or 0)
            tot_val = int(t_tok if t_tok is not None else (in_val + out_val))
            in_tokens += in_val
            out_tokens += out_val
            cached_tokens += ca_val
            total_tokens += tot_val
        else:
            in_val = 0
            out_val = 0
            tot_val = 0
            usage_unavailable_count += 1

        has_pricing = bool(r.get("pricing_available", False))
        if has_pricing and r.get("total_estimated_cost") is not None:
            pricing_available_count += 1
            c_in = float(r.get("input_cost") or 0.0)
            c_out = float(r.get("output_cost") or 0.0)
            c_ca = float(r.get("cached_cost") or 0.0)
            c_tot = float(r.get("total_estimated_cost") or 0.0)
            input_cost += c_in
            output_cost += c_out
            cached_cost += c_ca
            total_cost += c_tot
        else:
            pricing_unavailable_count += 1
            c_in = 0.0
            c_out = 0.0
            c_tot = 0.0

        provider = str(r.get("provider") or "unknown")
        model = str(r.get("actual_model") or r.get("model") or "Model information unavailable.")
        feature = str(r.get("feature") or "Other")

        pm_key = (provider, model)
        if pm_key not in by_provider_model:
            by_provider_model[pm_key] = {
                "provider": provider,
                "model": model,
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
                "requests": 0,
                "input_cost": 0.0,
                "output_cost": 0.0,
                "total_estimated_cost": 0.0,
                "pricing_available": False,
            }
        pm = by_provider_model[pm_key]
        pm["requests"] += 1
        pm["input_tokens"] += in_val
        pm["output_tokens"] += out_val
        pm["total_tokens"] += tot_val
        if has_pricing and r.get("total_estimated_cost") is not None:
            pm["pricing_available"] = True
            pm["input_cost"] += c_in
            pm["output_cost"] += c_out
            pm["total_estimated_cost"] += c_tot

        if feature not in by_feature:
            by_feature[feature] = {
                "feature": feature,
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
                "requests": 0,
                "estimated_cost": 0.0,
                "pricing_available": False,
            }
        feat = by_feature[feature]
        feat["requests"] += 1
        feat["input_tokens"] += in_val
        feat["output_tokens"] += out_val
        feat["total_tokens"] += tot_val
        if has_pricing and r.get("total_estimated_cost") is not None:
            feat["pricing_available"] = True
            feat["estimated_cost"] += c_tot

        if provider not in health_by_provider:
            health_by_provider[provider] = {
                "provider": provider,
                "total_requests": 0,
                "successful_requests": 0,
                "failed_requests": 0,
                "latency_sum": 0,
                "latency_count": 0,
                "last_success_at": None,
                "last_error": None,
                "rate_limited": False,
            }
        hp = health_by_provider[provider]
        hp["total_requests"] += 1
        if ok:
            hp["successful_requests"] += 1
            ts = r.get("created_at")
            if isinstance(ts, datetime):
                ts_iso = ts.isoformat()
                if not hp["last_success_at"] or ts_iso > hp["last_success_at"]:
                    hp["last_success_at"] = ts_iso
        else:
            hp["failed_requests"] += 1
            if not hp["last_error"] and (r.get("error_message") or r.get("error_category")):
                hp["last_error"] = r.get("error_message") or r.get("error_category")
        if r.get("rate_limited"):
            hp["rate_limited"] = True
        if lat > 0:
            hp["latency_sum"] += lat
            hp["latency_count"] += 1

    provider_rows = sorted(
        [
            {
                **v,
                "input_cost": round(v["input_cost"], 6) if v["pricing_available"] else None,
                "output_cost": round(v["output_cost"], 6) if v["pricing_available"] else None,
                "total_estimated_cost": round(v["total_estimated_cost"], 6) if v["pricing_available"] else None,
            }
            for v in by_provider_model.values()
        ],
        key=lambda x: x["total_tokens"],
        reverse=True,
    )
    feature_rows = sorted(
        [
            {
                **v,
                "estimated_cost": round(v["estimated_cost"], 6) if v["pricing_available"] else None,
            }
            for v in by_feature.values()
        ],
        key=lambda x: x["total_tokens"],
        reverse=True,
    )
    health_rows = {}
    for k, hp in health_by_provider.items():
        tot = hp["total_requests"]
        health_rows[k] = {
            "provider": k,
            "total_requests": tot,
            "successful_requests": hp["successful_requests"],
            "failed_requests": hp["failed_requests"],
            "success_rate_pct": round((hp["successful_requests"] / tot) * 100.0, 1) if tot > 0 else None,
            "avg_latency_ms": round(hp["latency_sum"] / hp["latency_count"]) if hp["latency_count"] > 0 else None,
            "last_success_at": hp["last_success_at"],
            "last_error": hp["last_error"],
            "rate_limited": hp["rate_limited"],
        }

    avg_tokens = round(total_tokens / total_requests, 1) if total_requests > 0 else 0
    avg_in = round(in_tokens / total_requests, 1) if total_requests > 0 else 0
    avg_out = round(out_tokens / total_requests, 1) if total_requests > 0 else 0
    has_any_pricing = pricing_available_count > 0

    return {
        "input_tokens": in_tokens,
        "output_tokens": out_tokens,
        "cached_input_tokens": cached_tokens,
        "total_tokens": total_tokens,
        "total_requests": total_requests,
        "successful_requests": successful_requests,
        "failed_requests": failed_requests,
        "avg_tokens_per_request": avg_tokens,
        "avg_input_tokens_per_request": avg_in,
        "avg_output_tokens_per_request": avg_out,
        "usage_unavailable_count": usage_unavailable_count,
        "pricing_available": has_any_pricing,
        "pricing_available_count": pricing_available_count,
        "pricing_unavailable_count": pricing_unavailable_count,
        "total_estimated_cost": round(total_cost, 6) if has_any_pricing else None,
        "input_cost": round(input_cost, 6) if has_any_pricing else None,
        "output_cost": round(output_cost, 6) if has_any_pricing else None,
        "cached_cost": round(cached_cost, 6) if (has_any_pricing and cached_cost > 0) else None,
        "avg_cost_per_request": round(total_cost / total_requests, 6) if (has_any_pricing and total_requests > 0) else None,
        "cost_per_1k_tokens": round((total_cost / total_tokens) * 1000.0, 6) if (has_any_pricing and total_tokens > 0) else None,
        "avg_latency_ms": round(latency_sum / latency_count) if latency_count > 0 else None,
        "by_provider": provider_rows,
        "by_feature": feature_rows,
        "health_by_provider": health_rows,
    }


def get_universal_ai_analytics(
    *,
    application_id: str | None = None,
    shop_domain: str | None = None,
    range_key: str = "30d",
    start_date: str | None = None,
    end_date: str | None = None,
    tz_offset_minutes: int | None = None,
    page: int = 1,
    limit: int = 20,
) -> dict[str, Any]:
    """Compute scoped, date-filtered AI usage, cost, health, and paginated activity."""
    app_id = str(application_id or getattr(settings, "DEFAULT_APPLICATION_ID", "default")).strip()
    try:
        norm_shop = normalize_shop_domain(shop_domain) if shop_domain else getattr(settings, "SHOPIFY_STORE_DOMAIN", "global")
    except Exception:
        norm_shop = str(shop_domain or "global").strip().lower()

    base_query: dict[str, Any] = {
        "application_id": app_id,
        "shop_domain": norm_shop,
    }

    start_dt, end_dt, prev_start_dt, prev_end_dt = resolve_date_range(
        range_key, start_date, end_date, tz_offset_minutes=tz_offset_minutes
    )
    current_query = dict(base_query)
    if start_dt or end_dt:
        ts_filter: dict[str, Any] = {}
        if start_dt:
            ts_filter["$gte"] = start_dt
        if end_dt:
            ts_filter["$lt"] = end_dt
        current_query["created_at"] = ts_filter

    try:
        current_records = list(
            ai_usage_collection.find(current_query).sort("created_at", -1).limit(5000)
        )
    except Exception as exc:
        logger.warning("Could not read current AI usage records: %s", exc)
        current_records = []

    prev_records: list[dict[str, Any]] = []
    if prev_start_dt and prev_end_dt:
        prev_query = {
            **base_query,
            "created_at": {"$gte": prev_start_dt, "$lt": prev_end_dt},
        }
        try:
            prev_records = list(
                ai_usage_collection.find(prev_query).sort("created_at", -1).limit(5000)
            )
        except Exception:
            prev_records = []

    current_agg = _aggregate_usage_period(current_records)
    prev_agg = _aggregate_usage_period(prev_records) if prev_records else None

    has_comparison = bool(prev_agg and prev_agg["total_requests"] > 0)
    comparison = {
        "has_comparison": has_comparison,
        "input_tokens_change_pct": _pct_change(current_agg["input_tokens"], prev_agg["input_tokens"]) if has_comparison else None,
        "output_tokens_change_pct": _pct_change(current_agg["output_tokens"], prev_agg["output_tokens"]) if has_comparison else None,
        "cost_change_pct": (
            _pct_change(current_agg["total_estimated_cost"] or 0.0, prev_agg["total_estimated_cost"] or 0.0)
            if (has_comparison and current_agg["pricing_available"] and prev_agg["pricing_available"])
            else None
        ),
    }

    safe_limit = max(1, min(int(limit or 20), 100))
    safe_page = max(1, int(page or 1))
    total_activity = len(current_records)
    total_pages = max(1, (total_activity + safe_limit - 1) // safe_limit)
    start_idx = (safe_page - 1) * safe_limit
    page_slice = current_records[start_idx : start_idx + safe_limit]

    recent_activity = []
    for r in page_slice:
        ts = r.get("created_at")
        recent_activity.append({
            "id": str(r.get("_id") or r.get("request_id") or ""),
            "timestamp": ts.isoformat() if hasattr(ts, "isoformat") else str(ts or ""),
            "feature": r.get("feature") or "Other",
            "sub_feature": r.get("sub_feature"),
            "conversation_id": r.get("conversation_id"),
            "provider": r.get("provider") or "unknown",
            "actual_model": r.get("actual_model") or r.get("model") or "Model information unavailable.",
            "input_tokens": r.get("prompt_tokens"),
            "output_tokens": r.get("completion_tokens"),
            "total_tokens": r.get("total_tokens"),
            "usage_available": bool(r.get("usage_available", r.get("total_tokens") is not None)),
            "usage_source": r.get("usage_source") or "unavailable",
            "estimated_cost": r.get("total_estimated_cost"),
            "pricing_available": bool(r.get("pricing_available", False)),
            "currency": r.get("currency") or "USD",
            "request_status": r.get("request_status") or ("success" if r.get("success", True) else "failed"),
            "latency_ms": r.get("latency_ms"),
        })

    latest_success_rec = next((r for r in current_records if r.get("success", True)), None)
    if latest_success_rec is None:
        try:
            latest_success_rec = ai_usage_collection.find_one(
                {**base_query, "success": True}
            )
        except Exception:
            latest_success_rec = None

    latest_success_ts = latest_success_rec.get("created_at") if isinstance(latest_success_rec, dict) else None
    latest_actual_model = (
        (latest_success_rec.get("actual_model") or latest_success_rec.get("model"))
        if isinstance(latest_success_rec, dict)
        else None
    )

    return {
        "range": range_key,
        "date_from": start_dt.isoformat() if start_dt else None,
        "date_to": end_dt.isoformat() if end_dt else None,
        "currency": "USD",
        "overview": {
            "input_tokens": current_agg["input_tokens"],
            "output_tokens": current_agg["output_tokens"],
            "total_tokens": current_agg["total_tokens"],
            "total_requests": current_agg["total_requests"],
            "avg_tokens_per_request": current_agg["avg_tokens_per_request"],
            "total_estimated_cost": current_agg["total_estimated_cost"],
            "pricing_available": current_agg["pricing_available"],
            "latest_actual_model": latest_actual_model,
            "latest_successful_request_at": (
                latest_success_ts.isoformat() if hasattr(latest_success_ts, "isoformat") else latest_success_ts
            ),
            "comparison": comparison,
        },
        "token_analytics": {
            "input_tokens": current_agg["input_tokens"],
            "output_tokens": current_agg["output_tokens"],
            "cached_input_tokens": current_agg["cached_input_tokens"],
            "total_tokens": current_agg["total_tokens"],
            "total_requests": current_agg["total_requests"],
            "avg_input_tokens_per_request": current_agg["avg_input_tokens_per_request"],
            "avg_output_tokens_per_request": current_agg["avg_output_tokens_per_request"],
            "usage_unavailable_count": current_agg["usage_unavailable_count"],
            "by_provider": current_agg["by_provider"],
            "by_feature": current_agg["by_feature"],
        },
        "cost_analytics": {
            "total_estimated_cost": current_agg["total_estimated_cost"],
            "input_cost": current_agg["input_cost"],
            "output_cost": current_agg["output_cost"],
            "cached_cost": current_agg["cached_cost"],
            "avg_cost_per_request": current_agg["avg_cost_per_request"],
            "cost_per_1k_tokens": current_agg["cost_per_1k_tokens"],
            "pricing_available": current_agg["pricing_available"],
            "pricing_unavailable_count": current_agg["pricing_unavailable_count"],
            "currency": "USD",
            "by_provider": current_agg["by_provider"],
            "by_feature": current_agg["by_feature"],
        },
        "health_by_provider": current_agg["health_by_provider"],
        "recent_activity": {
            "items": recent_activity,
            "total": total_activity,
            "page": safe_page,
            "limit": safe_limit,
            "total_pages": total_pages,
        },
    }
