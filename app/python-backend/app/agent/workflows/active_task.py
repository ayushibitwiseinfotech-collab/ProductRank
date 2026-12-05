"""Handle merchant replies for a task already in progress."""

import re

from app.agent.workflows.shopify_change_response import (
    format_verified_shopify_changes,
)

async def handle_active_task(
    message: str,
    conversation_id: str,
    active_task: dict,
    *,
    classify_message_fn,
    task_result_fn,
    save_response_fn,
    get_task_fn,
    confirm_fn,
    transition_fn,
    is_new_catalog_request_fn,
    is_retry_research_fn,
    is_approve_fn,
    is_yes_fn,
    is_no_fn,
    is_reject_fn,
    approve_proposal_fn,
    reject_proposal_fn,
    verify_proposal_fn,
    update_decision_fn,
    pending_proposal_fn,
    normalize_message_fn,
    process_next_product_fn,
    format_evidence_response_fn,
):
    """
    Handle conversational replies for an existing workflow.

    This runs before Gemini planning so that a simple Yes or No
    cannot accidentally become a new catalog task.
    """

    task_id = str(active_task.get("_id"))
    task_status = active_task.get("status")
    task_result = task_result_fn(active_task)
    intent = classify_message_fn(message)

    if intent == "status":
        return save_response_fn(
            task_id, conversation_id,
            f"Your current task status is: {task_status.replace('_', ' ')}. "
            f"{task_result.get('message', 'The task is saved and its state is available.')}",
            task_status, task_result,
        )

    if intent == "stop":
        if task_status == "verification_required":
            return save_response_fn(
                task_id, conversation_id,
                "This task needs Shopify update verification. I cannot mark it stopped or retry the update until its result is reconciled. No new changes were made.",
                task_status, task_result,
            )
        if task_status in {
            "awaiting_confirmation",
            "awaiting_research_permission",
        }:
            await confirm_fn(
                task_id=task_id,
                approved=False,
            )
            updated_task = get_task_fn(task_id) or active_task
            updated_result = task_result_fn(updated_task)
            return save_response_fn(
                task_id,
                conversation_id,
                updated_result.get(
                    "message",
                    "Research was declined. No product changes were made.",
                ),
                updated_task.get("status", "declined"),
                updated_result,
            )
        if task_status == "research_in_progress":
            return save_response_fn(
                task_id, conversation_id,
                "Research is currently running. I cannot safely interrupt the in-flight operation. I will preserve its result and will not start another product.",
                task_status, task_result,
            )
        stopped_result = {**task_result, "message": "The current workflow was stopped. No further products will be processed.", "next_action": "none", "stopped": True}
        stopped = transition_fn(
            task_id=task_id,
            expected_status=task_status,
            new_status="stopped",
            result=stopped_result,
        )
        current = stopped or get_task_fn(task_id) or active_task
        return save_response_fn(
            task_id, conversation_id,
            stopped_result["message"] if stopped else "The task changed while I was processing your request. Please check its current status.",
            current.get("status", "unknown"), task_result_fn(current),
        )

    if intent == "unsupported_mutation":
        return save_response_fn(
            task_id, conversation_id,
            "I can inspect product prices, SKUs, barcodes and inventory, but changing those fields is outside this agent's approved scope. I will not start another audit or modify them.",
            task_status, task_result,
        )

    if intent == "active_context_question":
        return save_response_fn(
            task_id,
            conversation_id,
            format_evidence_response_fn(
                task_result,
                include_proposal=bool(re.search(
                    r"\b(proposal|proposed description|proposed update)\b",
                    message,
                    re.IGNORECASE,
                )),
            ),
            task_status,
            task_result,
        )

    # A failed research task remains attached to the conversation.
    # Do not let a bare "approve" fall through to the planner and create
    # a duplicate task when there is no proposal waiting for approval.
    if task_status == "research_failed":
        if is_new_catalog_request_fn(message):
            return None

        failed_candidates = task_result.get("description_candidates") or []
        failed_index = task_result.get("current_candidate_index", 0)
        if not isinstance(failed_index, int) or failed_index < 0 or failed_index >= len(failed_candidates):
            failed_index = 0
        failed_candidate = (
            failed_candidates[failed_index]
            if failed_candidates and isinstance(failed_candidates[failed_index], dict)
            else {}
        )
        product_title = (
            task_result.get("current_product_title")
            or failed_candidate.get("product_title")
            or "the selected product"
        )
        failure_items = task_result.get("failures") or []
        failure_reason = (
            failure_items[0].get("message")
            if failure_items and isinstance(failure_items[0], dict)
            else task_result.get("message", "Research did not produce a safe proposal.")
        )

        if is_retry_research_fn(message):
            reopened = transition_fn(
                task_id=task_id,
                expected_status="research_failed",
                new_status="awaiting_research_permission",
                result={
                    **task_result,
                    "message": "A retry was explicitly requested. Research permission is being re-confirmed.",
                    "next_action": "merchant_confirmation",
                },
            )
            if not reopened:
                current = get_task_fn(task_id) or active_task
                return save_response_fn(
                    task_id, conversation_id,
                    "The task changed before it could be retried. Please check its status.",
                    current.get("status", "unknown"), task_result_fn(current),
                )
            await confirm_fn(task_id=task_id, approved=True)
            current = get_task_fn(task_id) or active_task
            current_result = task_result_fn(current)
            return save_response_fn(
                task_id, conversation_id,
                current_result.get("message", "The research retry has finished."),
                current.get("status", "research_failed"), current_result,
            )

        if is_approve_fn(message):
            return save_response_fn(
                task_id, conversation_id,
                (
                    f"Research for {product_title} did not produce a safe proposal. "
                    f"Reason: {failure_reason} "
                    "There is no proposal waiting for approval, so I cannot apply changes. "
                    "Reply 'retry research' to explicitly start a new research attempt. "
                    "No Shopify fields were changed."
                ),
                task_status, task_result,
            )

        # A failed task must not hijack the conversation. New requests such as
        # catalog audits, suggestions, or general questions continue normally.
        return None

    # A clear new catalog request takes precedence over an old research
    # confirmation. The old task remains saved and can be resumed explicitly.
    if task_status in {
        "awaiting_confirmation",
        "awaiting_research_permission",
    }:
        if is_new_catalog_request_fn(message) and not is_yes_fn(message):
            return None
        if not is_yes_fn(message) and not is_no_fn(message):
            return None

    # --------------------------------------------------
    # 1. Prevent duplicate research
    # --------------------------------------------------

    if task_status == "research_in_progress":
        return save_response_fn(
            task_id,
            conversation_id,
            (
                "Research for the current product is already in progress. "
                "Please wait for the result before sending another request."
            ),
            task_status,
            task_result,
        )

    # --------------------------------------------------
    # 2. Prevent automatic Shopify update retries
    # --------------------------------------------------

    if task_status == "verification_required":
        normalized = normalize_message_fn(message)
        if normalized in {
            "verify update",
            "verify the update",
            "reconcile update",
            "reconcile the update",
            "check update verification",
        }:
            proposal_id = task_result.get("current_proposal_id")
            if not proposal_id:
                return save_response_fn(
                    task_id,
                    conversation_id,
                    "This task has no saved proposal ID to reconcile. No Shopify mutation was retried.",
                    task_status,
                    task_result,
                )
            action_context = {"task_id": task_id}
            verification = await verify_proposal_fn(
                proposal_id,
                **action_context,
            )
            if verification.get("verified") is True:
                updated_result = {
                    **update_decision_fn(task_result, proposal_id, "approved"),
                    "approval_result": verification,
                    "shopify_updated": True,
                    "next_action": "merchant_decides_next_product",
                }
                transitioned = transition_fn(
                    task_id=task_id,
                    expected_status="verification_required",
                    new_status="awaiting_next_product",
                    result=updated_result,
                )
                if not transitioned:
                    return save_response_fn(
                        task_id,
                        conversation_id,
                        "Shopify read-back verified the approved fields, but the task changed concurrently. Refresh the task before continuing.",
                        task_status,
                        task_result,
                    )
                return save_response_fn(
                    task_id,
                    conversation_id,
                        format_verified_shopify_changes(
                            verification,
                            updated_result,
                            proposal_id,
                        ),
                    "awaiting_next_product",
                    updated_result,
                )
            if (
                verification.get("lifecycle_status")
                or verification.get("approval_status")
            ) == "verification_failed":
                failed_result = {
                    **update_decision_fn(
                        task_result,
                        proposal_id,
                        "verification_failed",
                    ),
                    "approval_result": verification,
                    "shopify_updated": False,
                    "next_action": "create_new_proposal",
                }
                transition_fn(
                    task_id=task_id,
                    expected_status="verification_required",
                    new_status="verification_failed",
                    result=failed_result,
                )
                return save_response_fn(
                    task_id,
                    conversation_id,
                    verification.get(
                        "message",
                        "Verification failed. No Shopify mutation was retried.",
                    ),
                    "verification_failed",
                    failed_result,
                )
            return save_response_fn(
                task_id,
                conversation_id,
                verification.get(
                    "message",
                    "The update is not yet verified. No Shopify mutation was retried.",
                ),
                task_status,
                {
                    **task_result,
                    "approval_result": verification,
                    "shopify_updated": False,
                    "next_action": "verify_current_proposal",
                },
            )

        # An unresolved proposal must not block unrelated work. Its persisted
        # task remains available for an explicit, read-only reconciliation.
        return None

    # --------------------------------------------------
    # 3. Merchant confirms or declines research
    # --------------------------------------------------

    if task_status in {
        "awaiting_confirmation",
        "awaiting_research_permission",
    }:

        if is_yes_fn(message):
            await confirm_fn(
                task_id=task_id,
                approved=True,
            )

            updated_task = get_task_fn(task_id) or active_task
            updated_result = task_result_fn(updated_task)

            response = updated_result.get(
                "message",
                "I have started researching the first product.",
            )

            return save_response_fn(
                task_id,
                conversation_id,
                response,
                updated_task.get("status", "research_in_progress"),
                updated_result,
            )

        if is_no_fn(message):
            await confirm_fn(
                task_id=task_id,
                approved=False,
            )

            updated_task = get_task_fn(task_id) or active_task
            updated_result = task_result_fn(updated_task)

            response = updated_result.get(
                "message",
                "Understood. I have cancelled the research workflow.",
            )

            return save_response_fn(
                task_id,
                conversation_id,
                response,
                updated_task.get("status", "declined"),
                updated_result,
            )

        return save_response_fn(
            task_id,
            conversation_id,
            (
                "Would you like me to research the first product and "
                "prepare a proposal? Please reply Yes or No."
            ),
            task_status,
            task_result,
        )

    # --------------------------------------------------
    if task_status == "awaiting_proposal_approval":
        return await pending_proposal_fn(
            message,
            conversation_id,
            active_task,
            approve_fn=approve_proposal_fn,
            reject_fn=reject_proposal_fn,
            verify_fn=verify_proposal_fn,
            transition_fn=transition_fn,
            get_task_fn=get_task_fn,
            save_response_fn=save_response_fn,
            task_result_fn=task_result_fn,
            is_approve_fn=is_approve_fn,
            is_reject_fn=is_reject_fn,
            update_decision_fn=update_decision_fn,
        )

    if task_status == "awaiting_information":
        return await pending_proposal_fn(
            message,
            conversation_id,
            active_task,
            approve_fn=approve_proposal_fn,
            reject_fn=reject_proposal_fn,
            verify_fn=verify_proposal_fn,
            transition_fn=transition_fn,
            get_task_fn=get_task_fn,
            save_response_fn=save_response_fn,
            task_result_fn=task_result_fn,
            is_approve_fn=is_approve_fn,
            is_reject_fn=is_reject_fn,
            update_decision_fn=update_decision_fn,
        )

    # 5. Merchant decides whether to research next product
    # --------------------------------------------------

    if task_status == "awaiting_next_product":

        normalized = normalize_message_fn(message)

        if (
            is_yes_fn(message)
            or normalized in {
                "next",
                "next product",
                "continue",
                "continue research",
            }
        ):
            return await process_next_product_fn(task_id)

        if (
            is_no_fn(message)
            or normalized in {
                "stop",
                "finish",
                "done",
            }
        ):
            completed_result = {
                **task_result,
                "message": (
                    "The product improvement workflow has been stopped."
                ),
                "next_action": "none",
            }

            stopped_task = transition_fn(
                task_id=task_id,
                expected_status="awaiting_next_product",
                new_status="completed",
                result=completed_result,
            )

            if not stopped_task:
                current_task = get_task_fn(task_id) or active_task

                return save_response_fn(
                    task_id,
                    conversation_id,
                    (
                        "The workflow state changed. "
                        "Please refresh the conversation."
                    ),
                    current_task.get("status", "unknown"),
                    task_result_fn(current_task),
                )

            return save_response_fn(
                task_id,
                conversation_id,
                completed_result["message"],
                "completed",
                completed_result,
            )

        return save_response_fn(
            task_id,
            conversation_id,
            "Would you like me to research the next product? Reply Yes or No.",
            task_status,
            task_result,
        )

    return None
