
import asyncio
from typing import Any
from bson import ObjectId
from bson.errors import InvalidId
from fastapi import APIRouter, Depends, Header, HTTPException, Query

from app.core.blocking import run_blocking

from app.integrations.connection_manager import require_connection
from app.integrations.merchant_context import StoreContext, require_store_context

from app.agent.service import (
    run_product_audit,
    get_product_readiness,
    get_product_suggestions,
    create_description_proposal,
    approve_description_proposal,
    approve_description_proposal_bound,
    get_proposal_record,
    reject_description_proposal,
    reject_description_proposal_bound,
    verify_proposal_update,
    verify_proposal_update_bound,
    shopify_client,
)
from app.agent.proposals.verifier import _is_task_associated_with_proposal

from app.agent.task_manager import task_collection, transition_task
from app.core.config import settings
from app.db.mongodb import check_mongodb
from app.agent.orchestrator import run_merchant_agent
from app.schemas.agent import ChatRequest, ProposalActionRequest, ProposalRequest


router = APIRouter(
    prefix="/agent",
    tags=["Commerce Readiness Agent"],
)


def _validate_proposal_action(proposal_id: str, request, context: StoreContext | None = None):
    if request is None:
        return {}
    shop_domain = getattr(context, "shop_domain", None) if context else None
    app_id = getattr(context, "application_id", None) if context else None
    proposal = get_proposal_record(proposal_id, shop_domain=shop_domain, application_id=app_id)
    if proposal.get("product_id") != request.product_id:
        raise ValueError("Proposal product does not match this action.")
    if proposal.get("proposal_version", 1) != request.proposal_version:
        raise ValueError("Proposal version changed; refresh before acting.")
    if proposal.get("proposed_updates") != request.approved_fields:
        raise ValueError("Approved fields changed; refresh before acting.")
    task_id_val = request.task_id or proposal.get("task_id")
    if request.task_id and not _is_task_associated_with_proposal(proposal, request.task_id):
        raise ValueError("Proposal task does not match this action.")

    if task_id_val and str(task_id_val).strip() not in {"null", "undefined", "all"}:
        proposal_store = proposal.get("store") or (shop_domain or settings.SHOPIFY_STORE_DOMAIN)
        task_query: dict[str, Any] = {
            "store": proposal_store,
        }
        if app_id:
            task_query["application_id"] = app_id
        try:
            task_query["$or"] = [
                {"_id": ObjectId(task_id_val)},
                {"_id": str(task_id_val)},
                {"task_id": str(task_id_val)},
            ]
        except (InvalidId, TypeError):
            task_query["$or"] = [
                {"_id": str(task_id_val)},
                {"task_id": str(task_id_val)},
            ]
        task = task_collection.find_one(task_query)
        if not task:
            from app.db.mongodb import database
            job = database["bulk_jobs"].find_one({"$or": [{"task_id": str(task_id_val)}, {"_id": str(task_id_val)}]})
            if not job:
                try:
                    job = database["bulk_jobs"].find_one({"_id": ObjectId(task_id_val)})
                except Exception:
                    pass
            if not job:
                raise ValueError("Proposal task does not reference this proposal.")
        task_result = task.get("result") or {}
        has_proposal_ref = (
            task_result.get("current_proposal_id") == proposal_id
            or task_result.get("proposal_id") == proposal_id
            or proposal_id in (task_result.get("proposal_ids") or [])
            or any(
                isinstance(item, dict) and str(item.get("proposal_id")) == str(proposal_id)
                for item in (task_result.get("proposals") or [])
            )
            or str(proposal.get("task_id")) == str(task_id_val)
        )
        if not has_proposal_ref:
            raise ValueError("Proposal task does not reference this proposal.")
        task_proposal = next(
            (
                item for item in task_result.get("proposals") or []
                if isinstance(item, dict)
                and str(item.get("proposal_id")) == str(proposal_id)
            ),
            None,
        )
        if task_proposal and (
            task_proposal.get("product_id") != request.product_id
            or task_proposal.get("proposal_version", 1) != request.proposal_version
            or task_proposal.get("proposed_updates") != request.approved_fields
        ):
            raise ValueError("Proposal task snapshot is stale or does not match.")

    return {
        "task_id": task_id_val,
        "product_id": request.product_id,
        "proposal_version": request.proposal_version,
        "approved_fields": request.approved_fields,
    }


