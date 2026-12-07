"""
Proposal executor module.

Responsibilities:
- Explicit merchant proposal approval and rejection execution.
- Store scoping and tenant isolation.
- Allowed-field whitelist enforcement before GraphQL mutation execution.
- Pre-mutation state recording (update_started / mutation_in_progress).
- Execution of Shopify update_product_fields mutation.
- Read-back verification and status transitions (verified / verification_failed / verification_required).
- Proposal rejection handling without mutating Shopify.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from bson import ObjectId
from bson.errors import InvalidId

from app.core.blocking import run_blocking

from app.agent.proposals.builder import APPROVABLE_PRODUCT_FIELDS
from app.repositories.shopify_connections import get_shopify_connection
from app.agent.proposals.verifier import (
    _compare_approved_fields,
    _flatten_approved_fields,
    _normalize_shopify_product_id,
    _proposal_matches_shopify_product,
    _resolve_proposal_store,
    _validate_proposal_action_context,
    invalidate_audit_cache_for_product,
    proposal_lifecycle_status,
    verify_proposal_update,
)


def _normalize_scopes(raw_scopes: Any) -> set[str]:
    if isinstance(raw_scopes, str):
        parts = raw_scopes.replace(",", " ").split()
        return {part.strip().lower() for part in parts if part.strip()}
    if isinstance(raw_scopes, (list, tuple, set)):
        return {str(item).strip().lower() for item in raw_scopes if str(item).strip()}
    return set()


def _determine_required_shopify_scopes(proposal: dict[str, Any]) -> list[str]:
    proposed_updates = proposal.get("proposed_updates") or {}
    if not isinstance(proposed_updates, dict) or not proposed_updates:
        return []

    required: list[str] = []
    has_product_or_variant_updates = any(
        k != "image_alt_text" and v is not None and v != []
        for k, v in proposed_updates.items()
    )
    if has_product_or_variant_updates:
        required.append("write_products")

    media_alt_updates = proposed_updates.get("image_alt_text")
    if isinstance(media_alt_updates, list) and media_alt_updates:
        required.append("write_files")

    return required


def _validate_shopify_scopes_for_proposal(
    proposal: dict[str, Any],
    application_id: str | None,
    shop_domain: str,
) -> None:
    required_scopes = _determine_required_shopify_scopes(proposal)
    if not required_scopes:
        return

    resolved_app_id = str(application_id or proposal.get("application_id") or "").strip()
    connection = get_shopify_connection(resolved_app_id, shop_domain)
    if not connection:
        raise ValueError(
            "Approval cannot proceed because no active Shopify connection was found for this store. "
            "Reauthorize the store and try again. No Shopify changes were submitted."
        )

    granted_scopes = _normalize_scopes(connection.get("scopes"))
    missing_scopes = [scope for scope in required_scopes if scope not in granted_scopes]
    if missing_scopes:
        missing_str = ", ".join(missing_scopes)
        raise ValueError(
            f"Approval cannot proceed because this store has not granted the required Shopify permission: "
            f"{missing_str}. Update the app permissions and reauthorize the store. No Shopify changes were submitted."
        )


def _variant_key(value: Any) -> str:
    raw = str(value or "").strip()
    return raw.rstrip("/").split("/")[-1]


def _weights_equal(left: Any, right: Any) -> bool:
    if left is None or right is None:
        return left is None and right is None
    if not isinstance(left, dict) or not isinstance(right, dict):
        return False
    if str(left.get("unit") or "").upper() != str(right.get("unit") or "").upper():
        return False
    try:
        return Decimal(str(left.get("value"))) == Decimal(str(right.get("value")))
    except (InvalidOperation, TypeError, ValueError):
        return False


def _variant_quality_stale_fields(
    product: dict[str, Any],
    updates: dict[str, Any],
) -> list[str]:
    variants_data = product.get("variants") or []
    if isinstance(variants_data, dict):
        variants = variants_data.get("nodes") or []
    elif isinstance(variants_data, list):
        variants = variants_data
    else:
        variants = []
    by_id = {
        _variant_key(variant.get("id")): variant
        for variant in variants
        if isinstance(variant, dict) and variant.get("id")
    }
    stale = []
    for field in ("sku", "weight"):
        for item in updates.get(field) or []:
            if not isinstance(item, dict):
                continue
            variant_id = _variant_key(item.get("variant_id"))
            variant = by_id.get(variant_id)
            before_key = "before_sku" if field == "sku" else "before_weight"
            if before_key not in item:
                continue
            if not variant:
                stale.append(field)
                continue
            if field == "sku":
                actual = str(variant.get("sku") or "").strip()
                before = str(item.get("before_sku") or "").strip()
                if actual != before:
                    stale.append(field)
            else:
                actual = (
                    ((variant.get("inventoryItem") or {}).get("measurement") or {})
                    .get("weight")
                )
                if not _weights_equal(actual, item.get("before_weight")):
                    stale.append(field)
    return sorted(set(stale))


async def _validate_proposed_sku_uniqueness(
    shopify_client: Any,
    updates: list[dict[str, Any]],
) -> None:
    find_by_sku = getattr(shopify_client, "find_variants_by_sku", None)
    if not callable(find_by_sku):
        raise ValueError(
            "The store's SKU uniqueness could not be checked. No Shopify update was sent."
        )
    proposed_candidates: dict[str, str] = {}
    for item in updates:
        if not isinstance(item, dict):
            raise ValueError("The saved SKU proposal is invalid. No Shopify update was sent.")
        candidate = str(item.get("after_sku") or "").strip()
        if not candidate:
            raise ValueError("The saved SKU proposal is empty. No Shopify update was sent.")
        candidate_key = candidate.casefold()
        intended_id = _variant_key(item.get("variant_id"))
        other_proposed_id = proposed_candidates.get(candidate_key)
        if other_proposed_id is not None and other_proposed_id != intended_id:
            raise ValueError(
                f"SKU '{candidate}' is assigned to multiple proposed variants. "
                "Refresh the proposal; no Shopify update was sent."
            )
        proposed_candidates[candidate_key] = intended_id
        matches = await find_by_sku(candidate)
        if any(
            isinstance(match, dict)
            and _variant_key(match.get("id")) != intended_id
            for match in matches
        ):
            raise ValueError(
                f"SKU '{candidate}' is now used by another variant. "
                "Refresh the proposal to generate a new suggestion; no Shopify update was sent."
            )


async def approve_description_proposal(
    proposal_id: str,
    *,
    shopify_client,
    proposal_collection,
    settings,
    task_id: str | None = None,
    product_id: str | None = None,
    proposal_version: int | None = None,
    approved_fields: dict | None = None,
    application_id: str | None = None,
    shop_domain: str | None = None,
    operation_id: str | None = None,
) -> dict[str, Any]:
    try:
        object_id = ObjectId(proposal_id)
    except (InvalidId, TypeError):
        raise ValueError("Invalid proposal ID.")

    resolved_store = _resolve_proposal_store(shop_domain, shopify_client, settings)
    proposal_filter = {
        "_id": object_id,
        "store": resolved_store,
    }
    if application_id:
        proposal_filter["application_id"] = application_id
    proposal = await run_blocking("executor_find_proposal", proposal_collection.find_one, proposal_filter, pool="bg", proposal_id=proposal_id, operation_id=operation_id, timeout=20.0)
    if not proposal:
        raise ValueError("Proposal not found.")
    _validate_proposal_action_context(
        proposal,
        proposal_id,
        task_id=task_id,
        product_id=product_id,
        proposal_version=proposal_version,
        approved_fields=approved_fields,
    )
    # Mock-generated previews are for local preview/download only.
    # Never allow these preview images to be uploaded to Shopify.
    generated_image = proposal.get("generated_image") or {}
    proposed_media = (proposal.get("proposed_updates") or {}).get("media") or {}

    is_mock_generated_image = (
        generated_image.get("mock_mode") is True
        or str(generated_image.get("engine") or "").casefold().startswith("mock")
        or any(
            "/mock." in str(url or "").casefold()
            for url in (
                generated_image.get("static_url"),
                proposed_media.get("url"),
            )
        )
    )

    if is_mock_generated_image:
        raise ValueError(
            "Mock-generated preview images cannot be uploaded to Shopify."
        )

    # Return the saved result when this proposal is already verified.
    # Do not send another Shopify mutation.
    if (
        proposal.get("approval_status") == "approved"
        and proposal_lifecycle_status(proposal) == "verified"
    ):
        return {
            "message": "This proposal was already approved and verified.",
            "approval_status": "approved",
            "lifecycle_status": "verified",
            "verified": True,
            "idempotent": True,
            "product": proposal.get("updated_product"),
            "field_results": proposal.get("field_results", {}),
        }

    proposal_status = proposal.get("approval_status")
    lifecycle_status = proposal_lifecycle_status(proposal)
    if proposal_status in {"rejected", "declined"} or lifecycle_status in {"rejected", "declined"}:
        raise ValueError("This proposal has already been rejected and cannot be approved.")

    import logging as _logging
    import time as _time
    _timing_log = _logging.getLogger("timing")
    _op_log_id = operation_id or "n/a"

    async def _run_timed_step(step_name: str, coro, timeout_sec: float = 35.0):
        _t0 = _time.perf_counter()
        _timing_log.warning(
            "[TIMING] executor step_start step=%s proposal_id=%s operation_id=%s",
            step_name,
            proposal_id,
            _op_log_id,
        )
        try:
            res = await asyncio.wait_for(coro, timeout=timeout_sec)
            _timing_log.warning(
                "[TIMING] executor step_end step=%s status=ok duration_ms=%.1f proposal_id=%s operation_id=%s",
                step_name,
                (_time.perf_counter() - _t0) * 1000.0,
                proposal_id,
                _op_log_id,
            )
            return res
        except asyncio.TimeoutError:
            _timing_log.warning(
                "[TIMING] executor step_end step=%s status=timeout duration_ms=%.1f proposal_id=%s operation_id=%s",
                step_name,
                (_time.perf_counter() - _t0) * 1000.0,
                proposal_id,
                _op_log_id,
            )
            raise
        except Exception as _step_exc:
            _timing_log.warning(
                "[TIMING] executor step_end step=%s status=error duration_ms=%.1f proposal_id=%s operation_id=%s err=%s",
                step_name,
                (_time.perf_counter() - _t0) * 1000.0,
                proposal_id,
                _op_log_id,
                _step_exc,
            )
            raise

    await _run_timed_step(
        "scope_validation",
        run_blocking("executor_validate_scopes", _validate_shopify_scopes_for_proposal, proposal, application_id, resolved_store, pool="bg", proposal_id=proposal_id, operation_id=operation_id, timeout=20.0),
        timeout_sec=20.0,
    )

    claimed_from_status = proposal_status
    claimed_from_lifecycle = lifecycle_status
    if proposal_status == "pending" and lifecycle_status not in {"pending", "stale"}:
        raise ValueError(
            "Proposal lifecycle state conflicts with its pending status. "
            "Refresh the saved proposal before acting."
        )

    proposed_updates = proposal.get("proposed_updates") or {}
    product_id = proposal.get("product_id")
    approved_values = _flatten_approved_fields(proposed_updates)

    if proposal_status in {"pending", "stale"}:
        claim_filter = {
            **proposal_filter,
            "approval_status": proposal_status,
            "product_id": product_id,
            "proposed_updates": proposed_updates,
        }
        if "lifecycle_status" in proposal and proposal["lifecycle_status"] in {"pending", "stale"}:
            claim_filter["lifecycle_status"] = proposal["lifecycle_status"]
    elif proposal_status == "approved" and lifecycle_status == "approved":
        already_started_or_applied = any(
            proposal.get(key) is not None
            for key in (
                "shopify_update_started_at",
                "mutation_result",
                "mutation_response",
                "mutation_user_errors",
                "mutation_graphql_errors",
                "mutation_error",
                "mutation_errors",
                "mutation_completed_at",
                "mutation_fields",
                "approval_snapshot",
                "verification_result",
                "verification_error",
                "verification_required_at",
                "verified_at",
                "observed_product",
                "field_results",
            )
        )
        if (
            proposal.get("approved_product_id") != product_id
            or proposal.get("approved_fields") != approved_values
            or already_started_or_applied
        ):
            raise ValueError(
                "The saved proposal is not an approved, unapplied proposal. "
                "No Shopify mutation was sent."
            )
        claim_filter = {
            **proposal_filter,
            "approval_status": "approved",
            "lifecycle_status": "approved",
            "product_id": product_id,
            "proposed_updates": proposed_updates,
            "approved_product_id": product_id,
            "approved_fields": approved_values,
        }
    else:
        raise ValueError(
            f"Proposal cannot be approved from status '{lifecycle_status}'. "
            "No Shopify mutation was sent."
        )

    if "proposal_version" in proposal:
        claim_filter["proposal_version"] = proposal["proposal_version"]

    claim = await run_blocking(
        "executor_claim_proposal",
        proposal_collection.update_one,
        claim_filter,
        {
            "$set": {
                "approval_status": "approving",
                "lifecycle_status": "approved",
                "approval_started_at": datetime.now(timezone.utc),
                "approved_at": datetime.now(timezone.utc),
                "approved_product_id": proposal.get("product_id"),
                "approved_fields": _flatten_approved_fields(
                    proposal.get("proposed_updates") or {}
                ),
            }
        },
        pool="bg",
        proposal_id=proposal_id,
        operation_id=operation_id,
        timeout=20.0,
    )

    if claim.modified_count != 1:
        existing = await run_blocking("executor_find_existing_proposal", proposal_collection.find_one, proposal_filter, pool="bg", proposal_id=proposal_id, operation_id=operation_id, timeout=20.0)
        if not existing:
            raise ValueError("Proposal not found.")
        existing_status = existing.get("approval_status")
        if (
            existing_status == "approved"
            and (
                existing.get("lifecycle_status") == "verified"
                or existing.get("verification_result") == "matched"
            )
        ):
            return {
                "message": "This proposal was already approved and verified.",
                "approval_status": "approved",
                "lifecycle_status": "verified",
                "verified": True,
                "idempotent": True,
                "product": existing.get("updated_product"),
                "field_results": existing.get("field_results", {}),
            }
        if existing_status in {
            "verification_required",
            "verification_failed",
        }:
            raise ValueError(
                f"Proposal is {existing.get('lifecycle_status') or existing_status}; "
                "use read-only verification if required. "
                "No Shopify mutation was sent."
            )
        if existing_status == "update_started":
            raise ValueError(
                "The Shopify mutation has started but its outcome is not "
                "recorded yet. Do not approve again; use the verification "
                "endpoint to perform a read-only reconciliation."
            )
        if existing_status == "approving":
            raise ValueError(
                "Proposal approval is already in progress. "
                "Wait for it to finish; do not submit another approval."
            )
        raise ValueError(
            f"Proposal cannot be approved from status "
            f"'{existing_status}'."
        )

    update_started = False
    mutation_result = None

    try:
        proposal = await run_blocking("executor_reload_proposal", proposal_collection.find_one, proposal_filter, pool="bg", proposal_id=proposal_id, operation_id=operation_id, timeout=20.0)
        if not proposal:
            raise ValueError("Proposal not found.")

        product_id = proposal.get("product_id")
        proposed_updates = proposal.get("proposed_updates") or {}
        original_values = proposal.get("current_values") or {}

        if not product_id:
            raise ValueError(
                "The saved proposal has no product ID. "
                "No Shopify mutation was sent."
            )

        if not isinstance(proposed_updates, dict) or not proposed_updates:
            raise ValueError(
                "The saved proposal has no valid approved fields. "
                "No Shopify mutation was sent."
            )

        invalid_fields = set(proposed_updates) - APPROVABLE_PRODUCT_FIELDS
        if invalid_fields:
            raise ValueError(
                "Proposal contains fields that cannot be changed: "
                + ", ".join(sorted(invalid_fields))
            )

        seo_updates = proposed_updates.get("seo")
        if seo_updates is not None and (
            not isinstance(seo_updates, dict)
            or set(seo_updates) - {"title", "description"}
        ):
            raise ValueError("Proposal contains unsupported SEO fields.")

        current_product = await _run_timed_step(
            "pre_read",
            shopify_client.get_product_by_id(product_id),
            timeout_sec=35.0,
        )
        expected_product_gid = _normalize_shopify_product_id(
            shopify_client,
            product_id,
        )
        if current_product.get("id") != expected_product_gid:
            raise RuntimeError("Shopify product ID mismatch.")

        current_seo = current_product.get("seo") or {}
        current_values = {
            "title": current_product.get("title") or "",
            "descriptionHtml": current_product.get("descriptionHtml") or "",
            "productType": current_product.get("productType") or "",
            "tags": current_product.get("tags") or [],
            "seo_title": current_seo.get("title") or "",
            "seo_description": current_seo.get("description") or "",
        }
        variants_data = current_product.get("variants") or []
        if isinstance(variants_data, dict):
            live_variants = variants_data.get("nodes") or []
        elif isinstance(variants_data, list):
            live_variants = variants_data
        else:
            live_variants = []
        current_values["sku"] = [
            {
                "variant_id": _variant_key(variant.get("id")),
                "variant_title": variant.get("title") or "",
                "sku": str(variant.get("sku") or "").strip(),
            }
            for variant in live_variants
            if isinstance(variant, dict)
        ]
        current_values["weight"] = [
            {
                "variant_id": _variant_key(variant.get("id")),
                "variant_title": variant.get("title") or "",
                "weight": (
                    ((variant.get("inventoryItem") or {}).get("measurement") or {})
                    .get("weight")
                ),
            }
            for variant in live_variants
            if isinstance(variant, dict)
        ]

        stale_fields = []
        for field in proposed_updates:
            if field == "seo":
                for seo_field in proposed_updates["seo"]:
                    original_key = (
                        "seo_title" if seo_field == "title"
                        else "seo_description"
                    )
                    orig_val = original_values.get(original_key)
                    curr_val = current_values.get(original_key)
                    proposed_seo_val = proposed_updates["seo"].get(seo_field)
                    if (
                        orig_val is not None
                        and orig_val != ""
                        and curr_val != orig_val
                        and curr_val != proposed_seo_val
                    ):
                        stale_fields.append(original_key)
            elif field in {"sku", "weight"}:
                continue
            elif field in current_values:
                original = original_values.get(field)
                current = current_values.get(field)
                if field == "tags":
                    original = sorted(str(x).casefold() for x in (original or []))
                    current = sorted(str(x).casefold() for x in (current or []))
                    proposed_tags = sorted(str(x).casefold() for x in (proposed_updates.get("tags") or []))
                    if original and current != original and current != proposed_tags:
                        stale_fields.append(field)
                else:
                    proposed_field_val = proposed_updates.get(field)
                    if (
                        original is not None
                        and original != ""
                        and current != original
                        and current != proposed_field_val
                    ):
                        stale_fields.append(field)

        stale_fields.extend(
            _variant_quality_stale_fields(current_product, proposed_updates)
        )
        proposed_media_items = proposed_updates.get("image_alt_text") or []
        live_media_nodes = (current_product.get("media") or {}).get("nodes") or []
        available_media_ids = {
            str(media.get("id") or "").strip()
            for media in live_media_nodes
            if isinstance(media, dict) and str(media.get("id") or "").strip().startswith("gid://shopify/MediaImage/")
        }
        media_id_by_url = {
            str((media.get("image") or {}).get("url") or "").strip(): str(media.get("id") or "").strip()
            for media in live_media_nodes
            if isinstance(media, dict)
            and str(media.get("id") or "").strip().startswith("gid://shopify/MediaImage/")
            and (media.get("image") or {}).get("url")
        }
        for item in proposed_media_items:
            if not isinstance(item, dict):
                raise ValueError("The saved image alt-text proposal is invalid.")
            media_id = str(item.get("media_id") or "").strip()
            if (not media_id or media_id not in available_media_ids) and item.get("image_url"):
                resolved_id = media_id_by_url.get(str(item.get("image_url") or "").strip(), "")
                if resolved_id:
                    item["media_id"] = resolved_id
                    media_id = resolved_id
            if not media_id or media_id not in available_media_ids:
                raise ValueError(
                    "The proposed image is no longer attached to this product. "
                    "Refresh the proposal; no Shopify update was sent."
                )
        if proposed_updates.get("sku") and not proposal.get("is_restoration"):
            await _validate_proposed_sku_uniqueness(
                shopify_client,
                proposed_updates.get("sku") or [],
            )

        if stale_fields:
            await run_blocking(
                "executor_mark_stale",
                proposal_collection.update_one,
                {
                    **proposal_filter,
                    "approval_status": "approving",
                },
                {
                    "$set": {
                        "approval_status": "stale",
                        "lifecycle_status": "stale",
                        "stale_fields": stale_fields,
                        "stale_detected_at": datetime.now(timezone.utc),
                    }
                },
                pool="bg",
                proposal_id=proposal_id,
                operation_id=operation_id,
                timeout=20.0,
            )
            raise ValueError(
                "Product fields changed after proposal creation: "
                + ", ".join(stale_fields)
                + ". The saved proposal was not applied."
            )

        # Persist this state BEFORE making the network mutation. If the
        # request times out, we must assume Shopify may have applied it.
        started_filter = {
            **proposal_filter,
            "approval_status": "approving",
            "product_id": product_id,
            "proposed_updates": proposed_updates,
        }
        if "proposal_version" in proposal:
            started_filter["proposal_version"] = proposal["proposal_version"]
        started = await _run_timed_step(
            "mongo_update_started",
            run_blocking(
                "executor_mongo_update_started",
                proposal_collection.update_one,
                started_filter,
                {
                    "$set": {
                        "approval_status": "update_started",
                        "lifecycle_status": "mutation_in_progress",
                        "verification_status": "pending",
                        "shopify_update_started_at": datetime.now(timezone.utc),
                        "proposal_version": proposal.get("proposal_version", 1),
                        "mutation_fields": sorted(proposed_updates),
                        "approved_product_id": product_id,
                        "approved_fields": _flatten_approved_fields(proposed_updates),
                        "approval_snapshot": {
                            "proposal_id": str(proposal_id),
                            "product_id": product_id,
                            "proposal_version": proposal.get("proposal_version", 1),
                            "fields": proposed_updates,
                        },
                    }
                },
                pool="bg",
                proposal_id=proposal_id,
                operation_id=operation_id,
                timeout=20.0,
            ),
            timeout_sec=20.0,
        )
        if started.modified_count != 1:
            raise RuntimeError(
                "Could not safely mark the proposal before Shopify update. "
                "No Shopify mutation was sent."
            )

        update_started = True

        media_alt_updates = proposed_updates.get("image_alt_text")
        price_updates = proposed_updates.get("price")
        sku_updates = proposed_updates.get("sku") or []
        weight_updates = proposed_updates.get("weight") or []
        product_field_updates = {
            k: v for k, v in proposed_updates.items()
            if k not in {"image_alt_text", "price", "sku", "weight"}
        }

        mutation_product = None
        mutation_response = None
        mutation_user_errors: list[Any] = []
        mutation_graphql_errors: list[Any] = []
        step_errors: dict[str, str] = {}
        raw_mutation_errors: list[str] = []

        if product_field_updates:
            try:
                mutation_result = await _run_timed_step(
                    "productUpdate",
                    shopify_client.update_product_fields(
                        product_id=product_id,
                        updates=product_field_updates,
                        return_response=True,
                    ),
                    timeout_sec=35.0,
                )
                mutation_product = mutation_result.get("product")
                mutation_response = mutation_result.get("response")
                mutation_user_errors.extend(mutation_result.get("user_errors") or [])
                mutation_graphql_errors.extend(mutation_result.get("graphql_errors") or [])
            except asyncio.TimeoutError as pu_timeout:
                raw_msg = str(pu_timeout).strip() or "step timeout: productUpdate"
                step_errors["productUpdate"] = (
                    f"productUpdate failed: {raw_msg}"
                    if str(pu_timeout).strip()
                    else "step timeout: productUpdate"
                )
                raw_mutation_errors.append(raw_msg)
            except Exception as pu_exc:
                raw_msg = str(pu_exc).strip() or type(pu_exc).__name__
                step_errors["productUpdate"] = f"productUpdate failed: {raw_msg}"
                raw_mutation_errors.append(raw_msg)

        if isinstance(media_alt_updates, list) and media_alt_updates:
            try:
                alt_result = await _run_timed_step(
                    "fileUpdate",
                    shopify_client.update_product_media_alt(
                        product_id=product_id,
                        media_updates=media_alt_updates,
                        return_response=True,
                    ),
                    timeout_sec=35.0,
                )
                if mutation_response is None:
                    mutation_response = alt_result.get("response")
                mutation_user_errors.extend(alt_result.get("user_errors") or [])
                mutation_graphql_errors.extend(alt_result.get("graphql_errors") or [])
            except asyncio.TimeoutError as fu_timeout:
                raw_msg = str(fu_timeout).strip() or "step timeout: fileUpdate"
                step_errors["fileUpdate"] = (
                    f"fileUpdate failed: {raw_msg}"
                    if str(fu_timeout).strip()
                    else "step timeout: fileUpdate"
                )
                raw_mutation_errors.append(raw_msg)
            except Exception as fu_exc:
                raw_msg = str(fu_exc).strip() or type(fu_exc).__name__
                step_errors["fileUpdate"] = f"fileUpdate failed: {raw_msg}"
                raw_mutation_errors.append(raw_msg)

        if price_updates:
            price_result = await shopify_client.update_product_variant_prices(
                product_id=product_id,
                price_updates=price_updates,
                return_response=True,
            )
            if mutation_response is None:
                mutation_response = price_result.get("response")
            mutation_user_errors.extend(price_result.get("user_errors") or [])
            mutation_graphql_errors.extend(price_result.get("graphql_errors") or [])

        quality_by_variant: dict[str, dict[str, Any]] = {}
        for item in sku_updates:
            if isinstance(item, dict):
                variant_id = str(item.get("variant_id") or "").strip()
                quality_by_variant.setdefault(variant_id, {"variant_id": variant_id})[
                    "after_sku"
                ] = item.get("after_sku")
        for item in weight_updates:
            if isinstance(item, dict):
                variant_id = str(item.get("variant_id") or "").strip()
                quality_item = quality_by_variant.setdefault(
                    variant_id, {"variant_id": variant_id}
                )
                quality_item["after_weight"] = item.get("after_weight")
                if item.get("allow_invalid_weight_restore"):
                    quality_item["allow_invalid_weight_restore"] = True
        if quality_by_variant:
            quality_result = await shopify_client.update_product_variant_quality(
                product_id=product_id,
                variant_updates=list(quality_by_variant.values()),
                return_response=True,
            )
            if mutation_response is None:
                mutation_response = quality_result.get("response")
            mutation_user_errors.extend(quality_result.get("user_errors") or [])
            mutation_graphql_errors.extend(quality_result.get("graphql_errors") or [])
        mutation_error = "; ".join(raw_mutation_errors) if raw_mutation_errors else None
        mutation_saved = await _run_timed_step(
            "mongo_mutation_saved",
            run_blocking(
                "executor_mongo_mutation_saved",
                proposal_collection.update_one,
                {
                    **proposal_filter,
                    "approval_status": "update_started",
                },
                {
                    "$set": {
                        "mutation_result": mutation_product,
                        "mutation_response": mutation_response,
                        "mutation_user_errors": mutation_user_errors,
                        "mutation_graphql_errors": mutation_graphql_errors,
                        "mutation_step_errors": step_errors,
                        "mutation_error": mutation_error,
                        "mutation_completed_at": datetime.now(timezone.utc),
                    }
                },
                pool="bg",
                proposal_id=proposal_id,
                operation_id=operation_id,
                timeout=20.0,
            ),
            timeout_sec=20.0,
        )
        if mutation_saved.modified_count != 1:
            raise RuntimeError(
                "Shopify returned a mutation response, but MongoDB could not "
                "persist it. The outcome will be reconciled without retrying."
            )

        # Never trust only the mutation response. Read the product again.
        saved_product = await _run_timed_step(
            "final_verify_read",
            shopify_client.get_product_by_id(product_id),
            timeout_sec=35.0,
        )
        if saved_product.get("id") != expected_product_gid:
            raise RuntimeError(
                "Shopify read-back did not return the exact proposal product."
            )
        matches, mismatch_reason = _proposal_matches_shopify_product(
            saved_product,
            proposed_updates,
        )
        if step_errors:
            matches = False
            mismatch_reason = "; ".join(step_errors.values())
        if mutation_user_errors or mutation_graphql_errors:
            matches = False
            mismatch_reason = (
                "Shopify reported mutation errors: "
                f"userErrors={mutation_user_errors}; GraphQL errors={mutation_graphql_errors}"
            )

        if not matches and ("media" in proposed_updates or "image_alt_text" in proposed_updates) and "fileUpdate" not in step_errors:
            for _retry_idx in range(1, 4):
                await asyncio.sleep(1.0)
                saved_product = await _run_timed_step(
                    f"read_back_retry_{_retry_idx}",
                    shopify_client.get_product_by_id(product_id),
                    timeout_sec=35.0,
                )
                matches, mismatch_reason = _proposal_matches_shopify_product(
                    saved_product,
                    proposed_updates,
                )
                if step_errors:
                    matches = False
                    mismatch_reason = "; ".join(step_errors.values())
                if matches and not mutation_user_errors and not mutation_graphql_errors:
                    break
                if mutation_user_errors or mutation_graphql_errors:
                    matches = False

        def _build_per_field_status(comp_map: dict[str, Any]) -> dict[str, dict[str, Any]]:
            _pfr_t0 = _time.perf_counter()
            per_field: dict[str, dict[str, Any]] = {}
            for f_key, comp in (comp_map or {}).items():
                st = str((comp or {}).get("status") or "").lower()
                mapped_status = "applied" if st == "successful" else ("skipped" if st == "skipped" else "failed")
                reason_val = (comp or {}).get("error")
                if mapped_status == "failed":
                    if f_key == "image_alt_text" and "fileUpdate" in step_errors:
                        reason_val = step_errors["fileUpdate"]
                    elif f_key != "image_alt_text" and "productUpdate" in step_errors:
                        reason_val = step_errors["productUpdate"]
                    elif not reason_val:
                        reason_val = mismatch_reason or "Shopify read-back did not match approved value."
                per_field[f_key] = {
                    "status": mapped_status,
                    "reason": reason_val,
                    "userErrors": mutation_user_errors if mapped_status == "failed" else [],
                }
            _timing_log.warning(
                "[TIMING] executor step_end step=per_field_results status=ok duration_ms=%.1f proposal_id=%s operation_id=%s",
                (_time.perf_counter() - _pfr_t0) * 1000.0,
                proposal_id,
                _op_log_id,
            )
            return per_field

        if not matches:
            comparisons = _compare_approved_fields(saved_product, proposed_updates)
            per_field_results = _build_per_field_status(comparisons)
            failure_saved = await run_blocking(
                "executor_mongo_failure_save",
                proposal_collection.update_one,
                {
                    **proposal_filter,
                    "approval_status": "update_started",
                },
                {
                    "$set": {
                        "approval_status": "verification_failed",
                        "lifecycle_status": "verification_failed",
                        "verification_status": "failed",
                        "verification_error": mismatch_reason,
                        "mutation_error": mutation_error,
                        "observed_product": saved_product,
                        "verified_at": datetime.now(timezone.utc),
                        "verification_result": "mismatch",
                        "mutation_user_errors": mutation_user_errors,
                        "mutation_graphql_errors": mutation_graphql_errors,
                        "field_results": comparisons,
                        "per_field_results": per_field_results,
                    }
                },
                pool="bg",
                proposal_id=proposal_id,
                operation_id=operation_id,
                timeout=20.0,
            )
            if failure_saved.modified_count != 1:
                raise RuntimeError(
                    "Shopify read-back found field mismatches, but MongoDB "
                    "could not persist the verification result."
                )
            return {
                "message": (
                    "Shopify mutation completed, but read-back verification "
                    f"failed: {mismatch_reason}"
                ),
                "approval_status": "verification_failed",
                "lifecycle_status": "verification_failed",
                "verified": False,
                "detail": mismatch_reason,
                "mutation_error": mutation_error,
                "product": saved_product,
                "field_results": comparisons,
                "per_field_results": per_field_results,
                "mutation_result": mutation_product,
                "mutation_response": mutation_response,
                "mutation_user_errors": mutation_user_errors,
                "mutation_graphql_errors": mutation_graphql_errors,
            }

        comparisons = _compare_approved_fields(saved_product, proposed_updates)
        per_field_results = _build_per_field_status(comparisons)
        saved = await _run_timed_step(
            "mongo_final_save",
            run_blocking(
                "executor_mongo_final_save",
                proposal_collection.update_one,
                {
                    **proposal_filter,
                    "approval_status": "update_started",
                },
                {
                    "$set": {
                        "approval_status": "approved",
                        "lifecycle_status": "verified",
                        "verification_status": "verified",
                        "updated_product": saved_product,
                        "verified_at": datetime.now(timezone.utc),
                        "verification_result": "matched",
                        "verification_status": "verified",
                        "field_results": comparisons,
                        "per_field_results": per_field_results,
                        "approved_at": datetime.now(timezone.utc),
                        "proposal_version": proposal.get("proposal_version", 1),
                        "mutation_result": mutation_product,
                        "mutation_response": mutation_response,
                        "mutation_user_errors": mutation_user_errors,
                        "mutation_graphql_errors": mutation_graphql_errors,
                    }
                },
                pool="bg",
                proposal_id=proposal_id,
                operation_id=operation_id,
                timeout=20.0,
            ),
            timeout_sec=20.0,
        )

        if saved.modified_count != 1:
            raise RuntimeError(
                "Shopify values were verified, but MongoDB could not save "
                "the approval status. Use the proposal verification endpoint; "
                "do not approve or update it again."
            )

        # Invalidate/refresh cached audit records so that recent updates reflect immediately
        await _run_timed_step(
            "audit_cache_invalidation",
            run_blocking("executor_invalidate_audit_cache", invalidate_audit_cache_for_product, saved_product, resolved_store, pool="bg", proposal_id=proposal_id, operation_id=operation_id, timeout=20.0),
            timeout_sec=20.0,
        )

        # Persist immutable Undo snapshot (or mark original snapshot restored if this is a restoration)
        undo_snapshot_id = proposal.get("undo_snapshot_id")
        try:
            from app.repositories.undo_snapshots import (
                create_undo_snapshot,
                mark_undo_restoration_result,
            )
            if proposal.get("is_restoration") and undo_snapshot_id:
                await _run_timed_step(
                    "undo_snapshot",
                    run_blocking(
                        "executor_mark_undo_restoration",
                        mark_undo_restoration_result,
                        str(undo_snapshot_id),
                        restoration_proposal_id=str(proposal_id),
                        status="restored_and_verified",
                        shop_domain=resolved_store,
                        application_id=application_id,
                        pool="bg",
                        proposal_id=proposal_id,
                        operation_id=operation_id,
                        timeout=20.0,
                    ),
                    timeout_sec=20.0,
                )
            elif not proposal.get("is_restoration"):
                snap = await _run_timed_step(
                    "undo_snapshot",
                    run_blocking(
                        "executor_create_undo_snapshot",
                        lambda: create_undo_snapshot(
                            shop_domain=resolved_store,
                            application_id=application_id,
                            product_id=str(product_id),
                            product_title=saved_product.get("title") or proposal.get("product_title") or "",
                            product_handle=saved_product.get("handle") or "",
                            original_values=current_values,
                            proposed_values=proposed_updates,
                            applied_values=proposed_updates,
                            proposal_id=str(proposal_id),
                            approval_reference=str(proposal_id),
                            verification_status="verified",
                        ),
                        pool="bg",
                        proposal_id=proposal_id,
                        operation_id=operation_id,
                        timeout=20.0,
                    ),
                    timeout_sec=20.0,
                )
                undo_snapshot_id = snap.get("snapshot_id")
                if undo_snapshot_id:
                    await _run_timed_step(
                        "mongo_undo_link",
                        run_blocking(
                            "executor_mongo_undo_link",
                            proposal_collection.update_one,
                            proposal_filter,
                            {"$set": {"undo_snapshot_id": undo_snapshot_id}},
                            pool="bg",
                            proposal_id=proposal_id,
                            operation_id=operation_id,
                            timeout=20.0,
                        ),
                        timeout_sec=20.0,
                    )
        except Exception as undo_exc:
            import logging
            logging.getLogger(__name__).warning(
                "Could not persist Undo snapshot for proposal %s: %s",
                proposal_id,
                undo_exc,
            )

        message = "Approved product fields updated and verified in Shopify."
        if mutation_user_errors or mutation_graphql_errors:
            message += (
                " Shopify also returned mutation errors; they were saved, "
                "and fresh read-back confirms every approved field."
            )
        return {
            "message": message,
            "approval_status": "approved",
            "lifecycle_status": "verified",
            "verified": True,
            "updated_fields": list(proposed_updates.keys()),
            "product": saved_product,
            "verified_product": saved_product,
            "field_results": comparisons,
            "per_field_results": per_field_results,
            "undo_snapshot_id": undo_snapshot_id,
            "is_restoration": bool(proposal.get("is_restoration")),
            "restoration_status": "restored_and_verified" if proposal.get("is_restoration") else "available_to_undo",
            "mutation_response": mutation_response,
            "mutation_user_errors": mutation_user_errors,
            "mutation_graphql_errors": mutation_graphql_errors,
            "field_results": _compare_approved_fields(
                saved_product,
                proposed_updates,
            ),
        }

    except Exception as exc:
        if update_started:
            # An exception after mutation begins has an uncertain outcome.
            # Do not reset to pending. A read-only reconciliation is required.
            await asyncio.to_thread(
                proposal_collection.update_one,
                {
                    **proposal_filter,
                    "approval_status": "update_started",
                },
                {
                    "$set": {
                        "approval_status": "verification_required",
                        "lifecycle_status": "verification_required",
                        "verification_error": str(exc),
                        "verification_required_at": datetime.now(timezone.utc),
                        "mutation_error": str(exc),
                        "mutation_errors": getattr(exc, "user_errors", None),
                        "mutation_response": getattr(
                            exc,
                            "mutation_response",
                            None,
                        ),
                    }
                },
            )
            reconciliation = await verify_proposal_update(
                proposal_id,
                shopify_client=shopify_client,
                shop_domain=resolved_store,
                application_id=application_id,
                proposal_collection=proposal_collection,
                settings=settings,
            )
            reconciliation["mutation_error"] = str(exc)
            if reconciliation.get("verified") is True:
                reconciliation["message"] = (
                    "Shopify reported a mutation error, but read-back confirms "
                    "all approved fields are present. The proposal is verified."
                )
            else:
                reconciliation["message"] = (
                    "Shopify mutation outcome was reconciled without retrying. "
                    f"{reconciliation.get('message', str(exc))}"
                )
            return reconciliation
        else:
            # Only failures known to have occurred before the mutation
            # can safely return to pending. Stale proposals remain stale.
            proposal_collection.update_one(
                {
                    **proposal_filter,
                    "approval_status": "approving",
                },
                {
                    "$set": {
                        "approval_status": claimed_from_status,
                        "lifecycle_status": claimed_from_lifecycle,
                    },
                    "$unset": {
                        "approval_started_at": "",
                    },
                },
            )
        raise


def reject_description_proposal(
    proposal_id: str,
    *,
    proposal_collection,
    settings,
    task_id: str | None = None,
    product_id: str | None = None,
    proposal_version: int | None = None,
    approved_fields: dict | None = None,
    application_id: str | None = None,
    shop_domain: str | None = None,
) -> dict[str, Any]:
    try:
        object_id = ObjectId(proposal_id)
    except (InvalidId, TypeError):
        raise ValueError("Invalid proposal ID.")

    resolved_store = _resolve_proposal_store(shop_domain, None, settings)
    proposal_filter = {
        "_id": object_id,
        "store": resolved_store,
    }
    if application_id:
        proposal_filter["application_id"] = application_id
    proposal = proposal_collection.find_one(proposal_filter)
    if not proposal:
        raise ValueError("Proposal not found.")
    _validate_proposal_action_context(
        proposal,
        proposal_id,
        task_id=task_id,
        product_id=product_id,
        proposal_version=proposal_version,
        approved_fields=approved_fields,
    )
    if (
        proposal.get("approval_status") != "pending"
        or proposal_lifecycle_status(proposal) != "pending"
    ):
        raise ValueError(
            "Pending proposal not found. It may already be processed."
        )
    reject_filter = {
        **proposal_filter,
        "approval_status": "pending",
        "product_id": proposal.get("product_id"),
        "proposed_updates": proposal.get("proposed_updates"),
    }
    if "lifecycle_status" in proposal:
        reject_filter["lifecycle_status"] = "pending"
    if "proposal_version" in proposal:
        reject_filter["proposal_version"] = proposal["proposal_version"]
    result = proposal_collection.update_one(
        reject_filter,
        {
            "$set": {
                "approval_status": "rejected",
                "lifecycle_status": "rejected",
                "rejected_at": datetime.now(timezone.utc),
            }
        },
    )

    if result.modified_count != 1:
        raise ValueError(
            "Pending proposal not found. It may already be processed."
        )

    return {
        "message": "Description proposal rejected.",
        "approval_status": "rejected",
    }
