import re

from app.agent.planner import understand_merchant_request

from app.agent.tools import (
    audit_catalog_tool,
    inspect_product_tool,
    get_suggestions_tool,
)

from app.agent.prioritizer import (
    prioritize_description_products,
)

from app.agent.task_manager import (
    create_task,
    update_task,
    transition_task,
    save_message,
    create_conversation,
    get_conversation_messages,
    validate_conversation,
    get_active_task,
    get_task,
    get_latest_task,
    get_conversation_tasks,
)

from app.agent.confirmation import (
    confirm_merchant_task,
    process_next_product,
)

from app.agent.intent_router import classify_message, extract_product_limit

from app.agent.service import (
    approve_description_proposal,
    approve_description_proposal_bound,
    create_shopify_facts_proposal,
    create_shopify_facts_proposal_for_task,
    get_proposal_details,
    get_proposal_status,
    reject_description_proposal,
    reject_description_proposal_bound,
    search_products_by_name,
    verify_proposal_update,
    verify_proposal_update_bound,
)
from app.agent.workflows.decisions import (
    is_approve as _is_approve,
    is_no as _is_no,
    is_reject as _is_reject,
    is_retry_research as _is_retry_research,
    is_yes as _is_yes,
    normalize_message as _normalize_message,
    update_proposal_decision as _update_proposal_decision,
)
from app.agent.workflows.product_selection import (
    is_selected_products_proposal_request as _is_selected_products_proposal_request,
    selected_candidates_from_suggestion_task as _selected_candidates_from_suggestion_task,
)
from app.agent.workflows.catalog_suggestions import (
    answer_catalog_suggestions as _answer_catalog_suggestions_impl,
    start_selected_products_proposal_workflow as _start_selected_products_proposal_workflow_impl,
)
from app.agent.workflows.proposal_approval import (
    handle_pending_proposal as _handle_pending_proposal,
)
from app.agent.workflows.evidence_response import (
    format_stored_evidence_response,
)
from app.agent.workflows.active_task import (
    handle_active_task as _handle_active_task_impl,
)
from app.agent.workflows.merchant_request import (
    run_merchant_request as _run_merchant_request_impl,
)


def _is_new_catalog_request(message: str) -> bool:
    """True when a message clearly starts fresh catalog-level work."""
    intent = classify_message(message)
    if intent in {"catalog_audit", "catalog_improvement", "catalog_suggestions"}:
        return True
    value = _normalize_message(message)
    if re.search(
        r"\b(improve|optimize|fix|suggest|prepare|inspect|check|find|compare)\b",
        value,
    ):
        return True
    return bool(
        re.search(r"\b(improve|optimize|fix|find|identify)\b", value)
        and re.search(r"\b(my )?(shopify )?(catalog|all products|products)\b", value)
    )


def _scope_repository_function(function, application_id=None, shop_domain=None):
    """Return an application and store-scoped repository callback."""
    if application_id is None and shop_domain is None:
        return function

    def scoped(*args, **kwargs):
        if application_id is not None:
            kwargs["application_id"] = application_id
        if shop_domain is not None:
            kwargs["shop_domain"] = shop_domain
        return function(*args, **kwargs)

    return scoped


def _task_result(task: dict) -> dict:
    result = task.get("result") or {}

    if not isinstance(result, dict):
        return {}

    return result


def _save_response(
    task_id: str,
    conversation_id: str,
    message: str,
    status: str,
    result: dict,
    *,
    application_id: str | None = None,
    shop_domain: str | None = None,
):
    scoped_save_message = _scope_repository_function(
        save_message,
        application_id=application_id,
        shop_domain=shop_domain,
    )

    scoped_save_message(
        task_id,
        "agent",
        message,
        conversation_id=conversation_id,
    )

    return {
        "task_id": task_id,
        "conversation_id": conversation_id,
        "status": status,
        "result": {
            **result,
            "message": message,
        },
    }


