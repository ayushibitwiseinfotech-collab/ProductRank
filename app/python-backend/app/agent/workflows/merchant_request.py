"""Route a new merchant message into the appropriate task workflow."""

from __future__ import annotations

import json
import re

from app.core.config import settings
from app.cloudflare_image_generation import generate_image_free
from app.agent.intent_router import classify_product_intent
from app.agent.workflows.conversational_intents import (
    _format_saved_proposal_details,
    _needs_filtered_audit_plan,
    _proposal_context_from_history,
    _proposal_contexts_from_history,
    format_saved_proposal_details,
    needs_filtered_audit_plan,
    proposal_context_from_history,
    proposal_contexts_from_history,
)
from app.agent.workflows.product_matcher import (
    _has_explicit_product_target,
    _is_bare_product_reference,
    _is_read_only_product_details_lookup,
    _latest_product_context_task,
    _normalize_product_reference,
    _product_search_text,
    _product_title_is_mentioned,
    _task_has_product_context,
    _task_has_stored_evidence,
    _task_product_ids,
    extract_explicit_product_names,
    has_explicit_product_target,
    is_bare_product_reference,
    is_read_only_product_details_lookup,
    latest_product_context_task,
    normalize_product_reference,
    product_search_text,
    product_title_is_mentioned,
    task_has_product_context,
    task_has_stored_evidence,
    task_product_ids,
)
from app.agent.workflows.product_selection import (
    referenced_selected_candidate,
)
from app.agent.workflows.shopify_change_response import format_proposal_status
from app.agent.workflows.task_execution import (
    execute_planned_task,
)
from app.shopify.client import ShopifyProductSearchError

__all__ = [
    "run_merchant_request",
    "_needs_filtered_audit_plan",
    "_has_explicit_product_target",
    "_normalize_product_reference",
    "_product_search_text",
    "_product_title_is_mentioned",
    "_is_bare_product_reference",
    "_is_read_only_product_details_lookup",
    "_proposal_context_from_history",
    "_proposal_contexts_from_history",
    "_format_saved_proposal_details",
    "_task_has_product_context",
    "_latest_product_context_task",
    "_task_product_ids",
    "_task_has_stored_evidence",
    "needs_filtered_audit_plan",
    "proposal_context_from_history",
    "proposal_contexts_from_history",
    "format_saved_proposal_details",
    "has_explicit_product_target",
    "normalize_product_reference",
    "product_search_text",
    "product_title_is_mentioned",
    "is_bare_product_reference",
    "is_read_only_product_details_lookup",
    "task_has_product_context",
    "latest_product_context_task",
    "task_product_ids",
    "task_has_stored_evidence",
]


