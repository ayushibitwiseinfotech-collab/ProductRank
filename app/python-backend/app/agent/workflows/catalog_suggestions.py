"""Read-only catalog suggestions and permission-gated follow-up workflows."""

from app.agent.audit_summary import summarize_catalog_results
from app.agent.intent_router import extract_product_limit
from app.agent.task_manager import create_task, save_message, update_task
from app.agent.tools import audit_catalog_tool, get_suggestions_tool


async def start_selected_products_proposal_workflow(
    message: str,
    conversation_id: str,
    source_task: dict,
    candidates: list,
    *,
    create_task_fn=create_task,
    update_task_fn=update_task,
    save_message_fn=save_message,
    supersede_fn,
):
    """Create a permission-gated improvement task from the exact prior selection."""
    plan = {
        "task_type": "improve_catalog",
        "scope": "selected_products",
        "product_id": None,
        "selected_product_ids": [item["product_id"] for item in candidates],
        "selected_from_task_id": str(source_task.get("_id")),
        "product_limit": len(candidates),
        "goals": [
            "Research the exact products selected in the preceding suggestions task and prepare evidence-backed proposals"
        ],
        "requires_research": True,
        "requires_merchant_approval": True,
    }
    task_id = create_task_fn(message, plan, conversation_id=conversation_id)
    supersede_fn(conversation_id, task_id)
    save_message_fn(task_id, "merchant", message, conversation_id=conversation_id)

    titles = [
        item.get("product_title") or "Untitled product"
        for item in candidates
    ]
    result = {
        "task_type": "improve_catalog",
        "message": (
            f"I found the {len(candidates)} products from your previous suggestions: "
            f"{', '.join(titles)}. "
            "I will use this exact selection and will not choose different products. "
            "May I research these products and prepare proposals? This permission only allows research; "
            "each Shopify change will still require your separate approval."
        ),
        "description_candidates": candidates,
        "selected_from_task_id": str(source_task.get("_id")),
        "requested_limit": len(candidates),
        "next_action": "merchant_confirmation",
        "approval_required": True,
        "research_started": False,
        "shopify_updated": False,
    }
    update_task_fn(task_id, "awaiting_research_permission", result)
    try:
        save_message_fn(
            task_id,
            "agent",
            result["message"],
            conversation_id=conversation_id,
            data=result,
        )
    except TypeError:
        save_message_fn(
            task_id,
            "agent",
            result["message"],
            conversation_id=conversation_id,
        )
    return {
        "task_id": task_id,
        "conversation_id": conversation_id,
        "status": "awaiting_research_permission",
        "plan": plan,
        "result": result,
    }


async def answer_catalog_suggestions(
    message: str,
    conversation_id: str,
    requested_limit: int | None = None,
    *,
    create_task_fn=create_task,
    update_task_fn=update_task,
    save_message_fn=save_message,
    supersede_fn,
    audit_catalog_fn=audit_catalog_tool,
    get_suggestions_fn=get_suggestions_tool,
):
    """Audit the catalog and return read-only suggestions for a bounded set."""
    limit = requested_limit or extract_product_limit(message, default=5)
    plan = {
        "task_type": "catalog_suggestions",
        "scope": "all_products",
        "product_id": None,
        "product_limit": limit,
        "goals": ["Select products needing attention and generate read-only suggestions"],
        "requires_research": False,
        "requires_merchant_approval": False,
    }
    task_id = create_task_fn(message, plan, conversation_id=conversation_id)
    supersede_fn(conversation_id, task_id)
    save_message_fn(task_id, "merchant", message, conversation_id=conversation_id)
    update_task_fn(task_id, "auditing")

    try:
        report = await audit_catalog_fn()
        rows = report.get("results", []) if isinstance(report, dict) else []
        if not isinstance(rows, list):
            raise ValueError("The catalog audit did not return product rows.")

        summary = summarize_catalog_results(rows)
        candidates = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            product_id = row.get("product_id") or row.get("id")
            issue_count = row.get("issue_count")
            issues = row.get("issues") or []
            has_issues = (
                (isinstance(issue_count, int) and issue_count > 0)
                or bool(issues)
                or row.get("is_ready") is False
            )
            if product_id and has_issues:
                candidates.append({
                    "product_id": str(product_id),
                    "product_title": (
                        row.get("title")
                        or row.get("product_title")
                        or "Untitled product"
                    ),
                    "issue_count": (
                        issue_count
                        if isinstance(issue_count, int)
                        else len(issues)
                    ),
                    "audit_row": row,
                })

        candidates.sort(
            key=lambda item: (
                -int(item.get("issue_count") or 0),
                str(item.get("product_title") or "").casefold(),
            )
        )
        selected = candidates[:limit]
        suggestions = []
        failures = []

        for candidate in selected:
            try:
                suggestion_report = await get_suggestions_fn(
                    candidate["product_id"]
                )
                suggestions.append({
                    "product_id": candidate["product_id"],
                    "product_title": candidate["product_title"],
                    "issue_count": candidate["issue_count"],
                    "audit": (
                        suggestion_report.get("audit")
                        if isinstance(suggestion_report, dict)
                        else candidate["audit_row"]
                    ),
                    "suggestions": (
                        suggestion_report.get("suggestions", {})
                        if isinstance(suggestion_report, dict)
                        else {}
                    ),
                })
            except Exception as exc:
                failures.append({
                    "product_id": candidate["product_id"],
                    "product_title": candidate["product_title"],
                    "message": (
                        f"Suggestions could not be generated "
                        f"({type(exc).__name__})."
                    ),
                    "error": str(exc),
                })

        if not selected:
            reply = (
                f"I checked {summary['total_products']} products and found no "
                "products with reported readiness issues. There are no "
                "affected products to prioritize right now."
            )
        else:
            reply = (
                f"I selected {len(selected)} of the products needing attention "
                f"(your requested limit was {limit}) and generated read-only "
                "suggestions. No Shopify products were changed. Review the "
                "suggestions below; any actual update will require separate approval."
            )
            if failures:
                reply += (
                    f" Suggestions could not be generated for "
                    f"{len(failures)} product(s)."
                )

        result = {
            "task_type": "catalog_suggestions",
            "message": reply,
            "requested_limit": limit,
            "selected_count": len(selected),
            "audit_summary": summary,
            "selected_products": [
                {
                    "product_id": candidate["product_id"],
                    "product_title": candidate["product_title"],
                    "selection_order": index,
                    "issue_count": candidate.get("issue_count", 0),
                    "audit_row": candidate.get("audit_row") or {},
                }
                for index, candidate in enumerate(selected)
            ],
            "product_suggestions": suggestions,
            "failures": failures,
            "shopify_updated": False,
            "approval_required": False,
        }
        final_status = "completed" if not failures else "completed_with_warnings"
        update_task_fn(task_id, final_status, result)
    except Exception as exc:
        result = {
            "task_type": "catalog_suggestions",
            "message": (
                "I could not prepare catalog suggestions because the Shopify "
                "audit failed. No products were changed."
            ),
            "error": str(exc),
            "shopify_updated": False,
        }
        update_task_fn(task_id, "failed", result)
        final_status = "failed"

    try:
        save_message_fn(
            task_id,
            "agent",
            result["message"],
            conversation_id=conversation_id,
            data=result,
        )
    except TypeError:
        save_message_fn(
            task_id,
            "agent",
            result["message"],
            conversation_id=conversation_id,
        )
    return {
        "task_id": task_id,
        "conversation_id": conversation_id,
        "status": final_status,
        "plan": plan,
        "result": result,
    }
