"""
Route definitions for the Agent Chat API.

Provides HTTP endpoints for chat messages, task confirmations, product research,
conversation history, merchant guidelines/rules, and store-specific memory.
"""

from typing import Any
import asyncio
import logging
import threading
import time
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response

from app.core.blocking import run_blocking
from app.core.config import settings

from app.agent.confirmation import confirm_merchant_task
from app.agent.intent_router import classify_message
from app.agent.orchestrator import run_merchant_agent
from app.agent.service import research_product_evidence
from app.agent.task_manager import (
    create_conversation,
    get_conversation_messages,
    save_message,
    validate_conversation,
    delete_conversation,
    delete_message,
)
from app.repositories.workflow_state import (
    create_operation,
    find_operation_by_client_request_id,
    get_conversation_message_audit_details,
    get_operation_status,
    list_conversation_operations,
    list_conversations as repo_list_conversations,
    list_tasks as repo_list_tasks,
    update_operation_status,
)
from app.api.v1.agent_chat_dependencies import (
    StoreContext,
    require_permission,
    require_store_context,
)
from app.api.v1.agent_chat_helpers import (
    _call,
    _call_async,
    _save_simple_chat_message,
    _answer_catalog_issue_request,
    get_chat_symbol,
)
from app.schemas.agent import (
    AgentConfirmationRequest,
    AgentMessageRequest,
    ResearchTestRequest,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/agent-chat",
    tags=["Autonomous Shopify Agent"],
)


@router.post("/message")
async def send_agent_message(
    request: AgentMessageRequest,
    context: StoreContext = Depends(require_store_context("catalog:read", allow_legacy_fallback=True)),
):
    application_id = context.application_id
    shop_domain = context.shop_domain
    shopify_client = context.shopify_client
    store_profile = context.store_profile

    validate_conversation_fn = get_chat_symbol("validate_conversation", validate_conversation, globals())
    create_conversation_fn = get_chat_symbol("create_conversation", create_conversation, globals())
    classify_message_fn = get_chat_symbol("classify_message", classify_message, globals())
    save_simple_chat_message_fn = get_chat_symbol("_save_simple_chat_message", _save_simple_chat_message, globals())
    require_permission_fn = get_chat_symbol("require_permission", require_permission, globals())
    answer_catalog_issue_request_fn = get_chat_symbol("_answer_catalog_issue_request", _answer_catalog_issue_request, globals())
    run_merchant_agent_fn = get_chat_symbol("run_merchant_agent", run_merchant_agent, globals())

    try:
        if request.conversation_id:
            _call(
                validate_conversation_fn,
                request.conversation_id,
                application_id=application_id,
                shop_domain=shop_domain,
            )
            conversation_id = request.conversation_id
        else:
            conversation_id = _call(
                create_conversation_fn,
                application_id=application_id,
                shop_domain=shop_domain,
            )

        intent = classify_message_fn(request.message)

        if intent == "greeting":
            save_simple_chat_message_fn(
                conversation_id,
                "merchant",
                request.message,
                application_id,
                shop_domain=shop_domain,
            )

            reply = (
                "Hello! I am ProductRank AI, your autonomous Product SEO Management Agent. "
                "I can help you audit your Shopify catalog, identify product issues, improve "
                "descriptions, optimize SEO, and manage product improvement proposals. "
                "What would you like to work on today?"
            )

            save_simple_chat_message_fn(
                conversation_id,
                "agent",
                reply,
                application_id,
                shop_domain=shop_domain,
            )

            return {
                "task_id": None,
                "conversation_id": conversation_id,
                "status": "conversation",
                "result": {
                    "task_type": "greeting",
                    "message": reply,
                },
            }

        if intent == "inspect_single_product_prompt":
            save_simple_chat_message_fn(
                conversation_id,
                "merchant",
                request.message,
                application_id,
                shop_domain=shop_domain,
            )
            reply = (
                "Which product would you like me to inspect? Please provide the "
                "product title or Shopify product ID, and I will analyze its "
                "readiness score, description, SEO metadata, and images."
            )
            save_simple_chat_message_fn(
                conversation_id,
                "agent",
                reply,
                application_id,
                shop_domain=shop_domain,
            )
            return {
                "task_id": None,
                "conversation_id": conversation_id,
                "status": "needs_product_selection",
                "result": {
                    "task_type": "inspect_single_product_prompt",
                    "message": reply,
                    "shopify_updated": False,
                },
            }

        if intent == "continue_audit":
            from app.agent.task_manager import get_conversation_tasks
            save_simple_chat_message_fn(
                conversation_id,
                "merchant",
                request.message,
                application_id,
                shop_domain=shop_domain,
            )
            tasks = _call(
                get_conversation_tasks,
                conversation_id,
                limit=25,
                application_id=application_id,
                shop_domain=shop_domain,
            ) or []
            prev_audit = next(
                (
                    t for t in tasks
                    if isinstance(t, dict)
                    and isinstance(t.get("result"), dict)
                    and (
                        t["result"].get("audit_results") is not None
                        or t["result"].get("candidates") is not None
                        or t["result"].get("description_candidates") is not None
                        or t.get("status") in {"awaiting_research_permission", "awaiting_next_product", "awaiting_product_selection"}
                    )
                ),
                None,
            )
            if not prev_audit:
                reply = (
                    "There is no previous catalog audit in this conversation to continue. "
                    "You can ask me to 'Audit my catalog' or 'Find products with missing descriptions' to start a new analysis."
                )
                save_simple_chat_message_fn(
                    conversation_id,
                    "agent",
                    reply,
                    application_id,
                    shop_domain=shop_domain,
                )
                return {
                    "task_id": None,
                    "conversation_id": conversation_id,
                    "status": "completed",
                    "result": {
                        "task_type": "continue_audit",
                        "message": reply,
                        "shopify_updated": False,
                    },
                }

            prev_res = prev_audit.get("result") or {}
            prev_items = (
                prev_res.get("audit_results")
                or prev_res.get("candidates")
                or prev_res.get("description_candidates")
                or []
            )
            affected_count = len(prev_items)
            top_titles = ", ".join(
                (p.get("product_title") or p.get("title") or "Untitled")
                for p in prev_items[:3]
                if isinstance(p, dict)
            )
            if affected_count > 0:
                reply = (
                    f"Continuing from your previous audit ({affected_count} product(s) identified"
                    + (f", including {top_titles}" if top_titles else "")
                    + "). Select any product card action below to generate improvements, or reply with a specific product name."
                )
            else:
                reply = (
                    "Your previous catalog audit found no remaining issues across the inspected products. "
                    "You can run a fresh audit anytime by asking 'Audit my catalog'."
                )
            cont_result = {
                "task_type": "continue_audit",
                "message": reply,
                "audit_results": prev_items,
                "audit_summary": prev_res.get("audit_summary"),
                "catalog_summary": prev_res.get("catalog_summary"),
                "shopify_updated": False,
            }
            save_simple_chat_message_fn(
                conversation_id,
                "agent",
                reply,
                application_id,
                shop_domain=shop_domain,
            )
            return {
                "task_id": str(prev_audit.get("_id") or ""),
                "conversation_id": conversation_id,
                "status": "completed",
                "result": cont_result,
            }

        if intent in {
            "catalog_product_count",
            "catalog_issue_count",
            "catalog_issue_list",
            "catalog_issue_filter",
        }:
            if context.connection and "permissions" in context.connection:
                require_permission_fn(context.connection, "audit:read")

            return await answer_catalog_issue_request_fn(
                request.message,
                conversation_id,
                intent,
                application_id,
                shop_domain=shop_domain,
                shopify_client=shopify_client,
            )

        if intent == "unsupported_mutation":
            save_simple_chat_message_fn(
                conversation_id,
                "merchant",
                request.message,
                application_id,
                shop_domain=shop_domain,
            )

            reply = (
                "I can review product prices, SKUs, barcodes "
                "and inventory, but I don't change those fields. "
                "I can still identify product readiness issues "
                "and suggest safe content improvements."
            )

            save_simple_chat_message_fn(
                conversation_id,
                "agent",
                reply,
                application_id,
                shop_domain=shop_domain,
            )

            return {
                "task_id": None,
                "conversation_id": conversation_id,
                "status": "unsupported",
                "result": {
                    "task_type": "unsupported_mutation",
                    "message": reply,
                    "shopify_updated": False,
                },
            }

        from app.services.ai_usage_service import ai_usage_scope

        if request.client_request_id:
            existing_op = await run_blocking(
                "message_find_op_by_client_request_id",
                find_operation_by_client_request_id,
                request.client_request_id,
                application_id=application_id,
                shop_domain=shop_domain,
                pool="read",
                timeout=20.0,
            )
            if existing_op:
                return existing_op

        if request.async_mode:
            op = await run_blocking(
                "message_create_operation",
                create_operation,
                conversation_id=conversation_id,
                application_id=application_id,
                shop_domain=shop_domain,
                request_type=intent or "chat",
                product_ids=request.product_ids,
                client_request_id=request.client_request_id,
                operation_status="running",
                pool="read",
                timeout=20.0,
            )
            op_id = op["operation_id"]

            async def _run_bg_message():
                try:
                    with ai_usage_scope(
                        application_id=application_id,
                        shop_domain=shop_domain,
                        conversation_id=conversation_id,
                        feature="Agent Chat",
                    ):
                        resp = await asyncio.wait_for(
                            _call_async(
                                run_merchant_agent_fn,
                                request.message,
                                conversation_id=conversation_id,
                                application_id=application_id,
                                shop_domain=shop_domain,
                                shopify_client=shopify_client,
                                store_profile=store_profile,
                                scope=request.scope,
                                product_ids=request.product_ids,
                                target_fields=request.target_fields,
                            ),
                            timeout=150.0,
                        )
                    res_obj = resp.get("result") if isinstance(resp, dict) else {}
                    raw_status = str((resp or {}).get("status") or "").lower()
                    has_pending = bool(
                        isinstance(res_obj, dict)
                        and (res_obj.get("requires_merchant_approval") or res_obj.get("current_proposal_id"))
                    )
                    op_st = (
                        "failed"
                        if raw_status in {"failed", "error"}
                        else "awaiting_approval"
                        if has_pending or raw_status == "awaiting_confirmation"
                        else "completed"
                    )
                    update_operation_status(
                        op_id,
                        application_id=application_id,
                        shop_domain=shop_domain,
                        operation_status=op_st,
                        linked_task_id=(resp or {}).get("task_id") if isinstance(resp, dict) else None,
                        proposal_id=res_obj.get("current_proposal_id") if isinstance(res_obj, dict) else None,
                        result=res_obj if isinstance(res_obj, dict) else {"message": str(resp)},
                        result_reference={
                            "conversation_id": conversation_id,
                            "task_id": (resp or {}).get("task_id") if isinstance(resp, dict) else None,
                        },
                    )
                except Exception as bg_exc:
                    logger.exception("Async agent message operation failed: %s", op_id)
                    update_operation_status(
                        op_id,
                        application_id=application_id,
                        shop_domain=shop_domain,
                        operation_status="failed",
                        error_details=str(bg_exc),
                    )

            asyncio.create_task(_run_bg_message())
            return {
                **op,
                "result": {
                    "task_type": "operation_started",
                    "message": "Processing your request...",
                },
            }

        with ai_usage_scope(
            application_id=application_id,
            shop_domain=shop_domain,
            conversation_id=conversation_id,
            feature="Agent Chat",
        ):
            return await _call_async(
                run_merchant_agent_fn,
                request.message,
                conversation_id=conversation_id,
                application_id=application_id,
                shop_domain=shop_domain,
                shopify_client=shopify_client,
                store_profile=store_profile,
                scope=request.scope,
                product_ids=request.product_ids,
                target_fields=request.target_fields,
            )

    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    except HTTPException:
        raise

    except Exception as exc:
        logger.exception("Agent message processing failed")
        msg_lower = str(exc).lower()
        if "429" in msg_lower or "rate limit" in msg_lower or "throttled" in msg_lower:
            raise HTTPException(
                status_code=429,
                detail="Shopify API rate limit reached. Please wait a moment and try again.",
            )
        if "timeout" in msg_lower or "timed out" in msg_lower:
            raise HTTPException(
                status_code=504,
                detail="The request to Shopify timed out. Please try again.",
            )
        if "unauthorized" in msg_lower or "401" in msg_lower or "authentication" in msg_lower:
            raise HTTPException(
                status_code=401,
                detail="Store authentication expired or is invalid. Please reconnect your Shopify store.",
            )
        raise HTTPException(
            status_code=500,
            detail=(
                "Unable to process your request right now. "
                "Please try again."
            ),
        )