async def run_merchant_request(
    message: str,
    conversation_id: str | None = None,
    *,
    scope: str | None = None,
    product_ids: list[str] | None = None,
    target_fields: list[str] | None = None,
    application_id: str | None = None,
    shop_domain: str | None = None,
    shopify_client=None,
    proposal_collection=None,
    validate_conversation_fn,
    classify_message_fn,
    save_message_fn,
    create_conversation_fn,
    extract_product_limit_fn,
    answer_catalog_suggestions_fn,
    is_selected_products_proposal_request_fn,
    get_latest_task_fn,
    get_conversation_tasks_fn,
    get_proposal_status_fn,
    get_proposal_details_fn,
    selected_candidates_from_suggestion_task_fn,
    start_selected_products_proposal_workflow_fn,
    get_active_task_fn,
    task_result_fn,
    handle_active_task_fn,
    get_conversation_messages_fn,
    understand_merchant_request_fn,
    normalize_message_fn,
    create_task_fn,
    supersede_stale_research_task_fn,
    update_task_fn,
    audit_catalog_tool_fn,
    prioritize_description_products_fn,
    inspect_product_tool_fn,
    get_suggestions_tool_fn,
    search_products_by_name_fn,
    transition_task_fn,
    create_shopify_facts_proposal_fn,
):
    """
    Coordinate the Shopify Commerce Readiness Agent.
    """

    # --------------------------------------------------
    # 1. Resolve persistent conversation
    # --------------------------------------------------

    if conversation_id:
        validate_conversation_fn(conversation_id)
    else:
        conversation_id = create_conversation_fn()

    # --------------------------------------------------
    # 2. Handle deterministic conversational intents first
    # --------------------------------------------------

    intent = classify_message_fn(message)
    if intent == "greeting":
        save_message_fn(None, "merchant", message, conversation_id=conversation_id)
        reply = (
            "Hello! I am ProductRank AI, your autonomous Product SEO Management Agent. "
            "I can help you audit your Shopify catalog, identify product issues, improve "
            "descriptions, optimize SEO, and manage product improvement proposals. "
            "What would you like to work on today?"
        )
        save_message_fn(None, "agent", reply, conversation_id=conversation_id)
        return {"task_id": None, "conversation_id": conversation_id, "status": "completed", "result": {"task_type": "greeting", "message": reply, "shopify_updated": False}}

    if intent == "inspect_single_product_prompt":
        save_message_fn(None, "merchant", message, conversation_id=conversation_id)
        reply = (
            "Which product would you like me to inspect? Please provide the "
            "product title or Shopify product ID, and I will analyze its "
            "readiness score, description, SEO metadata, and images."
        )
        save_message_fn(None, "agent", reply, conversation_id=conversation_id)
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
        save_message_fn(None, "merchant", message, conversation_id=conversation_id)
        historical_tasks = get_conversation_tasks_fn(conversation_id, limit=25) or []
        prev_audit = next(
            (
                t for t in historical_tasks
                if isinstance(t, dict)
                and isinstance(t.get("result"), dict)
                and (
                    t["result"].get("audit_results") is not None
                    or t["result"].get("candidates") is not None
                    or t["result"].get("description_candidates") is not None
                )
            ),
            None,
        )
        if not prev_audit:
            reply = (
                "There is no previous catalog audit in this conversation to continue. "
                "You can ask me to 'Audit my catalog' or 'Find products with missing descriptions' to start a new analysis."
            )
            save_message_fn(None, "agent", reply, conversation_id=conversation_id)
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
        reply = (
            f"Continuing from your previous audit ({len(prev_items)} product(s) identified). "
            "Select any product card action below to generate improvements, or reply with a specific product name."
        )
        save_message_fn(None, "agent", reply, conversation_id=conversation_id)
        return {
            "task_id": str(prev_audit.get("_id") or ""),
            "conversation_id": conversation_id,
            "status": "completed",
            "result": {
                "task_type": "continue_audit",
                "message": reply,
                "audit_results": prev_items,
                "audit_summary": prev_res.get("audit_summary"),
                "catalog_summary": prev_res.get("catalog_summary"),
                "shopify_updated": False,
            },
        }

    # Detect actual image-generation requests without intercepting
    # image-prompt writing or existing image-analysis requests.
    val_msg = (message or "").strip().lower()

    requests_image_generation = bool(
        re.search(
            r"\b(generate|create|make|draw|render|design|produce|regenerate|improve|enhance)\b",
            val_msg,
        )
        and re.search(
            r"\b(images?|photos?|photographs?|pictures?|illustrations?|"
            r"artworks?|banners?|backgrounds?|graphics?|visuals?)\b",
            val_msg,
        )
    )

    is_prompt_writing_request = bool(
        re.search(
            r"\b(prompts?|image[\s-]*prompts?|photo[\s-]*prompts?)\b",
            val_msg,
        )
    )

    is_existing_image_analysis = bool(
        re.search(
            r"\b(analy[sz]e|audit|inspect|review|describe|"
            r"missing\s+alt|alt\s+text)\b",
            val_msg,
        )
    )

    is_actual_img = (
        requests_image_generation
        and not is_prompt_writing_request
        and not is_existing_image_analysis
    )
    if is_actual_img:
        try:
            import base64

            from app.services.generated_image_storage import (
                detect_image_format,
                store_generated_image,
            )

            # Product selection is mandatory when the Image field
            # is selected in the chat composer.
            image_field_selected = any(
                str(field).strip().lower() in {"image", "images", "media"}
                for field in (target_fields or [])
            )

            selected_product = None
            selected_product_id = None
            selected_product_title = None
            selected_product_handle = None

            _single_selected_product = len({
                str(v).strip() for v in (product_ids or []) if v and str(v).strip()
            }) == 1

            if image_field_selected or _single_selected_product:
                selected_ids = list(dict.fromkeys(
                    str(value).strip()
                    for value in (product_ids or [])
                    if value and str(value).strip()
                ))

                if len(selected_ids) != 1:
                    raise ValueError(
                        "Select exactly one Shopify product before generating an image."
                    )

                if not shopify_client:
                    raise ValueError(
                        "The connected Shopify store is unavailable. "
                        "Reconnect the store and try again."
                    )

                # Verify the selected ID against the authenticated store.
                selected_product = await shopify_client.get_product_by_id(
                    selected_ids[0]
                )

                selected_product_id = str(
                    selected_product.get("id") or ""
                ).strip()

                selected_product_title = str(
                    selected_product.get("title") or ""
                ).strip()

                selected_product_handle = str(
                    selected_product.get("handle") or ""
                ).strip() or None

                if not selected_product_id or not selected_product_title:
                    raise ValueError(
                        "Shopify did not return valid details for the selected product."
                    )

            from app.cloudflare_image_generation.image_generator import (
                build_product_image_prompt,
            )

            generation_prompt = build_product_image_prompt(
                message,
                selected_product,
            )

            # Generate using the configured Cloudflare image model.
            b64_image = await generate_image_free(generation_prompt)

            # Decode the image and detect its actual binary format.
            image_bytes = base64.b64decode(b64_image, validate=True)
            content_type, _ = detect_image_format(image_bytes)

            product_metadata = None
            if isinstance(selected_product, dict):
                product_metadata = {
                    "id": selected_product_id,
                    "title": selected_product_title,
                    "productType": selected_product.get("productType"),
                    "vendor": selected_product.get("vendor"),
                    "tags": selected_product.get("tags") or [],
                }

            image_id = store_generated_image(
                image_bytes,
                application_id=application_id,
                shop_domain=shop_domain,
                conversation_id=conversation_id,
                prompt=message,
                content_type=content_type,
                product_id=selected_product_id,
                product_title=selected_product_title,
                product_handle=selected_product_handle,
                generation_prompt=generation_prompt,
                product_metadata=product_metadata,
            )

            numeric_pid = (
                selected_product_id.rstrip("/").split("/")[-1]
                if selected_product_id
                else None
            )
            image_result = {
                "task_type": "actual_image_generation_completed",
                "image": {
                    "id": image_id,
                    "generated_image_id": image_id,
                    "url": f"/api/v1/agent-chat/generated-images/{image_id}",
                    "content_type": content_type,
                    "prompt": message,
                    "product_id": selected_product_id,
                    "shopify_product_id": numeric_pid,
                    "shopify_product_gid": selected_product_id,
                    "product_title": selected_product_title,
                    "product_handle": selected_product_handle,
                    "shop_domain": shop_domain,
                    "generation_status": "completed",
                    "upload_status": "none",
                },
                "shopify_updated": False,
            }

            reply = "Here is the generated image for your prompt."

            save_message_fn(
                None, "merchant", message,
                conversation_id=conversation_id,
            )
            save_message_fn(
                None, "agent", reply,
                conversation_id=conversation_id,
                data={"result": image_result},
            )

            return {
                "task_id": None,
                "conversation_id": conversation_id,
                "status": "completed",
                "result": {
                    **image_result,
                    "message": reply,
                },
            }

        except Exception as e:
            reply = str(e)
            save_message_fn(
                None, "merchant", message,
                conversation_id=conversation_id,
            )
            save_message_fn(
                None, "agent", reply,
                conversation_id=conversation_id,
            )
            return {
                "task_id": None,
                "conversation_id": conversation_id,
                "status": "completed",
                "result": {
                    "task_type": "actual_image_generation_failed",
                    "message": reply,
                    "shopify_updated": False,
                },
            }

    active_task = get_active_task_fn(conversation_id)
    selection_reply_is_valid = False
    if active_task and active_task.get("status") == "awaiting_product_selection":
        selection_result = task_result_fn(active_task)
        selection_reply_is_valid, _ = referenced_selected_candidate(
            message,
            selection_result.get("description_candidates") or [],
        )

    explicit_product_match = None
    explicit_product_matches = []
    is_comparison_request = bool(re.search(
        r"\b(compare|versus|vs\.?)\b",
        message,
        re.IGNORECASE,
    ))
    has_product_id = bool(re.search(
        r"(?:\bgid://shopify/product/|"
        r"\b(?:(?:shopify\s+)?product\s+|numeric\s+)?id\s*[:#]?\s*)"
        r"(\d{6,})\b",
        message,
        re.IGNORECASE,
    ) or re.fullmatch(r"\s*\d{6,}\s*", message or ""))
    bare_product_reference = (
        intent is None and _is_bare_product_reference(message)
    )
    proposal_lookup_intents = {
        "proposal_status_question",
        "pending_proposals_question",
        "proposal_detail_question",
        "proposal_approval",
        "proposal_rejection",
    }
    if intent not in proposal_lookup_intents and not selection_reply_is_valid and not (scope == "specific_product" and product_ids) and (
       intent == "product_request"
        or (
            intent == "catalog_suggestions"
            and _has_explicit_product_target(message)
        )
    
    ):
        try:
            extracted_names = extract_explicit_product_names(message)
            mentioned_products = await search_products_by_name_fn(
                extracted_names or [],
                message=message,
            )
        except ShopifyProductSearchError as exc:
            reply = (
                "Shopify product lookup failed before a search result could "
                "be confirmed. No product was selected and no changes were made."
            )
            if exc.error_type == "authentication":
                reply = (
                    "Shopify authentication failed during product lookup. "
                    "Please check the store connection and try again. "
                    "No product was selected and no changes were made."
                )
            elif exc.error_type == "permissions":
                reply = (
                    "Shopify denied product lookup because the app is missing "
                    "required product permissions. No product was selected "
                    "and no changes were made."
                )
            elif exc.error_type == "pagination":
                reply = (
                    "Shopify product search did not finish paginating, so I "
                    "could not confirm a complete result. No product was "
                    "selected and no changes were made."
                )
            elif exc.error_type == "matching":
                reply = (
                    "I could not safely match Shopify's product search results "
                    "to the requested title. No product was selected and no "
                    "changes were made."
                )
            elif exc.graphql_errors:
                reply = (
                    "Shopify returned GraphQL errors during product lookup. "
                    "No product was selected and no changes were made."
                )
            save_message_fn(None, "merchant", message, conversation_id=conversation_id)
            save_message_fn(None, "agent", reply, conversation_id=conversation_id)
            return {
                "task_id": None,
                "conversation_id": conversation_id,
                "status": "product_lookup_failed",
                "result": {
                    "message": reply,
                    "lookup_status": "failed",
                    "lookup_error_type": exc.error_type,
                    "graphql_errors": exc.graphql_errors,
                    "shopify_updated": False,
                },
            }
        if any(
            isinstance(item, dict)
            and item.get("lookup_status") == "query_unavailable"
            for item in mentioned_products
        ):
            # Attempt to resolve product context ONLY if merchant explicitly refers to conversational context
            recovered_match = None
            is_referring_to_context = bool(
                re.search(
                    r"\b(this|the|that)\s+product\b|\bthis\b|\bfor\s+it\b|\babout\s+it\b|\bthese\s+products\b",
                    message,
                    re.IGNORECASE,
                )
            )
            if is_referring_to_context:
                try:
                    historical_tasks = get_conversation_tasks_fn(conversation_id, limit=20)
                    context_task = _latest_product_context_task(historical_tasks) if historical_tasks else None
                    if not context_task and active_task and _task_has_product_context(active_task):
                        context_task = active_task

                    if context_task:
                        c_res = task_result_fn(context_task)
                        c_plan = context_task.get("plan") or {}
                        c_prod = c_res.get("product") or c_res.get("product_details") or {}
                        ctx_prod_id = (
                            c_res.get("current_product_id")
                            or c_res.get("product_id")
                            or c_plan.get("product_id")
                            or (c_prod.get("id") or c_prod.get("product_id") if isinstance(c_prod, dict) else None)
                        )
                        ctx_prod_title = (
                            c_res.get("current_product_title")
                            or c_res.get("product_title")
                            or c_plan.get("context_product_title")
                            or (c_prod.get("title") or c_prod.get("name") if isinstance(c_prod, dict) else None)
                        )
                        if ctx_prod_id:
                            clean_id = str(ctx_prod_id).rstrip("/").split("/")[-1]
                            clean_gid = f"gid://shopify/Product/{clean_id}"
                            recovered_match = {
                                "product_id": clean_id,
                                "product_gid": clean_gid,
                                "numeric_product_id": clean_id,
                                "product_title": str(ctx_prod_title or f"Product {clean_id}"),
                            }
                except Exception:
                    recovered_match = None

            if recovered_match:
                mentioned_products = [recovered_match]
            else:
                reply = (
                    "I could not identify a product title to search in Shopify. "
                    "Please include the product's exact or partial title. "
                    "No product was selected and no changes were made."
                )
                save_message_fn(None, "merchant", message, conversation_id=conversation_id)
                save_message_fn(None, "agent", reply, conversation_id=conversation_id)
                return {
                    "task_id": None,
                    "conversation_id": conversation_id,
                    "status": "product_name_required",
                    "result": {
                        "message": reply,
                        "lookup_status": "query_unavailable",
                        "shopify_updated": False,
                    },
                }
        if intent is None:
            mentioned_products = [
                item for item in mentioned_products
                if (
                    isinstance(item, dict)
                    and (
                        item.get("ambiguous")
                        and any(
                            _product_title_is_mentioned(
                                message,
                                candidate.get("product_title", ""),
                            )
                            for candidate in item.get("matches", [])
                        )
                        or item.get("product_id")
                        and _product_title_is_mentioned(
                            message,
                            item.get("product_title", ""),
                        )
                        or item.get("not_found")
                    )
                )
            ]
        ambiguous_matches = [
            item for item in mentioned_products
            if isinstance(item, dict) and item.get("ambiguous")
        ]
        if ambiguous_matches:
            choices = [
                candidate
                for match in ambiguous_matches
                for candidate in match.get("matches", [])
            ]
            reply = (
                "I found multiple Shopify products matching that title. "
                "Please choose the correct Shopify product ID:\n"
                + "\n".join(
                    f"- {item.get('product_title')} — numeric ID "
                    f"{item.get('numeric_product_id')}; Shopify GID "
                    f"{item.get('product_gid') or item.get('product_id')}"
                    for item in choices
                )
            )
            parsed_intent = classify_product_intent(message)
            ambig_imp_type = parsed_intent.get("improvement_type") or "description"
            ambig_tgt_fields = parsed_intent.get("target_fields") or (["media"] if ambig_imp_type == "image" else ["descriptionHtml"])
            selection_plan = {
                "task_type": "improve_catalog" if intent in {"product_request", "catalog_improvement"} else (intent or "improve_catalog"),
                "scope": "specific_product",
                "requested_intent": intent,
                "target_fields": ambig_tgt_fields,
                "improvement_type": ambig_imp_type,
                "original_message": message,
                "product_selection_action": intent or "improve_catalog",
            }
            selection_result = {
                "task_type": "product_selection",
                "message": reply,
                "description_candidates": choices,
                "shopify_updated": False,
            }
            task_id = None
            if create_task_fn:
                import inspect
                created = create_task_fn(
                    message,
                    selection_plan,
                    conversation_id=conversation_id,
                )
                if inspect.iscoroutine(created):
                    created = await created
                task_id = str(created.get("_id") or created.get("task_id") or "") if isinstance(created, dict) else str(created or "")
            if task_id and supersede_stale_research_task_fn:
                supersede_stale_research_task_fn(conversation_id, task_id)
            if task_id and update_task_fn:
                update_task_fn(task_id, "awaiting_product_selection", selection_result)
            save_message_fn(task_id, "merchant", message, conversation_id=conversation_id)
            save_message_fn(task_id, "agent", reply, conversation_id=conversation_id)
            return {
                "task_id": task_id,
                "conversation_id": conversation_id,
                "status": "awaiting_product_selection",
                "plan": selection_plan,
                "result": selection_result,
            }
        explicit_matches = [
            item for item in mentioned_products
            if isinstance(item, dict) and item.get("product_id")
        ]
        explicit_product_matches = explicit_matches
        unmatched_items = [
            item.get("requested_name")
            for item in mentioned_products
            if isinstance(item, dict) and item.get("not_found") and item.get("requested_name")
        ]
        if len(explicit_matches) == 1 and not unmatched_items:
            explicit_product_match = explicit_matches[0]
        elif not explicit_matches and has_product_id and any(
            isinstance(item, dict) and item.get("not_found")
            for item in mentioned_products
        ):
            reply = (
                "Shopify returned zero matching products for one or more "
                "requested product IDs. No other product was selected."
            )
            save_message_fn(None, "merchant", message, conversation_id=conversation_id)
            save_message_fn(None, "agent", reply, conversation_id=conversation_id)
            return {
                "task_id": None,
                "conversation_id": conversation_id,
                "status": "product_not_found",
                "result": {"message": reply, "shopify_updated": False},
            }
        elif not explicit_matches and not is_comparison_request and (
            _has_explicit_product_target(message)
            or bare_product_reference
            or (
                intent == "product_request"
                and any(
                    isinstance(item, dict) and item.get("not_found")
                    for item in mentioned_products
                )
            )
        ):
            searched_title = (
                ", ".join(unmatched_items)
                if unmatched_items
                else "the requested product"
            )
            reply = (
                f"Shopify returned zero matching products for '{searched_title}'. "
                "Please check the product title or ID in your Shopify store. "
                "No task was started and no changes were made."
            )
            save_message_fn(None, "merchant", message, conversation_id=conversation_id)
            save_message_fn(None, "agent", reply, conversation_id=conversation_id)
            return {
                "task_id": None,
                "conversation_id": conversation_id,
                "status": "product_not_found",
                "result": {
                    "message": reply,
                    "shopify_updated": False,
                },
            }
        elif intent == "catalog_suggestions":
            return await answer_catalog_suggestions_fn(
                message,
                conversation_id,
                requested_limit=extract_product_limit_fn(message, default=5),
            )

    if (
        intent == "new_proposal_request"
        and not is_selected_products_proposal_request_fn(message)
        and not explicit_product_match
        and not has_product_id
    ):
        historical_tasks = get_conversation_tasks_fn(
            conversation_id,
            limit=100,
        )
        product_id = None
        product_title = None

        is_referring_to_context = bool(
            re.search(
                r"\b(this|the|that)\s+product\b|\bthis\b|\bthe\s+suggestions?\b|\bthese\s+suggestions?\b|\bfor\s+it\b",
                message,
                re.IGNORECASE,
            )
        )

        latest_task_with_prod = _latest_product_context_task(historical_tasks)
        if latest_task_with_prod and is_referring_to_context:
            lt_res = latest_task_with_prod.get("result") or {}
            lt_plan = latest_task_with_prod.get("plan") or {}
            lt_prod = lt_res.get("product") or lt_res.get("product_details") or {}
            cand_id = (
                (lt_prod.get("id") or lt_prod.get("product_id"))
                if isinstance(lt_prod, dict)
                else None
            ) or lt_res.get("current_product_id") or lt_res.get("product_id") or lt_plan.get("product_id")
            cand_title = (
                (lt_prod.get("title") or lt_prod.get("name"))
                if isinstance(lt_prod, dict)
                else None
            ) or lt_res.get("current_product_title") or lt_res.get("product_title") or lt_plan.get("context_product_title") or ((lt_plan.get("product_names") or [None])[0])
            if cand_id:
                product_id = str(cand_id).rstrip("/").split("/")[-1]
                product_title = cand_title

        if not product_id:
            contexts, context_error = _proposal_contexts_from_history(
                message,
                historical_tasks,
            )
            product_ids = {
                item.get("product_id")
                for item in contexts
                if item.get("product_id")
            }
            if not contexts or len(product_ids) != 1:
                if latest_task_with_prod:
                    lt_res = latest_task_with_prod.get("result") or {}
                    lt_plan = latest_task_with_prod.get("plan") or {}
                    lt_prod = lt_res.get("product") or lt_res.get("product_details") or {}
                    cand_id = (
                        (lt_prod.get("id") or lt_prod.get("product_id"))
                        if isinstance(lt_prod, dict)
                        else None
                    ) or lt_res.get("current_product_id") or lt_res.get("product_id") or lt_plan.get("product_id")
                    cand_title = (
                        (lt_prod.get("title") or lt_prod.get("name"))
                        if isinstance(lt_prod, dict)
                        else None
                    ) or lt_res.get("current_product_title") or lt_res.get("product_title") or lt_plan.get("context_product_title") or ((lt_plan.get("product_names") or [None])[0])
                    if cand_id:
                        product_id = str(cand_id).rstrip("/").split("/")[-1]
                        product_title = cand_title

                if not product_id:
                    reply = context_error or (
                        "I found multiple products in this conversation. Please "
                        "specify which product should get a new proposal."
                    )
                    save_message_fn(None, "merchant", message, conversation_id=conversation_id)
                    save_message_fn(None, "agent", reply, conversation_id=conversation_id)
                    return {
                        "task_id": None,
                        "conversation_id": conversation_id,
                        "status": "needs_product_selection",
                        "result": {
                            "task_type": "new_proposal",
                            "message": reply,
                            "shopify_updated": False,
                        },
                    }
            else:
                selected_context = contexts[0]
                product_id = next(iter(product_ids))
                product_title = selected_context.get("product_title")
        plan = {
            "task_type": "improve_catalog",
            "scope": "specific_product",
            "product_id": product_id,
            "product_names": [product_title] if product_title else [],
            "context_product_title": product_title,
            "creates_new_proposal": True,
            "replaces_proposal_id": None,
            "goals": ["Create a new proposal using current Shopify product data"],
            "requires_research": False,
            "requires_merchant_approval": True,
        }
        task_id = create_task_fn(
            message,
            plan,
            conversation_id=conversation_id,
        )
        supersede_stale_research_task_fn(conversation_id, task_id)
        save_message_fn(
            task_id,
            "merchant",
            message,
            conversation_id=conversation_id,
        )
        return await execute_planned_task(
            message,
            conversation_id,
            plan,
            task_id,
            update_task_fn=update_task_fn,
            audit_catalog_tool_fn=audit_catalog_tool_fn,
            prioritize_description_products_fn=prioritize_description_products_fn,
            extract_product_limit_fn=extract_product_limit_fn,
            inspect_product_tool_fn=inspect_product_tool_fn,
            get_suggestions_tool_fn=get_suggestions_tool_fn,
            save_message_fn=save_message_fn,
            create_shopify_facts_proposal_fn=create_shopify_facts_proposal_fn,
        )

    if intent == "proposal_detail_question":
        historical_tasks = get_conversation_tasks_fn(
            conversation_id,
            limit=100,
        )
        contexts, context_error = _proposal_contexts_from_history(
            message,
            historical_tasks,
        )
        if not contexts:
            save_message_fn(None, "merchant", message, conversation_id=conversation_id)
            save_message_fn(None, "agent", context_error, conversation_id=conversation_id)
            return {
                "task_id": None,
                "conversation_id": conversation_id,
                "status": "proposal_not_found",
                "result": {
                    "task_type": "proposal_details",
                    "message": context_error,
                    "shopify_updated": False,
                },
            }

        product_ids = {item.get("product_id") for item in contexts}
        product_id = next(iter(product_ids)) if len(product_ids) == 1 else None
        detail_result = get_proposal_details_fn(
            [item["proposal_id"] for item in contexts],
            product_id=product_id,
            prefer_rejected=bool(
                re.search(r"\breject(?:ed|ion)?\b", message.casefold())
            ),
        )
        proposal = detail_result.get("proposal")
        if not proposal:
            reply = detail_result.get(
                "message",
                "I could not retrieve the saved proposal details.",
            )
            selected_task_id = contexts[0].get("task_id")
            save_message_fn(
                selected_task_id,
                "merchant",
                message,
                conversation_id=conversation_id,
            )
            save_message_fn(
                selected_task_id,
                "agent",
                reply,
                conversation_id=conversation_id,
            )
            return {
                "task_id": selected_task_id,
                "conversation_id": conversation_id,
                "status": "proposal_ambiguous" if detail_result.get("ambiguous") else "proposal_not_found",
                "result": {
                    "task_type": "proposal_details",
                    "message": reply,
                    "shopify_updated": False,
                },
            }

        reply = _format_saved_proposal_details(proposal)
        selected_context = next(
            (
                item for item in contexts
                if item["proposal_id"] == proposal["proposal_id"]
            ),
            contexts[0],
        )
        task_id = selected_context.get("task_id")
        save_message_fn(
            task_id,
            "merchant",
            message,
            conversation_id=conversation_id,
        )
        save_message_fn(
            task_id,
            "agent",
            reply,
            conversation_id=conversation_id,
        )
        return {
            "task_id": task_id,
            "conversation_id": conversation_id,
            "status": proposal["approval_status"],
            "result": {
                "task_type": "proposal_details",
                "message": reply,
                "proposal": proposal,
                "shopify_updated": False,
            },
        }

    def _load_scoped_proposals(extra_filter: dict) -> list[dict]:
        """Safely query persisted proposals scoped to current store/application."""
        coll = proposal_collection
        if coll is None:
            try:
                from app.db.mongodb import proposal_collection as default_prop_coll
                coll = default_prop_coll
            except Exception:
                coll = None
        if coll is None or not hasattr(coll, "find"):
            return []
        query = dict(extra_filter)
        if shop_domain:
            try:
                from app.schemas.shopify_connection import normalize_shop_domain
                query["store"] = normalize_shop_domain(shop_domain)
            except Exception:
                query["store"] = str(shop_domain).strip().lower()
        if application_id:
            query["application_id"] = str(application_id).strip()
        try:
            cursor = coll.find(query)
            if hasattr(cursor, "sort"):
                cursor = cursor.sort([("updated_at", -1), ("approved_at", -1), ("created_at", -1), ("_id", -1)])
            if hasattr(cursor, "limit"):
                cursor = cursor.limit(50)
            return list(cursor)
        except Exception:
            return []

    if intent == "pending_proposals_question":
        historical_tasks = get_conversation_tasks_fn(conversation_id, limit=100)
        db_pending = _load_scoped_proposals({"approval_status": {"$in": ["pending", "stale"]}})
        db_decided_ids = set()
        for decided in _load_scoped_proposals({"approval_status": {"$in": ["approved", "applied", "rejected", "declined"]}}):
            if decided.get("_id"):
                db_decided_ids.add(str(decided["_id"]))
            if decided.get("proposal_id"):
                db_decided_ids.add(str(decided["proposal_id"]))

        pending_by_id: dict[str, dict] = {}
        for doc in db_pending:
            pid = str(doc.get("proposal_id") or doc.get("_id") or "")
            if not pid or pid in db_decided_ids:
                continue
            item = dict(doc)
            item["proposal_id"] = pid
            item.pop("_id", None)
            pending_by_id[pid] = item

        for task in historical_tasks:
            res = task_result_fn(task) if isinstance(task, dict) else {}
            if not isinstance(res, dict):
                continue
            candidates = list(res.get("proposals") or [])
            if res.get("current_proposal_id"):
                candidates.append(res)
            for p in candidates:
                if not isinstance(p, dict):
                    continue
                pid = str(p.get("proposal_id") or p.get("current_proposal_id") or "")
                status_val = str(p.get("approval_status") or p.get("status") or "").lower()
                if not pid or pid in db_decided_ids:
                    continue
                if status_val in {"approved", "applied", "rejected", "declined", "completed", "already_good"}:
                    continue
                if pid not in pending_by_id:
                    item = dict(p)
                    item["proposal_id"] = pid
                    item.setdefault("approval_status", "pending")
                    pending_by_id[pid] = item

        pending_list = list(pending_by_id.values())
        if not pending_list:
            reply = "There are currently no pending proposals awaiting your approval."
            save_message_fn(None, "merchant", message, conversation_id=conversation_id)
            save_message_fn(None, "agent", reply, conversation_id=conversation_id)
            return {
                "task_id": None,
                "conversation_id": conversation_id,
                "status": "completed",
                "result": {
                    "task_type": "pending_proposals",
                    "message": reply,
                    "proposals": [],
                    "approval_required": False,
                    "shopify_updated": False,
                },
            }

        lines = [
            f"You have {len(pending_list)} pending proposal(s) awaiting your review and approval:",
            "",
        ]
        for idx, prop in enumerate(pending_list[:15], 1):
            p_title = prop.get("product_title") or prop.get("title") or "Product"
            fields = prop.get("target_fields") or list((prop.get("proposed_updates") or {}).keys())
            fields_str = ", ".join(fields) if fields else (prop.get("improvement_type") or "catalog")
            lines.append(f"{idx}. **{p_title}** — pending `{fields_str}` update (requires approval)")
        if len(pending_list) > 15:
            lines.append(f"...and {len(pending_list) - 15} more pending proposals.")
        reply = "\n".join(lines)
        save_message_fn(None, "merchant", message, conversation_id=conversation_id)
        save_message_fn(None, "agent", reply, conversation_id=conversation_id)
        return {
            "task_id": pending_list[0].get("task_id"),
            "conversation_id": conversation_id,
            "status": "awaiting_proposal_approval",
            "result": {
                "task_type": "pending_proposals",
                "message": reply,
                "proposals": pending_list,
                "proposals_prepared": len(pending_list),
                "approval_required": True,
                "shopify_updated": False,
            },
        }

    if intent == "proposal_status_question":
        historical_tasks = get_conversation_tasks_fn(
            conversation_id,
            limit=100,
        )
        asks_approved_overview = bool(
            re.search(
                r"\b(?:what|which|show|list|view|see|check|any)\b.*\b(?:changes?|updates?|edits?|proposals?)\b.*\b(?:already\s+)?(?:approved|applied|completed|saved)\b"
                r"|\b(?:already\s+)?(?:approved|applied)\s+(?:changes?|updates?|proposals?)\b",
                message,
                re.IGNORECASE,
            )
            and not _has_explicit_product_target(message)
        )
        if asks_approved_overview:
            db_approved = _load_scoped_proposals({
                "$or": [
                    {"approval_status": {"$in": ["approved", "applied"]}},
                    {"verification_status": "verified"},
                ]
            })
            approved_by_id: dict[str, dict] = {}
            for doc in db_approved:
                pid = str(doc.get("proposal_id") or doc.get("_id") or "")
                if not pid:
                    continue
                item = dict(doc)
                item["proposal_id"] = pid
                item.pop("_id", None)
                approved_by_id[pid] = item

            for task in historical_tasks:
                res = task_result_fn(task) if isinstance(task, dict) else {}
                if not isinstance(res, dict):
                    continue
                for p in (res.get("proposals") or []):
                    if not isinstance(p, dict):
                        continue
                    pid = str(p.get("proposal_id") or "")
                    st = str(p.get("approval_status") or p.get("status") or "").lower()
                    if pid and (st in {"approved", "applied"} or p.get("verified") is True):
                        if pid not in approved_by_id:
                            item = dict(p)
                            item["proposal_id"] = pid
                            approved_by_id[pid] = item

            approved_list = list(approved_by_id.values())
            db_pending = _load_scoped_proposals({"approval_status": {"$in": ["pending", "stale"]}})
            pending_count = len(db_pending)

            if not approved_list:
                pending_note = (
                    f" You currently have {pending_count} pending proposal(s) awaiting your approval."
                    if pending_count > 0
                    else ""
                )
                reply = f"No product changes have been approved or applied in Shopify yet.{pending_note}"
                save_message_fn(None, "merchant", message, conversation_id=conversation_id)
                save_message_fn(None, "agent", reply, conversation_id=conversation_id)
                return {
                    "task_id": None,
                    "conversation_id": conversation_id,
                    "status": "completed",
                    "result": {
                        "task_type": "approved_changes_status",
                        "message": reply,
                        "approved_proposals": [],
                        "pending_count": pending_count,
                        "shopify_updated": False,
                    },
                }

            lines = [
                f"{len(approved_list)} product proposal(s) have already been approved:",
                "",
            ]
            for idx, prop in enumerate(approved_list[:15], 1):
                p_title = prop.get("product_title") or prop.get("title") or "Product"
                fields = list((prop.get("proposed_updates") or {}).keys()) or (prop.get("target_fields") or [])
                fields_str = ", ".join(fields) if fields else (prop.get("improvement_type") or "catalog")
                ver_status = prop.get("verification_status") or ("verified" if prop.get("verified") else "applied")
                lines.append(f"{idx}. **{p_title}** — approved `{fields_str}` ({ver_status} in Shopify Admin -> Products -> {p_title})")
            if len(approved_list) > 15:
                lines.append(f"...and {len(approved_list) - 15} more approved proposals.")
            if pending_count > 0:
                lines.append("")
                lines.append(f"There are also {pending_count} pending proposal(s) still awaiting your approval.")
            reply = "\n".join(lines)
            save_message_fn(None, "merchant", message, conversation_id=conversation_id)
            save_message_fn(None, "agent", reply, conversation_id=conversation_id)
            return {
                "task_id": approved_list[0].get("task_id"),
                "conversation_id": conversation_id,
                "status": "approved",
                "result": {
                    "task_type": "approved_changes_status",
                    "message": reply,
                    "approved_proposals": approved_list,
                    "approved_count": len(approved_list),
                    "pending_count": pending_count,
                    "shopify_updated": True,
                },
            }

        proposal_contexts, context_error = _proposal_contexts_from_history(
            message,
            historical_tasks,
        )
        if not proposal_contexts:
            save_message_fn(None, "merchant", message, conversation_id=conversation_id)
            save_message_fn(None, "agent", context_error, conversation_id=conversation_id)
            return {
                "task_id": None,
                "conversation_id": conversation_id,
                "status": "proposal_not_found",
                "result": {
                    "message": context_error,
                    "shopify_updated": False,
                },
            }

        saved_proposal_result = get_proposal_details_fn(
            [item["proposal_id"] for item in proposal_contexts],
            # Resolve the selected IDs against MongoDB, not task snapshots.
            # The saved record is authoritative for the product ID and status.
            product_id=None,
            prefer_rejected=bool(
                re.search(r"\breject(?:ed|ion)?\b", message.casefold())
            ),
        )
        saved_proposal = saved_proposal_result.get("proposal")
        if not saved_proposal:
            reply = saved_proposal_result.get(
                "message",
                "I could not retrieve a saved proposal record for that product.",
            )
            save_message_fn(None, "merchant", message, conversation_id=conversation_id)
            save_message_fn(None, "agent", reply, conversation_id=conversation_id)
            return {
                "task_id": None,
                "conversation_id": conversation_id,
                "status": (
                    "proposal_ambiguous"
                    if saved_proposal_result.get("ambiguous")
                    else "proposal_not_found"
                ),
                "result": {
                    "task_type": "proposal_status",
                    "message": reply,
                    "shopify_updated": False,
                },
            }

        status_result = await get_proposal_status_fn(
            saved_proposal["proposal_id"]
        )
        reply = format_proposal_status(status_result)
        selected_context = next(
            (
                item for item in proposal_contexts
                if item["proposal_id"] == saved_proposal["proposal_id"]
            ),
            {},
        )
        task_id = selected_context.get("task_id") or saved_proposal.get("task_id")
        save_message_fn(
            task_id,
            "merchant",
            message,
            conversation_id=conversation_id,
        )
        save_message_fn(
            task_id,
            "agent",
            reply,
            conversation_id=conversation_id,
        )
        return {
            "task_id": task_id,
            "conversation_id": conversation_id,
            "status": status_result.get(
                "proposal_status",
                status_result["approval_status"],
            ),
            "result": {
                "task_type": "proposal_status",
                **status_result,
                "shopify_updated": status_result["shopify_changes_applied"],
            },
        }

    # A proposal request referring to the products just suggested must reuse
    # those exact Shopify IDs and titles. Do this before active-task handling
    # and before the planner can independently select a different product.
    if is_selected_products_proposal_request_fn(message):
        latest_suggestion_task = get_latest_task_fn(conversation_id)
        selected_candidates = selected_candidates_from_suggestion_task_fn(
            latest_suggestion_task or {}
        )
        if selected_candidates:
            return await start_selected_products_proposal_workflow_fn(
                message,
                conversation_id,
                latest_suggestion_task,
                selected_candidates,
            )
        reply = (
            "I could not find a saved product selection in this conversation. "
            "Please request catalog suggestions first or name a Shopify product ID; "
            "I will not choose different products."
        )
        save_message_fn(None, "merchant", message, conversation_id=conversation_id)
        save_message_fn(None, "agent", reply, conversation_id=conversation_id)
        return {
            "task_id": None,
            "conversation_id": conversation_id,
            "status": "needs_selection",
            "result": {
                "task_type": "improve_catalog",
                "message": reply,
                "shopify_updated": False,
            },
        }

    explicit_product_id_in_message = re.search(
        r"\b(?:shopify\s+)?product\s*id\s*[:#]?\s*(?:gid://shopify/product/)?\d{6,}\b",
        message,
        re.IGNORECASE,
    )
    if intent == "active_context_question":
        history_tasks = get_conversation_tasks_fn(
            conversation_id,
            limit=100,
        )
        if explicit_product_match:
            requested_id = str(explicit_product_match["product_id"]).rstrip("/").split("/")[-1]
            active_task = next(
                (
                    task for task in history_tasks
                    if requested_id in _task_product_ids(task)
                    and _task_has_stored_evidence(task)
                ),
                None,
            )
        else:
            has_current_context = (
                active_task
                and (
                    _task_has_stored_evidence(active_task)
                    or bool((active_task.get("result") or {}).get("proposals"))
                    or bool((active_task.get("result") or {}).get("current_proposal_id"))
                    or active_task.get("status") == "awaiting_proposal_approval"
                )
            )
            if not has_current_context:
                active_task = next(
                    (
                        task for task in history_tasks
                        if _task_has_stored_evidence(task)
                        or bool((task.get("result") or {}).get("proposals"))
                        or bool((task.get("result") or {}).get("current_proposal_id"))
                    ),
                    active_task or get_latest_task_fn(conversation_id),
                )
        if not active_task:
            reply = (
                "There is no saved research or evidence in this conversation yet. "
                "I will not start research unless you first approve it."
            )
            save_message_fn(None, "merchant", message, conversation_id=conversation_id)
            save_message_fn(None, "agent", reply, conversation_id=conversation_id)
            return {
                "task_id": None,
                "conversation_id": conversation_id,
                "status": "completed",
                "result": {
                    "message": reply,
                    "shopify_updated": False,
                },
            }

    if not active_task and intent in {"status", "unsupported_mutation"}:
        latest_task = get_latest_task_fn(conversation_id)
        if intent == "status":
            status_text = (latest_task or {}).get("status", "no task has been started")
            latest_result = task_result_fn(latest_task or {})
            detail = latest_result.get("message")
            reply = f"Your latest task status is: {status_text.replace('_', ' ')}."
            if detail:
                reply += f" {detail}"
            return {
                "task_id": str(latest_task.get("_id")) if latest_task else None,
                "conversation_id": conversation_id,
                "status": status_text,
                "result": {**latest_result, "message": reply},
            }
        reply = "I can audit and recommend improvements, but I do not change prices, SKUs, barcodes or inventory. No task was started and no Shopify changes were made."
        return {"task_id": None, "conversation_id": conversation_id, "status": "unsupported", "result": {"message": reply, "shopify_updated": False}}

    if (
        active_task
        and active_task.get("status") == "awaiting_product_selection"
        and (
            selection_reply_is_valid
            or (
                not explicit_product_match
                and not has_product_id
                and not bare_product_reference
                and intent not in {
                    "product_request",
                    "catalog_suggestions",
                    "catalog_audit",
                    "catalog_improvement",
                }
                and not _has_explicit_product_target(message)
            )
        )
    ):
        selection_result = task_result_fn(active_task)
        candidates = selection_result.get("description_candidates") or []
        found, chosen = referenced_selected_candidate(
            message,
            candidates,
        )
        if not found or not chosen:
            choices = "\n".join(
                f"{index + 1}. {candidate.get('product_title')} "
                f"({candidate.get('product_id')})"
                for index, candidate in enumerate(candidates)
            )
            reply = (
                "Several Shopify products match that name. Reply with the "
                "number or exact product title to choose one:\n" + choices
            )
            save_message_fn(
                str(active_task.get("_id")),
                "agent",
                reply,
                conversation_id=conversation_id,
            )
            return {
                "task_id": str(active_task.get("_id")),
                "conversation_id": conversation_id,
                "status": "awaiting_product_selection",
                "result": {**selection_result, "message": reply},
            }

        plan = dict(active_task.get("plan") or {})
        chosen_pid = chosen.get("product_id") or chosen.get("product_gid") or chosen.get("numeric_product_id")
        chosen_title = chosen.get("product_title") or "Selected product"
        plan["product_id"] = chosen_pid
        plan["product_names"] = [chosen_title]
        plan["context_product_title"] = chosen_title
        plan["scope"] = "specific_product"
        plan["selected_product_ids"] = [chosen_pid]
        plan["resolved_products"] = [{
            "product_id": chosen_pid,
            "product_title": chosen_title,
        }]
        claimed = transition_task_fn(
            task_id=str(active_task.get("_id")),
            expected_status="awaiting_product_selection",
            new_status="planning",
            extra_fields={"plan": plan},
        )
        if not claimed:
            return {
                "task_id": str(active_task.get("_id")),
                "conversation_id": conversation_id,
                "status": "awaiting_product_selection",
                "result": {
                    **selection_result,
                    "message": "The product selection changed while processing. Please retry your choice.",
                },
            }
        save_message_fn(
            str(active_task.get("_id")),
            "merchant",
            message,
            conversation_id=conversation_id,
        )
        return await execute_planned_task(
            message,
            conversation_id,
            plan,
            str(active_task.get("_id")),
            update_task_fn=update_task_fn,
            audit_catalog_tool_fn=audit_catalog_tool_fn,
            prioritize_description_products_fn=prioritize_description_products_fn,
            extract_product_limit_fn=extract_product_limit_fn,
            inspect_product_tool_fn=inspect_product_tool_fn,
            get_suggestions_tool_fn=get_suggestions_tool_fn,
            save_message_fn=save_message_fn,
            create_shopify_facts_proposal_fn=create_shopify_facts_proposal_fn,
        )

    active_weight_followup = False
    if active_task and active_task.get("status") in {
        "awaiting_information",
        "awaiting_proposal_approval",
    }:
        active_result = task_result_fn(active_task) or {}
        if not isinstance(active_result, dict):
            active_result = {}
        awaiting_weight_proposals = [
            item
            for item in (active_result.get("proposals") or [])
            if isinstance(item, dict)
            and item.get("improvement_type") == "product_quality"
            and not (item.get("proposed_updates") or {}).get("weight")
            and any(
                re.search(r"actual measured.*weight", str(note), re.IGNORECASE)
                or "which variant was measured" in str(note).casefold()
                for note in (item.get("missing_information") or [])
            )
        ]
        looks_like_weight_input = bool(
            re.search(r"\b(?:weight|weighs?)\b", message, re.IGNORECASE)
            or re.match(
                r"\s*[+-]?(?:\d+(?:\.\d*)?|\.\d+)\s*[A-Za-z]+\b",
                message,
                re.IGNORECASE,
            )
        )
        target_product_ids = {
            str(item.get("product_id") or "").rstrip("/").split("/")[-1]
            for item in awaiting_weight_proposals
        }
        explicit_product_number = re.search(r"\d{6,}", message)
        requested_product_id = (
            str(explicit_product_match.get("product_id") or "")
            .rstrip("/")
            .split("/")[-1]
            if explicit_product_match
            else explicit_product_number.group(0) if explicit_product_number else None
        )
        active_weight_followup = bool(
            awaiting_weight_proposals
            and looks_like_weight_input
            and (
                requested_product_id in target_product_ids
                if requested_product_id
                else not explicit_product_id_in_message
            )
        )

    if (
        active_task
        and (
            (
                not explicit_product_match
                and not explicit_product_id_in_message
                and intent not in {
                    "product_request",
                    "catalog_audit",
                    "catalog_suggestions",
                    "catalog_improvement",
                }
            )
            or active_weight_followup
        )
    ):

        save_message_fn(
            str(active_task.get("_id")),
            "merchant",
            message,
            conversation_id=conversation_id,
        )

        handled_response = await handle_active_task_fn(
            message=message,
            conversation_id=conversation_id,
            active_task=active_task,
        )

        if handled_response:
            return handled_response

    # --------------------------------------------------
    # 3. Understand a new request
    # --------------------------------------------------

    history = get_conversation_messages_fn(
        conversation_id,
        limit=settings.CONVERSATION_HISTORY_LIMIT,
    )

    if (
        explicit_product_match
        and intent == "product_request"
        and (
            _is_read_only_product_details_lookup(message)
            or classify_product_intent(message).get("action_type") == "inspect"
        )
    ):
        product_id = explicit_product_match["product_id"]
        product_title = explicit_product_match["product_title"]
        insp_intent = classify_product_intent(message)
        insp_imp_type = (
            "price"
            if (target_fields and "price" in target_fields) or insp_intent.get("improvement_type") == "price"
            else insp_intent.get("improvement_type")
        )
        insp_tgt_fields = target_fields or insp_intent.get("target_fields") or []
        plan = {
            "task_type": "inspect_product",
            "scope": "specific_product",
            "product_id": product_id,
            "product_names": [product_title],
            "context_product_title": product_title,
            "selected_product_ids": [product_id],
            "resolved_products": [{
                "product_id": product_id,
                "product_title": product_title,
            }],
            "improvement_type": insp_imp_type,
            "target_fields": insp_tgt_fields,
            "requires_research": insp_imp_type == "price",
            "requires_merchant_approval": False,
        }
    elif explicit_product_match and intent is None:
        product_id = explicit_product_match["product_id"]
        product_title = explicit_product_match["product_title"]
        plan = {
            "task_type": "inspect_product",
            "scope": "specific_product",
            "product_id": product_id,
            "product_names": [product_title],
            "context_product_title": product_title,
            "selected_product_ids": [product_id],
            "resolved_products": [{
                "product_id": product_id,
                "product_title": product_title,
            }],
            "requires_research": False,
            "requires_merchant_approval": False,
        }
    elif explicit_product_match and intent == "catalog_suggestions":
        product_id = explicit_product_match["product_id"]
        product_title = explicit_product_match["product_title"]
        plan = {
            "task_type": "product_suggestions",
            "scope": "specific_product",
            "product_id": product_id,
            "product_names": [product_title],
            "context_product_title": product_title,
            "selected_product_ids": [product_id],
            "resolved_products": [{
                "product_id": product_id,
                "product_title": product_title,
                "product": explicit_product_match.get("product"),
            }],
            "requires_research": False,
            "requires_merchant_approval": False,
        }
    elif (
        explicit_product_match
        and (intent == "product_request" or intent == "catalog_improvement")
        and classify_product_intent(message).get("action_type") == "improve"
    ):
        prod_intent = classify_product_intent(message)
        imp_type = prod_intent.get("improvement_type") or "description"
        tgt_fields = prod_intent.get("target_fields") or ["descriptionHtml"]
        product_id = explicit_product_match["product_id"]
        product_title = explicit_product_match["product_title"]
        plan = {
            "task_type": "improve_catalog",
            "scope": "specific_product",
            "product_id": product_id,
            "product_names": [product_title],
            "context_product_title": product_title,
            "selected_product_ids": [product_id],
            "resolved_products": [{
                "product_id": product_id,
                "product_title": product_title,
                "product": explicit_product_match.get("product"),
            }],
            "improvement_type": imp_type,
            "target_fields": tgt_fields,
            "goals": [f"Prepare {imp_type} improvement proposal for {product_title}."],
            "requires_research": False,
            "requires_merchant_approval": True,
        }
    elif intent == "catalog_improvement":
        catalog_intent = classify_product_intent(message)
        imp_type = catalog_intent.get("improvement_type") or "description"
        tgt_fields = catalog_intent.get("target_fields") or ["descriptionHtml"]
        plan = {
            "task_type": "improve_catalog",
            "scope": "all_products",
            "product_id": None,
            "product_names": [],
            "goals": [
                f"Audit the catalog and prepare {imp_type} improvement proposals for products with issues."
            ],
            "requires_research": True,
            "requires_merchant_approval": True,
            "improvement_type": imp_type,
            "target_fields": tgt_fields,
        }
    elif intent == "catalog_audit":
        if _needs_filtered_audit_plan(message):
            plan = await understand_merchant_request_fn(
                message,
                conversation_history=history,
            )
            plan["task_type"] = "audit_catalog"
            plan["scope"] = "all_products"
            plan["product_id"] = None
            plan["requires_research"] = False
            plan["requires_merchant_approval"] = False
        else:
            plan = {
                "task_type": "audit_catalog",
                "scope": "all_products",
                "product_id": None,
                "goals": ["Audit every product in the Shopify catalog and report readiness issues"],
                "requires_research": False,
                "requires_merchant_approval": False,
                "field_filters": {},
            }
    else:
        plan = await understand_merchant_request_fn(
            message,
            conversation_history=history,
        )
        prod_intent_early = classify_product_intent(message)
        if prod_intent_early.get("improvement_type") and prod_intent_early["improvement_type"] != "general":
            plan["improvement_type"] = prod_intent_early["improvement_type"]
            plan["target_fields"] = prod_intent_early.get("target_fields", [])
            if prod_intent_early.get("action_type") == "improve":
                plan["task_type"] = "improve_catalog"

    # Explicit UI Scope and Target Fields take precedence
    if scope:
        plan["scope"] = scope
        plan["task_type"] = "improve_catalog"
        if scope == "all_products":
            plan["product_id"] = None
            plan["product_names"] = []
            plan["resolved_products"] = []
        elif scope == "specific_product" and product_ids:
            plan["product_id"] = product_ids[0]
            plan["selected_product_ids"] = [product_ids[0]]
            plan["resolved_products"] = [{"product_id": product_ids[0], "product_title": "Selected product"}]
        elif scope == "selected_products" and product_ids:
            plan["selected_product_ids"] = product_ids
            plan["resolved_products"] = [{"product_id": pid, "product_title": "Selected product"} for pid in product_ids]

    if target_fields:
        plan["target_fields"] = target_fields
        if "title" in target_fields and "descriptionHtml" in target_fields and "seo" in target_fields:
            plan["improvement_type"] = "combined"
        elif "descriptionHtml" in target_fields and "seo" in target_fields:
            plan["improvement_type"] = "description_and_seo"
        elif "descriptionHtml" in target_fields:
            plan["improvement_type"] = "description"
        elif "seo" in target_fields:
            plan["improvement_type"] = "seo"
        elif "seo_title" in target_fields:
            plan["improvement_type"] = "seo_title"
        elif "seo_description" in target_fields:
            plan["improvement_type"] = "seo_description"
        elif "price" in target_fields:
            plan["improvement_type"] = "price"
        elif "tags" in target_fields:
            plan["improvement_type"] = "tags"
        elif "title" in target_fields:
            plan["improvement_type"] = "title"
        elif "media" in target_fields:
            plan["improvement_type"] = "image"

    if explicit_product_match:
        plan["product_id"] = explicit_product_match["product_id"]
        plan["product_names"] = [explicit_product_match["product_title"]]
        plan["context_product_title"] = explicit_product_match["product_title"]
        plan["scope"] = "specific_product"
        plan["selected_product_ids"] = [explicit_product_match["product_id"]]
        plan["resolved_products"] = [{
            "product_id": explicit_product_match["product_id"],
            "product_title": explicit_product_match["product_title"],
            "product": explicit_product_match.get("product"),
        }]
        product_intent = classify_product_intent(message)
        if product_intent.get("improvement_type") in {"image", "product_quality", "missing_information", "description", "seo", "seo_title", "seo_description", "price", "description_and_seo", "image_and_description", "tags", "title", "tags_and_type", "combined"}:
            plan["improvement_type"] = product_intent["improvement_type"]
            plan["target_fields"] = target_fields or product_intent.get("target_fields") or plan.get("target_fields")
            if product_intent.get("action_type") == "improve":
                plan["task_type"] = "improve_catalog"
    elif len(explicit_product_matches) > 1:
        extracted_names = extract_explicit_product_names(message)
        is_multi_product_workflow = (
            bool(extracted_names)
            or plan.get("task_type") in {"improve_catalog", "catalog_improvement", "audit_catalog", "product_suggestions"}
            or plan.get("scope") == "selected_products"
        )
        if not is_multi_product_workflow and plan.get("task_type") != "compare_products":
            reply = (
                "I found multiple Shopify product IDs. Please ask about one "
                "product, or use a compare request to compare them."
            )
            save_message_fn(None, "merchant", message, conversation_id=conversation_id)
            save_message_fn(None, "agent", reply, conversation_id=conversation_id)
            return {
                "task_id": None,
                "conversation_id": conversation_id,
                "status": "needs_product_selection",
                "result": {
                    "message": reply,
                    "description_candidates": explicit_product_matches,
                    "shopify_updated": False,
                },
            }
        plan["resolved_products"] = [
            {
                "product_id": item["product_id"],
                "product_title": item["product_title"],
            }
            for item in explicit_product_matches
        ]
        plan["selected_product_ids"] = [
            item["product_id"] for item in plan["resolved_products"]
        ]
        plan["scope"] = "selected_products"
        plan["task_type"] = "improve_catalog"
        if unmatched_items:
            plan["unmatched_products"] = unmatched_items

    if not plan.get("product_names"):
        extracted_names = extract_explicit_product_names(message)
        if extracted_names:
            plan["product_names"] = extracted_names
            if len(extracted_names) > 1:
                plan["scope"] = "selected_products"
                plan["task_type"] = plan.get("task_type") or "improve_catalog"
    product_names = plan.get("product_names") or []
    refers_to_saved_selection = (
        not explicit_product_match
        and not product_names
        and bool(re.search(
            r"\b(this|that|same|first|second|third|next|remaining|selected|these|those|all)\b",
            normalize_message_fn(message),
        ))
    )
    if refers_to_saved_selection:
        product_names = []
    product_id_in_message = re.search(
       r"\b(?:(?:shopify\s+)?product\s+|numeric\s+)?id\s*[:#]?\s*(\d{6,})\b",
        message,
        re.IGNORECASE,
    )
    # Explicit UI Scope and Target Fields take precedence
    if scope:
        plan["scope"] = scope
        plan["task_type"] = "improve_catalog"
        if scope == "all_products":
            plan["product_id"] = None
            plan["product_names"] = []
            plan["resolved_products"] = []
        elif scope == "specific_product" and product_ids:
            plan["product_id"] = product_ids[0]
            plan["selected_product_ids"] = [product_ids[0]]
            plan["resolved_products"] = [{"product_id": product_ids[0], "product_title": "Selected product"}]
        elif scope == "selected_products" and product_ids:
            plan["selected_product_ids"] = product_ids
            plan["resolved_products"] = [{"product_id": pid, "product_title": "Selected product"} for pid in product_ids]

    if target_fields:
        plan["target_fields"] = target_fields
        if "title" in target_fields and "descriptionHtml" in target_fields and "seo" in target_fields:
            plan["improvement_type"] = "combined"
        elif "descriptionHtml" in target_fields and "seo" in target_fields:
            plan["improvement_type"] = "description_and_seo"
        elif "descriptionHtml" in target_fields:
            plan["improvement_type"] = "description"
        elif "seo" in target_fields:
            plan["improvement_type"] = "seo"
        elif "seo_title" in target_fields:
            plan["improvement_type"] = "seo_title"
        elif "seo_description" in target_fields:
            plan["improvement_type"] = "seo_description"
        elif "price" in target_fields:
            plan["improvement_type"] = "price"
        elif "tags" in target_fields:
            plan["improvement_type"] = "tags"
        elif "title" in target_fields:
            plan["improvement_type"] = "title"
        elif "media" in target_fields:
            plan["improvement_type"] = "image"

    if explicit_product_match:
        plan["product_id"] = explicit_product_match["product_id"]
        plan["scope"] = "specific_product"
    elif len(explicit_product_matches) > 1:
        plan.pop("product_id", None)
        plan["scope"] = "selected_products"
    elif product_id_in_message:
        plan["product_id"] = product_id_in_message.group(1)
        plan["scope"] = "specific_product"
    elif not refers_to_saved_selection and (product_names or (
        plan.get("scope") == "specific_product"
        or plan.get("task_type") in {"inspect_product", "product_suggestions"}
    )):
        matches = (
            [explicit_product_match]
            if explicit_product_match
            else await search_products_by_name_fn(
                product_names,
                message=message,
            )
        )
        if not product_names and not matches:
            reply = (
                "I could not identify a Shopify product name in that request. "
                "Please include the product title or product ID; I will not "
                "choose a different product."
            )
            save_message_fn(None, "merchant", message, conversation_id=conversation_id)
            save_message_fn(None, "agent", reply, conversation_id=conversation_id)
            return {
                "task_id": None,
                "conversation_id": conversation_id,
                "status": "needs_product_name",
                "result": {
                    "message": reply,
                    "shopify_updated": False,
                },
            }
        ambiguous_matches = [
            match
            for match in matches
            if isinstance(match, dict) and match.get("ambiguous")
        ]
        missing_names = [
            match.get("requested_name")
            for match in matches
            if isinstance(match, dict) and match.get("not_found")
        ]
        # If the user requested an improvement across a category or keyword (e.g. 'Improve description for pots'),
        # resolve the matched products into a selected-products workflow rather than halting with a 'choose one' prompt.
        if ambiguous_matches and len(product_names) == 1 and plan.get("task_type") in {"improve_catalog", "audit_catalog", "product_suggestions"}:
            choices = [
                candidate
                for match in ambiguous_matches
                for candidate in match.get("matches", [])
            ]
            seen_choice_ids = set()
            unique_choices = []
            for c in choices:
                cid = c.get("product_id")
                if cid and cid not in seen_choice_ids:
                    seen_choice_ids.add(cid)
                    unique_choices.append({
                        "product_id": cid,
                        "product_title": c.get("product_title") or "Untitled product",
                    })
            if unique_choices:
                plan["resolved_products"] = unique_choices
                plan["selected_product_ids"] = [c["product_id"] for c in unique_choices]
                plan["scope"] = "selected_products"
                plan["task_type"] = "improve_catalog"
                plan["category_keyword"] = product_names[0]
                ambiguous_matches = []

        if ambiguous_matches:
            choices = [
                candidate
                for match in ambiguous_matches
                for candidate in match.get("matches", [])
            ]
            plan["product_selection_action"] = plan.get("task_type")
            task_id = create_task_fn(message, plan, conversation_id=conversation_id)
            supersede_stale_research_task_fn(conversation_id, task_id)
            reply = "I found multiple Shopify products matching that name. Please choose one:\n" + "\n".join(
                f"{index + 1}. {item.get('product_title')} — numeric ID "
                f"{item.get('numeric_product_id')}; Shopify GID "
                f"{item.get('product_gid') or item.get('product_id')}"
                for index, item in enumerate(choices)
            )
            result = {
                "task_type": "product_selection",
                "message": reply,
                "description_candidates": choices,
                "shopify_updated": False,
            }
            update_task_fn(task_id, "awaiting_product_selection", result)
            save_message_fn(task_id, "merchant", message, conversation_id=conversation_id)
            save_message_fn(task_id, "agent", reply, conversation_id=conversation_id)
            return {
                "task_id": task_id,
                "conversation_id": conversation_id,
                "status": "awaiting_product_selection",
                "plan": plan,
                "result": result,
            }

        resolved_products = [
            {
                "product_id": match["product_id"],
                "product_title": match["product_title"],
            }
            for match in matches
            if isinstance(match, dict) and match.get("product_id")
        ]
        if not resolved_products:
            requested = ", ".join(missing_names or product_names)
            reply = (
                f"Shopify returned zero matching products for '{requested}'. "
                "No other product was selected."
            )
            save_message_fn(None, "merchant", message, conversation_id=conversation_id)
            save_message_fn(None, "agent", reply, conversation_id=conversation_id)
            return {
                "task_id": None,
                "conversation_id": conversation_id,
                "status": "product_not_found",
                "result": {
                    "message": reply,
                    "shopify_updated": False,
                },
            }

        if missing_names:
            plan["unmatched_products"] = missing_names

        plan["resolved_products"] = resolved_products
        plan["selected_product_ids"] = [
            item["product_id"] for item in resolved_products
        ]
        if len(resolved_products) == 1 and not missing_names:
            plan["product_id"] = resolved_products[0]["product_id"]
            plan["context_product_title"] = resolved_products[0]["product_title"]
            plan["scope"] = "specific_product"
        else:
            plan["scope"] = "selected_products"

    # Resolve references such as "this product", "the same product", or
    # "the first product" from the latest saved task instead of asking the
    # merchant to repeat a product ID that is already known.
    conversation_tasks = get_conversation_tasks_fn(
        conversation_id,
        limit=100,
    )
    latest_context_task = _latest_product_context_task(conversation_tasks)
    context_result = task_result_fn(latest_context_task or {})
    context_plan = (latest_context_task or {}).get("plan") or {}
    context_product = (
        context_result.get("product_details")
        or context_result.get("product")
        or {}
    )
    context_candidates = (
        context_result.get("description_candidates")
        or context_plan.get("resolved_products")
        or []
    )

    if context_result.get("task_type") == "catalog_suggestions":
        context_candidates = selected_candidates_from_suggestion_task_fn(
            latest_context_task or {}
        )

    is_catalog_wide_request = bool(
        plan.get("scope") == "all_products"
        or plan.get("task_type") in {"audit_catalog", "catalog_improvement"}
        or re.search(
            r"\b(all|entire|whole|every)\s+(?:catalog|store|inventory|products?|items?)\b|\ball\s+products\b",
            normalize_message_fn(message),
        )
    )

    refers_to_saved_group = bool(
        not is_catalog_wide_request
        and not plan.get("resolved_products")
        and not plan.get("product_names")
        and not product_names
        and re.search(
            r"\b(remaining|these|those|selected|same)\s+(?:the\s+)?(?:\d+\s+)?products?\b|"
            r"\ball\s+(?:of\s+)?(?:these|those|the\s+selected)\s+products?\b|"
            r"\b(?:improve|prepare|research)\s+(?:these|those|selected|remaining)\b",
            normalize_message_fn(message),
        )
    )
    if context_candidates and refers_to_saved_group:
        current_index = context_result.get("current_candidate_index", -1)
        if not isinstance(current_index, int):
            current_index = -1
        selected_candidates = (
            context_candidates[current_index + 1:]
            if re.search(r"\bremaining\b", normalize_message_fn(message))
            else context_candidates
        )
        if selected_candidates:
            if re.search(r"\bremaining\b", normalize_message_fn(message)):
                stored_products = [
                    {
                        "product_id": item.get("product_id"),
                        "product_title": item.get("product_title"),
                        "issue_count": item.get("issue_count"),
                        "audit": item.get("audit") or item.get("audit_row") or {},
                        "suggestions": item.get("suggestions") or {},
                    }
                    for item in selected_candidates
                ]
                reply = (
                    f"Here are the {len(stored_products)} remaining products from "
                    "your saved selection:\n"
                    + "\n".join(
                        f"{index + 1}. {item['product_title']} "
                        f"({item['product_id']})"
                        for index, item in enumerate(stored_products)
                    )
                )
                save_message_fn(
                    str((latest_context_task or {}).get("_id")),
                    "merchant",
                    message,
                    conversation_id=conversation_id,
                )
                save_message_fn(
                    str((latest_context_task or {}).get("_id")),
                    "agent",
                    reply,
                    conversation_id=conversation_id,
                )
                return {
                    "task_id": str((latest_context_task or {}).get("_id")),
                    "conversation_id": conversation_id,
                    "status": "completed",
                    "result": {
                        "task_type": "catalog_suggestions",
                        "message": reply,
                        "product_suggestions": stored_products,
                        "selected_products": selected_candidates,
                        "shopify_updated": False,
                    },
                }
            plan["resolved_products"] = selected_candidates
            plan["selected_product_ids"] = [
                candidate["product_id"]
                for candidate in selected_candidates
            ]
            plan["scope"] = "selected_products"

    current_candidate_index = context_result.get("current_candidate_index")
    if explicit_product_match or explicit_product_id_in_message:
        candidate_reference, referenced_candidate = False, None
    else:
        candidate_reference, referenced_candidate = referenced_selected_candidate(
            message,
            context_candidates,
            current_candidate_index,
        )
    implicit_product_context = bool(
        not is_catalog_wide_request
        and intent == "product_request"
        and not plan.get("product_id")
        and not (plan.get("product_names") or [])
        and plan.get("task_type") != "compare_products"
        and plan.get("scope") != "all_products"
        and not explicit_product_match
        and not explicit_product_id_in_message
    )
    if implicit_product_context and not candidate_reference:
        if len(context_candidates) > 1:
            candidate_reference = True
            referenced_candidate = None
        elif len(context_candidates) == 1:
            candidate_reference = True
            referenced_candidate = context_candidates[0]

    if candidate_reference and not referenced_candidate:
        choices = "\n".join(
            f"{index + 1}. {candidate.get('product_title')}"
            for index, candidate in enumerate(context_candidates)
        )
        reply = (
            "I cannot tell which selected product you mean. Reply with the "
            "number or product title:\n"
            f"{choices}\n"
            "I will not substitute another product."
        )
        selection_plan = {
            "task_type": plan.get("task_type") or "inspect_product",
            "scope": "selected_products",
            "product_names": [],
            "selected_product_ids": [
                candidate.get("product_id")
                for candidate in context_candidates
                if candidate.get("product_id")
            ],
            "product_selection_action": plan.get("task_type") or "inspect_product",
        }
        selection_task_id = create_task_fn(
            message,
            selection_plan,
            conversation_id=conversation_id,
        )
        supersede_stale_research_task_fn(
            conversation_id,
            selection_task_id,
        )
        selection_result = {
            "task_type": "product_selection",
            "message": reply,
            "description_candidates": context_candidates,
            "shopify_updated": False,
        }
        update_task_fn(
            selection_task_id,
            "awaiting_product_selection",
            selection_result,
        )
        save_message_fn(
            selection_task_id,
            "merchant",
            message,
            conversation_id=conversation_id,
        )
        save_message_fn(
            selection_task_id,
            "agent",
            reply,
            conversation_id=conversation_id,
        )
        return {
            "task_id": selection_task_id,
            "conversation_id": conversation_id,
            "status": "awaiting_product_selection",
            "plan": selection_plan,
            "result": selection_result,
        }

    if candidate_reference:
        plan["product_id"] = str(referenced_candidate["product_id"])
        plan["scope"] = "specific_product"
        plan["context_product_title"] = referenced_candidate.get("product_title")

    explicit_context_reference = (
        not is_catalog_wide_request
        and (
            bool(re.search(
                r"\b(this product|that product|same product|selected product|first product|next product|it)\b",
                normalize_message_fn(message),
            ))
            or implicit_product_context
        )
    )
    if not is_catalog_wide_request and not plan.get("product_id") and explicit_context_reference:
        resolved_product_id = (
            context_result.get("current_product_id")
            or context_result.get("product_id")
            or context_product.get("product_id")
            or context_product.get("id")
            or context_plan.get("product_id")
            or (context_candidates[0].get("product_id") if context_candidates else None)
        )
        if resolved_product_id:
            plan["product_id"] = str(resolved_product_id)
            plan["scope"] = "specific_product"
            matching_candidate = next(
                (item for item in context_candidates
                 if str(item.get("product_id")) == str(resolved_product_id)),
                None,
            )
            if matching_candidate and matching_candidate.get("product_title"):
                plan["context_product_title"] = matching_candidate["product_title"]
            elif context_result.get("current_product_title"):
                plan["context_product_title"] = context_result["current_product_title"]
            elif context_product.get("title"):
                plan["context_product_title"] = context_product["title"]
            elif context_plan.get("context_product_title"):
                plan["context_product_title"] = context_plan["context_product_title"]
            elif context_candidates:
                plan["context_product_title"] = context_candidates[0].get("product_title")

    # The planner may already have supplied a product ID. Still replace a
    # generic planner label with the actual title from the selected list.
    if plan.get("product_id") and context_candidates:
        matching_candidate = next(
            (item for item in context_candidates
             if str(item.get("product_id")) == str(plan["product_id"])),
            None,
        )
        if matching_candidate and matching_candidate.get("product_title"):
            plan["context_product_title"] = matching_candidate["product_title"]

    # --------------------------------------------------
    # 4. Create task
    # --------------------------------------------------

    task_id = create_task_fn(
        message,
        plan,
        conversation_id=conversation_id,
    )

    # Preserve old task records while ensuring a fresh request is not blocked.
    supersede_stale_research_task_fn(conversation_id, task_id)

    save_message_fn(
        task_id,
        "merchant",
        message,
        conversation_id=conversation_id,
    )

    return await execute_planned_task(
        message,
        conversation_id,
        plan,
        task_id,
        update_task_fn=update_task_fn,
        audit_catalog_tool_fn=audit_catalog_tool_fn,
        prioritize_description_products_fn=prioritize_description_products_fn,
        extract_product_limit_fn=extract_product_limit_fn,
        inspect_product_tool_fn=inspect_product_tool_fn,
        get_suggestions_tool_fn=get_suggestions_tool_fn,
        save_message_fn=save_message_fn,
        create_shopify_facts_proposal_fn=create_shopify_facts_proposal_fn,
    )
