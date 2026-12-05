"""Merchant approval and rejection handling for one product proposal."""

import re

from app.agent.workflows.shopify_change_response import (
    format_verified_shopify_changes,
)


async def handle_pending_proposal(
    message: str,
    conversation_id: str,
    active_task: dict,
    *,
    approve_fn,
    reject_fn,
    verify_fn,
    transition_fn,
    get_task_fn,
    save_response_fn,
    task_result_fn,
    is_approve_fn,
    is_reject_fn,
    update_decision_fn,
    application_id: str | None = None,
    shop_domain: str | None = None,
    shopify_client=None,
):
    task_id = str(active_task.get("_id"))
    task_status = active_task.get("status")
    task_result = task_result_fn(active_task)

    if task_status in {
        "awaiting_proposal_approval",
        "awaiting_approval",
        "awaiting_information",
    }:
        from app.agent.proposals.builder import parse_merchant_weight

        pending_weight_proposals = [
            item
            for item in (task_result.get("proposals") or [])
            if isinstance(item, dict)
            and item.get("improvement_type") == "product_quality"
            and not (item.get("proposed_updates") or {}).get("weight")
            and any(
                re.search(r"actual measured.*weight", str(note), re.IGNORECASE)
                or "which variant was measured" in str(note).casefold()
                for note in (item.get("missing_information") or [])
            )
        ]
        measured_weight = parse_merchant_weight(message)
        if task_status == "awaiting_information" and pending_weight_proposals and measured_weight is None:
            return save_response_fn(
                task_id,
                conversation_id,
                "Please provide the actual measured variant weight as a positive number with a Shopify-supported unit (g, kg, oz, or lb), and identify the product and variant if more than one is awaiting information. No estimate or Shopify change will be made.",
                task_status,
                task_result,
            )
        if len(pending_weight_proposals) > 1 and measured_weight is not None:
            return save_response_fn(
                task_id,
                conversation_id,
                "More than one product is awaiting a measured weight. Identify the product and variant for this measurement; no Shopify changes were made.",
                task_status,
                task_result,
            )
        if len(pending_weight_proposals) == 1 and measured_weight is not None:
            waiting_proposal = pending_weight_proposals[0]
            product_id = waiting_proposal.get("product_id")
            if measured_weight.get("error"):
                return save_response_fn(
                    task_id,
                    conversation_id,
                    f"Weight not added: {measured_weight['error']} Provide the actual measured variant weight in g, kg, oz, or lb. No Shopify changes were made.",
                    task_status,
                    task_result,
                )
            if not product_id:
                raise ValueError(
                    "The pending weight request has no product ID. "
                    "Refresh the proposal before supplying a measurement."
                )

            from app.agent.service import create_shopify_facts_proposal_for_task

            weight_message = (
                message
                if re.search(r"\bweight\b", message or "", re.IGNORECASE)
                else f"Weight is {message}"
            )
            updated_proposal = await create_shopify_facts_proposal_for_task(
                str(product_id),
                task_id=task_id,
                conversation_id=conversation_id,
                application_id=application_id or active_task.get("application_id"),
                shopify_client=shopify_client,
                shop_domain=shop_domain or active_task.get("store"),
                improvement_type="product_quality",
                target_fields=["weight"],
                message=weight_message,
            )
            proposed_weight = (updated_proposal.get("proposed_updates") or {}).get("weight")
            if not proposed_weight:
                details = " ".join(updated_proposal.get("missing_information") or [])
                reply = (
                    f"I could not assign that measurement safely. {details} "
                    "No Shopify changes were made."
                ).strip()
                if task_status == "awaiting_information":
                    updated_proposals = [
                        {
                            **item,
                            **updated_proposal,
                        }
                        if isinstance(item, dict)
                        and str(item.get("product_id")) == str(product_id)
                        else item
                        for item in (task_result.get("proposals") or [])
                    ]
                    new_result = {
                        **task_result,
                        "proposals": updated_proposals,
                        "message": reply,
                    }
                    claimed = transition_fn(
                        task_id=task_id,
                        expected_status=task_status,
                        new_status="awaiting_information",
                        result=new_result,
                    )
                    if not claimed:
                        return save_response_fn(
                            task_id,
                            conversation_id,
                            "The information request changed while processing your measurement. Refresh the task before retrying; no Shopify mutation was sent.",
                            task_status,
                            task_result,
                        )
                    return save_response_fn(
                        task_id,
                        conversation_id,
                        reply,
                        "awaiting_information",
                        new_result,
                    )
                return save_response_fn(
                    task_id, conversation_id, reply, task_status, task_result
                )

            updated_proposals = [
                {
                    **item,
                    **updated_proposal,
                }
                if isinstance(item, dict)
                and str(item.get("product_id")) == str(product_id)
                else item
                for item in (task_result.get("proposals") or [])
            ]
            new_result = {
                **task_result,
                "proposals": updated_proposals,
                "message": (
                    "I added the merchant-provided measured weight to the existing proposal. "
                    "Review the image alt text, SKU, and weight together, then approve or reject. "
                    "No Shopify changes have been made."
                ),
                "approval_required": True,
            }
            claimed = transition_fn(
                task_id=task_id,
                expected_status=task_status,
                new_status="awaiting_proposal_approval",
                result=new_result,
            )
            if not claimed:
                return save_response_fn(
                    task_id,
                    conversation_id,
                    "The proposal changed while adding the measured weight. Refresh it before trying again; no Shopify mutation was sent.",
                    task_status,
                    task_result,
                )
            return save_response_fn(
                task_id,
                conversation_id,
                new_result["message"],
                "awaiting_proposal_approval",
                new_result,
            )

        if task_status == "awaiting_information" and not pending_weight_proposals:
            return None

    # 4. Merchant approves or rejects one proposal
    # --------------------------------------------------

    if task_status in {"awaiting_proposal_approval", "awaiting_approval"} or (
        isinstance(task_result, dict)
        and task_result.get("remaining_products", 0) > 0
        and task_status in {"completed", "in_progress"}
    ):

        # Check for bulk approval / rejection intent
        msg_lower = (message or "").lower().strip()
        is_bulk_approve = bool(re.search(r"\b(approve\s+all|apply\s+all|accept\s+all)\b", msg_lower))
        is_bulk_reject = bool(re.search(r"\b(reject\s+all|decline\s+all|dismiss\s+all)\b", msg_lower))
        is_continue_batch = bool(re.search(r"\b(continue|next\s+batch|process\s+next|process\s+remaining|proceed)\b", msg_lower))

        if is_continue_batch and task_result.get("remaining_products", 0) > 0:
            from app.services.bulk_job_service import BulkJobService
            from app.agent.service import create_shopify_facts_proposal_for_task
            from app.db.mongodb import database
            job_id = task_result.get("job_id")
            if not job_id:
                job_coll = database["bulk_jobs"]
                job_doc = job_coll.find_one({"task_id": task_id})
                if job_doc:
                    job_id = str(job_doc["_id"])
            if job_id:
                def _bound_create_proposal(pid, **kwargs):
                    return create_shopify_facts_proposal_for_task(
                        pid,
                        application_id=kwargs.pop("application_id", application_id or active_task.get("application_id")),
                        shop_domain=kwargs.pop("shop_domain", shop_domain or active_task.get("store")),
                        shopify_client=kwargs.pop("shopify_client", shopify_client),
                        **kwargs,
                    )

                batch_res = await BulkJobService.process_next_batch(
                    job_id,
                    create_proposal_fn=_bound_create_proposal,
                    message=message,
                )
                job = batch_res.get("job") or {}
                new_batch_proposals = batch_res.get("batch_proposals", [])
                total_candidates = job.get("total_products", len(task_result.get("description_candidates", [])))
                current_idx = job.get("current_index", len(task_result.get("proposals", [])))
                remaining = max(0, total_candidates - current_idx)

                existing_proposals = list(task_result.get("proposals", []))
                seen_pids = {p.get("product_id") for p in existing_proposals if isinstance(p, dict)}
                for p in new_batch_proposals:
                    if p.get("product_id") not in seen_pids:
                        existing_proposals.append(p)
                        seen_pids.add(p.get("product_id"))

                is_image_job = task_result.get("improvement_type") == "image" or any(p.get("improvement_type") == "image" or p.get("prompt") for p in existing_proposals if isinstance(p, dict))
                if is_image_job:
                    prep_count = sum(1 for p in existing_proposals if isinstance(p, dict) and (p.get("prompt") or p.get("generation_prompt") or p.get("proposed_updates")) and p.get("status") != "failed" and p.get("prompt_status") != "Failed")
                else:
                    prep_count = sum(1 for p in existing_proposals if isinstance(p, dict) and p.get("proposed_updates") and p.get("approval_status") == "pending")

                if remaining > 0:
                    batch_msg = (
                        f"Processed next batch: {current_idx} of {total_candidates} products processed "
                        f"({len(new_batch_proposals)} proposals in this batch, {remaining} remaining in job). "
                        "Review and approve eligible proposals below, or reply 'Continue' to process the next batch."
                    )
                else:
                    batch_msg = (
                        f"All {total_candidates} products in this job have been processed ({prep_count} total proposals prepared). "
                        "Review and approve eligible proposals below. No Shopify changes have been made yet."
                    )

                new_result = {
                    **task_result,
                    "message": batch_msg,
                    "proposals": existing_proposals,
                    "products_inspected": current_idx,
                    "remaining_products": remaining,
                    "is_incomplete": remaining > 0,
                    "proposals_prepared": prep_count,
                    "approval_required": prep_count > 0,
                }
                transition_fn(
                    task_id=task_id,
                    expected_status=task_status,
                    new_status="awaiting_proposal_approval",
                    result=new_result,
                )
                return save_response_fn(
                    task_id,
                    conversation_id,
                    batch_msg,
                    "awaiting_proposal_approval",
                    new_result,
                )

        if is_bulk_approve or is_bulk_reject:
            from app.services.bulk_job_service import BulkJobService
            app_id = application_id or active_task.get("application_id")
            store_domain = shop_domain or active_task.get("store") or getattr(shopify_client, "shop_domain", None)
            if not app_id or not store_domain:
                try:
                    from app.core.config import settings
                    from app.db.mongodb import database
                    app_collection = database["connected_applications"]
                    app_doc = app_collection.find_one({}) or {}
                    app_id = app_id or app_doc.get("application_id") or str(app_doc.get("_id", "")) or None
                    store_domain = store_domain or app_doc.get("shop_domain") or settings.SHOPIFY_STORE_DOMAIN
                except Exception:
                    from app.core.config import settings
                    store_domain = store_domain or settings.SHOPIFY_STORE_DOMAIN

            if is_bulk_approve:
                bulk_res = await BulkJobService.bulk_approve_eligible(
                    task_id=task_id,
                    shopify_client=shopify_client,
                    shop_domain=store_domain,
                    application_id=app_id,
                )
                approved_count = bulk_res.get("approved_count", 0)
                failed_count = bulk_res.get("failed_count", 0)

                approved_list = bulk_res.get("approved_proposals") or bulk_res.get("approved") or []
                failed_list = bulk_res.get("failed_proposals") or bulk_res.get("failed") or []
                approved_map = {
                    str(a.get("proposal_id")): a
                    for a in approved_list
                    if isinstance(a, dict) and a.get("proposal_id")
                }
                failed_map = {
                    str(f.get("proposal_id")): f
                    for f in failed_list
                    if isinstance(f, dict) and f.get("proposal_id")
                }

                updated_proposals = []
                for prop in task_result.get("proposals", []):
                    if isinstance(prop, dict):
                        pid = str(prop.get("proposal_id") or "")
                        if pid in approved_map and approved_map[pid].get("status") == "approved":
                            updated_proposals.append({
                                **prop,
                                "approval_status": "approved",
                                "lifecycle_status": "verified",
                                "status": "verified",
                                "verified": bool(approved_map[pid].get("verified", True)),
                            })
                        elif pid in failed_map:
                            fail_info = failed_map[pid]
                            updated_proposals.append({
                                **prop,
                                "approval_status": fail_info.get("approval_status") or "failed",
                                "lifecycle_status": fail_info.get("approval_status") or "failed",
                                "status": "failed",
                                "verified": False,
                                "error": fail_info.get("error"),
                            })
                        else:
                            updated_proposals.append(prop)

                remaining_products = task_result.get("remaining_products", 0)
                approved_proposals_list = bulk_res.get("approved_proposals") or bulk_res.get("approved") or []
                successful_titles = [a.get("product_title") or "Product" for a in approved_proposals_list if a.get("status") == "approved"]
                is_description_only = task_result.get("improvement_type") == "description" or task_result.get("target_fields") == ["descriptionHtml"]

                if is_description_only and failed_count == 0 and len(successful_titles) > 0:
                    lines = [
                        f"All {len(successful_titles)} product descriptions have been successfully updated and verified in Shopify.",
                        "",
                        "Updated products:",
                    ]
                    for idx, title in enumerate(successful_titles, start=1):
                        lines.append(f"{idx}. {title}")
                    lines.append("")
                    lines.append("Only product descriptions were changed.")
                    if remaining_products > 0:
                        lines.append("")
                        lines.append(f"Processing is still ongoing for this job ({remaining_products} products remaining). Reply 'Continue' to process the next batch.")
                    msg = "\n".join(lines)
                elif approved_count > 0:
                    lines = [
                        "Bulk approval completed.",
                        "",
                        f"{len(approved_proposals_list) + failed_count} proposals reviewed.",
                        f"{approved_count} successfully applied and verified.",
                    ]
                    if successful_titles:
                        lines.append("")
                        lines.append("Updated products:")
                        for idx, title in enumerate(successful_titles, start=1):
                            lines.append(f"{idx}. {title}")
                    if failed_count > 0:
                        lines.append("")
                        lines.append(f"{failed_count} failed:")
                        for f in bulk_res.get("failed_proposals") or bulk_res.get("failed") or []:
                            prod_t = f.get("product_title", "Product")
                            err_m = f.get("error", "Unknown error")
                            lines.append(f"  • {prod_t}: {err_m}")
                    lines.append("")
                    lines.append("No unapproved changes were made.")
                    if remaining_products > 0:
                        lines.append("")
                        lines.append(f"Processing is still ongoing for this job ({remaining_products} products remaining). Reply 'Continue' to process the next batch.")
                    msg = "\n".join(lines)
                else:
                    msg = (
                        f"No proposals were applied (0 approved). "
                        + (f"{failed_count} proposal(s) failed or could not be verified on Shopify. " if failed_count else "No pending proposals were eligible for application. ")
                        + "No modifications were made to your live Shopify catalog."
                    )
                if remaining_products > 0:
                    final_status = "awaiting_proposal_approval"
                else:
                    final_status = "completed" if failed_count == 0 and approved_count > 0 else ("failed" if failed_count > 0 else "completed")
                has_more_pending = bool(
                    failed_count > 0
                    or remaining_products > 0
                    or any(
                        isinstance(p, dict) and p.get("approval_status") == "pending"
                        for p in updated_proposals
                    )
                )
                new_result = {
                    **task_result,
                    "message": msg,
                    "bulk_approval_result": bulk_res,
                    "shopify_updated": approved_count > 0,
                    "approval_required": has_more_pending,
                    "proposals": updated_proposals,
                }
                transition_fn(
                    task_id=task_id,
                    expected_status=task_status,
                    new_status=final_status,
                    result=new_result,
                )
                return save_response_fn(
                    task_id,
                    conversation_id,
                    msg,
                    final_status,
                    new_result,
                )
            else:
                bulk_res = BulkJobService.bulk_reject_all(
                    task_id=task_id,
                    shop_domain=store_domain,
                    application_id=app_id,
                )
                updated_proposals = []
                for prop in task_result.get("proposals", []):
                    if isinstance(prop, dict):
                        updated_proposals.append({
                            **prop,
                            "approval_status": "declined",
                            "lifecycle_status": "declined",
                            "status": "declined",
                        })

                msg = f"Declined all {bulk_res.get('rejected_count', 0)} proposals. No Shopify changes were made."
                new_result = {
                    **task_result,
                    "message": msg,
                    "bulk_rejection_result": bulk_res,
                    "shopify_updated": False,
                    "approval_required": False,
                    "proposals": updated_proposals,
                }
                transition_fn(
                    task_id=task_id,
                    expected_status=task_status,
                    new_status="declined",
                    result=new_result,
                )
                return save_response_fn(
                    task_id,
                    conversation_id,
                    msg,
                    "declined",
                    new_result,
                )

        proposal_id = task_result.get("current_proposal_id")

        if not proposal_id:
            return save_response_fn(
                task_id,
                conversation_id,
                (
                    "I could not find the pending proposal for this task. "
                    "I have not made any Shopify changes. Please check "
                    "the task before continuing."
                ),
                task_status,
                task_result,
            )

        # The MongoDB proposal is authoritative for product, version, and
        # fields. Bind by task only; copied task summaries may be stale.
        action_context = {"task_id": task_id}

        # ----------------------------------------------
        # 4A. Explicit proposal approval
        # ----------------------------------------------

        if is_approve_fn(message):

            try:
                approval_result = await approve_fn(
                    proposal_id,
                    **action_context,
                )
            except Exception as approval_error:
                # If the Shopify mutation may have started, reconcile by
                # reading Shopify. Never retry a possibly completed write.
                try:
                    approval_result = await verify_fn(
                        proposal_id,
                        **action_context,
                    )
                except ValueError:
                    # The service confirmed that no verification state exists
                    # (for example, validation failed before a Shopify write).
                    return save_response_fn(
                        task_id,
                        conversation_id,
                        (
                            "I could not approve this proposal: "
                            f"{approval_error} "
                            "No automatic retry was performed. Review the proposal status before trying again."
                        ),
                        task_status,
                        task_result,
                    )
                except Exception as verification_error:
                    verification_result = {
                        **update_decision_fn(
                            task_result,
                            proposal_id,
                            "verification_required",
                        ),
                        "approval_error_type": type(approval_error).__name__,
                        "approval_error": str(approval_error),
                        "verification_error_type": type(verification_error).__name__,
                        "verification_error": str(verification_error),
                        "next_action": "manual_update_verification",
                        "shopify_updated": False,
                    }
                    transition_fn(
                        task_id=task_id,
                        expected_status="awaiting_proposal_approval",
                        new_status="verification_required",
                        result=verification_result,
                    )
                    current_task = get_task_fn(task_id) or active_task
                    return save_response_fn(
                        task_id,
                        conversation_id,
                        (
                            "The Shopify update result is uncertain and could not be verified. "
                            "I will not retry it. Please review the product and task status before taking further action."
                        ),
                        current_task.get("status", "verification_required"),
                        task_result_fn(current_task),
                    )

                if (
                    approval_result.get("approval_status") != "approved"
                    or approval_result.get("verified") is not True
                ):
                    verification_task_result = {
                        **update_decision_fn(
                            task_result,
                            proposal_id,
                            approval_result.get("lifecycle_status")
                            or approval_result.get(
                                "approval_status",
                                "verification_required",
                            ),
                        ),
                        "approval_result": approval_result,
                        "next_action": "manual_update_verification",
                        "shopify_updated": False,
                    }
                    failed = (
                        approval_result.get("lifecycle_status")
                        or approval_result.get("approval_status")
                    ) == "verification_failed"
                    verification_task_result["next_action"] = (
                        "create_new_proposal"
                        if failed
                        else "manual_update_verification"
                    )
                    transition_fn(
                        task_id=task_id,
                        expected_status="awaiting_proposal_approval",
                        new_status=(
                            "verification_failed"
                            if failed
                            else "verification_required"
                        ),
                        result=verification_task_result,
                    )
                    current_task = get_task_fn(task_id) or active_task
                    return save_response_fn(
                        task_id,
                        conversation_id,
                        approval_result.get(
                            "message",
                            "The Shopify update could not be verified. I will not retry it automatically.",
                        ),
                        current_task.get(
                            "status",
                            "verification_failed" if failed else "verification_required",
                        ),
                        task_result_fn(current_task),
                    )

            if not isinstance(approval_result, dict):
                approval_result = {
                    "message": str(approval_result),
                }

            approval_status = approval_result.get("approval_status")

            # An uncertain Shopify update must be verified.
            # Never retry it automatically.
            if approval_status in {
                "verification_required",
                "verification_failed",
                "update_started",
            }:
                verification_result = {
                    **update_decision_fn(
                        task_result,
                        proposal_id,
                        approval_result.get("lifecycle_status")
                        or approval_status,
                    ),
                    "approval_result": approval_result,
                    "shopify_updated": False,
                    "next_action": "verify_current_proposal",
                }

                failed = (
                    approval_result.get("lifecycle_status")
                    or approval_status
                ) == "verification_failed"
                verification_result["next_action"] = (
                    "create_new_proposal"
                    if failed
                    else "verify_current_proposal"
                )
                transition_fn(
                    task_id=task_id,
                    expected_status="awaiting_proposal_approval",
                    new_status=(
                        "verification_failed"
                        if failed
                        else "verification_required"
                    ),
                    result=verification_result,
                )

                current_task = get_task_fn(task_id) or active_task

                return save_response_fn(
                    task_id,
                    conversation_id,
                    approval_result.get(
                        "message",
                        (
                            "The Shopify update requires verification. "
                            "I will not retry it automatically."
                        ),
                    ),
                    current_task.get(
                        "status",
                        "verification_failed" if failed else "verification_required",
                    ),
                    task_result_fn(current_task),
                )

            # Advance only when the service confirms approval
            # and successful Shopify verification.
            if (
                approval_status != "approved"
                or approval_result.get("verified") is not True
            ):
                return save_response_fn(
                    task_id,
                    conversation_id,
                    approval_result.get(
                        "message",
                        (
                            "The proposal was not confirmed as successfully "
                            "applied. The workflow has not advanced."
                        ),
                    ),
                    task_status,
                    task_result,
                )

            updated_result = {
                **update_decision_fn(
                    task_result,
                    proposal_id,
                    "approved",
                ),
                "approval_result": approval_result,
                "shopify_updated": True,
                "next_action": "merchant_decides_next_product",
            }

            claimed = transition_fn(
                task_id=task_id,
                expected_status="awaiting_proposal_approval",
                new_status="awaiting_next_product",
                result=updated_result,
            )

            if not claimed:
                current_task = get_task_fn(task_id) or active_task

                return save_response_fn(
                    task_id,
                    conversation_id,
                    (
                        "Shopify confirmed the proposal update, but the "
                        "workflow state changed concurrently. Please "
                        "refresh before continuing."
                    ),
                    current_task.get("status", "unknown"),
                    task_result_fn(current_task),
                )

            verified_message = format_verified_shopify_changes(
                approval_result,
                updated_result,
                proposal_id,
            )
            return save_response_fn(
                task_id,
                conversation_id,
                verified_message,
                "awaiting_next_product",
                updated_result,
            )

        # ----------------------------------------------
        # 4B. Explicit proposal rejection
        # ----------------------------------------------

        if is_reject_fn(message):

            rejection_result = reject_fn(
                proposal_id,
                **action_context,
            )

            if not isinstance(rejection_result, dict):
                rejection_result = {
                    "message": str(rejection_result),
                }

            rejection_status = rejection_result.get("approval_status")

            # Do not advance unless rejection is confirmed.
            if rejection_status != "rejected":
                return save_response_fn(
                    task_id,
                    conversation_id,
                    rejection_result.get(
                        "message",
                        (
                            "The rejection could not be confirmed. "
                            "The workflow has not advanced."
                        ),
                    ),
                    task_status,
                    task_result,
                )

            updated_result = {
                **update_decision_fn(
                    task_result,
                    proposal_id,
                    "rejected",
                ),
                "rejection_result": rejection_result,
                "shopify_updated": False,
                "next_action": "merchant_decides_next_product",
            }

            claimed = transition_fn(
                task_id=task_id,
                expected_status="awaiting_proposal_approval",
                new_status="awaiting_next_product",
                result=updated_result,
            )

            if not claimed:
                current_task = get_task_fn(task_id) or active_task

                return save_response_fn(
                    task_id,
                    conversation_id,
                    (
                        "The proposal rejection was processed, but the "
                        "workflow state changed concurrently. Please "
                        "refresh before continuing."
                    ),
                    current_task.get("status", "unknown"),
                    task_result_fn(current_task),
                )

            return save_response_fn(
                task_id,
                conversation_id,
                rejection_result.get(
                    "message",
                    (
                        "The proposal was rejected. No Shopify changes "
                        "were made. Would you like me to research "
                        "the next product?"
                    ),
                ),
                "awaiting_next_product",
                updated_result,
            )

        # ----------------------------------------------
        # 4C. View proposal details or ask merchant for a decision
        # ----------------------------------------------

        asks_to_view_proposal = bool(
            re.search(
                r"\b(show|view|inspect|what|details?|see|display|compare|read)\b.*\b(proposal|description|update|change)s?\b|"
                r"\bwhat(?:'s|\s+is)\s+the\s+proposal\b|"
                r"\b(current\s+and\s+proposed|proposed\s+updates?)\b",
                message,
                re.IGNORECASE,
            )
        )
        if asks_to_view_proposal:
            proposals = task_result.get("proposals") or []
            prop = next(
                (p for p in proposals if isinstance(p, dict) and p.get("proposal_id") == proposal_id),
                proposals[0] if proposals and isinstance(proposals[0], dict) else {},
            )
            prod_title = prop.get("product_title") or task_result.get("current_product_title") or "the product"
            curr_vals = prop.get("current_values") or {}
            curr_desc = curr_vals.get("description") or curr_vals.get("descriptionHtml") or "Empty (no content in Shopify yet)"
            updates = prop.get("proposed_updates") or {}
            prop_desc = (
                (updates.get("description") or updates.get("descriptionHtml"))
                if isinstance(updates, dict)
                else None
            ) or prop.get("proposed_description") or str(updates)

            review_text = (
                f"Proposal details for {prod_title}:\n"
                f"- Product: {prod_title}\n"
                f"- Status: PENDING approval\n"
                f"- Current Shopify description:\n{curr_desc}\n\n"
                f"- Proposed description:\n{prop_desc}\n\n"
                "Reply 'Approve' to apply these changes to Shopify, or 'Reject' to discard them. "
                "No Shopify changes have been made yet."
            )
            return save_response_fn(
                task_id,
                conversation_id,
                review_text,
                task_status,
                task_result,
            )

        return save_response_fn(
            task_id,
            conversation_id,
            (
                "I have one product proposal waiting for your decision. "
                "Reply Approve to apply it to Shopify, or Reject to discard it."
            ),
            task_status,
            task_result,
        )

    # --------------------------------------------------