def _build_task_confirmation_payload(
    *,
    task_id: str | None,
    proposal_id: str | None,
    approved: bool,
    res_obj: dict | None,
    exec_st: str,
    ver_st: str,
    error_detail: str | None = None,
) -> dict:
    from datetime import datetime, timezone
    r = res_obj if isinstance(res_obj, dict) else {}
    approval_res = r.get("approval_result") if isinstance(r.get("approval_result"), dict) else {}
    product_title = (
        r.get("current_product_title")
        or approval_res.get("product_title")
        or (r.get("updated_product") or {}).get("title")
        or "Catalog Task"
    )
    conf_st = (
        "Confirmation failed"
        if exec_st == "failed" and not approved
        else "Confirmation failed"
        if error_detail
        else "Declined"
        if not approved
        else "Task confirmed"
    )
    exec_label = {
        "applied": "Applied",
        "rejected": "Not executed",
        "failed": "Execution failed",
        "in_progress": "In progress",
    }.get(exec_st, exec_st or "Not executed")
    ver_label = {
        "verified": "Verified",
        "verification_pending": "Verification pending",
        "failed": "Failed",
        "not_applicable": "Not applicable",
    }.get(ver_st, ver_st or "Not applied")
    return {
        "task_name": f"{'Approve & Apply' if approved else 'Decline'}: {product_title}",
        "task_id": task_id,
        "proposal_id": proposal_id or r.get("proposal_id"),
        "product_title": product_title,
        "requested_operation": "Apply approved changes to Shopify" if approved else "Decline proposal",
        "confirmation_status": conf_st,
        "execution_status": exec_label,
        "verification_status": ver_label,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "error": error_detail,
        "message": r.get("message") or error_detail or "",
    }


@router.post("/confirm")
async def confirm_agent_task(
    request: AgentConfirmationRequest,
    context: StoreContext = Depends(require_store_context("tasks:confirm", allow_legacy_fallback=True)),
):
    import time as _time
    _timing_log = logging.getLogger("timing")
    _route_t0 = _time.perf_counter()
    _timing_log.warning(
        "[TIMING] POST /confirm entry proposal_id=%s client_request_id=%s async_mode=%s",
        request.proposal_id,
        request.client_request_id,
        request.async_mode,
    )
    confirm_merchant_task_fn = get_chat_symbol("confirm_merchant_task", confirm_merchant_task, globals())
    save_message_fn = get_chat_symbol("save_message", save_message, globals())
    try:
        from app.services.ai_usage_service import ai_usage_scope

        if request.client_request_id:
            _find_t0 = _time.perf_counter()
            existing_op = await run_blocking(
                "confirm_find_op_by_client_request_id",
                find_operation_by_client_request_id,
                request.client_request_id,
                application_id=context.application_id,
                shop_domain=context.shop_domain,
                pool="read",
                timeout=20.0,
            )
            _timing_log.warning(
                "[TIMING] POST /confirm find_operation_by_client_request_id operation_id=%s proposal_id=%s %.3fs",
                (existing_op or {}).get("operation_id"),
                request.proposal_id,
                _time.perf_counter() - _find_t0,
            )
            if existing_op:
                _timing_log.warning(
                    "[TIMING] POST /confirm exit (existing) operation_id=%s proposal_id=%s %.3fs",
                    existing_op.get("operation_id"),
                    request.proposal_id,
                    _time.perf_counter() - _route_t0,
                )
                return existing_op

        if request.async_mode:
            _create_t0 = _time.perf_counter()
            op = await run_blocking(
                "confirm_create_operation",
                create_operation,
                conversation_id=request.conversation_id,
                application_id=context.application_id,
                shop_domain=context.shop_domain,
                request_type="proposal_approval",
                proposal_id=request.proposal_id,
                client_request_id=request.client_request_id,
                operation_status="running",
                pool="read",
                timeout=20.0,
            )
            op_id = op["operation_id"]
            _timing_log.warning(
                "[TIMING] POST /confirm create_operation operation_id=%s proposal_id=%s %.3fs",
                op_id,
                request.proposal_id,
                _time.perf_counter() - _create_t0,
            )

            async def _run_bg_confirm():
                raw_status = ""
                try:
                    with ai_usage_scope(
                        application_id=context.application_id,
                        shop_domain=context.shop_domain,
                        conversation_id=request.conversation_id,
                        feature="Product Optimization",
                    ):
                        import inspect as _inspect
                        _confirm_kwargs: dict[str, Any] = {
                            "task_id": request.task_id,
                            "approved": request.approved,
                            "application_id": context.application_id,
                            "shop_domain": context.shop_domain,
                            "shopify_client": context.shopify_client,
                            "proposal_id": request.proposal_id,
                            "proposal_ids": request.proposal_ids,
                        }
                        try:
                            _csig = _inspect.signature(confirm_merchant_task_fn)
                            if "operation_id" in _csig.parameters or any(
                                p.kind == _inspect.Parameter.VAR_KEYWORD
                                for p in _csig.parameters.values()
                            ):
                                _confirm_kwargs["operation_id"] = op_id
                        except Exception:
                            pass
                        resp = await asyncio.wait_for(
                            _call_async(confirm_merchant_task_fn, **_confirm_kwargs),
                            timeout=600.0,
                        )
                    res_obj = (resp or {}).get("result") if isinstance(resp, dict) else {}
                    raw_status = str((resp or {}).get("status") or "").lower()

                    bulk_result = (
                    res_obj.get("bulk_approval_result")
                    if isinstance(res_obj, dict)
                    else None
                    )

                    bulk_is_present = isinstance(bulk_result, dict)

                    if bulk_is_present:
                        bulk_approved = (
                            bulk_result.get("approved_proposals")
                            or bulk_result.get("approved")
                            or []
                        )
                        bulk_failed = (
                            bulk_result.get("failed_proposals")
                            or bulk_result.get("failed")
                            or []
                        )
                        bulk_skipped = (
                            bulk_result.get("skipped_proposals")
                            or bulk_result.get("skipped")
                            or []
                        )

                        bulk_verified_count = sum(
                            1 for item in bulk_approved
                            if isinstance(item, dict) and item.get("verified") is True
                        )
                        bulk_failed_count = len(bulk_failed)
                        bulk_skipped_count = len(bulk_skipped)

                        # Compare every selected proposal with exactly one returned result.
                        requested_proposal_ids = {
                            str(pid) for pid in (request.proposal_ids or [])
                            if pid is not None
                        }
                        
                        bulk_result_items = [
                            item for item in (bulk_approved + bulk_failed + bulk_skipped)
                            if isinstance(item, dict)
                        ]
                        
                        bulk_result_ids = [
                            str(item.get("proposal_id") or item.get("_id") or item.get("id"))
                            for item in bulk_result_items
                            if item.get("proposal_id") or item.get("_id") or item.get("id")
                        ]
                        
                        bulk_verified_ids = {
                            str(item.get("proposal_id") or item.get("_id") or item.get("id"))
                            for item in bulk_approved
                            if isinstance(item, dict)
                            and item.get("verified") is True
                            and (item.get("proposal_id") or item.get("_id") or item.get("id"))
                        }
                        
                        bulk_all_verified = (
                            bool(requested_proposal_ids)
                            and len(bulk_result_ids) == len(set(bulk_result_ids))
                            and set(bulk_result_ids) == requested_proposal_ids
                            and bulk_verified_ids == requested_proposal_ids
                            and bulk_failed_count == 0
                            and bulk_skipped_count == 0
                            and bulk_verified_count == len(bulk_approved)
                        )

                        shopify_ok = bulk_all_verified
                    else:
                        shopify_ok = bool(
                            isinstance(res_obj, dict)
                            and res_obj.get("shopify_updated") is True
                        )
                    if bulk_is_present and request.approved:
                        op_st = "completed"

                        if bulk_all_verified:
                            exec_st = "applied"
                            ver_st = "verified"
                        elif bulk_verified_count > 0:
                            exec_st = "partial"
                            ver_st = "partial"
                        elif bulk_failed_count > 0 or bulk_skipped_count > 0:
                            exec_st = "failed"
                            ver_st = "partial"
                        else:
                            exec_st = "failed"
                            ver_st = "verification_pending"

                    elif raw_status == "verification_required":
                        op_st = "verification_pending"
                        exec_st = "applied"
                        ver_st = "verification_pending"

                    elif not request.approved:
                        op_st = "completed"
                        exec_st = "rejected"
                        ver_st = "not_applicable"

                    elif shopify_ok:
                        op_st = "completed"
                        exec_st = "applied"
                        ver_st = "verified"

                    else:
                        op_st = "failed" if raw_status in {"failed", "error"} else "completed"
                        exec_st = "failed" if raw_status in {"failed", "error"} else "applied"
                        ver_st = "failed" if raw_status in {"failed", "error"} else "verification_pending"

                    save_task_id = request.task_id or (
                        resp.get("task_id") if isinstance(resp, dict) else None
                    )
                    conv_id = (
                        resp.get("conversation_id") if isinstance(resp, dict) else None
                    ) or request.conversation_id
                    task_conf = _build_task_confirmation_payload(
                        task_id=save_task_id,
                        proposal_id=request.proposal_id,
                        approved=request.approved,
                        res_obj=res_obj if isinstance(res_obj, dict) else None,
                        exec_st=exec_st,
                        ver_st=ver_st,
                        error_detail=(
                            res_obj.get("message")
                            if isinstance(res_obj, dict) and op_st == "failed"
                            else None
                        ),
                    )
                    if isinstance(res_obj, dict):
                        res_obj = {**res_obj, "task_confirmation": task_conf}

                    if conv_id and isinstance(res_obj, dict) and res_obj.get("message") and save_message_fn:
                        try:
                            ack_data = dict(res_obj)
                            ack_data["proposals"] = []
                            ack_data["requires_merchant_approval"] = False
                            ack_data["task_confirmation"] = task_conf
                            await run_blocking(
                                "confirm_save_message",
                                _call,
                                save_message_fn,
                                save_task_id,
                                "agent",
                                res_obj["message"],
                                conversation_id=conv_id,
                                data=ack_data,
                                application_id=context.application_id,
                                shop_domain=context.shop_domain,
                                pool="bg",
                                proposal_id=request.proposal_id,
                                operation_id=op_id,
                                timeout=20.0,
                            )
                        except Exception:
                            pass

                    await run_blocking(
                        "confirm_update_operation_status",
                        update_operation_status,
                        op_id,
                        application_id=context.application_id,
                        shop_domain=context.shop_domain,
                        operation_status=op_st,
                        execution_status=exec_st,
                        verification_status=ver_st,
                        linked_task_id=save_task_id,
                        result=res_obj if isinstance(res_obj, dict) else {},
                        pool="bg",
                        proposal_id=request.proposal_id,
                        operation_id=op_id,
                        timeout=20.0,
                    )
                except Exception as bg_exc:
                    logger.exception("Async confirmation operation failed: %s", op_id)
                    err_text = (
                        "Confirmation timed out while waiting for Shopify response."
                        if isinstance(bg_exc, asyncio.TimeoutError)
                        else str(bg_exc) or "Confirmation could not be processed."
                    )
                    task_conf = _build_task_confirmation_payload(
                        task_id=request.task_id,
                        proposal_id=request.proposal_id,
                        approved=request.approved,
                        res_obj=None,
                        exec_st="failed",
                        ver_st="failed",
                        error_detail=err_text,
                    )
                    if request.conversation_id and save_message_fn:
                        try:
                            await run_blocking(
                                "confirm_save_error_message",
                                _call,
                                save_message_fn,
                                request.task_id,
                                "agent",
                                f"Task confirmation failed: {err_text}",
                                conversation_id=request.conversation_id,
                                data={
                                    "task_type": "task_confirmation_failed",
                                    "task_confirmation": task_conf,
                                    "shopify_updated": False,
                                    "proposals": [],
                                },
                                application_id=context.application_id,
                                shop_domain=context.shop_domain,
                                pool="bg",
                                proposal_id=request.proposal_id,
                                operation_id=op_id,
                                timeout=20.0,
                            )
                        except Exception:
                            pass
                    await run_blocking(
                        "confirm_update_operation_failed",
                        update_operation_status,
                        op_id,
                        application_id=context.application_id,
                        shop_domain=context.shop_domain,
                        operation_status="failed",
                        execution_status="failed",
                        verification_status="failed",
                        error_details=err_text,
                        result={"task_confirmation": task_conf, "message": err_text},
                        pool="bg",
                        proposal_id=request.proposal_id,
                        operation_id=op_id,
                        timeout=20.0,
                    )

            _bg_task = asyncio.create_task(_run_bg_confirm())
            try:
                from app.main import track_background_task
                track_background_task(_bg_task)
            except Exception:
                pass
            _timing_log.warning(
                "[TIMING] POST /confirm exit (async) operation_id=%s proposal_id=%s %.3fs",
                op_id,
                request.proposal_id,
                _time.perf_counter() - _route_t0,
            )
            return {
                **op,
                "result": {
                    "task_type": "operation_started",
                    "message": "Applying approved changes...",
                },
            }

        with ai_usage_scope(
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            feature="Product Optimization",
        ):
            response = await _call_async(
                confirm_merchant_task_fn,
                task_id=request.task_id,
                approved=request.approved,
                application_id=context.application_id,
                shop_domain=context.shop_domain,
                shopify_client=context.shopify_client,
                proposal_id=request.proposal_id,
                proposal_ids=request.proposal_ids,
            )
        if isinstance(response, dict) and response.get("conversation_id"):
            conv_id = response["conversation_id"]
            res = response.get("result") or {}
            msg = res.get("message")
            if msg and save_message_fn:
                try:
                    ack_data = dict(res)
                    # The original task message already retains and updates the proposal cards.
                    # Do not duplicate proposal cards into the completion acknowledgment message.
                    ack_data["proposals"] = []
                    ack_data["requires_merchant_approval"] = False
                    save_task_id = request.task_id or (response.get("task_id") if isinstance(response, dict) else None)
                    _call(
                        save_message_fn,
                        save_task_id,
                        "agent",
                        msg,
                        conversation_id=conv_id,
                        data=ack_data,
                        application_id=context.application_id,
                        shop_domain=context.shop_domain,
                    )
                except Exception:
                    pass
        return response

    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    except Exception:
        logger.exception("Agent confirmation failed")
        raise HTTPException(
            status_code=500,
            detail=(
                "Confirmation could not be processed. "
                "Check the backend logs for details."
            ),
        )


