"""Billing, Subscription Sync, and Credit Management API Routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.v1.agent_chat_dependencies import StoreContext, require_store_context
from app.services.billing_service import (
    InsufficientCreditsError,
    consume_credits,
    get_billing_summary,
    get_billing_transparency_summary,
    get_conversation_usage_summary,
    sync_verified_subscription,
)

billing_router = APIRouter(prefix="/billing", tags=["Billing"])


@billing_router.get("/status")
def get_billing_status_route(
    context: StoreContext = Depends(
        require_store_context("tasks:read", allow_legacy_fallback=False)
    ),
):
    """Return verified plan, credit allowance/usage, and Pro BYOK status."""
    return get_billing_summary(
        shop_domain=context.shop_domain,
        application_id=context.application_id,
    )


@billing_router.get("/transparency")
def get_billing_transparency_route(
    range_key: str = Query(default="this_period", alias="range"),
    start_date: str | None = Query(default=None),
    end_date: str | None = Query(default=None),
    tz_offset_minutes: int | None = Query(default=None),
    feature: str | None = Query(default=None),
    search: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=15, ge=1, le=100),
    include_conversations: bool = Query(default=False),
    context: StoreContext = Depends(
        require_store_context("tasks:read", allow_legacy_fallback=False)
    ),
):
    """Return verified billing summary with token usage, spending breakdown, trends, and history."""
    return get_billing_transparency_summary(
        shop_domain=context.shop_domain,
        application_id=context.application_id,
        range_key=range_key,
        start_date=start_date,
        end_date=end_date,
        tz_offset_minutes=tz_offset_minutes,
        feature=feature,
        search=search,
        page=page,
        limit=limit,
        include_conversations=include_conversations,
    )


@billing_router.get("/conversations")
def get_billing_conversations_route(
    limit: int = Query(default=25, ge=1, le=100),
    context: StoreContext = Depends(
        require_store_context("tasks:read", allow_legacy_fallback=False)
    ),
):
    """Return live Agent Chat conversation usage metrics without private transcripts."""
    return get_conversation_usage_summary(
        shop_domain=context.shop_domain,
        application_id=context.application_id,
        limit=limit,
    )


@billing_router.post("/sync")
async def sync_billing_subscription_route(
    payload: dict,
    context: StoreContext = Depends(
        require_store_context("tasks:confirm", allow_legacy_fallback=False)
    ),
):
    """Synchronize plan and credits using verified Shopify activeSubscriptions."""
    active_subscriptions = (payload or {}).get("active_subscriptions")
    if not isinstance(active_subscriptions, list):
        raise HTTPException(
            status_code=400,
            detail="active_subscriptions list from Shopify verification is required.",
        )

    webhook_event_id = (payload or {}).get("webhook_event_id")
    return sync_verified_subscription(
        shop_domain=context.shop_domain,
        application_id=context.application_id,
        active_subscriptions=active_subscriptions,
        webhook_event_id=str(webhook_event_id) if webhook_event_id else None,
    )


@billing_router.post("/credits/consume")
async def consume_credits_route(
    payload: dict,
    context: StoreContext = Depends(
        require_store_context("tasks:confirm", allow_legacy_fallback=False)
    ),
):
    """Atomically deduct credits for an AI operation with request_id idempotency."""
    cost = (payload or {}).get("cost")
    request_id = str((payload or {}).get("request_id") or "").strip()
    try:
        return consume_credits(
            shop_domain=context.shop_domain,
            application_id=context.application_id,
            cost=int(cost),
            request_id=request_id,
        )
    except InsufficientCreditsError as exc:
        raise HTTPException(status_code=402, detail=str(exc))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