def _supersede_stale_research_task(
    conversation_id: str,
    new_task_id: str,
    application_id: str | None = None,
    shop_domain: str | None = None,
):
    """Retire stale conversational workflows without deleting their history."""

    scoped_get_active_task = _scope_repository_function(
        get_active_task,
        application_id=application_id,
        shop_domain=shop_domain,
    )
    scoped_transition_task = _scope_repository_function(
        transition_task,
        application_id=application_id,
        shop_domain=shop_domain,
    )

    previous = scoped_get_active_task(conversation_id)

    if not previous or previous.get("status") not in {
        "research_failed",
        "awaiting_confirmation",
        "awaiting_research_permission",
        "awaiting_product_selection",
        "awaiting_proposal_approval",
        "awaiting_next_product",
    }:
        return

    previous_status = previous.get("status")
    previous_result = _task_result(previous)

    scoped_transition_task(
        task_id=str(previous.get("_id")),
        expected_status=previous_status,
        new_status="superseded",
        result={
            **previous_result,
            "previous_status": previous_status,
            "superseded_by_task_id": new_task_id,
            "message": (
                "This task remains in conversation history and was superseded "
                "by a newer merchant request. Any saved proposal remains in "
                "MongoDB and no Shopify mutation was performed by superseding it."
            ),
        },
    )


async def _start_selected_products_proposal_workflow(
    message: str,
    conversation_id: str,
    source_task: dict,
    candidates: list,
    application_id: str | None = None,
    shop_domain: str | None = None,
):
    scoped = lambda function: _scope_repository_function(
        function,
        application_id=application_id,
        shop_domain=shop_domain,
    )

    return await _start_selected_products_proposal_workflow_impl(
        message,
        conversation_id,
        source_task,
        candidates,
        create_task_fn=scoped(create_task),
        update_task_fn=scoped(update_task),
        save_message_fn=scoped(save_message),
        supersede_fn=lambda conversation_id, new_task_id: (
            _supersede_stale_research_task(
                conversation_id,
                new_task_id,
                application_id=application_id,
                shop_domain=shop_domain,
            )
        ),
    )


async def _answer_catalog_suggestions(
    message: str,
    conversation_id: str,
    requested_limit: int | None = None,
    application_id: str | None = None,
    shop_domain: str | None = None,
    shopify_client=None,
):
    scoped = lambda function: _scope_repository_function(
        function,
        application_id=application_id,
        shop_domain=shop_domain,
    )

    return await _answer_catalog_suggestions_impl(
        message,
        conversation_id,
        requested_limit,
        create_task_fn=scoped(create_task),
        update_task_fn=scoped(update_task),
        save_message_fn=scoped(save_message),
        supersede_fn=lambda conversation_id, new_task_id: (
            _supersede_stale_research_task(
                conversation_id,
                new_task_id,
                application_id=application_id,
                shop_domain=shop_domain,
            )
        ),
        audit_catalog_fn=lambda **kwargs: audit_catalog_tool(
            shopify_client=shopify_client,
            application_id=application_id,
            **kwargs,
        ),
        get_suggestions_fn=lambda product_id: get_suggestions_tool(
            product_id,
            shopify_client=shopify_client,
        ),
    )


async def _approve_proposal_action(
    proposal_id: str,
    shopify_client=None,
    shop_domain=None,
    application_id=None,
    **action_context,
):
    if action_context:
        res = await approve_description_proposal_bound(
            proposal_id,
            shopify_client=shopify_client,
            shop_domain=shop_domain,
            application_id=application_id,
            **action_context,
        )
    else:
        res = await approve_description_proposal(
            proposal_id,
            shopify_client=shopify_client,
            shop_domain=shop_domain,
            application_id=application_id,
        )

    if application_id and shop_domain and isinstance(res, dict) and res.get("approval_status") == "approved":
        try:
            from app.agent.memory_service import learn_from_proposal_approval
            proposal_details = get_proposal_details(proposal_id)
            if proposal_details:
                learn_from_proposal_approval(application_id, shop_domain, proposal_details)
        except Exception:
            pass

    return res