def _sync_proposal_task(
    proposal_id: str,
    approval_result: dict,
    task_id: str | None = None,
):
    proposal_store = approval_result.get("store") or settings.SHOPIFY_STORE_DOMAIN
    query = {
        "store": proposal_store,
        "result.current_proposal_id": proposal_id,
    }
    if task_id:
        try:
            query["_id"] = ObjectId(task_id)
        except (InvalidId, TypeError):
            return
    task = task_collection.find_one(query, sort=[("updated_at", -1)])
    if not task:
        return

    task_id = str(task["_id"])
    result = dict(task.get("result") or {})
    result["approval_result"] = approval_result
    lifecycle_status = approval_result.get("lifecycle_status")
    approval_status = approval_result.get("approval_status")
    if not lifecycle_status:
        lifecycle_status = (
            "verified"
            if approval_result.get("verified") is True
            else approval_status
        )
    verified = lifecycle_status == "verified"
    proposal_status = approval_status or lifecycle_status
    result["approval_required"] = lifecycle_status == "pending"
    result["lifecycle_status"] = lifecycle_status
    result["next_action"] = {
        "verified": "merchant_decides_next_product",
        "rejected": "merchant_decides_next_product",
        "verification_required": "verify_current_proposal",
        "verification_failed": "create_new_proposal",
    }.get(lifecycle_status, result.get("next_action"))
    result["proposals"] = [
        {
            **proposal,
            **(
                {
                    "approval_status": (
                        "approved" if verified else proposal_status
                    ),
                    "lifecycle_status": lifecycle_status,
                    "proposal_version": approval_result.get(
                        "proposal_version",
                        proposal.get("proposal_version", 1),
                    ),
                    "current_values": approval_result.get(
                        "current_values",
                        proposal.get("current_values", {}),
                    ),
                    "proposed_updates": approval_result.get(
                        "proposed_updates",
                        proposal.get("proposed_updates", {}),
                    ),
                    "approved_fields": approval_result.get(
                        "approved_fields",
                        proposal.get("approved_fields", {}),
                    ),
                    "mutation_fields": approval_result.get(
                        "mutation_fields",
                        proposal.get("mutation_fields", []),
                    ),
                    "mutation_result": approval_result.get(
                        "mutation_result",
                        proposal.get("mutation_result"),
                    ),
                    "mutation_error": approval_result.get(
                        "mutation_error",
                        proposal.get("mutation_error"),
                    ),
                    "mutation_errors": approval_result.get(
                        "mutation_errors",
                        proposal.get("mutation_errors", []),
                    ),
                    "verification_error": approval_result.get(
                        "detail",
                        approval_result.get(
                            "verification_error",
                            proposal.get("verification_error"),
                        ),
                    ),
                    "verification_result": approval_result.get(
                        "verification_result",
                        proposal.get("verification_result"),
                    ),
                    "field_results": approval_result.get("field_results", {}),
                    "verified_product": (
                        approval_result.get("product")
                        or approval_result.get("updated_product")
                        if verified
                        else proposal.get("verified_product")
                    ),
                }
                if proposal.get("proposal_id") == proposal_id
                else {}
            ),
        }
        for proposal in result.get("proposals") or []
    ]
    if verified or lifecycle_status == "rejected":
        result["shopify_updated"] = verified
        transition_task(
            task_id,
            expected_status=task.get("status"),
            new_status="awaiting_next_product",
            result=result,
        )
        return

    task_status = (
        "verification_failed"
        if lifecycle_status == "verification_failed"
        else "verification_required"
        if lifecycle_status in {"verification_required", "mutation_in_progress"}
        else "awaiting_proposal_approval"
    )
    transition_task(
        task_id,
        expected_status=task.get("status"),
        new_status=task_status,
        result=result,
    )


@router.get("/health")
async def agent_health():
    return {
        "status": "running",
        "mongodb_connected": check_mongodb(),
    }


@router.get("/shopify/test")
async def test_shopify(
    application: dict = Depends(require_connection("catalog:read")),
    x_shop_domain: str | None = Header(default=None, alias="X-Shop-Domain"),
    shop: str | None = Query(default=None),
):
    try:
        target_shop = x_shop_domain or shop or application.get("shop_domain")
        if not target_shop:
            from app.repositories.shopify_connections import get_active_store
            active_store_doc = get_active_store(application["application_id"])
            if active_store_doc:
                target_shop = active_store_doc.get("shop_domain")

        if target_shop:
            from app.schemas.shopify_connection import normalize_shop_domain
            from app.shopify.client_factory import get_shopify_client_for_store
            norm_shop = normalize_shop_domain(target_shop)
            client = get_shopify_client_for_store(application["application_id"], norm_shop)
            shop_info = await client.test_connection()
        else:
            shop_info = await shopify_client.test_connection()

        return {
            "connected": True,
            "shop": shop_info,
        }

    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=str(exc),
        )


@router.post("/audit")
async def audit_store_products(
    context: StoreContext = Depends(require_store_context("audit:read", allow_legacy_fallback=True)),
):
    try:
        return await run_product_audit(
            shopify_client=context.shopify_client,
            application_id=context.application_id,
        )

    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=str(exc),
        )