@router.post("/research-test")
async def test_product_research(
    request: ResearchTestRequest,
    context: StoreContext = Depends(require_store_context("catalog:read", allow_legacy_fallback=True)),
):
    research_product_evidence_fn = get_chat_symbol("research_product_evidence", research_product_evidence, globals())
    try:
        return await _call_async(
            research_product_evidence_fn,
            request.product_id,
            shopify_client=context.shopify_client,
            shop_domain=context.shop_domain,
            application_id=context.application_id,
        )

    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    except Exception:
        logger.exception("Product research test failed")
        raise HTTPException(
            status_code=500,
            detail="Product research failed. Check the backend logs for details.",
        )


@router.get("/products/{product_id}/details")
async def get_product_details(
    product_id: str,
    context: StoreContext = Depends(require_store_context("catalog:read", allow_legacy_fallback=True)),
):
    """Retrieve complete live Shopify product details, issues, and smart recommendations for View Details modal."""
    clean_id = (product_id or "").strip()
    if not clean_id or clean_id in {"undefined", "null", "none"}:
        raise HTTPException(status_code=400, detail="A valid Shopify product ID is required.")

    shopify_client = context.shopify_client
    if not shopify_client:
        raise HTTPException(
            status_code=503,
            detail="Shopify store connection is unavailable. Please reconnect your store.",
        )

    try:
        from app.agent.auditor import audit_product
        from app.agent.product_intelligence import build_product_details_payload
        from app.db.mongodb import proposal_collection
        from app.schemas.shopify_connection import normalize_shop_domain

        product = await shopify_client.get_product_by_id(clean_id)
        if not product:
            raise HTTPException(status_code=404, detail="Product not found in Shopify store.")

        readiness = audit_product(product)

        proposals: list[dict] = []
        try:
            resolved_store = normalize_shop_domain(context.shop_domain) if context.shop_domain else None
            query: dict = {"product_id": {"$regex": f"{clean_id.rstrip('/').split('/')[-1]}$"}}
            if resolved_store:
                query["store"] = resolved_store
            if context.application_id:
                query["application_id"] = context.application_id
            proposals = list(proposal_collection.find(query).limit(20))
        except Exception:
            logger.warning("Could not load proposal history for product details", exc_info=True)

        return {"product": build_product_details_payload(product, readiness, proposals)}
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        logger.exception("Failed to retrieve product details for %s", clean_id)
        msg_lower = str(exc).lower()
        if "429" in msg_lower or "rate limit" in msg_lower or "throttled" in msg_lower:
            raise HTTPException(status_code=429, detail="Shopify rate limit reached. Please try again shortly.")
        if "timeout" in msg_lower or "timed out" in msg_lower:
            raise HTTPException(status_code=504, detail="Timed out retrieving product details from Shopify.")
        raise HTTPException(
            status_code=502,
            detail="Unable to retrieve product details. Please try again.",
        )


async def _build_store_metadata(context: StoreContext) -> dict:
    """Return safe, non-sensitive store & OAuth scope metadata for the connected Shopify store."""
    conn = context.connection if isinstance(context.connection, dict) else {}
    raw_granted = conn.get("scopes") or conn.get("granted_scopes") or conn.get("scope") or []
    if isinstance(raw_granted, str):
        granted_scopes = [s.strip() for s in raw_granted.split(",") if s.strip()]
    elif isinstance(raw_granted, list):
        granted_scopes = [str(s).strip() for s in raw_granted if str(s).strip()]
    else:
        granted_scopes = []

    shop_info: dict = {}
    if context.shopify_client and hasattr(context.shopify_client, "test_connection"):
        try:
            shop_info = await context.shopify_client.test_connection() or {}
        except Exception:
            shop_info = {}

    return {
        "shop_domain": context.shop_domain or "",
        "shop_name": shop_info.get("name") or context.shop_domain or "",
        "currency": shop_info.get("currencyCode") or "",
        "country": (shop_info.get("billingAddress") or {}).get("country") if isinstance(shop_info.get("billingAddress"), dict) else "",
        "timezone": shop_info.get("ianaTimezone") or "",
        "connection_status": "connected" if context.shopify_client else "disconnected",
        "auth_status": "authenticated" if context.application_id else "unauthenticated",
        "registered_scopes": ["write_products", "write_metaobjects", "write_metaobject_definitions"],
        "granted_scopes": granted_scopes,
    }


_INTELLIGENCE_CACHE: dict[tuple[str, str], tuple[float, dict]] = {}
_INTELLIGENCE_CACHE_LOCK = threading.Lock()
_INTELLIGENCE_INFLIGHT_LOCKS: dict[tuple[str, str], asyncio.Lock] = {}
_INTELLIGENCE_CACHE_TTL_SECONDS = 600.0


@router.get("/intelligence")
async def get_catalog_intelligence(
    refresh: bool = False,
    cache_only: bool = False,
    context: StoreContext = Depends(require_store_context("catalog:read", allow_legacy_fallback=True)),
):
    """Return Product Intelligence Center data: health scores, smart priorities, recommendations, and improvement tracking."""
    shopify_client = context.shopify_client
    if not shopify_client:
        raise HTTPException(
            status_code=503,
            detail="Shopify store connection is unavailable. Please reconnect your store.",
        )

    cache_key = (
        str(context.application_id or "").strip(),
        str(context.shop_domain or "").strip().lower(),
    )
    if not refresh:
        now_mono = time.monotonic()
        with _INTELLIGENCE_CACHE_LOCK:
            cached = _INTELLIGENCE_CACHE.get(cache_key)
            if cached and cached[0] > now_mono:
                return {**cached[1], "cached": True}
        if cache_only:
            # Build fast persisted metrics from the latest audit & proposals so Dashboard never shows '—' when data exists
            try:
                def _load_persisted_cache_only_summary():
                    from app.db.mongodb import proposal_collection
                    from app.repositories.workflow_state import message_collection
                    from app.schemas.shopify_connection import normalize_shop_domain

                    resolved_store = normalize_shop_domain(context.shop_domain) if context.shop_domain else None
                    msg_q: dict = {"role": "agent", "data.task_type": "audit_catalog"}
                    prop_q: dict = {"$or": [{"lifecycle_status": "verified"}, {"verified": True}]}
                    if resolved_store:
                        msg_q["store"] = resolved_store
                        prop_q["store"] = resolved_store
                    if context.application_id:
                        msg_q["application_id"] = context.application_id
                        prop_q["application_id"] = context.application_id

                    latest_audit_msg = message_collection.find_one(
                        msg_q,
                        {"data.audit_summary": 1, "data.catalog_summary": 1, "created_at": 1},
                        sort=[("created_at", -1)],
                    )
                    audit_sum = (
                        (latest_audit_msg or {}).get("data", {}).get("audit_summary")
                        or (latest_audit_msg or {}).get("data", {}).get("catalog_summary")
                        or {}
                    )
                    verified_props = list(
                        proposal_collection.find(prop_q, {"product_id": 1}).limit(500)
                    )
                    optimized_count = len({
                        str(p.get("product_id") or "").rstrip("/").split("/")[-1]
                        for p in verified_props
                        if p.get("product_id")
                    })
                    if audit_sum:
                        return {
                            "cached": True,
                            "source": "persisted_audit",
                            "needs_refresh": False,
                            "summary": {
                                "total_products": audit_sum.get("total_products", 0),
                                "optimized_products": optimized_count,
                                "average_health_score": (
                                    audit_sum.get("average_health_score")
                                    or audit_sum.get("average_readiness_score")
                                    or audit_sum.get("health_score")
                                    or audit_sum.get("readiness_score")
                                    or 0
                                ),
                                "critical_products": audit_sum.get("critical_products", 0),
                                "warning_products": audit_sum.get("warning_products") or audit_sum.get("products_with_issues") or 0,
                                "healthy_products": audit_sum.get("healthy_products") or audit_sum.get("ready_products") or 0,
                                "total_audited_products": audit_sum.get("total_products", 0),
                            },
                            "products": [],
                        }
                    return None

                persisted = await asyncio.to_thread(_load_persisted_cache_only_summary)
                if persisted:
                    return persisted
            except Exception:
                logger.warning("Persisted dashboard summary lookup failed", exc_info=True)
            return {
                "cached": False,
                "needs_refresh": True,
                "summary": None,
                "products": [],
            }

    with _INTELLIGENCE_CACHE_LOCK:
        store_lock = _INTELLIGENCE_INFLIGHT_LOCKS.setdefault(cache_key, asyncio.Lock())

    async with store_lock:
        if not refresh:
            now_mono = time.monotonic()
            with _INTELLIGENCE_CACHE_LOCK:
                cached = _INTELLIGENCE_CACHE.get(cache_key)
                if cached and cached[0] > now_mono:
                    return {**cached[1], "cached": True}

        try:
            from app.agent.product_intelligence import build_catalog_intelligence
            from app.agent.tools import audit_catalog_tool
            from app.db.mongodb import proposal_collection
            from app.schemas.shopify_connection import normalize_shop_domain

            report, store_meta = await asyncio.gather(
                audit_catalog_tool(
                    shopify_client=shopify_client,
                    application_id=context.application_id,
                ),
                _build_store_metadata(context),
            )
            audit_results = report.get("results") or []

            proposals: list[dict] = []
            try:
                resolved_store = normalize_shop_domain(context.shop_domain) if context.shop_domain else None
                query: dict = {}
                if resolved_store:
                    query["store"] = resolved_store
                if context.application_id:
                    query["application_id"] = context.application_id
                proposals = list(proposal_collection.find(query).limit(200))
            except Exception:
                logger.warning("Could not load proposal history for intelligence center", exc_info=True)

            payload = {
                **build_catalog_intelligence(audit_results, proposals),
                "store": store_meta,
                "cached": False,
            }
            with _INTELLIGENCE_CACHE_LOCK:
                _INTELLIGENCE_CACHE[cache_key] = (
                    time.monotonic() + _INTELLIGENCE_CACHE_TTL_SECONDS,
                    payload,
                )
            return payload
        except HTTPException:
            raise
        except Exception as exc:
            logger.exception("Failed to build catalog intelligence")
            msg_lower = str(exc).lower()
            if "429" in msg_lower or "rate limit" in msg_lower or "throttled" in msg_lower:
                raise HTTPException(status_code=429, detail="Shopify rate limit reached. Please try again shortly.")
            if "timeout" in msg_lower or "timed out" in msg_lower:
                raise HTTPException(status_code=504, detail="Timed out scanning catalog from Shopify.")
            raise HTTPException(
                status_code=502,
                detail="Unable to load Product Intelligence data. Please try again.",
            )


@router.get("/products/search")
async def search_shopify_products(
    query: str = "",
    limit: int = 20,
    context: StoreContext = Depends(require_store_context("catalog:read", allow_legacy_fallback=True)),
):
    """Search live Shopify products by title or fetch recent catalog products."""
    shopify_client = context.shopify_client
    if not shopify_client:
        return {"products": []}
    try:
        if query.strip():
            raw_products = await shopify_client.search_products_by_title(query.strip())
        else:
            raw_products = await shopify_client.get_products(limit=limit)

        products = []
        for p in raw_products or []:
            if isinstance(p, dict):
                gid = p.get("id") or ""
                num_id = gid.split("/")[-1] if "/" in gid else gid
                featured = p.get("featuredImage") or {}
                img_url = featured.get("url") if isinstance(featured, dict) else ""
                products.append({
                    "id": gid,
                    "numeric_id": num_id,
                    "title": p.get("title") or "Untitled Product",
                    "vendor": p.get("vendor") or "",
                    "product_type": p.get("productType") or "",
                    "image_url": img_url,
                })
        return {"products": products[:limit]}
    except Exception as exc:
        logger.warning(f"Live product search failed: {exc}")
        return {"products": []}


@router.get("/conversations")
def read_conversations(
    limit: int = 20,
    context: StoreContext = Depends(require_store_context("tasks:read", allow_legacy_fallback=True)),
):
    """List recent conversations scoped to the active store."""
    try:
        convs = repo_list_conversations(
            limit=limit,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
        )
        return {"conversations": convs}
    except Exception:
        logger.exception("Failed to list conversations")
        raise HTTPException(status_code=500, detail="Could not list conversations.")


