"""
Helper functions and utilities for Agent Chat API.

Provides argument introspection, message persistence, dynamic symbol resolution
for test compatibility/monkeypatching, and catalog issue request handling.
"""

import inspect
import logging
import re
import sys

from pymongo.errors import PyMongoError

from app.agent.catalog.issue_report import build_issue_report
from app.agent.task_manager import (
    create_task,
    save_message,
    update_task,
)
from app.agent.tools import audit_catalog_tool
from app.shopify.client import ShopifyClient, ShopifyProductScanError

logger = logging.getLogger(__name__)


def get_chat_symbol(name: str, fallback=None, local_globals=None):
    """
    Resolve a symbol dynamically to support test monkeypatching.

    Checks (in priority order):
    1. local_globals (if provided and symbol was modified from default)
    2. app.api.v1.agent_chat module attributes (where tests apply monkeypatches)
    3. fallback / default callable
    """
    if local_globals is not None:
        local_val = local_globals.get(name)
        if local_val is not None and local_val is not fallback:
            return local_val

    facade = sys.modules.get("app.api.v1.agent_chat")
    if facade is not None and hasattr(facade, name):
        return getattr(facade, name)

    return fallback


def _call(fn, *args, **kwargs):
    """Invoke callable passing only kwargs accepted by its signature."""
    try:
        sig = inspect.signature(fn)
        has_var = any(
            p.kind == inspect.Parameter.VAR_KEYWORD
            for p in sig.parameters.values()
        )
        if not has_var:
            kwargs = {k: v for k, v in kwargs.items() if k in sig.parameters}
    except (ValueError, TypeError):
        pass
    return fn(*args, **kwargs)


async def _call_async(fn, *args, **kwargs):
    """Invoke async callable passing only kwargs accepted by its signature."""
    try:
        sig = inspect.signature(fn)
        has_var = any(
            p.kind == inspect.Parameter.VAR_KEYWORD
            for p in sig.parameters.values()
        )
        if not has_var:
            kwargs = {k: v for k, v in kwargs.items() if k in sig.parameters}
    except (ValueError, TypeError):
        pass
    return await fn(*args, **kwargs)


def _save_simple_chat_message(
    conversation_id: str,
    role: str,
    message: str,
    application_id: str,
    shop_domain: str | None = None,
):
    save_fn = get_chat_symbol("save_message", save_message, globals())
    _call(
        save_fn,
        task_id=None,
        role=role,
        content=message,
        conversation_id=conversation_id,
        application_id=application_id,
        shop_domain=shop_domain,
    )


async def _answer_catalog_issue_request(
    message: str,
    conversation_id: str,
    intent: str,
    application_id: str,
    shop_domain: str | None = None,
    shopify_client: ShopifyClient | None = None,
):
    """Answer catalog issue requests using a fresh, paginated Shopify scan."""
    create_task_fn = get_chat_symbol("create_task", create_task, globals())
    save_message_fn = get_chat_symbol("save_message", save_message, globals())
    update_task_fn = get_chat_symbol("update_task", update_task, globals())
    audit_catalog_tool_fn = get_chat_symbol("audit_catalog_tool", audit_catalog_tool, globals())
    build_issue_report_fn = get_chat_symbol("build_issue_report", build_issue_report, globals())

    plan = {
        "task_type": intent,
        "scope": "all_products",
        "product_id": None,
        "goals": ["Inspect live Shopify product readiness and issues"],
        "requires_research": False,
        "requires_merchant_approval": False,
    }

    task_id = _call(
        create_task_fn,
        merchant_message=message,
        plan=plan,
        conversation_id=conversation_id,
        application_id=application_id,
        shop_domain=shop_domain,
    )

    _call(
        save_message_fn,
        task_id,
        "merchant",
        message,
        conversation_id=conversation_id,
        application_id=application_id,
        shop_domain=shop_domain,
    )

    _call(
        update_task_fn,
        task_id,
        "auditing",
        application_id=application_id,
        shop_domain=shop_domain,
    )

    def save_scan_progress(progress):
        _call(
            update_task_fn,
            task_id,
            "auditing",
            {
                "task_type": intent,
                "message": "Scanning live Shopify products.",
                "scan_progress": progress,
                "shopify_updated": False,
            },
            application_id=application_id,
            shop_domain=shop_domain,
        )

    try:
        report = None
        is_names_followup = bool(
            re.search(
                r"\b(?:display\s+(?:product\s+)?(?:titles?|names?)|"
                r"show\s+(?:only\s+)?(?:product\s+)?(?:titles?|names?)|"
                r"list\s+(?:only\s+)?(?:product\s+)?(?:titles?|names?)|"
                r"only\s+show\s+(?:product\s+)?(?:titles?|names?)|"
                r"hide\s+(?:all\s+)?details|"
                r"product\s+titles?|product\s+names?)\b",
                message,
                re.I,
            )
        )
        if conversation_id and is_names_followup:
            from app.agent.task_manager import get_latest_task
            latest_task = _call(get_latest_task, conversation_id, application_id=application_id, shop_domain=shop_domain)
            if latest_task and isinstance(latest_task.get("result"), dict) and latest_task["result"].get("catalog_summary"):
                report = {
                    "results": latest_task["result"].get("candidates") or latest_task["result"].get("audit_results") or [],
                    "audit_id": latest_task["result"].get("audit_id"),
                    **latest_task["result"].get("catalog_summary", {}),
                }

        if not report:
            report = await _call_async(
                audit_catalog_tool_fn,
                progress_callback=save_scan_progress,
                shopify_client=shopify_client,
                shop_domain=shop_domain,
                application_id=application_id,
            )

        if not isinstance(report.get("results"), list):
            raise ValueError(
                "The live Shopify scan did not return product rows."
            )

        result = build_issue_report_fn(report, intent, message)
        result["audit_id"] = report.get("audit_id")
        reply = result["message"]

        _call(
            update_task_fn,
            task_id,
            "completed",
            result,
            application_id=application_id,
            shop_domain=shop_domain,
        )

        response_status = "completed" if result["scan_complete"] else "partial"

    except PyMongoError:
        logger.exception("Catalog audit report could not be saved to MongoDB")
        reply = (
            "The live Shopify scan could not be saved to MongoDB, so no "
            "complete count or product list is available."
        )
        result = {
            "task_type": intent,
            "message": reply,
            "error_code": "catalog_audit_persistence_failed",
            "shopify_updated": False,
        }
        _call(
            update_task_fn,
            task_id,
            "failed",
            result,
            application_id=application_id,
            shop_domain=shop_domain,
        )
        response_status = "failed"

    except (RuntimeError, ValueError, ShopifyProductScanError):
        logger.exception("Catalog issue request failed")
        reply = (
            "I couldn't complete the live Shopify catalog request. "
            "No complete count or product list is available; check the "
            "backend logs and try again."
        )
        result = {
            "task_type": intent,
            "message": reply,
            "error_code": "catalog_scan_unavailable",
            "shopify_updated": False,
        }
        _call(
            update_task_fn,
            task_id,
            "failed",
            result,
            application_id=application_id,
            shop_domain=shop_domain,
        )
        response_status = "failed"

    _call(
        save_message_fn,
        task_id,
        "agent",
        reply,
        conversation_id=conversation_id,
        data=result,
        application_id=application_id,
        shop_domain=shop_domain,
    )

    return {
        "task_id": task_id,
        "conversation_id": conversation_id,
        "status": response_status,
        "plan": plan,
        "result": result,
    }


__all__ = [
    "get_chat_symbol",
    "_call",
    "_call_async",
    "_save_simple_chat_message",
    "_answer_catalog_issue_request",
]