@router.post("/chat")
async def chat_with_agent(
    request: ChatRequest,
    context: StoreContext = Depends(require_store_context("catalog:read", allow_legacy_fallback=True)),
):
    try:
        return await run_merchant_agent(
            request.message,
            conversation_id=request.conversation_id,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            shopify_client=context.shopify_client,
            store_profile=context.store_profile,
        )

    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=str(exc),
        )


@router.get("/products/{product_id}/readiness")
async def product_readiness(
    product_id: str,
    context: StoreContext = Depends(require_store_context("catalog:read", allow_legacy_fallback=True)),
):
    try:
        return await get_product_readiness(product_id, shopify_client=context.shopify_client)

    except ValueError as exc:
        raise HTTPException(
            status_code=404,
            detail=str(exc),
        )

    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=str(exc),
        )


@router.get("/products/{product_id}/suggestions")
async def product_suggestions(
    product_id: str,
    context: StoreContext = Depends(require_store_context("catalog:read", allow_legacy_fallback=True)),
):
    try:
        return await get_product_suggestions(product_id, shopify_client=context.shopify_client)

    except ValueError as exc:
        raise HTTPException(
            status_code=404,
            detail=str(exc),
        )

    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=str(exc),
        )


@router.post("/proposals")
async def create_proposal(
    request: ProposalRequest,
    context: StoreContext = Depends(require_store_context("proposals:write", allow_legacy_fallback=True)),
):
    try:
        return await create_description_proposal(
            request.product_id,
            application_id=context.application_id,
            shopify_client=context.shopify_client,
            shop_domain=context.shop_domain,
        )

    except ValueError as exc:
        raise HTTPException(
            status_code=404,
            detail=str(exc),
        )

    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=str(exc),
        )


@router.get("/proposals")
async def list_proposals(
    product_id: str | None = None,
    task_id: str | None = None,
    status: str | None = None,
    improvement_type: str | None = None,
    compact: bool = False,
    limit: int = Query(default=20, ge=1, le=200),
    skip: int = Query(default=0, ge=0),
    context: StoreContext = Depends(require_store_context("proposals:read", allow_legacy_fallback=True)),
):
    """
    List persisted proposals for the authenticated merchant store.
    Supports filtering by product_id, task_id, approval status, and improvement type.
    """
    from app.db.mongodb import proposal_collection
    from app.schemas.shopify_connection import normalize_shop_domain

    resolved_store = normalize_shop_domain(context.shop_domain) if context.shop_domain else settings.SHOPIFY_STORE_DOMAIN
    query = {"store": resolved_store}
    if context.application_id:
        query["application_id"] = context.application_id
    if product_id:
        query["product_id"] = product_id
    if task_id:
        query["task_id"] = task_id
    if status:
        query["$or"] = [
            {"approval_status": status},
            {"status": status},
            {"lifecycle_status": status},
        ]
    if improvement_type:
        query["improvement_type"] = improvement_type

    projection = (
        {
            "mutation_response": 0,
            "observed_product": 0,
            "updated_product": 0,
            "evidence": 0,
            "audit": 0,
            "explanations": 0,
        }
        if compact
        else None
    )

    def _query_proposals():
        cursor = (
            proposal_collection.find(query, projection)
            .sort([("updated_at", -1), ("created_at", -1)])
            .skip(skip)
            .limit(limit)
            .max_time_ms(20000)
        )
        items = []
        for doc in cursor:
            doc["_id"] = str(doc["_id"])
            if "proposal_id" not in doc:
                doc["proposal_id"] = doc["_id"]
            for dt_field in ["created_at", "updated_at", "applied_at", "verified_at"]:
                if doc.get(dt_field) and hasattr(doc[dt_field], "isoformat"):
                    doc[dt_field] = doc[dt_field].isoformat()
            items.append(doc)
        if skip == 0 and len(items) < limit:
            total_count = len(items)
        else:
            total_count = proposal_collection.count_documents(query, maxTimeMS=20000)
        return items, total_count

    proposals_list, total = await run_blocking("list_proposals", _query_proposals, pool="read", timeout=20.0)
    return {
        "proposals": proposals_list,
        "total": total,
        "limit": limit,
        "skip": skip,
    }


@router.get("/proposals/{proposal_id}")
async def read_proposal(
    proposal_id: str,
    context: StoreContext = Depends(require_store_context("proposals:read", allow_legacy_fallback=True)),
):
    try:
        proposal = get_proposal_record(
            proposal_id,
            shop_domain=context.shop_domain,
            application_id=context.application_id,
        )
        _sync_proposal_task(
            proposal_id,
            proposal,
            task_id=proposal.get("task_id"),
        )
        return {"proposal": proposal}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/proposals/{proposal_id}/approve")