@router.get("/tasks")
async def read_tasks(
    limit: int = 20,
    context: StoreContext = Depends(require_store_context("tasks:read", allow_legacy_fallback=True)),
):
    """List recent tasks scoped to the active store."""
    try:
        tasks = repo_list_tasks(
            limit=limit,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
        )
        return {"tasks": tasks}
    except Exception:
        logger.exception("Failed to list tasks")
        raise HTTPException(status_code=500, detail="Could not list tasks.")


@router.get("/operations/by-client-request/{client_request_id}")
async def read_operation_by_client_request(
    client_request_id: str,
    context: StoreContext = Depends(require_store_context("tasks:read", allow_legacy_fallback=True)),
):
    """Resolve an existing operation by client_request_id for idempotent recovery."""
    op = await run_blocking(
        "get_operation_by_client_request_id",
        find_operation_by_client_request_id,
        client_request_id,
        application_id=context.application_id,
        shop_domain=context.shop_domain,
        pool="read",
        timeout=20.0,
    )
    if not op:
        raise HTTPException(status_code=404, detail="Operation not found for this client_request_id.")
    return op


@router.get("/operations/{operation_id}")
async def read_operation_status(
    operation_id: str,
    context: StoreContext = Depends(require_store_context("tasks:read", allow_legacy_fallback=True)),
):
    """Retrieve persisted status and result of a long-running operation."""
    try:
        op = await run_blocking(
            "get_operation_status",
            get_operation_status,
            operation_id,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            pool="read",
            operation_id=operation_id,
            timeout=20.0,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not op:
        raise HTTPException(status_code=404, detail="Operation not found for this store.")
    return op


@router.get("/conversations/{conversation_id}/operations")
def read_conversation_operations(
    conversation_id: str,
    limit: int = 10,
    context: StoreContext = Depends(require_store_context("tasks:read", allow_legacy_fallback=True)),
):
    """List recent/active operations for a conversation to survive browser refreshes."""
    try:
        ops = list_conversation_operations(
            conversation_id,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            limit=limit,
        )
        return {"operations": ops}
    except Exception:
        logger.exception("Failed to list conversation operations")
        raise HTTPException(status_code=500, detail="Could not list conversation operations.")


@router.get("/conversations/{conversation_id}/messages")
def read_conversation_messages(
    conversation_id: str,
    limit: int = settings.CONVERSATION_HISTORY_LIMIT,
    before_id: str | None = None,
    skip: int = 0,
    context: StoreContext = Depends(require_store_context("tasks:read", allow_legacy_fallback=True)),
):
    get_conversation_messages_fn = get_chat_symbol("get_conversation_messages", get_conversation_messages, globals())
    try:
        kwargs = {
            "conversation_id": conversation_id,
            "limit": limit,
            "application_id": context.application_id,
            "shop_domain": context.shop_domain,
        }
        if before_id:
            kwargs["before_id"] = before_id
        if skip:
            kwargs["skip"] = skip

        msgs = _call(
            get_conversation_messages_fn,
            **kwargs,
        )
        has_more = isinstance(msgs, list) and len(msgs) >= max(1, int(limit or 1))
        next_before_id = msgs[0].get("id") if (has_more and msgs and isinstance(msgs[0], dict)) else None
        return {
            "conversation_id": conversation_id,
            "messages": msgs,
            "has_more": bool(has_more and next_before_id),
            "next_before_id": next_before_id,
        }

    except ValueError as exc:
        msg = str(exc)
        status_code = 400 if "invalid" in msg.lower() else 404
        raise HTTPException(status_code=status_code, detail=msg)

    except Exception:
        logger.exception("Conversation history could not be loaded")
        raise HTTPException(
            status_code=500,
            detail="Conversation history could not be loaded.",
        )


@router.get("/conversations/{conversation_id}/messages/{message_id}/details")
async def read_conversation_message_details(
    conversation_id: str,
    message_id: str,
    page: int = 1,
    limit: int = 20,
    context: StoreContext = Depends(require_store_context("tasks:read", allow_legacy_fallback=True)),
):
    """Retrieve paginated full audit details for a single message on demand."""
    try:
        return _call(
            get_conversation_message_audit_details,
            conversation_id,
            message_id,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            page=page,
            limit=limit,
        )
    except ValueError as exc:
        msg = str(exc)
        status_code = 400 if "invalid" in msg.lower() else 404
        raise HTTPException(status_code=status_code, detail=msg)
    except Exception:
        logger.exception("Message audit details could not be loaded")
        raise HTTPException(
            status_code=500,
            detail="Detailed audit results could not be loaded.",
        )


@router.delete("/conversations")
async def remove_all_conversations(
    context: StoreContext = Depends(require_store_context("tasks:confirm", allow_legacy_fallback=True)),
):
    """Permanently delete all conversations and messages for the current store only."""
    try:
        from app.repositories.workflow_state import delete_all_conversations

        result = await asyncio.to_thread(
            delete_all_conversations,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
        )
        return {"success": True, **result}
    except Exception:
        logger.exception("Failed to delete all conversations")
        raise HTTPException(status_code=500, detail="Failed to delete conversations.")


@router.delete("/conversations/{conversation_id}")
async def remove_conversation(
    conversation_id: str,
    context: StoreContext = Depends(require_store_context("tasks:confirm", allow_legacy_fallback=True)),
):
    """Permanently delete a conversation and its messages with strict store isolation."""
    try:
        deleted = delete_conversation(
            conversation_id=conversation_id,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
        )
        if not deleted:
            raise HTTPException(status_code=404, detail="Conversation could not be deleted.")
        return {
            "success": True,
            "message": "Conversation and its messages were successfully deleted.",
            "conversation_id": conversation_id,
        }
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception:
        logger.exception("Failed to delete conversation")
        raise HTTPException(status_code=500, detail="Failed to delete conversation.")


@router.delete("/conversations/{conversation_id}/messages/{message_id}")
async def remove_conversation_message(
    conversation_id: str,
    message_id: str,
    context: StoreContext = Depends(require_store_context("tasks:confirm", allow_legacy_fallback=True)),
):
    """Permanently delete an individual message with parent conversation and store validation."""
    try:
        deleted = delete_message(
            message_id=message_id,
            conversation_id=conversation_id,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
        )
        if not deleted:
            raise HTTPException(status_code=404, detail="Message could not be deleted.")
        return {
            "success": True,
            "message": "Message was successfully deleted.",
            "conversation_id": conversation_id,
            "message_id": message_id,
        }
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception:
        logger.exception("Failed to delete message")
        raise HTTPException(status_code=500, detail="Failed to delete message.")


# ---------------------------------------------------------------------------
# Phase 4 Merchant Guidelines & Rules Endpoints
# ---------------------------------------------------------------------------

@router.post("/rules", status_code=201)
async def create_guideline(
    payload: dict,
    context: StoreContext = Depends(require_store_context("proposals:write", allow_legacy_fallback=True)),
):
    """Create a natural-language guideline/rule for the authenticated store."""
    from app.repositories.merchant_rules import create_merchant_rule
    rule_text = payload.get("rule_text") or ""
    category = payload.get("category") or "general"
    is_active = payload.get("is_active", True)
    try:
        rule = create_merchant_rule(
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            rule_text=rule_text,
            category=category,
            is_active=is_active,
        )
        return rule
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception:
        logger.exception("Failed to create merchant rule")
        raise HTTPException(status_code=500, detail="Failed to create merchant rule.")


@router.get("/rules")
def list_guidelines(
    active_only: bool = False,
    context: StoreContext = Depends(require_store_context("catalog:read", allow_legacy_fallback=True)),
):
    """List all guidelines or active-only guidelines for the authenticated store."""
    from app.repositories.merchant_rules import list_merchant_rules
    try:
        rules = list_merchant_rules(
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            active_only=active_only,
        )
        return {"rules": rules, "count": len(rules)}
    except Exception:
        logger.exception("Failed to list merchant rules")
        raise HTTPException(status_code=500, detail="Failed to list merchant rules.")


@router.get("/rules/{rule_id}")
async def get_guideline(
    rule_id: str,
    context: StoreContext = Depends(require_store_context("catalog:read", allow_legacy_fallback=True)),
):
    """Retrieve a single rule scoped to the authenticated store."""
    from app.repositories.merchant_rules import get_merchant_rule
    try:
        rule = get_merchant_rule(
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            rule_id=rule_id,
        )
        if not rule:
            raise HTTPException(status_code=404, detail="Rule not found.")
        return rule
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to get merchant rule")
        raise HTTPException(status_code=500, detail="Failed to get merchant rule.")


@router.put("/rules/{rule_id}")
async def update_guideline(
    rule_id: str,
    payload: dict,
    context: StoreContext = Depends(require_store_context("proposals:write", allow_legacy_fallback=True)),
):
    """Update rule text, category, or active status."""
    from app.repositories.merchant_rules import update_merchant_rule
    try:
        rule = update_merchant_rule(
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            rule_id=rule_id,
            rule_text=payload.get("rule_text"),
            category=payload.get("category"),
            is_active=payload.get("is_active"),
        )
        if not rule:
            raise HTTPException(status_code=404, detail="Rule not found.")
        return rule
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to update merchant rule")
        raise HTTPException(status_code=500, detail="Failed to update merchant rule.")


@router.delete("/rules/{rule_id}")
async def delete_guideline(
    rule_id: str,
    context: StoreContext = Depends(require_store_context("proposals:write", allow_legacy_fallback=True)),
):
    """Delete a rule scoped to the authenticated store."""
    from app.repositories.merchant_rules import delete_merchant_rule
    try:
        deleted = delete_merchant_rule(
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            rule_id=rule_id,
        )
        if not deleted:
            raise HTTPException(status_code=404, detail="Rule not found.")
        return {"status": "deleted", "rule_id": rule_id}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to delete merchant rule")
        raise HTTPException(status_code=500, detail="Failed to delete merchant rule.")


@router.patch("/rules/{rule_id}/status")
async def toggle_guideline_status(
    rule_id: str,
    payload: dict,
    context: StoreContext = Depends(require_store_context("proposals:write", allow_legacy_fallback=True)),
):
    """Enable or disable a rule for the authenticated store."""
    from app.repositories.merchant_rules import toggle_merchant_rule
    is_active = payload.get("is_active")
    if is_active is None:
        raise HTTPException(status_code=400, detail="'is_active' boolean field is required.")
    try:
        rule = toggle_merchant_rule(
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            rule_id=rule_id,
            is_active=bool(is_active),
        )
        if not rule:
            raise HTTPException(status_code=404, detail="Rule not found.")
        return rule
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to toggle rule status")
        raise HTTPException(status_code=500, detail="Failed to toggle rule status.")


# ---------------------------------------------------------------------------
# Phase 4 Store-Specific Memory Endpoints
# ---------------------------------------------------------------------------

@router.post("/memory", status_code=201)
async def record_store_memory(
    payload: dict,
    context: StoreContext = Depends(require_store_context("proposals:write", allow_legacy_fallback=True)),
):
    """Record an explicit memory/preference for the authenticated store."""
    from app.repositories.store_memory import create_memory
    try:
        memory = create_memory(
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            title=payload.get("title") or "",
            content=payload.get("content") or "",
            memory_type=payload.get("memory_type", "brand_preference"),
            tags=payload.get("tags", []),
            source=payload.get("source", "merchant_instruction"),
        )
        return memory
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception:
        logger.exception("Failed to record store memory")
        raise HTTPException(status_code=500, detail="Failed to record store memory.")


@router.get("/memory")
async def list_store_memories(
    memory_type: str | None = None,
    status: str = "active",
    limit: int = 50,
    context: StoreContext = Depends(require_store_context("catalog:read", allow_legacy_fallback=True)),
):
    """List persistent memories for the authenticated store."""
    from app.repositories.store_memory import list_memories
    try:
        memories = list_memories(
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            memory_type=memory_type,
            status=status,
            limit=limit,
        )
        return {"memories": memories, "count": len(memories)}
    except Exception:
        logger.exception("Failed to list store memories")
        raise HTTPException(status_code=500, detail="Failed to list store memories.")


@router.get("/memory/relevant")
async def get_relevant_memories(
    query: str | None = None,
    tags: str | None = None,
    limit: int = 4,
    context: StoreContext = Depends(require_store_context("catalog:read", allow_legacy_fallback=True)),
):
    """Retrieve top-K relevant memories matching query keywords or tags."""
    from app.repositories.store_memory import search_relevant_memories
    try:
        query_kws = query.split() if query else []
        tag_list = [t.strip() for t in tags.split(",") if t.strip()] if tags else []
        memories = search_relevant_memories(
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            query_keywords=query_kws,
            tags=tag_list,
            limit=limit,
        )
        return {"relevant_memories": memories, "count": len(memories)}
    except Exception:
        logger.exception("Failed to search relevant memories")
        raise HTTPException(status_code=500, detail="Failed to search relevant memories.")


@router.get("/memory/{memory_id}")
async def get_single_memory(
    memory_id: str,
    context: StoreContext = Depends(require_store_context("catalog:read", allow_legacy_fallback=True)),
):
    """Get a single memory record, strictly isolated by store."""
    from app.repositories.store_memory import get_memory
    try:
        memory = get_memory(
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            memory_id=memory_id,
        )
        if not memory:
            raise HTTPException(status_code=404, detail="Memory record not found.")
        return memory
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to get memory record")
        raise HTTPException(status_code=500, detail="Failed to get memory record.")


@router.put("/memory/{memory_id}")
async def update_store_memory(
    memory_id: str,
    payload: dict,
    context: StoreContext = Depends(require_store_context("proposals:write", allow_legacy_fallback=True)),
):
    """Correct or edit a memory record for the authenticated store."""
    from app.repositories.store_memory import update_memory
    try:
        memory = update_memory(
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            memory_id=memory_id,
            title=payload.get("title"),
            content=payload.get("content"),
            tags=payload.get("tags"),
            status=payload.get("status"),
        )
        if not memory:
            raise HTTPException(status_code=404, detail="Memory record not found.")
        return memory
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to update memory record")
        raise HTTPException(status_code=500, detail="Failed to update memory record.")


@router.delete("/memory/{memory_id}")
async def delete_store_memory(
    memory_id: str,
    context: StoreContext = Depends(require_store_context("proposals:write", allow_legacy_fallback=True)),
):
    """Delete a memory record for the authenticated store."""
    from app.repositories.store_memory import delete_memory
    try:
        deleted = delete_memory(
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            memory_id=memory_id,
        )
        if not deleted:
            raise HTTPException(status_code=404, detail="Memory record not found.")
        return {"status": "deleted", "memory_id": memory_id}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to delete memory record")
        raise HTTPException(status_code=500, detail="Failed to delete memory record.")


# ---------------------------------------------------------------------------
# Undo, Restoration, Workspace Overview, Proposals History, Tags & Research
# ---------------------------------------------------------------------------

def _serialize_proposal_summary(doc: dict) -> dict:
    safe = dict(doc)
    pid = str(safe.pop("_id", safe.get("proposal_id") or ""))
    safe["proposal_id"] = pid
    approval = str(safe.get("approval_status") or "pending").lower()
    lifecycle = str(safe.get("lifecycle_status") or "pending").lower()

    if safe.get("restoration_status") == "restored_and_verified":
        display_status = "Restored and Verified"
    elif lifecycle == "verified" or safe.get("verified") is True or safe.get("verification_result") == "matched":
        display_status = "Applied and Verified"
        if not safe.get("is_restoration") and not safe.get("undo_snapshot_id") and pid:
            try:
                from app.db.mongodb import audit_history_collection
                snap = audit_history_collection.find_one({
                    "record_type": "product_undo",
                    "proposal_id": pid,
                })
                if snap:
                    safe["undo_snapshot_id"] = str(snap["_id"])
                    if snap.get("restoration_status"):
                        safe["restoration_status"] = snap["restoration_status"]
                        if safe["restoration_status"] == "restored_and_verified":
                            display_status = "Restored and Verified"
            except Exception:
                pass
    elif approval == "update_started" or lifecycle == "mutation_in_progress":
        display_status = "Executing"
    elif approval == "verification_required" or (safe.get("mutation_completed_at") and lifecycle != "verified"):
        display_status = "Applied"
    elif approval in {"verification_failed", "failed"} or lifecycle == "verification_failed":
        display_status = "Failed"
    elif approval in {"rejected", "declined"} or lifecycle in {"rejected", "declined"}:
        display_status = "Rejected"
    elif approval == "approved":
        display_status = "Approved"
    else:
        display_status = "Pending Approval"

    safe["display_status"] = display_status
    return safe


@router.get("/undo")
async def list_undo_history(
    product_id: str | None = None,
    limit: int = 50,
    context: StoreContext = Depends(require_store_context("proposals:read", allow_legacy_fallback=True)),
):
    """List immutable Undo snapshots scoped to the authenticated store."""
    from app.repositories.undo_snapshots import list_undo_snapshots
    try:
        snapshots = list_undo_snapshots(
            shop_domain=context.shop_domain,
            application_id=context.application_id,
            product_id=product_id,
            limit=limit,
        )
        return {"snapshots": snapshots, "count": len(snapshots)}
    except Exception:
        logger.exception("Failed to list Undo snapshots")
        raise HTTPException(status_code=500, detail="Failed to load Undo history.")


@router.get("/undo/{snapshot_id}/preview")
async def preview_undo_changes(
    snapshot_id: str,
    context: StoreContext = Depends(require_store_context("proposals:read", allow_legacy_fallback=True)),
):
    """Compare stored Previous Details against live Shopify Current Details."""
    from app.repositories.undo_snapshots import preview_undo_restoration
    if not context.shopify_client:
        raise HTTPException(status_code=503, detail="Shopify store connection is unavailable.")
    try:
        return await preview_undo_restoration(
            snapshot_id,
            shopify_client=context.shopify_client,
            shop_domain=context.shop_domain,
            application_id=context.application_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception:
        logger.exception("Failed to preview Undo restoration")
        raise HTTPException(status_code=500, detail="Failed to preview Undo restoration.")


@router.post("/undo/{snapshot_id}/restore")
async def create_undo_restoration_proposal(
    snapshot_id: str,
    payload: dict | None = None,
    context: StoreContext = Depends(require_store_context("proposals:write", allow_legacy_fallback=True)),
):
    """Create a pending restoration proposal requiring explicit merchant approval."""
    from app.repositories.undo_snapshots import prepare_undo_restoration_proposal
    if not context.shopify_client:
        raise HTTPException(status_code=503, detail="Shopify store connection is unavailable.")
    force_override = bool((payload or {}).get("force_override", False))
    try:
        return await prepare_undo_restoration_proposal(
            snapshot_id,
            shopify_client=context.shopify_client,
            shop_domain=context.shop_domain,
            application_id=context.application_id,
            force_override=force_override,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception:
        logger.exception("Failed to create restoration proposal")
        raise HTTPException(status_code=500, detail="Failed to prepare restoration proposal.")


@router.get("/proposals/pending")
async def list_pending_proposals(
    limit: int = 50,
    context: StoreContext = Depends(require_store_context("proposals:read", allow_legacy_fallback=True)),
):
    """List proposals awaiting merchant approval for the authenticated store."""
    from app.db.mongodb import proposal_collection
    from app.schemas.shopify_connection import normalize_shop_domain
    norm_shop = normalize_shop_domain(context.shop_domain) if context.shop_domain else settings.SHOPIFY_STORE_DOMAIN
    query: dict = {"store": norm_shop, "approval_status": "pending"}
    if context.application_id:
        query["application_id"] = context.application_id
    try:
        docs = list(proposal_collection.find(query).sort("created_at", -1).limit(max(1, min(limit, 100))))
        items = [_serialize_proposal_summary(d) for d in docs]
        return {"proposals": items, "count": len(items)}
    except Exception:
        logger.exception("Failed to list pending proposals")
        raise HTTPException(status_code=500, detail="Failed to load pending proposals.")


@router.get("/proposals/history")
async def list_proposals_history(
    limit: int = 50,
    context: StoreContext = Depends(require_store_context("proposals:read", allow_legacy_fallback=True)),
):
    """List approved, applied, verified, failed, and restored proposal history for the store."""
    from app.db.mongodb import proposal_collection
    from app.schemas.shopify_connection import normalize_shop_domain
    norm_shop = normalize_shop_domain(context.shop_domain) if context.shop_domain else settings.SHOPIFY_STORE_DOMAIN
    query: dict = {
        "store": norm_shop,
        "approval_status": {"$ne": "pending"},
    }
    if context.application_id:
        query["application_id"] = context.application_id
    try:
        docs = list(proposal_collection.find(query).sort("created_at", -1).limit(max(1, min(limit, 100))))
        items = [_serialize_proposal_summary(d) for d in docs]
        return {"history": items, "count": len(items)}
    except Exception:
        logger.exception("Failed to list proposal history")
        raise HTTPException(status_code=500, detail="Failed to load approved changes history.")


@router.get("/workspace/overview")
async def get_workspace_overview(
    context: StoreContext = Depends(require_store_context("catalog:read", allow_legacy_fallback=True)),
):
    """
    Return accurate store-isolated Shopify product totals (across full pagination),
    unique optimization metrics, and workflow/Undo statistics.
    """
    from datetime import datetime, timezone
    from app.agent.product_intelligence import build_catalog_intelligence
    from app.agent.tools import audit_catalog_tool
    from app.db.mongodb import proposal_collection
    from app.repositories.undo_snapshots import list_undo_snapshots
    from app.schemas.shopify_connection import normalize_shop_domain

    if not context.shopify_client:
        raise HTTPException(status_code=503, detail="Shopify store connection is unavailable.")

    try:
        report = await audit_catalog_tool(
            shopify_client=context.shopify_client,
            application_id=context.application_id,
        )
        audit_results = report.get("results") or []
        norm_shop = normalize_shop_domain(context.shop_domain) if context.shop_domain else settings.SHOPIFY_STORE_DOMAIN
        prop_query: dict = {"store": norm_shop}
        if context.application_id:
            prop_query["application_id"] = context.application_id

        proposals = list(proposal_collection.find(prop_query))
        intel = build_catalog_intelligence(audit_results, proposals)
        summary = intel.get("summary") or {}

        snapshots = list_undo_snapshots(
            shop_domain=norm_shop,
            application_id=context.application_id,
            limit=200,
        )

        # Unique product counts & accurate workflow counts (never mixing product totals with proposal totals)
        pending_count = sum(1 for p in proposals if p.get("approval_status") == "pending")
        approved_count = sum(1 for p in proposals if p.get("approval_status") == "approved")
        applied_count = sum(
            1 for p in proposals
            if p.get("mutation_completed_at") is not None or p.get("lifecycle_status") in {"verified", "verification_required"}
        )
        verified_count = sum(
            1 for p in proposals
            if p.get("lifecycle_status") == "verified" or p.get("verification_result") == "matched"
        )
        failed_count = sum(
            1 for p in proposals
            if p.get("approval_status") in {"verification_failed", "failed"}
            or p.get("lifecycle_status") == "verification_failed"
        )
        available_undo = sum(1 for s in snapshots if s.get("restoration_status") == "available_to_undo")
        restored_count = sum(1 for s in snapshots if s.get("restoration_status") == "restored_and_verified")

        total_products = summary.get("total_products", 0)
        optimized_products = summary.get("optimized_products", 0)
        ready_products = summary.get("ready_products", 0)
        needs_improvement = summary.get("products_needing_attention", 0)
        critical_count = (summary.get("priority_counts") or {}).get("critical", 0)

        return {
            "store": norm_shop,
            "last_synchronized_at": datetime.now(timezone.utc).isoformat(),
            "scan_complete": bool(report.get("scan_complete", True)),
            "product_totals": {
                "all_products": total_products,
                "active_products": summary.get("active_products", 0),
                "draft_products": summary.get("draft_products", 0),
                "archived_products": summary.get("archived_products", 0),
            },
            "optimization_statistics": {
                "optimized_products": optimized_products,
                "not_optimized": max(0, total_products - optimized_products),
                "needs_improvement": needs_improvement,
                "ready_products": ready_products,
                "critical_issues": critical_count,
            },
            "workflow_statistics": {
                "pending_proposals": pending_count,
                "approved_changes": approved_count,
                "applied_changes": applied_count,
                "verified_changes": verified_count,
                "failed_changes": failed_count,
                "available_undo_actions": available_undo,
                "restored_changes": restored_count,
            },
            "products": intel.get("products") or [],
        }
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to build workspace overview")
        raise HTTPException(status_code=500, detail="Failed to load Shopify workspace overview.")


@router.post("/products/{product_id}/tags/analyze")
async def analyze_product_tags_endpoint(
    product_id: str,
    context: StoreContext = Depends(require_store_context("catalog:read", allow_legacy_fallback=True)),
):
    """Research and analyze existing product tags for the selected product."""
    from app.agent.tag_optimizer import analyze_and_recommend_tags
    from app.agent.research_service import (
        has_validated_external_research,
        research_product_evidence,
    )

    if not context.shopify_client:
        raise HTTPException(status_code=503, detail="Shopify store connection is unavailable.")
    try:
        product = await context.shopify_client.get_product_by_id(product_id)
        research_result = await research_product_evidence(
            product_id,
            context.shopify_client,
            shop_domain=context.shop_domain,
            application_id=context.application_id,
        )
        research_findings = research_result.get("research") or {}
        research_evidence = research_result.get("evidence") or {}
        can_reuse_research = has_validated_external_research(
            research_findings,
            research_evidence,
        )
        analysis = analyze_and_recommend_tags(
            product,
            research=research_findings if can_reuse_research else None,
            evidence=research_evidence if can_reuse_research else None,
        )
        analysis["research_source_indicator"] = (
            research_result.get("research_source_indicator")
            if can_reuse_research
            else "Shopify Product Facts (external research unverified)"
        )
        analysis["research_status"] = research_findings.get("research_status", "unavailable")
        analysis["research_timestamp"] = research_findings.get("research_timestamp")
        return analysis
    except Exception:
        logger.exception("Failed to analyze product tags")
        raise HTTPException(status_code=500, detail="Failed to analyze product tags.")


@router.post("/products/{product_id}/research")
async def run_live_product_research_endpoint(
    product_id: str,
    payload: dict | None = None,
    context: StoreContext = Depends(require_store_context("catalog:read", allow_legacy_fallback=True)),
):
    """Run live product research or reuse fresh saved research for the store."""
    from app.agent.research_service import research_product_evidence

    if not context.shopify_client:
        raise HTTPException(status_code=503, detail="Shopify store connection is unavailable.")
    force_refresh = bool((payload or {}).get("force_refresh", False))
    try:
        return await research_product_evidence(
            product_id,
            context.shopify_client,
            shop_domain=context.shop_domain,
            application_id=context.application_id,
            force_refresh=force_refresh,
        )
    except Exception:
        logger.exception("Failed to run product research")
        raise HTTPException(status_code=500, detail="Failed to perform product research.")



@router.get("/generated-images/{image_id}")
async def get_generated_chat_image(
    image_id: str,
    context: StoreContext = Depends(
        require_store_context("tasks:read", allow_legacy_fallback=True)
    ),
):
    """Return a generated image only to its owning application and Shopify store."""
    from app.services.generated_image_storage import (
        normalize_shop_domain,
        open_generated_image,
    )

    try:
        image_file = open_generated_image(image_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Generated image not found.") from None

    try:
        metadata = image_file.metadata or {}

        belongs_to_application = (
            metadata.get("application_id") == str(context.application_id)
        )
        belongs_to_store = (
            metadata.get("shop_domain")
            == normalize_shop_domain(context.shop_domain)
        )

        if not belongs_to_application or not belongs_to_store:
            raise HTTPException(
                status_code=404,
                detail="Generated image not found.",
            )

        content_type = metadata.get("content_type", "image/png")
        if not content_type.startswith("image/"):
            raise HTTPException(
                status_code=404,
                detail="Generated image not found.",
            )

        image_bytes = image_file.read()

        return Response(
            content=image_bytes,
            media_type=content_type,
            headers={
                "Content-Disposition": 'inline; filename="generated-image.png"',
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )
    finally:
        image_file.close()


__all__ = [
    "router",
    "send_agent_message",
    "confirm_agent_task",
    "test_product_research",
    "read_conversation_messages",
    "create_guideline",
    "list_guidelines",
    "get_guideline",
    "update_guideline",
    "delete_guideline",
    "toggle_guideline_status",
    "record_store_memory",
    "list_store_memories",
    "get_relevant_memories",
    "get_single_memory",
    "update_store_memory",
    "delete_store_memory",
]



# ---------------------------------------------------------------------------
# Generated image -> Shopify upload workflow
# ---------------------------------------------------------------------------


@router.post("/generated-images/{image_id}/upload-to-shopify")
async def upload_generated_image_to_shopify_route(
    image_id: str,
    payload: dict,
    context: StoreContext = Depends(
        require_store_context("images:write", allow_legacy_fallback=False)
    ),
):
    """Upload one generated GridFS image to a Shopify product gallery.

    Requires explicit merchant approval. Uploads the generated image,
    moves it to the first gallery position, and verifies the Shopify result.
    """
    from app.services.image_generation.shopify_upload import (
        upload_generated_image_to_shopify,
        GeneratedImageShopifyUploadError,
    )

    if not context.shopify_client:
        raise HTTPException(
            status_code=503,
            detail="Shopify store connection is unavailable. Please reconnect your store.",
        )

    product_id = str((payload or {}).get("product_id") or "").strip()
    if not product_id:
        raise HTTPException(
            status_code=400,
            detail="A Shopify product ID is required.",
        )

    approved = bool((payload or {}).get("approved", False))
    if not approved:
        raise HTTPException(
            status_code=400,
            detail="Explicit merchant approval is required before uploading.",
        )

    alt_text = str((payload or {}).get("alt_text") or "").strip()

    try:
        result = await upload_generated_image_to_shopify(
            image_id=image_id,
            product_id=product_id,
            shopify_client=context.shopify_client,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            alt_text=alt_text,
        )
    except ValueError as exc:
        msg = str(exc)
        low = msg.lower()
        if "not found" in low:
            raise HTTPException(status_code=404, detail=msg)
        if "does not belong" in low:
            raise HTTPException(status_code=403, detail=msg)
        raise HTTPException(status_code=400, detail=msg)
    except GeneratedImageShopifyUploadError as exc:
        msg = str(exc)
        low = msg.lower()
        logger.warning("Generated image upload failed: %s", msg)
        if "rejected" in low:
            raise HTTPException(status_code=422, detail=msg)
        if "unavailable" in low:
            raise HTTPException(status_code=503, detail=msg)
        if "could not be confirmed" in low or "could not confirm" in low or "timed out" in low:
            raise HTTPException(status_code=504, detail=msg)
        raise HTTPException(status_code=502, detail=msg)
    except Exception:
        logger.exception("Unexpected failure during generated image upload")
        raise HTTPException(
            status_code=500,
            detail="Upload failed unexpectedly. Please try again.",
        )

    return {"success": True, **result}


@router.post("/generated-images/{image_id}/verify")
async def verify_generated_image_upload_route(
    image_id: str,
    context: StoreContext = Depends(
        require_store_context("tasks:read", allow_legacy_fallback=True)
    ),
):
    """Read-only Shopify media verification for an existing generated-image upload."""
    from app.services.image_generation.shopify_upload import (
        verify_generated_image_upload,
        GeneratedImageShopifyUploadError,
    )

    if not context.shopify_client:
        raise HTTPException(
            status_code=503,
            detail="Shopify store connection is unavailable. Please reconnect your store.",
        )

    try:
        result = await verify_generated_image_upload(
            image_id=image_id,
            shopify_client=context.shopify_client,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except GeneratedImageShopifyUploadError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception:
        logger.exception("Unexpected failure during generated image verification")
        raise HTTPException(
            status_code=500,
            detail="Verification failed unexpectedly. Please try again.",
        )

    return {"success": True, **result}


@router.post("/generated-images/undo/{audit_id}")
async def undo_generated_image_upload_route(
    audit_id: str,
    context: StoreContext = Depends(
        require_store_context("images:write", allow_legacy_fallback=False)
    ),
):
    """Undo a prior Shopify image upload.

    Removes the exact uploaded media from the product gallery. The
    original generated image in GridFS is preserved.
    """
    from app.services.image_generation.shopify_upload import (
        undo_shopify_image_upload,
        GeneratedImageShopifyUploadError,
    )

    if not context.shopify_client:
        raise HTTPException(
            status_code=503,
            detail="Shopify store connection is unavailable. Please reconnect your store.",
        )

    try:
        result = await undo_shopify_image_upload(
            audit_id=audit_id,
            shopify_client=context.shopify_client,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except GeneratedImageShopifyUploadError as exc:
        logger.warning("Generated image undo failed: %s", exc)
        raise HTTPException(status_code=502, detail=str(exc))
    except Exception:
        logger.exception("Unexpected failure during generated image undo")
        raise HTTPException(
            status_code=500,
            detail="Undo failed unexpectedly. Please try again.",
        )

    return {"success": True, **result}


@router.get("/generated-images/{image_id}/status")
async def get_generated_image_upload_status_route(
    image_id: str,
    context: StoreContext = Depends(
        require_store_context("tasks:read", allow_legacy_fallback=True)
    ),
):
    """Return accurate Shopify upload and undo status for a generated image."""
    from app.db.mongodb import audit_history_collection
    from app.services.generated_image_storage import normalize_shop_domain
    from app.services.image_generation.shopify_upload import AUDIT_EVENT_UPLOAD

    clean_image_id = str(image_id or "").strip()
    if not clean_image_id:
        raise HTTPException(status_code=400, detail="Generated image ID is required.")

    record = audit_history_collection.find_one(
        {
            "event_type": AUDIT_EVENT_UPLOAD,
            "generated_image_id": clean_image_id,
            "application_id": str(context.application_id),
            "shop_domain": normalize_shop_domain(context.shop_domain),
        },
        sort=[("created_at", -1)],
    )

    if not record:
        return {
            "image_id": clean_image_id,
            "uploaded": False,
            "status": "none",
            "undo_available": False,
            "can_upload": True,
            "can_retry": False,
            "status_label": "Ready to upload",
            "audit_id": None,
            "product_id": None,
            "product_title": None,
            "media_id": None,
            "featured_image_verified": False,
            "review_reason": None,
            "undone_at": None,
        }

    status = str(record.get("status") or "manual_review")
    is_applied = status == "applied"
    is_safe_released = (
        status == "released"
        and not record.get("shopify_media_id")
        and not record.get("resource_url")
    )
    can_upload = is_safe_released

    undo_avail = (
        is_applied
        and record.get("undo_available") is True
        and bool(record.get("shopify_product_id"))
        and bool(record.get("shopify_media_id"))
    )

    labels = {
        "pending": "Upload pending - do not retry",
        "verification_pending": "Verification pending - retry verification without re-uploading",
        "applied": "Success — Verified in Shopify",
        "manual_review": "Needs verification - do not re-upload",
        "rejected": "Upload rejected",
        "undone": "Undone",
        "released": "Ready to upload - previous attempt stopped before Shopify",
    }

    can_verify = (
        status in ("verification_pending", "manual_review", "reordering")
        and bool(record.get("shopify_media_id"))
        and bool(record.get("shopify_product_id"))
    )

    return {
        "image_id": clean_image_id,
        "uploaded": is_applied,
        "status": status,
        "undo_available": undo_avail,
        "can_upload": can_upload,
        "can_retry": False,
        "can_verify": can_verify,
        "status_label": labels.get(status, "Upload status requires review"),
        "audit_id": str(record.get("_id")),
        "product_id": record.get("shopify_product_id"),
        "product_title": record.get("product_title"),
        "media_id": record.get("shopify_media_id"),
        "featured_image_verified": (
            status == "applied"
            and record.get("featured_image_verified") is True
        ),
        "review_reason": record.get("review_reason"),
        "undone_at": (
            record.get("undone_at").isoformat()
            if record.get("undone_at")
            else None
        ),
    }


# ---------------------------------------------------------------------------
# Collection-level SEO optimization, verification & Undo
# ---------------------------------------------------------------------------


@router.post("/collections/propose")
async def propose_collection_seo_route(
    payload: dict,
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Capture original Shopify collection values and generate field-scoped SEO proposals."""
    from app.services.collection_seo_service import propose_collection_seo

    if not context.shopify_client:
        raise HTTPException(status_code=503, detail="Shopify store connection is unavailable.")

    collection_ids = (payload or {}).get("collection_ids") or []
    target_fields = (payload or {}).get("target_fields") or []
    instructions = str((payload or {}).get("instructions") or "").strip()

    try:
        records = await propose_collection_seo(
            collection_ids=collection_ids,
            target_fields=target_fields,
            shopify_client=context.shopify_client,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            instructions=instructions,
        )
        return {"proposals": records, "count": len(records)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.exception("Failed to generate collection SEO proposals")
        raise HTTPException(status_code=502, detail=str(exc))


@router.post("/collections/apply")
async def apply_collection_seo_route(
    payload: dict,
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Apply explicitly approved collection fields to Shopify and verify saved values."""
    from app.services.collection_seo_service import apply_collection_seo

    if not context.shopify_client:
        raise HTTPException(status_code=503, detail="Shopify store connection is unavailable.")

    audit_id = str((payload or {}).get("audit_id") or "").strip()
    approved = bool((payload or {}).get("approved", False))
    approved_fields = (payload or {}).get("approved_fields") or {}

    try:
        result = await apply_collection_seo(
            audit_id=audit_id,
            approved=approved,
            approved_fields=approved_fields,
            shopify_client=context.shopify_client,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
        )
        return {"success": True, "record": result}
    except ValueError as exc:
        msg = str(exc)
        status_code = 404 if "not found" in msg.lower() else 400
        raise HTTPException(status_code=status_code, detail=msg)
    except Exception as exc:
        logger.exception("Failed to apply collection SEO updates")
        raise HTTPException(status_code=502, detail=str(exc))


@router.post("/collections/undo/{audit_id}")
async def undo_collection_seo_route(
    audit_id: str,
    payload: dict | None = None,
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Restore only the fields changed by a collection optimization using original values."""
    from app.services.collection_seo_service import undo_collection_seo

    if not context.shopify_client:
        raise HTTPException(status_code=503, detail="Shopify store connection is unavailable.")

    approved = bool((payload or {}).get("approved", False))
    force_override = bool((payload or {}).get("force_override", False))

    try:
        result = await undo_collection_seo(
            audit_id=audit_id,
            approved=approved,
            force_override=force_override,
            shopify_client=context.shopify_client,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
        )
        return {"success": True, "record": result}
    except ValueError as exc:
        msg = str(exc)
        status_code = 404 if "not found" in msg.lower() else 400
        raise HTTPException(status_code=status_code, detail=msg)
    except Exception as exc:
        logger.exception("Failed to undo collection SEO update")
        raise HTTPException(status_code=502, detail=str(exc))


@router.get("/collections/history")
async def list_collection_seo_history_route(
    limit: int = 50,
    context: StoreContext = Depends(
        require_store_context("proposals:read", allow_legacy_fallback=True)
    ),
):
    """Return persisted collection optimization Before & After audit history."""
    from app.services.collection_seo_service import list_collection_optimizations

    records = await run_blocking(
        "list_collection_optimizations",
        list_collection_optimizations,
        shop_domain=context.shop_domain,
        application_id=context.application_id,
        limit=limit,
        pool="read",
        timeout=20.0,
    )
    return {"history": records, "count": len(records)}


@router.post("/csv-seo/upload")
async def upload_csv_seo_route(
    payload: dict[str, Any],
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Upload and validate a Shopify CSV, match products in chunks, and generate Before/After SEO proposals."""
    import base64
    from app.services.csv_seo_service import create_csv_seo_job

    filename = str(payload.get("filename") or "upload.csv")
    content_type = payload.get("content_type")
    if payload.get("csv_base64"):
        try:
            raw_bytes = base64.b64decode(str(payload["csv_base64"]), validate=True)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid base64 CSV payload: {exc}")
    else:
        csv_text = payload.get("csv_content")
        if csv_text is None:
            raise HTTPException(status_code=400, detail="csv_content or csv_base64 is required.")
        raw_bytes = str(csv_text).encode("utf-8")

    raw_fields = payload.get("target_fields")
    if isinstance(raw_fields, str):
        parsed_fields = [f.strip() for f in raw_fields.split(",") if f.strip()] or None
    elif isinstance(raw_fields, list):
        parsed_fields = [str(f).strip() for f in raw_fields if str(f).strip()] or None
    else:
        parsed_fields = None

    instructions = str(payload.get("instructions") or "")
    chunk_size = int(payload.get("chunk_size") or 50)
    try:
        job = await create_csv_seo_job(
            raw_bytes=raw_bytes,
            filename=filename,
            content_type=content_type,
            shopify_client=context.shopify_client,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            target_fields=parsed_fields,
            instructions=instructions,
            chunk_size=chunk_size,
        )
        return {"success": True, "job": job}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.exception("Failed to process CSV SEO upload")
        raise HTTPException(status_code=502, detail=str(exc))


@router.get("/csv-seo/jobs")
async def list_csv_seo_jobs_route(
    limit: int = 20,
    context: StoreContext = Depends(
        require_store_context("proposals:read", allow_legacy_fallback=True)
    ),
):
    """List store-scoped CSV SEO jobs from audit_history."""
    from app.services.csv_seo_service import list_csv_seo_jobs

    jobs = await run_blocking(
        "list_csv_seo_jobs",
        list_csv_seo_jobs,
        shop_domain=context.shop_domain,
        application_id=context.application_id,
        limit=limit,
        pool="read",
        timeout=20.0,
    )
    return {"jobs": jobs, "count": len(jobs)}


@router.get("/quality/jobs/{job_id}")
async def get_quality_job_route(
    job_id: str,
    job_type: str = "sku",
    context: StoreContext = Depends(
        require_store_context("proposals:read", allow_legacy_fallback=True)
    ),
):
    """Fetch full details for a single store-scoped SKU, Weight, or Variant job."""
    from app.services.catalog_quality_service import get_quality_job

    try:
        job = await run_blocking(
            "get_quality_job",
            get_quality_job,
            job_id=job_id,
            job_type=job_type,
            shop_domain=context.shop_domain,
            application_id=context.application_id,
            pool="read",
            timeout=20.0,
        )
        return {"success": True, "job": job}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)


@router.get("/csv-seo/jobs/{job_id}")
async def get_csv_seo_job_route(
    job_id: str,
    context: StoreContext = Depends(
        require_store_context("proposals:read", allow_legacy_fallback=True)
    ),
):
    """Fetch a single store-scoped CSV SEO job and its Before/After proposals."""
    from app.services.csv_seo_service import get_csv_seo_job

    try:
        job = await run_blocking(
            "get_csv_seo_job",
            get_csv_seo_job,
            job_id=job_id,
            shop_domain=context.shop_domain,
            application_id=context.application_id,
            pool="read",
            timeout=20.0,
        )
        return {"job": job}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)


@router.post("/csv-seo/jobs/{job_id}/decision")
async def decide_csv_seo_job_route(
    job_id: str,
    payload: dict[str, Any],
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Approve or reject individual CSV SEO rows or fields independently of Shopify."""
    from app.services.csv_seo_service import decide_csv_seo_proposals

    try:
        res = await run_blocking(
            "decide_csv_seo_proposals",
            decide_csv_seo_proposals,
            job_id=job_id,
            decisions=payload.get("decisions") or [],
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            pool="bg",
            timeout=20.0,
        )
        return {"success": True, **res}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)


@router.post("/csv-seo/jobs/{job_id}/apply-shopify")
@router.post("/csv-seo/jobs/{job_id}/apply")
async def apply_csv_seo_job_route(
    job_id: str,
    payload: dict[str, Any],
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Apply only merchant-approved CSV SEO changes to matched Shopify products and verify via read-back."""
    from app.services.csv_seo_service import apply_csv_seo_proposals

    try:
        result = await apply_csv_seo_proposals(
            job_id=job_id,
            approved=bool(payload.get("approved", False)),
            approved_items=payload.get("approved_items"),
            shopify_client=context.shopify_client,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
        )
        return {"success": True, **result}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)
    except Exception as exc:
        logger.exception("Failed to apply CSV SEO proposals")
        raise HTTPException(status_code=502, detail=str(exc))


@router.post("/csv-seo/jobs/{job_id}/ai-fill")
async def ai_fill_csv_new_products_route(
    job_id: str,
    payload: dict[str, Any],
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Populate available fields for unmatched CSV products without inventing price, barcode, inventory, or weight."""
    from app.services.csv_seo_service import ai_fill_csv_new_products

    try:
        result = await ai_fill_csv_new_products(
            job_id=job_id,
            row_ids=payload.get("row_ids"),
            existing_inputs=payload.get("existing_inputs"),
            shopify_client=context.shopify_client,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
        )
        return {"success": True, **result}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)
    except Exception as exc:
        logger.exception("Failed to AI fill unmatched CSV products")
        raise HTTPException(status_code=502, detail=str(exc))


@router.post("/csv-seo/jobs/{job_id}/create-products")
async def create_new_products_from_csv_route(
    job_id: str,
    payload: dict[str, Any],
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Create explicitly approved unmatched CSV rows as new Shopify products and verify via read-back."""
    from app.services.csv_seo_service import create_new_products_from_csv_job

    try:
        result = await create_new_products_from_csv_job(
            job_id=job_id,
            approved=bool(payload.get("approved", False)),
            row_ids=payload.get("row_ids"),
            product_inputs=payload.get("product_inputs"),
            shopify_client=context.shopify_client,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
        )
        return {"success": True, **result}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)
    except Exception as exc:
        logger.exception("Failed to create new products from CSV SEO job")
        raise HTTPException(status_code=502, detail=str(exc))


@router.post("/csv-seo/jobs/{job_id}/verify-readback")
async def verify_csv_new_products_readback_route(
    job_id: str,
    payload: dict[str, Any],
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Retry Shopify read-back verification for verification_pending CSV rows without repeating mutations."""
    from app.services.csv_seo_service import verify_csv_new_products_readback

    try:
        result = await verify_csv_new_products_readback(
            job_id=job_id,
            row_ids=payload.get("row_ids"),
            shopify_client=context.shopify_client,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
        )
        return {"success": True, **result}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)
    except Exception as exc:
        logger.exception("Failed to verify CSV product read-back")
        raise HTTPException(status_code=502, detail=str(exc))


@router.post("/csv-seo/jobs/{job_id}/images/generate")
async def generate_csv_product_images_route(
    job_id: str,
    payload: dict[str, Any],
    context: StoreContext = Depends(
        require_store_context("images:write", allow_legacy_fallback=True)
    ),
):
    """Generate GridFS product images for CSV rows without mutating Shopify."""
    from app.services.csv_seo_service import generate_csv_product_images

    try:
        result = await generate_csv_product_images(
            job_id=job_id,
            row_ids=payload.get("row_ids"),
            instructions=str(payload.get("instructions") or ""),
            force_regenerate=bool(payload.get("force_regenerate", False)),
            application_id=context.application_id,
            shop_domain=context.shop_domain,
        )
        return {"success": True, **result}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)
    except Exception as exc:
        logger.exception("Failed to generate CSV product images")
        raise HTTPException(status_code=502, detail=str(exc))


@router.post("/csv-seo/jobs/{job_id}/images/attach")
async def attach_csv_product_image_route(
    job_id: str,
    payload: dict[str, Any],
    context: StoreContext = Depends(
        require_store_context("images:write", allow_legacy_fallback=True)
    ),
):
    """Attach a merchant-uploaded image to a CSV product row in GridFS."""
    from app.services.csv_seo_service import attach_csv_product_image

    try:
        result = await run_blocking(
            "attach_csv_product_image",
            attach_csv_product_image,
            job_id=job_id,
            row_id=str(payload.get("row_id") or ""),
            image_base64=str(payload.get("image_base64") or ""),
            filename=str(payload.get("filename") or "upload.png"),
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            pool="write",
            timeout=20.0,
        )
        return {"success": True, **result}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)
    except Exception as exc:
        logger.exception("Failed to attach CSV product image")
        raise HTTPException(status_code=502, detail=str(exc))


@router.post("/csv-seo/jobs/{job_id}/images/decision")
async def decide_csv_product_images_route(
    job_id: str,
    payload: dict[str, Any],
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Approve or reject generated/attached images for CSV product rows."""
    from app.services.csv_seo_service import decide_csv_product_images

    try:
        result = await run_blocking(
            "decide_csv_product_images",
            decide_csv_product_images,
            job_id=job_id,
            decisions=list(payload.get("decisions") or []),
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            pool="write",
            timeout=20.0,
        )
        return {"success": True, **result}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)


@router.post("/csv-seo/jobs/{job_id}/images/upload-shopify")
async def upload_csv_approved_images_to_shopify_route(
    job_id: str,
    payload: dict[str, Any],
    context: StoreContext = Depends(
        require_store_context("images:write", allow_legacy_fallback=True)
    ),
):
    """Upload explicitly approved CSV product images to Shopify with read-back verification."""
    from app.services.csv_seo_service import upload_csv_approved_images_to_shopify

    try:
        result = await upload_csv_approved_images_to_shopify(
            job_id=job_id,
            approved=bool(payload.get("approved", False)),
            row_ids=payload.get("row_ids"),
            shopify_client=context.shopify_client,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
        )
        return {"success": True, **result}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)
    except Exception as exc:
        logger.exception("Failed to upload CSV product images to Shopify")
        raise HTTPException(status_code=502, detail=str(exc))


@router.post("/csv-seo/jobs/{job_id}/variants")
async def save_csv_product_variants_route(
    job_id: str,
    payload: dict[str, Any],
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Save, edit, or remove proposed variants for a CSV product row."""
    from app.services.csv_seo_service import save_csv_product_variants

    try:
        result = await run_blocking(
            "save_csv_product_variants",
            save_csv_product_variants,
            job_id=job_id,
            row_id=str(payload.get("row_id") or ""),
            variants=list(payload.get("variants") or []),
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            pool="write",
            timeout=20.0,
        )
        return {"success": True, **result}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)


@router.post("/csv-seo/jobs/{job_id}/variants/suggest-sku")
async def suggest_csv_variant_sku_route(
    job_id: str,
    payload: dict[str, Any],
    context: StoreContext = Depends(
        require_store_context("proposals:read", allow_legacy_fallback=True)
    ),
):
    """Generate a collision-checked SKU suggestion for a proposed CSV variant."""
    from app.services.csv_seo_service import suggest_csv_variant_sku

    try:
        result = await suggest_csv_variant_sku(
            job_id=job_id,
            row_id=str(payload.get("row_id") or ""),
            option_values=list(payload.get("optionValues") or []),
            shopify_client=context.shopify_client,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
        )
        return {"success": True, **result}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)


@router.post("/csv-seo/jobs/{job_id}/variants/auto-add")
async def auto_add_csv_product_variants_route(
    job_id: str,
    payload: dict[str, Any],
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Analyze verified CSV product info and prepare variant proposals without mutating Shopify."""
    from app.services.csv_seo_service import auto_add_csv_product_variants

    try:
        result = await auto_add_csv_product_variants(
            job_id=job_id,
            row_id=str(payload.get("row_id") or ""),
            shopify_client=context.shopify_client,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
        )
        return {"success": True, **result}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)


@router.post("/csv-seo/jobs/{job_id}/variants/decision")
async def decide_csv_product_variants_route(
    job_id: str,
    payload: dict[str, Any],
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Approve or reject proposed variants on a CSV product row."""
    from app.services.csv_seo_service import decide_csv_product_variants

    try:
        result = await run_blocking(
            "decide_csv_product_variants",
            decide_csv_product_variants,
            job_id=job_id,
            row_id=str(payload.get("row_id") or ""),
            variant_ids=list(payload.get("variant_ids") or []),
            action=str(payload.get("action") or ""),
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            pool="write",
            timeout=20.0,
        )
        return {"success": True, **result}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)


@router.post("/csv-seo/jobs/{job_id}/variants/create-shopify")
async def create_csv_approved_variants_on_shopify_route(
    job_id: str,
    payload: dict[str, Any],
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Create explicitly approved variants on Shopify with read-back verification."""
    from app.services.csv_seo_service import create_csv_approved_variants_on_shopify

    try:
        result = await create_csv_approved_variants_on_shopify(
            job_id=job_id,
            approved=bool(payload.get("approved", False)),
            row_ids=payload.get("row_ids"),
            shopify_client=context.shopify_client,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
        )
        return {"success": True, **result}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)
    except Exception as exc:
        logger.exception("Failed to create CSV variants on Shopify")
        raise HTTPException(status_code=502, detail=str(exc))


@router.get("/csv-seo/jobs/{job_id}/export/shopify-csv")
async def export_csv_seo_shopify_route(
    job_id: str,
    context: StoreContext = Depends(
        require_store_context("proposals:read", allow_legacy_fallback=True)
    ),
):
    """Download formula-injection-safe updated Shopify-compatible CSV."""
    from app.services.csv_seo_service import export_updated_shopify_csv

    try:
        csv_text = await run_blocking(
            "export_updated_shopify_csv",
            export_updated_shopify_csv,
            job_id=job_id,
            shop_domain=context.shop_domain,
            application_id=context.application_id,
            pool="read",
            timeout=20.0,
        )
        return Response(
            content=csv_text,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="shopify_seo_updated_{job_id}.csv"'},
        )
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)


@router.get("/csv-seo/jobs/{job_id}/export/report")
async def export_csv_seo_report_route(
    job_id: str,
    context: StoreContext = Depends(
        require_store_context("proposals:read", allow_legacy_fallback=True)
    ),
):
    """Download formula-injection-safe CSV optimization report."""
    from app.services.csv_seo_service import export_csv_optimization_report

    try:
        csv_text = await run_blocking(
            "export_csv_optimization_report",
            export_csv_optimization_report,
            job_id=job_id,
            shop_domain=context.shop_domain,
            application_id=context.application_id,
            pool="read",
            timeout=20.0,
        )
        return Response(
            content=csv_text,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="csv_seo_report_{job_id}.csv"'},
        )
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)


@router.post("/quality/sku/scan")
async def scan_store_skus_route(
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Scan all Shopify products/variants for missing, duplicate, or invalid SKUs."""
    from app.services.catalog_quality_service import scan_store_skus

    try:
        job = await scan_store_skus(
            shopify_client=context.shopify_client,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
        )
        return {"success": True, "job": job}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.exception("Failed to scan store SKUs")
        raise HTTPException(status_code=502, detail=str(exc))


@router.post("/quality/sku/jobs/{job_id}/apply")
async def apply_sku_proposals_route(
    job_id: str,
    payload: dict[str, Any],
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Apply approved SKU updates after collision checks and verify via Shopify read-back."""
    from app.services.catalog_quality_service import apply_sku_proposals

    try:
        res = await apply_sku_proposals(
            job_id=job_id,
            approved=bool(payload.get("approved", False)),
            approved_items=payload.get("approved_items"),
            apply_all=bool(payload.get("apply_all", False)),
            shopify_client=context.shopify_client,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
        )
        return {"success": True, **res}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)
    except Exception as exc:
        logger.exception("Failed to apply SKU proposals")
        raise HTTPException(status_code=502, detail=str(exc))


@router.post("/quality/sku/jobs/{job_id}/verify-readback")
async def verify_sku_readback_route(
    job_id: str,
    payload: dict[str, Any],
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Safely retry Shopify read-back verification for verification_pending SKUs without repeating mutations."""
    from app.services.catalog_quality_service import verify_sku_proposals_readback

    try:
        res = await verify_sku_proposals_readback(
            job_id=job_id,
            variant_ids=payload.get("variant_ids"),
            shopify_client=context.shopify_client,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
        )
        return {"success": True, **res}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)
    except Exception as exc:
        logger.exception("Failed to verify SKU read-back")
        raise HTTPException(status_code=502, detail=str(exc))


@router.post("/quality/sku/jobs/{job_id}/reject")
async def reject_sku_proposals_route(
    job_id: str,
    payload: dict[str, Any],
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Reject selected SKU suggestions without mutating Shopify."""
    from app.services.catalog_quality_service import reject_sku_proposals

    try:
        res = await run_blocking(
            "reject_sku_proposals",
            reject_sku_proposals,
            job_id=job_id,
            variant_ids=payload.get("variant_ids") or [],
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            pool="bg",
            timeout=20.0,
        )
        return {"success": True, **res}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)


@router.post("/quality/weight/scan")
async def scan_store_weights_route(
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Scan all Shopify variants for missing, zero, negative, or invalid weights."""
    from app.services.catalog_quality_service import scan_store_weights

    try:
        job = await scan_store_weights(
            shopify_client=context.shopify_client,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
        )
        return {"success": True, "job": job}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.exception("Failed to scan store weights")
        raise HTTPException(status_code=502, detail=str(exc))


@router.post("/quality/weight/jobs/{job_id}/propose")
async def submit_weight_proposals_route(
    job_id: str,
    payload: dict[str, Any],
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Validate merchant-supplied packaged weights and create pending Before/After proposals."""
    from app.services.catalog_quality_service import submit_weight_proposals

    try:
        res = await run_blocking(
            "submit_weight_proposals",
            submit_weight_proposals,
            job_id=job_id,
            weight_entries=payload.get("weight_entries") or [],
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            pool="bg",
            timeout=20.0,
        )
        return {"success": True, **res}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)


@router.post("/quality/weight/jobs/{job_id}/apply")
async def apply_weight_proposals_route(
    job_id: str,
    payload: dict[str, Any],
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Apply approved merchant-measured weights and verify via Shopify read-back."""
    from app.services.catalog_quality_service import apply_weight_proposals

    try:
        res = await apply_weight_proposals(
            job_id=job_id,
            approved=bool(payload.get("approved", False)),
            approved_variant_ids=payload.get("approved_variant_ids"),
            shopify_client=context.shopify_client,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
        )
        return {"success": True, **res}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)
    except Exception as exc:
        logger.exception("Failed to apply weight proposals")
        raise HTTPException(status_code=502, detail=str(exc))


@router.post("/quality/variants/scan")
async def scan_variant_opportunities_route(
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Identify products that may need additional variants without inventing commercial/inventory data."""
    from app.services.catalog_quality_service import scan_variant_opportunities

    try:
        job = await scan_variant_opportunities(
            shopify_client=context.shopify_client,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
        )
        return {"success": True, "job": job}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.exception("Failed to scan variant opportunities")
        raise HTTPException(status_code=502, detail=str(exc))


@router.post("/quality/variants/jobs/{job_id}/decision")
async def decide_variant_recommendations_route(
    job_id: str,
    payload: dict[str, Any],
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Approve, reject, or edit AI-generated variant recommendations."""
    from app.services.catalog_quality_service import decide_variant_recommendations

    try:
        res = await run_blocking(
            "decide_variant_recommendations",
            decide_variant_recommendations,
            job_id=job_id,
            action=str(payload.get("action") or ""),
            recommendation_ids=payload.get("recommendation_ids"),
            product_id=payload.get("product_id"),
            select_all_eligible=bool(payload.get("select_all_eligible", False)),
            edited_option_values=payload.get("edited_option_values"),
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            pool="bg",
            timeout=20.0,
        )
        return {"success": True, **res}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)


@router.post("/quality/variants/jobs/{job_id}/add-manual")
async def add_manual_variant_proposal_route(
    job_id: str,
    payload: dict[str, Any],
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Add a manual variant proposal to a product in a variant scan job without mutating Shopify."""
    from app.services.catalog_quality_service import add_manual_variant_proposal

    try:
        res = await run_blocking(
            "add_manual_variant_proposal",
            add_manual_variant_proposal,
            job_id=job_id,
            product_id=str(payload.get("product_id") or ""),
            option_values=list(payload.get("optionValues") or []),
            commercial_fields=payload.get("commercial_fields"),
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            pool="bg",
            timeout=20.0,
        )
        return {"success": True, **res}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)


@router.post("/quality/variants/jobs/{job_id}/remove-proposal")
async def remove_variant_proposal_route(
    job_id: str,
    payload: dict[str, Any],
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Remove an unapproved variant proposal from a product in a variant scan job."""
    from app.services.catalog_quality_service import remove_variant_proposal

    try:
        res = await run_blocking(
            "remove_variant_proposal",
            remove_variant_proposal,
            job_id=job_id,
            product_id=str(payload.get("product_id") or ""),
            recommendation_id=str(payload.get("recommendation_id") or ""),
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            pool="bg",
            timeout=20.0,
        )
        return {"success": True, **res}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)


@router.post("/quality/variants/jobs/{job_id}/auto-generate")
async def auto_generate_variant_suggestions_route(
    job_id: str,
    payload: dict[str, Any],
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Auto-generate evidence-backed variant suggestions from verified Shopify product metadata."""
    from app.services.catalog_quality_service import auto_generate_variant_suggestions_for_product

    try:
        res = await auto_generate_variant_suggestions_for_product(
            job_id=job_id,
            product_id=str(payload.get("product_id") or ""),
            shopify_client=context.shopify_client,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
        )
        return {"success": True, **res}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)


@router.post("/quality/variants/jobs/{job_id}/propose")
async def prepare_variant_proposal_route(
    job_id: str,
    payload: dict[str, Any],
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Validate merchant-confirmed variant specifications and save pending proposal."""
    from app.services.catalog_quality_service import prepare_variant_proposal

    try:
        res = await run_blocking(
            "prepare_variant_proposal",
            prepare_variant_proposal,
            job_id=job_id,
            product_id=str(payload.get("product_id") or ""),
            variants_spec=payload.get("variants_spec") or [],
            application_id=context.application_id,
            shop_domain=context.shop_domain,
            pool="bg",
            timeout=20.0,
        )
        return {"success": True, **res}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)


@router.post("/quality/variants/jobs/{job_id}/auto-prepare")
async def auto_prepare_variant_proposal_route(
    job_id: str,
    payload: dict[str, Any],
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Prepare auto-create variant specs with collision-checked SKUs without inventing price/barcode/weight/inventory."""
    from app.services.catalog_quality_service import auto_prepare_variant_proposal

    try:
        res = await auto_prepare_variant_proposal(
            job_id=job_id,
            product_id=str(payload.get("product_id") or ""),
            shopify_client=context.shopify_client,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
        )
        return {"success": True, **res}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)
    except Exception as exc:
        logger.exception("Failed to auto-prepare variant proposal")
        raise HTTPException(status_code=502, detail=str(exc))


@router.post("/quality/variants/jobs/{job_id}/apply")
async def apply_variant_proposal_route(
    job_id: str,
    payload: dict[str, Any],
    context: StoreContext = Depends(
        require_store_context("proposals:write", allow_legacy_fallback=True)
    ),
):
    """Create approved variants on Shopify and verify via live read-back."""
    from app.services.catalog_quality_service import apply_variant_proposal

    try:
        res = await apply_variant_proposal(
            job_id=job_id,
            product_id=payload.get("product_id"),
            approved_product_ids=payload.get("approved_product_ids"),
            approved=bool(payload.get("approved", False)),
            shopify_client=context.shopify_client,
            application_id=context.application_id,
            shop_domain=context.shop_domain,
        )
        return {"success": True, **res}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)
    except Exception as exc:
        logger.exception("Failed to create Shopify variants")
        raise HTTPException(status_code=502, detail=str(exc))


@router.get("/quality/jobs")
async def list_quality_jobs_route(
    job_type: str | None = None,
    limit: int = 20,
    context: StoreContext = Depends(
        require_store_context("proposals:read", allow_legacy_fallback=True)
    ),
):
    """List store-scoped SKU, Weight, and Variant jobs from audit_history."""
    from app.services.catalog_quality_service import list_quality_jobs

    jobs = await run_blocking(
        "list_quality_jobs",
        list_quality_jobs,
        job_type=job_type,
        shop_domain=context.shop_domain,
        application_id=context.application_id,
        limit=limit,
        pool="read",
        timeout=20.0,
    )
    return {"jobs": jobs, "count": len(jobs)}


@router.get("/quality/jobs/{job_id}")
async def get_quality_job_route(
    job_id: str,
    job_type: str = "sku",
    context: StoreContext = Depends(
        require_store_context("proposals:read", allow_legacy_fallback=True)
    ),
):
    """Fetch full details for a single store-scoped SKU, Weight, or Variant job."""
    from app.services.catalog_quality_service import get_quality_job

    try:
        job = await run_blocking(
            "get_quality_job",
            get_quality_job,
            job_id=job_id,
            job_type=job_type,
            shop_domain=context.shop_domain,
            application_id=context.application_id,
            pool="read",
            timeout=20.0,
        )
        return {"success": True, "job": job}
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg)

