from app.agent.task_manager import (
    get_task,
    transition_task,
    save_message,
)
from app.agent.service import (
    create_description_proposal,
    approve_description_proposal,
    reject_description_proposal_bound,
)
from app.agent.workflows.candidates import get_candidates as _get_candidates
from app.agent.workflows.next_product import (
    process_next_product as _process_next_product,
)
from app.shopify.client_factory import get_shopify_client_for_store
import re


def _safe_failure_detail(exc: Exception) -> str:
    """Return a useful error detail without exposing common credentials."""
    detail = str(exc).strip() or type(exc).__name__
    detail = re.sub(
        r"(?i)(api[_ -]?key|access[_ -]?token|password|authorization)(\s*[:=]\s*)[^\s,;]+",
        r"\1\2[redacted]",
        detail,
    )
    detail = re.sub(
        r"\b(?:shpat|shpca|shpss|shpua|AIza)[A-Za-z0-9_-]{10,}\b",
        "[redacted]",
        detail,
    )
    return detail[:400]


async def _build_verified_product_readiness(
    approval_result: dict,
    product_id: str | None,
    shopify_client=None,
) -> dict | None:
    """
    Re-evaluate Product Checks from the live verified Shopify product after
    a mutation succeeds and passes readback verification.
    """
    if not isinstance(approval_result, dict):
        return None
    if approval_result.get("verified") is not True or approval_result.get("approval_status") != "approved":
        return None

    clean_target = str(product_id or approval_result.get("product_id") or "").rstrip("/").split("/")[-1]
    refresh = approval_result.get("readiness_refresh") or {}
    report_results = (refresh.get("report") or {}).get("results") or []
    for row in report_results:
        if isinstance(row, dict):
            row_id = str(row.get("product_id") or "").rstrip("/").split("/")[-1]
            if clean_target and row_id == clean_target:
                return row

    fresh_product = approval_result.get("verified_product")
    if not isinstance(fresh_product, dict) and shopify_client and clean_target:
        get_by_id = getattr(shopify_client, "get_product_by_id", None)
        if callable(get_by_id):
            try:
                import inspect
                res = get_by_id(clean_target)
                fresh_product = await res if inspect.isawaitable(res) else res
            except Exception:
                fresh_product = None

    if isinstance(fresh_product, dict) and fresh_product.get("id"):
        from app.agent.auditor import audit_product
        return audit_product(fresh_product)
    return None


def _normalize_numeric_id(value) -> str:
    return str(value or "").strip().rstrip("/").split("/")[-1]


def _sync_audit_rows(rows: list | None, updated_product: dict | None) -> list | None:
    if not isinstance(rows, list) or not isinstance(updated_product, dict):
        return rows
    target_id = _normalize_numeric_id(updated_product.get("product_id"))
    if not target_id:
        return rows
    synced = []
    for row in rows:
        if isinstance(row, dict):
            row_id = _normalize_numeric_id(row.get("product_id"))
            if row_id == target_id:
                synced.append({
                    **row,
                    **updated_product,
                    "product_title": updated_product.get("title") or row.get("product_title"),
                    "health_score": updated_product.get("readiness_score", row.get("health_score")),
                })
                continue
        synced.append(row)
    return synced


def sync_conversation_audit_messages(
    conversation_id: str | None,
    updated_product: dict | None,
    *,
    msg_collection=None,
) -> int:
    """
    Persist refreshed Product Checks into saved audit messages for this conversation
    so a browser page refresh never restores stale pre-optimization Product Checks.
    """
    if not conversation_id or not isinstance(updated_product, dict):
        return 0
    target_id = _normalize_numeric_id(updated_product.get("product_id"))
    if not target_id:
        return 0

    col = msg_collection
    if col is None:
        from app.repositories.workflow_state import message_collection
        col = message_collection

    updated_count = 0
    try:
        docs = list(col.find({"conversation_id": str(conversation_id)}))
    except Exception:
        return 0

    for doc in docs:
        if not isinstance(doc, dict):
            continue
        res = doc.get("result")
        if not isinstance(res, dict):
            continue
        changed = False
        new_res = dict(res)
        for key in ("audit_results", "candidates"):
            rows = res.get(key)
            if isinstance(rows, list):
                synced_rows = _sync_audit_rows(rows, updated_product)
                if synced_rows != rows:
                    new_res[key] = synced_rows
                    changed = True
        if changed and doc.get("_id") is not None:
            try:
                col.update_one({"_id": doc["_id"]}, {"$set": {"result": new_res}})
                updated_count += 1
            except Exception:
                pass
    return updated_count