def _reject_proposal_action(
    proposal_id: str,
    shop_domain=None,
    application_id=None,
    message=None,
    **action_context,
):
    if action_context:
        res = reject_description_proposal_bound(
            proposal_id,
            shop_domain=shop_domain,
            application_id=application_id,
            **action_context,
        )
    else:
        res = reject_description_proposal(
            proposal_id,
            shop_domain=shop_domain,
            application_id=application_id,
        )

    if application_id and shop_domain and message and len(str(message).strip()) > 5:
        try:
            from app.agent.memory_service import learn_from_merchant_feedback
            learn_from_merchant_feedback(application_id, shop_domain, str(message).strip())
        except Exception:
            pass

    return res


async def _verify_proposal_action(
    proposal_id: str,
    shopify_client=None,
    shop_domain=None,
    application_id=None,
    **action_context,
):
    if action_context:
        return await verify_proposal_update_bound(
            proposal_id,
            shopify_client=shopify_client,
            shop_domain=shop_domain,
            application_id=application_id,
            **action_context,
        )
    return await verify_proposal_update(
        proposal_id,
        shopify_client=shopify_client,
        shop_domain=shop_domain,
    )


async def _handle_active_task(
    message: str,
    conversation_id: str,
    active_task: dict,
    application_id: str | None = None,
    shop_domain: str | None = None,
    shopify_client=None,
    store_profile: dict | None = None,
):
    scoped = lambda function: _scope_repository_function(
        function,
        application_id=application_id,
        shop_domain=shop_domain,
    )

    return await _handle_active_task_impl(
        message,
        conversation_id,
        active_task,
        classify_message_fn=classify_message,
        task_result_fn=_task_result,
        save_response_fn=lambda *args, **kwargs: _save_response(
            *args,
            **kwargs,
            application_id=application_id,
            shop_domain=shop_domain,
        ),
        get_task_fn=scoped(get_task),
        confirm_fn=lambda **kwargs: confirm_merchant_task(
            **kwargs,
            application_id=application_id,
            shop_domain=shop_domain,
            shopify_client=shopify_client,
        ),
        transition_fn=scoped(transition_task),
        is_new_catalog_request_fn=_is_new_catalog_request,
        is_retry_research_fn=_is_retry_research,
        is_approve_fn=_is_approve,
        is_yes_fn=_is_yes,
        is_no_fn=_is_no,
        is_reject_fn=_is_reject,
        approve_proposal_fn=lambda proposal_id, **kwargs: _approve_proposal_action(
            proposal_id,
            shopify_client=shopify_client,
            shop_domain=shop_domain,
            application_id=application_id,
            **kwargs,
        ),
        reject_proposal_fn=lambda proposal_id, **kwargs: _reject_proposal_action(
            proposal_id,
            shop_domain=shop_domain,
            application_id=application_id,
            **kwargs,
        ),
        verify_proposal_fn=lambda proposal_id, **kwargs: _verify_proposal_action(
            proposal_id,
            shopify_client=shopify_client,
            shop_domain=shop_domain,
            application_id=application_id,
            **kwargs,
        ),
        update_decision_fn=_update_proposal_decision,
        pending_proposal_fn=lambda *args, **kwargs: _handle_pending_proposal(
            *args,
            application_id=application_id,
            shop_domain=shop_domain,
            shopify_client=shopify_client,
            **kwargs,
        ),
        normalize_message_fn=_normalize_message,
        process_next_product_fn=lambda task_id: process_next_product(
            task_id,
            application_id=application_id,
            shop_domain=shop_domain,
            shopify_client=shopify_client,
        ),
        format_evidence_response_fn=format_evidence_response_fn if 'format_evidence_response_fn' in locals() else format_stored_evidence_response,
    )


