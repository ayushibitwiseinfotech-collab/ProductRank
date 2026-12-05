"""PRO-Exclusive Universal AI Provider Manager API Routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from app.agent.ai_providers.universal_adapters import verify_provider_connection
from app.api.v1.agent_chat_dependencies import StoreContext, require_store_context
from app.services.ai_provider_service import (
    add_merchant_provider,
    delete_merchant_provider,
    get_cost_settings,
    list_merchant_providers,
    save_cost_settings,
    set_default_merchant_provider,
    toggle_merchant_provider,
    update_merchant_provider,
    verify_pro_eligibility,
    verify_saved_provider,
)
from app.services.ai_usage_service import get_universal_ai_analytics

ai_manager_router = APIRouter(
    prefix="/agent/ai-manager",
    tags=["Universal AI Provider Manager"],
)

_read_store_context = require_store_context("tasks:read", allow_legacy_fallback=False)
_write_store_context = require_store_context("tasks:confirm", allow_legacy_fallback=False)


def _require_pro_plan(context: StoreContext) -> dict:
    eligibility = verify_pro_eligibility(
        shop_domain=context.shop_domain,
        application_id=context.application_id,
    )
    if not eligibility.get("eligible"):
        raise HTTPException(
            status_code=403,
            detail=eligibility.get("reason")
            or "Universal AI Provider Manager is available exclusively on the PRO plan.",
        )
    return eligibility


@ai_manager_router.get("/eligibility")
async def get_ai_manager_eligibility(
    context: StoreContext = Depends(_read_store_context),
):
    """Return verified PRO subscription eligibility without exposing provider secrets."""
    eligibility = verify_pro_eligibility(
        shop_domain=context.shop_domain,
        application_id=context.application_id,
    )
    return {
        "eligible": eligibility["eligible"],
        "plan_id": eligibility["plan_id"],
        "plan_name": eligibility["plan_name"],
        "subscription_status": eligibility["subscription_status"],
        "expired": eligibility["expired"],
        "reason": eligibility["reason"],
    }


@ai_manager_router.get("/providers")
async def list_ai_providers_route(
    context: StoreContext = Depends(_read_store_context),
):
    _require_pro_plan(context)
    return list_merchant_providers(
        shop_domain=context.shop_domain,
        application_id=context.application_id,
    )


@ai_manager_router.post("/providers/verify-draft")
async def verify_draft_provider_route(
    payload: dict,
    context: StoreContext = Depends(_write_store_context),
):
    _require_pro_plan(context)
    body = payload or {}
    try:
        return verify_provider_connection(
            provider_type=str(body.get("provider_type") or ""),
            api_key=str(body.get("api_key") or ""),
            base_url=body.get("base_url"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@ai_manager_router.post("/providers")
async def add_ai_provider_route(
    payload: dict,
    context: StoreContext = Depends(_write_store_context),
):
    _require_pro_plan(context)
    body = payload or {}
    try:
        return add_merchant_provider(
            shop_domain=context.shop_domain,
            application_id=context.application_id,
            provider_type=str(body.get("provider_type") or ""),
            api_key=str(body.get("api_key") or ""),
            display_name=body.get("display_name"),
            base_url=body.get("base_url"),
            verify_now=bool(body.get("verify_now", True)),
            set_as_default=bool(body.get("set_as_default", False)),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@ai_manager_router.patch("/providers/{provider_id}")
async def update_ai_provider_route(
    provider_id: str,
    payload: dict,
    context: StoreContext = Depends(_write_store_context),
):
    _require_pro_plan(context)
    body = payload or {}
    try:
        return update_merchant_provider(
            shop_domain=context.shop_domain,
            application_id=context.application_id,
            provider_id=provider_id,
            api_key=body.get("api_key"),
            display_name=body.get("display_name"),
            base_url=body.get("base_url"),
            verify_now=bool(body.get("verify_now", True)),
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@ai_manager_router.post("/providers/{provider_id}/verify")
async def verify_saved_provider_route(
    provider_id: str,
    context: StoreContext = Depends(_write_store_context),
):
    _require_pro_plan(context)
    try:
        return verify_saved_provider(
            shop_domain=context.shop_domain,
            application_id=context.application_id,
            provider_id=provider_id,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@ai_manager_router.post("/providers/{provider_id}/toggle")
async def toggle_ai_provider_route(
    provider_id: str,
    payload: dict,
    context: StoreContext = Depends(_write_store_context),
):
    _require_pro_plan(context)
    body = payload or {}
    try:
        return toggle_merchant_provider(
            shop_domain=context.shop_domain,
            application_id=context.application_id,
            provider_id=provider_id,
            enabled=bool(body.get("enabled", True)),
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@ai_manager_router.post("/providers/{provider_id}/default")
async def set_default_ai_provider_route(
    provider_id: str,
    context: StoreContext = Depends(_write_store_context),
):
    _require_pro_plan(context)
    try:
        return set_default_merchant_provider(
            shop_domain=context.shop_domain,
            application_id=context.application_id,
            provider_id=provider_id,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@ai_manager_router.delete("/providers/{provider_id}")
async def delete_ai_provider_route(
    provider_id: str,
    context: StoreContext = Depends(_write_store_context),
):
    _require_pro_plan(context)
    try:
        return delete_merchant_provider(
            shop_domain=context.shop_domain,
            application_id=context.application_id,
            provider_id=provider_id,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@ai_manager_router.get("/analytics")
async def get_ai_manager_analytics_route(
    range_key: str = Query(default="30d", alias="range"),
    start_date: str | None = Query(default=None),
    end_date: str | None = Query(default=None),
    tz_offset_minutes: int | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    context: StoreContext = Depends(_read_store_context),
):
    eligibility = _require_pro_plan(context)
    analytics = get_universal_ai_analytics(
        application_id=context.application_id,
        shop_domain=context.shop_domain,
        range_key=range_key,
        start_date=start_date,
        end_date=end_date,
        tz_offset_minutes=tz_offset_minutes,
        page=page,
        limit=limit,
    )
    providers = list_merchant_providers(
        shop_domain=context.shop_domain,
        application_id=context.application_id,
    )
    cost_settings = get_cost_settings(
        shop_domain=context.shop_domain,
        application_id=context.application_id,
    )
    credits = (eligibility.get("billing_summary") or {}).get("credits") or {}
    return {
        **analytics,
        "providers": providers["providers"],
        "default_provider_id": providers["default_provider_id"],
        "supported_providers": providers["supported_providers"],
        "cost_settings": cost_settings,
        "application_credits": {
            "remaining": credits.get("remaining"),
            "allowance": credits.get("allowance"),
            "consumed": credits.get("consumed"),
        },
    }


@ai_manager_router.put("/cost-settings")
async def save_cost_settings_route(
    payload: dict,
    context: StoreContext = Depends(_write_store_context),
):
    _require_pro_plan(context)
    body = payload or {}
    try:
        return save_cost_settings(
            shop_domain=context.shop_domain,
            application_id=context.application_id,
            purchase_amount=body.get("purchase_amount"),
            currency=str(body.get("currency") or "USD"),
            purchase_type=str(body.get("purchase_type") or "pay_as_you_go"),
            budget_limit=body.get("budget_limit"),
            alert_threshold_pct=body.get("alert_threshold_pct"),
        )
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