async def confirm_merchant_task(
    task_id: str,
    approved: bool,
    application_id: str | None = None,
    shop_domain: str | None = None,
    shopify_client=None,
    proposal_id: str | None = None,
    proposal_ids: list[str] | None = None,
    operation_id: str | None = None,
):
    """
    Start or decline the research stage for a catalog improvement task.

    Merchant permission here authorizes research and proposal preparation
    only. It never authorizes a Shopify product update.
    Strictly verifies store ownership to prevent cross-store task confirmation.
    """

    from bson import ObjectId
    from app.db.mongodb import database
    prop_coll = database["description_proposals"]
    task_coll = database["agent_tasks"]

    # Normalize empty or string-null task_id and proposal_id
    if isinstance(task_id, str) and task_id.strip() in {"", "null", "undefined"}:
        task_id = None
    if isinstance(proposal_id, str) and proposal_id.strip() in {"", "null", "undefined"}:
        proposal_id = None

    clean_proposal_ids = [str(pid).strip() for pid in (proposal_ids or []) if str(pid).strip()]
    if clean_proposal_ids and not proposal_id:
        proposal_id = "all"

    prop_doc = None
    if proposal_id and proposal_id != "all" and ObjectId.is_valid(proposal_id):
        prop_doc = prop_coll.find_one({"_id": ObjectId(proposal_id)})
        if not prop_doc:
            raise ValueError("Proposal not found.")
        # Validate store and application isolation
        active_store = shop_domain or (getattr(shopify_client, "shop_domain", None) if shopify_client else None)
        if active_store and prop_doc.get("store"):
            from app.schemas.shopify_connection import normalize_shop_domain
            try:
                if normalize_shop_domain(active_store) != normalize_shop_domain(prop_doc["store"]):
                    raise ValueError("Proposal does not belong to the active store.")
            except ValueError as ve:
                if str(ve) == "Proposal does not belong to the active store.":
                    raise
        if application_id and prop_doc.get("application_id"):
            if str(prop_doc["application_id"]) != str(application_id):
                raise ValueError("Proposal does not belong to the active application.")

    task = None
    if task_id and task_id != "all":
        task = get_task(
            task_id,
            application_id=application_id,
            shop_domain=shop_domain,
        )

    # Attempt 1: Resolve task from proposal doc
    if not task and prop_doc and prop_doc.get("task_id"):
        task = get_task(str(prop_doc["task_id"]), application_id=application_id, shop_domain=shop_domain)
        if task:
            task_id = str(task.get("_id") or prop_doc["task_id"])

    # Attempt 2: Check if task_id itself is a proposal_id
    if not task and not prop_doc and task_id and task_id != "all" and ObjectId.is_valid(task_id):
        maybe_prop = prop_coll.find_one({"_id": ObjectId(task_id)})
        if maybe_prop:
            prop_doc = maybe_prop
            if not proposal_id or proposal_id == "all":
                proposal_id = task_id
            if prop_doc.get("task_id"):
                resolved_task_id = str(prop_doc["task_id"])
                task = get_task(resolved_task_id, application_id=application_id, shop_domain=shop_domain)
                if task:
                    task_id = resolved_task_id

    # Attempt 3: Check if task contains proposal_id in proposals list
    if not task and proposal_id and proposal_id != "all":
        task_match = task_coll.find_one({
            "$or": [
                {"result.proposals.proposal_id": proposal_id},
                {"result.current_proposal_id": proposal_id},
                {"result.proposal_ids": proposal_id},
            ]
        })
        if task_match:
            task_id = str(task_match["_id"])
            task = get_task(task_id, application_id=application_id, shop_domain=shop_domain) or task_match

    # Direct proposal approval when task is absent but proposal is safely resolved
    if not task and prop_doc:
        target_proposal_id = str(prop_doc["_id"])
        conversation_id = prop_doc.get("conversation_id")
        task_store = prop_doc.get("store") or shop_domain

        client = shopify_client
        if client is None and application_id and task_store:
            try:
                client = get_shopify_client_for_store(application_id, task_store)
            except Exception:
                client = None

        if not approved:
            try:
                reject_description_proposal_bound(
                    target_proposal_id,
                    shop_domain=task_store,
                    application_id=application_id,
                )
            except Exception:
                pass
            return {
                "task_id": None,
                "conversation_id": conversation_id,
                "status": "declined",
                "result": {
                    "message": "Proposal was declined. No Shopify changes were made.",
                    "proposal_id": target_proposal_id,
                    "proposal_status": "declined",
                    "shopify_updated": False,
                    "approval_required": False,
                },
            }
        else:
            approval_result = await approve_description_proposal(
                target_proposal_id,
                shopify_client=client,
                shop_domain=task_store,
                application_id=application_id,
            )
            product_title = approval_result.get("product_title") or prop_doc.get("product_title") or "Product"
            updated_product = await _build_verified_product_readiness(
                approval_result,
                prop_doc.get("product_id"),
                shopify_client=client,
            )
            if updated_product and conversation_id:
                sync_conversation_audit_messages(conversation_id, updated_product)
            return {
                "task_id": None,
                "conversation_id": conversation_id,
                "status": "completed",
                "result": {
                    "message": (
                        f"Proposal for {product_title} has been approved and applied to Shopify. "
                        "The changes were verified on live Shopify."
                    ),
                    "proposal_id": target_proposal_id,
                    "proposal_status": "approved",
                    "approval_result": approval_result,
                    "updated_product": updated_product,
                    "undo_snapshot_id": approval_result.get("undo_snapshot_id"),
                    "restoration_status": approval_result.get("restoration_status"),
                    "shopify_updated": True,
                    "approval_required": False,
                },
            }

    if not task:
        raise ValueError("Agent task not found.")

    task_plan = task.get("plan") or {}
    task_type = task_plan.get("task_type") or "improve_catalog"
    if task_type not in {"improve_catalog", "product_request", "catalog_improvement", "inspect_product", "new_proposal"}:
        raise ValueError(
            f"This task (type: '{task_type}') does not support confirmation."
        )

    permission_status = task.get("status")
    # If a specific proposal is being approved/rejected and the proposal is valid, allow action even if task status completed
    is_specific_proposal_action = bool(proposal_id and proposal_id != "all")
    if not is_specific_proposal_action and permission_status not in {
        "awaiting_confirmation",
        "awaiting_research_permission",
        "awaiting_proposal_approval",
        "awaiting_approval",
    }:
        raise ValueError(
            f"This task is not waiting for merchant confirmation (status: '{permission_status}'). "
            "It may already have been processed."
        )

    conversation_id = task.get("conversation_id")
    task_store = task.get("store") or shop_domain

    # Resolve store-specific Shopify client
    client = shopify_client
    if client is None and application_id and task_store:
        try:
            client = get_shopify_client_for_store(application_id, task_store)
        except Exception:
            client = None

    # Handle inline proposal approval / rejection when task is awaiting proposal approval or specific proposal targeted
    if is_specific_proposal_action or permission_status in {"awaiting_proposal_approval", "awaiting_approval"}:
        task_res = task.get("result") or {}
        target_proposal_id = proposal_id or task_res.get("current_proposal_id")
        if not target_proposal_id:
            proposals = task_res.get("proposals") or []
            if proposals and isinstance(proposals[0], dict):
                target_proposal_id = proposals[0].get("proposal_id")

        # ----------------------------------------------------
        # Handle "all" bulk approval or bulk rejection
        # ----------------------------------------------------
        if target_proposal_id == "all" or proposal_id == "all":
            from app.services.bulk_job_service import BulkJobService
            if approved:
                bulk_res = await BulkJobService.bulk_approve_eligible(
                    task_id=task_id,
                    proposal_ids=clean_proposal_ids or None,
                    shopify_client=client,
                    shop_domain=task_store,
                    application_id=application_id,
                    operation_id=operation_id,
                )
                approved_count = bulk_res.get("approved_count", 0)
                failed_count = bulk_res.get("failed_count", 0)
                applied_count = bulk_res.get("applied_count", approved_count)
                already_applied = bulk_res.get("already_applied_count", 0)
                total_reviewed = bulk_res.get("total_reviewed", approved_count + failed_count)
                total_eligible = bulk_res.get("total_eligible", approved_count + failed_count)
                verified_count = bulk_res.get("verified_count", approved_count)
                skipped_count = bulk_res.get("skipped_count", 0)

                approved_ids = {str(a.get("proposal_id")) for a in (bulk_res.get("approved_proposals") or bulk_res.get("approved") or []) if a.get("status") == "approved"}
                failed_items = {str(f.get("proposal_id")): f for f in (bulk_res.get("failed_proposals") or bulk_res.get("failed") or [])}

                updated_proposals = []
                for prop in task_res.get("proposals", []):
                    if isinstance(prop, dict):
                        p_id = str(prop.get("proposal_id") or prop.get("_id") or "")
                        if p_id in approved_ids:
                            updated_proposals.append({
                                **prop,
                                "approval_status": "approved",
                                "lifecycle_status": "verified",
                                "status": "verified",
                                "verified": True,
                            })
                        elif p_id in failed_items:
                            f_item = failed_items[p_id]
                            updated_proposals.append({
                                **prop,
                                "approval_status": "failed",
                                "lifecycle_status": "failed",
                                "status": "failed",
                                "verified": False,
                                "error": f_item.get("error", "Shopify update failed"),
                            })
                        else:
                            updated_proposals.append(prop)

                # Check if there are remaining products in the ongoing batch job
                remaining_products = task_res.get("remaining_products", 0)

                # Check if this bulk approval was strictly for descriptions
                approved_proposals_list = bulk_res.get("approved_proposals") or bulk_res.get("approved") or []
                successful_titles = [a.get("product_title") or "Product" for a in approved_proposals_list if a.get("status") == "approved"]
                is_description_only = task_res.get("improvement_type") == "description" or task_res.get("target_fields") == ["descriptionHtml"]

                if is_description_only and failed_count == 0 and len(successful_titles) > 0:
                    lines = [
                        f"All {len(successful_titles)} product descriptions have been successfully updated and verified in Shopify.",
                        "",
                        f"Proposals reviewed: {total_reviewed} | Verified: {verified_count}",
                        "",
                        "Updated products:",
                    ]
                    for idx, title in enumerate(successful_titles, start=1):
                        lines.append(f"{idx}. {title}")
                    lines.append("")
                    lines.append("Only product descriptions were changed.")
                elif applied_count == 0 and failed_count > 0:
                    lines = [
                        "Bulk approval failed. No Shopify products were updated.",
                        "",
                        f"Proposals reviewed: {total_reviewed}",
                        f"Eligible for update: {total_eligible}",
                        "Successfully applied to Shopify: 0",
                        f"Failed updates: {failed_count}",
                    ]
                    lines.append("")
                    lines.append("Failed updates:")
                    for f in bulk_res.get("failed_proposals") or bulk_res.get("failed") or []:
                        prod_t = f.get("product_title", "Product")
                        err_m = f.get("error", "Unknown error")
                        lines.append(f"  • {prod_t}: {err_m}")
                    lines.append("")
                    lines.append("No modifications were made to your live Shopify catalog.")
                elif applied_count > 0 and failed_count > 0:
                    lines = [
                        "Bulk approval partially completed.",
                        "",
                        f"Proposals reviewed: {total_reviewed}",
                        f"Eligible for update: {total_eligible}",
                        f"Successfully applied to Shopify: {applied_count}",
                        f"Verified on live catalog: {verified_count}",
                        f"Failed updates: {failed_count}",
                    ]
                    if successful_titles:
                        lines.append("")
                        lines.append("Updated products:")
                        for idx, title in enumerate(successful_titles, start=1):
                            lines.append(f"{idx}. {title}")
                    lines.append("")
                    lines.append("Failed updates:")
                    for f in bulk_res.get("failed_proposals") or bulk_res.get("failed") or []:
                        prod_t = f.get("product_title", "Product")
                        err_m = f.get("error", "Unknown error")
                        lines.append(f"  • {prod_t}: {err_m}")
                    lines.append("")
                    lines.append("No unapproved changes were made.")
                elif applied_count == 0 and failed_count == 0 and already_applied == 0:
                    lines = [
                        "No proposals were eligible for Shopify application (0 approved).",
                        "",
                        f"Proposals reviewed: {total_reviewed}",
                        f"Eligible for update: {total_eligible}",
                        "Successfully applied to Shopify: 0",
                    ]
                    if skipped_count > 0:
                        lines.append(f"Skipped (read-only / prompts): {skipped_count}")
                    lines.append("")
                    lines.append("No modifications were made to your live Shopify catalog.")
                else:
                    lines = [
                        "Bulk approval completed.",
                        "",
                        f"Proposals reviewed: {total_reviewed}",
                        f"Eligible for update: {total_eligible}",
                        f"Successfully applied to Shopify: {applied_count}",
                        f"Verified on live catalog: {verified_count}",
                    ]
                    if skipped_count > 0:
                        lines.append(f"Skipped (read-only / prompts): {skipped_count}")
                    if already_applied > 0:
                        lines.append(f"Already applied (up to date): {already_applied}")
                    if successful_titles:
                        lines.append("")
                        lines.append("Updated products:")
                        for idx, title in enumerate(successful_titles, start=1):
                            lines.append(f"{idx}. {title}")
                    lines.append("")
                    lines.append("No unapproved changes were made.")

                if remaining_products > 0:
                    lines.append("")
                    lines.append(f"Processing is still ongoing for this job ({remaining_products} products remaining). Reply 'Continue' to process the next batch.")

                msg = "\n".join(lines)

                has_more_pending = any(
                    isinstance(p, dict) and p.get("approval_status") == "pending" and not p.get("is_read_only") and p.get("improvement_type") != "image" and bool(p.get("proposed_updates"))
                    for p in updated_proposals
                ) or (remaining_products > 0)

                result = {
                    **task_res,
                    "message": msg,
                    "bulk_approval_result": bulk_res,
                    "shopify_updated": applied_count > 0 or already_applied > 0,
                    "approval_required": has_more_pending,
                    "proposals": updated_proposals,
                }
                new_status = "awaiting_proposal_approval" if has_more_pending else ("failed" if failed_count > 0 and approved_count == 0 else "completed")
            else:
                bulk_res = BulkJobService.bulk_reject_all(
                    task_id=task_id,
                    proposal_ids=clean_proposal_ids or None,
                    shop_domain=task_store,
                    application_id=application_id,
                )
                updated_proposals = []
                for prop in task_res.get("proposals", []):
                    if isinstance(prop, dict):
                        updated_proposals.append({
                            **prop,
                            "approval_status": "declined",
                            "lifecycle_status": "declined",
                            "status": "declined",
                        })

                result = {
                    **task_res,
                    "message": f"Declined all {bulk_res.get('rejected_count', 0)} proposals. No Shopify changes were made.",
                    "bulk_rejection_result": bulk_res,
                    "shopify_updated": False,
                    "approval_required": False,
                    "proposals": updated_proposals,
                }
                new_status = "declined"

            claimed_task = transition_task(
                task_id=task_id,
                expected_status=permission_status,
                new_status=new_status,
                result=result,
                application_id=application_id,
                shop_domain=task_store,
            )
            if not claimed_task:
                from app.repositories.workflow_state import update_task
                update_task(
                    task_id=task_id,
                    status=new_status,
                    result=result,
                    application_id=application_id,
                    shop_domain=task_store,
                )

            return {
                "task_id": task_id,
                "conversation_id": conversation_id,
                "status": new_status,
                "result": result,
            }

        if not target_proposal_id:
            raise ValueError(
                "Could not find a pending proposal ID associated with this task."
            )

        if not approved:
            try:
                reject_description_proposal_bound(
                    target_proposal_id,
                    shop_domain=task_store,
                    application_id=application_id,
                    task_id=task_id,
                )
            except Exception:
                pass

            updated_proposals = []
            if "proposals" in task_res and isinstance(task_res["proposals"], list):
                for prop in task_res["proposals"]:
                    if isinstance(prop, dict) and prop.get("proposal_id") == target_proposal_id:
                        updated_proposals.append({
                            **prop,
                            "approval_status": "declined",
                            "lifecycle_status": "declined",
                            "status": "declined",
                        })
                    else:
                        updated_proposals.append(prop)

            has_more_pending = any(
                isinstance(p, dict) and p.get("approval_status") == "pending"
                for p in updated_proposals
            )

            result = {
                **task_res,
                "message": "Proposal was declined. No Shopify changes were made.",
                "proposal_id": target_proposal_id,
                "proposal_status": "declined",
                "shopify_updated": False,
                "approval_required": has_more_pending,
            }
            if updated_proposals:
                result["proposals"] = updated_proposals

            new_status = "awaiting_proposal_approval" if has_more_pending else "declined"
            claimed_task = transition_task(
                task_id=task_id,
                expected_status=permission_status,
                new_status=new_status,
                result=result,
                application_id=application_id,
                shop_domain=task_store,
            )

            if not claimed_task:
                if is_specific_proposal_action:
                    from app.repositories.workflow_state import update_task
                    update_task(
                        task_id=task_id,
                        status=new_status,
                        result=result,
                        application_id=application_id,
                        shop_domain=task_store,
                    )
                else:
                    raise ValueError(
                        "This task has already been processed by another request."
                    )

            return {
                "task_id": task_id,
                "conversation_id": conversation_id,
                "status": new_status,
                "result": result,
            }

        # Merchant approved the proposal -> apply and verify with live Shopify
        approval_result = await approve_description_proposal(
            target_proposal_id,
            shopify_client=client,
            shop_domain=task_store,
            application_id=application_id,
        )

        product_title = (
            task_res.get("current_product_title")
            or approval_result.get("product_title")
            or "Product"
        )

        updated_proposals = []
        if "proposals" in task_res and isinstance(task_res["proposals"], list):
            for prop in task_res["proposals"]:
                if isinstance(prop, dict) and prop.get("proposal_id") == target_proposal_id:
                    updated_proposals.append({
                        **prop,
                        "approval_status": "approved",
                        "lifecycle_status": "verified",
                        "status": "verified",
                        "verified": True,
                        "undo_snapshot_id": approval_result.get("undo_snapshot_id") or prop.get("undo_snapshot_id"),
                        "restoration_status": approval_result.get("restoration_status") or prop.get("restoration_status"),
                    })
                else:
                    updated_proposals.append(prop)

        has_more_pending = any(
            isinstance(p, dict) and p.get("approval_status") == "pending"
            for p in updated_proposals
        )

        updated_product = await _build_verified_product_readiness(
            approval_result,
            approval_result.get("product_id") or task_res.get("product_id"),
            shopify_client=client,
        )

        result = {
            **task_res,
            "message": (
                f"Proposal for {product_title} has been approved and applied to Shopify. "
                "The changes were verified on live Shopify."
            ),
            "proposal_id": target_proposal_id,
            "proposal_status": "approved",
            "approval_result": approval_result,
            "updated_product": updated_product,
            "shopify_updated": True,
            "approval_required": has_more_pending,
        }
        if updated_product:
            if isinstance(result.get("audit_results"), list):
                result["audit_results"] = _sync_audit_rows(result["audit_results"], updated_product)
            if isinstance(result.get("candidates"), list):
                result["candidates"] = _sync_audit_rows(result["candidates"], updated_product)
            if conversation_id:
                sync_conversation_audit_messages(conversation_id, updated_product)
        if updated_proposals:
            result["proposals"] = updated_proposals

        new_status = "awaiting_proposal_approval" if has_more_pending else "completed"
        claimed_task = transition_task(
            task_id=task_id,
            expected_status=permission_status,
            new_status=new_status,
            result=result,
            application_id=application_id,
            shop_domain=task_store,
        )








        if not claimed_task:
            if is_specific_proposal_action:
                from app.repositories.workflow_state import update_task
                update_task(
                    task_id=task_id,
                    status=new_status,
                    result=result,
                    application_id=application_id,
                    shop_domain=task_store,
                )
            else:
                raise ValueError(
                    "This task has already been processed by another request."
                )

        return {
            "task_id": task_id,
            "conversation_id": conversation_id,
            "status": new_status,
            "result": result,
        }

    if not approved:
        result = {
            "message": (
                "Research was declined. No product changes were made."
            ),
            "shopify_updated": False,
            "approval_required": True,
        }

        claimed_task = transition_task(
            task_id=task_id,
            expected_status=permission_status,
            new_status="declined",
            result=result,
            application_id=application_id,
            shop_domain=task_store,
        )

        if not claimed_task:
            if is_specific_proposal_action:
                from app.repositories.workflow_state import update_task
                update_task(
                    task_id=task_id,
                    status=new_status,
                    result=result,
                    application_id=application_id,
                    shop_domain=task_store,
                )
            else:
                raise ValueError(
                    "This task has already been processed by another request."
                )

        return {
            "task_id": task_id,
            "conversation_id": conversation_id,
            "status": "declined",
            "result": result,
        }

    candidates = _get_candidates(task)

    if not candidates:
        result = {
            "message": (
                "There are no valid product candidates to research. "
                "No Shopify changes were made."
            ),
            "proposals": [],
            "failures": [],
            "shopify_updated": False,
            "approval_required": True,
        }

        new_status = "completed"
        claimed_task = transition_task(
            task_id=task_id,
            expected_status=permission_status,
            new_status=new_status,
            result=result,
            application_id=application_id,
            shop_domain=task_store,
        )

        if not claimed_task:
            if is_specific_proposal_action:
                from app.repositories.workflow_state import update_task
                update_task(
                    task_id=task_id,
                    status=new_status,
                    result=result,
                    application_id=application_id,
                    shop_domain=task_store,
                )
            else:
                raise ValueError(
                    "This task has already been processed by another request."
                )

        return {
            "task_id": task_id,
            "conversation_id": conversation_id,
            "status": "completed",
            "result": result,
        }

    claimed_task = transition_task(
        task_id=task_id,
        expected_status=permission_status,
        new_status="research_in_progress",
        result={
            "message": "Research permission received.",
            "description_candidates": candidates,
            "current_candidate_index": 0,
            "proposals": [],
            "failures": [],
            "shopify_updated": False,
            "approval_required": True,
        },
        application_id=application_id,
        shop_domain=task_store,
    )

    if not claimed_task:
        raise ValueError(
            "This task has already been claimed by another request. "
            "Please refresh the conversation."
        )

    candidate = candidates[0]
    product_id = candidate.get("product_id")

    task_plan = task.get("plan") or {}
    improvement_type = task_plan.get("improvement_type")
    target_fields = task_plan.get("target_fields")
    merchant_message = task.get("merchant_message")

    try:
        proposal = await create_description_proposal(
            product_id,
            application_id=application_id,
            shopify_client=client,
            shop_domain=task_store,
            improvement_type=improvement_type,
            target_fields=target_fields,
            message=merchant_message,
        )

        proposal_summary = {
            "proposal_id": proposal.get("proposal_id"),
            "product_id": proposal.get("product_id"),
            "product_title": proposal.get("product_title"),
            "approval_status": proposal.get("approval_status"),
            "research_status": proposal.get("research_status"),
            "evidence_status": proposal.get("evidence_status"),
            "current_values": proposal.get("current_values", {}),
            "proposed_updates": proposal.get("proposed_updates", {}),
            "evidence": proposal.get("evidence", {}),
            "research": proposal.get("research", {}),
            "missing_information": proposal.get("missing_information", []),
            "explanations": proposal.get("explanations", []),
            "field_reasons": proposal.get("field_reasons", {}),
            "audit": proposal.get("audit", {}),
        }

        has_updates = bool(proposal.get("proposed_updates"))
        is_needs_info = proposal.get("approval_status") == "needs_information" or not has_updates
        task_status = "awaiting_information" if is_needs_info else "awaiting_proposal_approval"
        task_message = (
            f"I prepared a proposal for one product using verified Shopify facts. "
            "Please review it before deciding whether to approve it. "
            "I have not updated Shopify."
            if not is_needs_info
            else (
                f"I inspected {proposal.get('product_title') or candidate.get('product_title')}. "
                + " ".join(proposal.get("missing_information", []))
                + " Please provide the missing product facts so I can prepare an accurate proposal."
            )
        )

        result = {
            "message": task_message,
            "description_candidates": candidates,
            "current_candidate_index": 0,
            "current_product_id": product_id,
            "current_product_title": proposal.get("product_title") or candidate.get("product_title"),
            "current_proposal_id": None if is_needs_info else proposal.get("proposal_id"),
            "proposals": [] if is_needs_info else [proposal_summary],
            "failures": [],
            "next_action": "merchant_review_and_individual_proposal_approval" if not is_needs_info else "merchant_provide_information_or_retry",
            "research_implemented": True,
            "shopify_updated": False,
            "approval_required": not is_needs_info,
            "remaining_products": len(candidates) - 1,
        }

        transition_task(
            task_id=task_id,
            expected_status="research_in_progress",
            new_status=task_status,
            result=result,
            application_id=application_id,
            shop_domain=task_store,
        )

        return {
            "task_id": task_id,
            "conversation_id": conversation_id,
            "status": task_status,
            "result": result,
        }

    except Exception as exc:
        import logging as _logging
        _logging.getLogger(__name__).error(
            "confirm_merchant_task fallback triggered for task_id=%s product_id=%s: %s",
            task_id,
            locals().get("product_id"),
            exc,
            exc_info=True,
        )
        # Fall back to verified Shopify facts before declaring research_failed
        try:
            from app.agent.proposals.builder import create_shopify_facts_proposal
            from app.agent.recommender import prepare_description_proposal
            from app.core.config import settings
            from app.db.mongodb import proposal_collection

            fallback_prop = await create_shopify_facts_proposal(
                product_id,
                shopify_client=client,
                proposal_collection=proposal_collection,
                settings=settings,
                prepare_description_proposal=prepare_description_proposal,
                task_id=task_id,
                conversation_id=conversation_id,
                application_id=application_id,
                shop_domain=task_store,
                improvement_type=improvement_type,
                target_fields=target_fields,
                message=merchant_message,
            )
            fallback_summary = {
                "proposal_id": fallback_prop.get("proposal_id"),
                "product_id": fallback_prop.get("product_id"),
                "product_title": fallback_prop.get("product_title"),
                "approval_status": fallback_prop.get("approval_status"),
                "research_status": "failed",
                "evidence_status": "shopify_data_only",
                "current_values": fallback_prop.get("current_values", {}),
                "proposed_updates": fallback_prop.get("proposed_updates", {}),
                "evidence": fallback_prop.get("evidence", {}),
                "research": {"research_status": "failed"},
                "missing_information": fallback_prop.get("missing_information", []) or [
                    "External research failed or produced low evidence. A safe proposal was drafted using verified Shopify product data only."
                ],
                "explanations": fallback_prop.get("explanations", []),
                "field_reasons": fallback_prop.get("field_reasons", {}),
                "audit": fallback_prop.get("audit", {}),
            }
            res_status = "awaiting_proposal_approval" if fallback_prop.get("approval_status") == "pending" else "awaiting_information"
            fallback_result = {
                "message": (
                    f"External research was unavailable. I drafted a safe proposal for {fallback_prop.get('product_title') or candidate.get('product_title')} "
                    "using verified Shopify facts instead. No Shopify changes were made."
                ),
                "description_candidates": candidates,
                "current_candidate_index": 0,
                "current_product_id": product_id,
                "current_product_title": fallback_prop.get("product_title") or candidate.get("product_title"),
                "current_proposal_id": fallback_prop.get("proposal_id"),
                "proposals": [fallback_summary],
                "failures": [],
                "next_action": "merchant_review_and_individual_proposal_approval",
                "research_implemented": False,
                "shopify_updated": False,
                "approval_required": True,
                "remaining_products": len(candidates) - 1,
            }
            transition_task(
                task_id=task_id,
                expected_status="research_in_progress",
                new_status=res_status,
                result=fallback_result,
                application_id=application_id,
                shop_domain=task_store,
            )
            return {
                "task_id": task_id,
                "conversation_id": conversation_id,
                "status": res_status,
                "result": fallback_result,
            }
        except Exception:
            pass

        research = getattr(exc, "research", {}) or {}
        evidence = getattr(exc, "evidence", {}) or {}
        product_title = (
            getattr(exc, "product_title", None)
            or candidate.get("product_title")
            or "Selected product"
        )
        missing_information = (
            evidence.get("missing_information", [])
            if isinstance(evidence, dict)
            else []
        )
        if not missing_information:
            missing_information = [
                "Research did not produce enough validated, product-specific evidence to prepare a safe description proposal."
            ]
        result = {
            "message": (
                f"I could not prepare a safe proposal for {product_title}. "
                f"Reason: {_safe_failure_detail(exc)} "
                "I have retained the research results and evidence assessment where available. "
                "No Shopify changes were made."
            ),
            "description_candidates": candidates,
            "current_candidate_index": 0,
            "current_product_id": product_id,
            "current_product_title": product_title,
            "research": research,
            "evidence": evidence,
            "missing_information": missing_information,
            "proposals": [],
            "failures": [
                {
                    "product_id": product_id,
                    "product_title": product_title,
                    "message": _safe_failure_detail(exc),
                    "error_type": type(exc).__name__,
                    "research_status": research.get("research_status") if isinstance(research, dict) else None,
                    "evidence_status": evidence.get("validation_status") if isinstance(evidence, dict) else None,
                    "research": research,
                    "evidence": evidence,
                    "missing_information": missing_information,
                }
            ],
            "next_action": "review_evidence_or_retry_research",
            "shopify_updated": False,
            "approval_required": True,
        }

        transition_task(
            task_id=task_id,
            expected_status="research_in_progress",
            new_status="research_failed",
            result=result,
            application_id=application_id,
            shop_domain=task_store,
        )

        return {
            "task_id": task_id,
            "conversation_id": conversation_id,
            "status": "research_failed",
            "result": result,
        }