async def approve_proposal(
    proposal_id: str,
    request: ProposalActionRequest | None = None,
    context: StoreContext = Depends(require_store_context("proposals:write", allow_legacy_fallback=True)),
):
    try:
        action_ctx = _validate_proposal_action(proposal_id, request, context=context)
        if action_ctx:
            result = await approve_description_proposal_bound(
                proposal_id,
                shopify_client=context.shopify_client,
                shop_domain=context.shop_domain,
                application_id=context.application_id,
                **action_ctx,
            )
        else:
            result = await approve_description_proposal(
                proposal_id,
                shopify_client=context.shopify_client,
                shop_domain=context.shop_domain,
                application_id=context.application_id,
            )
        _sync_proposal_task(
            proposal_id,
            result,
            task_id=action_ctx.get("task_id"),
        )
        return result

    except ValueError as exc:
        message = str(exc)

        if "invalid" in message.lower():
            status_code = 400
        elif "not found" in message.lower():
            status_code = 404
        else:
            status_code = 409

        raise HTTPException(
            status_code=status_code,
            detail=message,
        )

    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=str(exc),
        )


@router.post("/proposals/{proposal_id}/reject")
async def reject_proposal(
    proposal_id: str,
    request: ProposalActionRequest | None = None,
    context: StoreContext = Depends(require_store_context("proposals:write", allow_legacy_fallback=True)),
):
    try:
        action_ctx = _validate_proposal_action(proposal_id, request, context=context)
        if action_ctx:
            result = reject_description_proposal_bound(
                proposal_id,
                shop_domain=context.shop_domain,
                application_id=context.application_id,
                **action_ctx,
            )
        else:
            result = reject_description_proposal(
                proposal_id,
                shop_domain=context.shop_domain,
                application_id=context.application_id,
            )
        _sync_proposal_task(
            proposal_id,
            result,
            task_id=action_ctx.get("task_id"),
        )
        return result

    except ValueError as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        )

    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=str(exc),
        )



@router.post("/proposals/{proposal_id}/verify")
async def verify_proposal(
    proposal_id: str,
    request: ProposalActionRequest | None = None,
    context: StoreContext = Depends(require_store_context("proposals:read", allow_legacy_fallback=True)),
):
    """
    Read Shopify after an uncertain update. This endpoint never retries
    the mutation; it only reconciles the proposal against current values.
    """
    try:
        action_ctx = _validate_proposal_action(proposal_id, request, context=context)
        if action_ctx:
            result = await verify_proposal_update_bound(
                proposal_id,
                shopify_client=context.shopify_client,
                shop_domain=context.shop_domain,
                application_id=context.application_id,
                **action_ctx,
            )
        else:
            result = await verify_proposal_update(
                proposal_id,
                shopify_client=context.shopify_client,
                shop_domain=context.shop_domain,
            )
        _sync_proposal_task(
            proposal_id,
            result,
            task_id=action_ctx.get("task_id"),
        )
        return result
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))


# -------------------------------------------------------------
# AI Providers & Usage Endpoints
# -------------------------------------------------------------

@router.get("/ai/providers")
async def get_ai_providers_endpoint(
    context: StoreContext = Depends(require_store_context("tasks:read", allow_legacy_fallback=True)),
):
    """Return health, configuration, and status for all AI providers."""
    from app.services.ai_usage_service import get_provider_status
    return get_provider_status(
        application_id=context.application_id,
        shop_domain=context.shop_domain,
    )


@router.get("/ai/usage")
async def get_ai_usage_endpoint(
    context: StoreContext = Depends(require_store_context("tasks:read", allow_legacy_fallback=True)),
):
    """Return token usage, estimated cost, and cloud vs local metrics."""
    from app.services.ai_usage_service import get_ai_usage_summary
    return get_ai_usage_summary(
        application_id=context.application_id,
        shop_domain=context.shop_domain,
    )


@router.post("/ai/credentials")
async def save_ai_credentials_endpoint(
    body: dict,
    context: StoreContext = Depends(require_store_context("settings:write", allow_legacy_fallback=True)),
):
    """Securely save merchant-owned AI credentials for this application."""
    from app.services.ai_usage_service import save_merchant_credentials
    if isinstance(body, dict) and body.get("gemini_key") and not str(body.get("gemini_key")).startswith("••"):
        from app.services.billing_service import get_billing_summary
        summary = get_billing_summary(
            shop_domain=context.shop_domain,
            application_id=context.application_id,
        )
        if not (summary.get("byok") or {}).get("eligible"):
            raise HTTPException(
                status_code=403,
                detail="Custom Gemini API keys (BYOK) require an active verified Pro plan.",
            )
    return save_merchant_credentials(
        application_id=context.application_id,
        credentials=body,
    )