async def run_merchant_agent(
    message: str,
    conversation_id: str | None = None,
    application_id: str | None = None,
    shop_domain: str | None = None,
    shopify_client=None,
    store_profile: dict | None = None,
    scope: str | None = None,
    product_ids: list[str] | None = None,
    target_fields: list[str] | None = None,
):
    # Conservative learning: record explicit merchant preference statements into store memory
    if application_id and shop_domain and message:
        try:
            from app.agent.memory_service import learn_from_merchant_instruction
            learn_from_merchant_instruction(application_id, shop_domain, message)
        except Exception:
            pass

    scoped = lambda function: _scope_repository_function(
        function,
        application_id=application_id,
        shop_domain=shop_domain,
    )

    return await _run_merchant_request_impl(
        message,
        conversation_id,
        scope=scope,
        product_ids=product_ids,
        target_fields=target_fields,
        application_id=application_id,
        shop_domain=shop_domain,
        shopify_client=shopify_client,
        validate_conversation_fn=scoped(validate_conversation),
        classify_message_fn=classify_message,
        save_message_fn=scoped(save_message),
        create_conversation_fn=scoped(create_conversation),
        extract_product_limit_fn=extract_product_limit,
        answer_catalog_suggestions_fn=lambda *args, **kwargs: (
            _answer_catalog_suggestions(
                *args,
                **kwargs,
                application_id=application_id,
                shop_domain=shop_domain,
                shopify_client=shopify_client,
            )
        ),
        is_selected_products_proposal_request_fn=_is_selected_products_proposal_request,
        get_latest_task_fn=scoped(get_latest_task),
        get_conversation_tasks_fn=scoped(get_conversation_tasks),
        selected_candidates_from_suggestion_task_fn=_selected_candidates_from_suggestion_task,
        start_selected_products_proposal_workflow_fn=lambda *args, **kwargs: (
            _start_selected_products_proposal_workflow(
                *args,
                **kwargs,
                application_id=application_id,
                shop_domain=shop_domain,
            )
        ),
        get_active_task_fn=scoped(get_active_task),
        task_result_fn=_task_result,
        handle_active_task_fn=lambda *args, **kwargs: _handle_active_task(
            *args,
            **kwargs,
            application_id=application_id,
            shop_domain=shop_domain,
            shopify_client=shopify_client,
            store_profile=store_profile,
        ),
        get_conversation_messages_fn=scoped(get_conversation_messages),
        understand_merchant_request_fn=lambda *args, **kwargs: understand_merchant_request(
            *args,
            store_profile=store_profile,
            **kwargs,
        ),
        normalize_message_fn=_normalize_message,
        create_task_fn=scoped(create_task),
        supersede_stale_research_task_fn=lambda conversation_id, new_task_id: (
            _supersede_stale_research_task(
                conversation_id,
                new_task_id,
                application_id=application_id,
                shop_domain=shop_domain,
            )
        ),
        update_task_fn=scoped(update_task),
        audit_catalog_tool_fn=lambda **kwargs: audit_catalog_tool(
            shopify_client=shopify_client,
            application_id=application_id,
            **kwargs,
        ),
        prioritize_description_products_fn=prioritize_description_products,
        inspect_product_tool_fn=lambda product_id: inspect_product_tool(
            product_id,
            shopify_client=shopify_client,
        ),
        get_suggestions_tool_fn=lambda product_id: get_suggestions_tool(
            product_id,
            shopify_client=shopify_client,
        ),
        search_products_by_name_fn=lambda *args, **kwargs: search_products_by_name(
            *args,
            shopify_client=shopify_client,
            **kwargs,
        ),
        transition_task_fn=scoped(transition_task),
        create_shopify_facts_proposal_fn=lambda product_id, **kwargs: create_shopify_facts_proposal_for_task(
            product_id,
            application_id=kwargs.pop("application_id", application_id),
            shop_domain=kwargs.pop("shop_domain", shop_domain),
            shopify_client=kwargs.pop("shopify_client", shopify_client),
            **kwargs,
        ),
        get_proposal_status_fn=lambda proposal_id: get_proposal_status(
            proposal_id,
            shopify_client=shopify_client,
            shop_domain=shop_domain,
            application_id=application_id,
        ),
        get_proposal_details_fn=lambda *args, **kwargs: get_proposal_details(
            *args,
            shop_domain=shop_domain,
            application_id=application_id,
            **kwargs,
        ),
    )