async def process_next_product(
    task_id: str,
    application_id: str | None = None,
    shop_domain: str | None = None,
    shopify_client=None,
):
    task = get_task(task_id, application_id=application_id, shop_domain=shop_domain) or {}
    task_plan = task.get("plan") or {}

    def _create_proposal(product_id, **kwargs):
        return create_description_proposal(
            product_id,
            application_id=application_id,
            shopify_client=shopify_client,
            shop_domain=shop_domain,
            improvement_type=kwargs.get("improvement_type") or task_plan.get("improvement_type"),
            target_fields=kwargs.get("target_fields") or task_plan.get("target_fields"),
            message=kwargs.get("message") or task.get("merchant_message"),
        )

    return await _process_next_product(
        task_id,
        get_task_fn=lambda task_id: get_task(
            task_id,
            application_id=application_id,
            shop_domain=shop_domain,
        ),
        transition_task_fn=lambda **kwargs: transition_task(
            **kwargs,
            application_id=application_id,
            shop_domain=shop_domain,
        ),
        save_message_fn=lambda *args, **kwargs: save_message(
            *args,
            **kwargs,
            application_id=application_id,
            shop_domain=shop_domain,
        ),
        create_description_proposal_fn=_create_proposal,
        safe_failure_detail_fn=_safe_failure_detail,
        get_candidates_fn=_get_candidates,
    )
