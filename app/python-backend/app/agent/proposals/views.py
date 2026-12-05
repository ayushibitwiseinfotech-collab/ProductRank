"""
Proposal views module.

Responsibilities:
- Proposal status checking against live Shopify products (get_proposal_status).
- Proposal record retrieval with lifecycle states and field results (get_proposal_record).
- Proposal details retrieval with product ambiguity handling (get_proposal_details).
"""

from __future__ import annotations

from typing import Any

from bson import ObjectId
from bson.errors import InvalidId

from app.agent.proposals.verifier import proposal_lifecycle_status
from app.core.config import settings
from app.schemas.shopify_connection import normalize_shop_domain
from app.shopify.access import shopify_client as default_shopify_client


def _get_default_collection():
    from app.db.mongodb import proposal_collection
    return proposal_collection


def _resolve_client_and_store(client_arg=None, shop_domain=None):
    client = client_arg if client_arg is not None else default_shopify_client
    if shop_domain:
        try:
            store = normalize_shop_domain(shop_domain)
        except ValueError:
            store = str(shop_domain).strip().lower()
    else:
        store = getattr(client, "shop_domain", None) or settings.SHOPIFY_STORE_DOMAIN
    return client, store


async def get_proposal_status(
    proposal_id: str,
    *,
    shopify_client=None,
    shop_domain: str | None = None,
    application_id: str | None = None,
    proposal_collection=None,
) -> dict[str, Any]:
    """Read the persisted proposal decision and compare it with live Shopify."""
    try:
        object_id = ObjectId(proposal_id)
    except (InvalidId, TypeError) as exc:
        raise ValueError("Invalid saved proposal ID.") from exc

    client, store = _resolve_client_and_store(shopify_client, shop_domain)
    collection = proposal_collection if proposal_collection is not None else _get_default_collection()

    query: dict[str, Any] = {
        "_id": object_id,
        "store": store,
    }
    if application_id is not None:
        query["application_id"] = str(application_id).strip()

    proposal = collection.find_one(query)
    if not proposal:
        raise ValueError("Saved proposal not found.")

    product_id = proposal.get("product_id")
    if not product_id:
        raise ValueError("Saved proposal has no Shopify product ID.")
    product = await client.get_product_by_id(product_id)
    expected_product_id = client.normalize_product_id(product_id)
    if product.get("id") != expected_product_id:
        raise RuntimeError("Shopify returned a different product for this proposal.")

    original_values = proposal.get("current_values") or {}
    proposed_updates = proposal.get("proposed_updates") or {}
    field_comparisons = {}
    baseline_complete = True
    for field, expected in proposed_updates.items():
        if field == "seo" and isinstance(expected, dict):
            entries = [
                (
                    f"seo.{seo_field}",
                    expected_value,
                    "seo_" + seo_field,
                    (product.get("seo") or {}).get(seo_field),
                )
                for seo_field, expected_value in expected.items()
            ]
        else:
            entries = [
                (
                    field,
                    expected,
                    field,
                    product.get(field),
                )
            ]

        for label, expected_value, baseline_key, actual_value in entries:
            if baseline_key not in original_values:
                baseline_complete = False
                field_comparisons[label] = {
                    "baseline_available": False,
                    "expected": expected_value,
                    "actual": actual_value,
                    "matches_proposal": actual_value == expected_value,
                }
                continue
            original_value = original_values.get(baseline_key)
            actual_comparable = actual_value if actual_value is not None else ""
            original_comparable = original_value if original_value is not None else ""
            expected_comparable = expected_value if expected_value is not None else ""
            if label == "tags":
                actual_comparable = sorted(
                    str(item).strip().casefold()
                    for item in (actual_value or [])
                )
                original_comparable = sorted(
                    str(item).strip().casefold()
                    for item in (original_value or [])
                )
                expected_comparable = sorted(
                    str(item).strip().casefold()
                    for item in (expected_value or [])
                )
            field_comparisons[label] = {
                "baseline_available": True,
                "unchanged_from_proposal_baseline": (
                    actual_comparable == original_comparable
                ),
                "matches_proposal": actual_comparable == expected_comparable,
                "original": original_value,
                "proposed": expected_value,
                "actual": actual_value,
            }

    mutation_history = {
        "mutation_started_at": proposal.get("shopify_update_started_at"),
        "mutation_fields": proposal.get("mutation_fields"),
        "approved_at": proposal.get("approved_at"),
        "verified_at": proposal.get("verified_at"),
        "verification_result": proposal.get("verification_result"),
        "rejected_at": proposal.get("rejected_at"),
        "mutation_attempted": bool(
            proposal.get("shopify_update_started_at")
            or proposal.get("mutation_fields")
            or proposal.get("approved_at")
        ),
    }
    no_changes_confirmed = (
        proposal.get("approval_status") == "rejected"
        and not mutation_history["mutation_attempted"]
        and baseline_complete
        and bool(field_comparisons)
        and all(
            field.get("unchanged_from_proposal_baseline") is True
            for field in field_comparisons.values()
        )
    )
    verified_applied = (
        proposal.get("approval_status") == "approved"
        and proposal.get("verification_result") == "matched"
        and bool(field_comparisons)
        and all(
            field.get("matches_proposal") is True
            for field in field_comparisons.values()
        )
    )
    saved_status = proposal.get("approval_status", "unknown")
    if saved_status == "verification_failed":
        proposal_status = "verification_failed"
    elif verified_applied:
        proposal_status = "applied"
    else:
        proposal_status = saved_status

    shopify_changes_applied = (
        False if no_changes_confirmed
        else True if verified_applied
        else None
    )
    title = proposal.get("product_title") or product.get("title") or "This product"
    if no_changes_confirmed:
        message = (
            f"The {title} proposal was rejected. "
            "No Shopify changes were applied."
        )
    elif proposal.get("approval_status") == "rejected":
        message = (
            f"The {title} proposal is recorded as rejected, but its saved "
            "mutation history or current Shopify values do not confirm that "
            "the product remained unchanged."
        )
    elif proposal_status == "verification_failed":
        message = (
            f"The {title} proposal has status 'verification_failed'. "
            "Shopify read-back did not confirm the approved values; see the "
            "field comparison and verification history."
        )
    elif proposal_status == "applied":
        message = (
            f"The {title} proposal was approved and its changes are applied. "
            "A fresh Shopify read confirmed the approved values."
        )
    elif mutation_history["mutation_attempted"]:
        message = (
            f"The {title} proposal status is '{proposal.get('approval_status')}'. "
            "A Shopify mutation is recorded; see the live field comparison "
            "and verification history before concluding whether it was applied."
        )
    else:
        message = (
            f"The {title} proposal status is '{proposal.get('approval_status')}'. "
            "No Shopify mutation is recorded for this proposal."
        )

    return {
        "proposal_id": str(proposal["_id"]),
        "product_id": product_id,
        "product_title": title,
        "approval_status": proposal.get("approval_status", "unknown"),
        "proposal_status": proposal_status,
        "message": message,
        "mutation_history": mutation_history,
        "field_comparisons": field_comparisons,
        "no_changes_confirmed": no_changes_confirmed,
        "shopify_changes_applied": shopify_changes_applied,
        "shopify_product": product,
    }


def get_proposal_record(
    proposal_id: str,
    *,
    shop_domain: str | None = None,
    application_id: str | None = None,
    proposal_collection=None,
) -> dict[str, Any]:
    """Return the persisted proposal lifecycle enforcing (application_id, store) scoping."""
    try:
        object_id = ObjectId(proposal_id)
    except (InvalidId, TypeError) as exc:
        raise ValueError("Invalid saved proposal ID.") from exc

    _, store = _resolve_client_and_store(shop_domain=shop_domain)
    collection = proposal_collection if proposal_collection is not None else _get_default_collection()
    query: dict[str, Any] = {
        "_id": object_id,
        "store": store,
    }
    if application_id is not None:
        query["application_id"] = str(application_id).strip()

    proposal = collection.find_one(query)
    if not proposal:
        raise ValueError("Saved proposal not found.")

    return {
        "proposal_id": str(proposal["_id"]),
        "task_id": proposal.get("task_id"),
        "conversation_id": proposal.get("conversation_id"),
        "product_id": proposal.get("product_id"),
        "product_title": proposal.get("product_title"),
        "approval_status": proposal.get("approval_status", "unknown"),
        "lifecycle_status": proposal_lifecycle_status(proposal),
        "proposal_version": proposal.get("proposal_version", 1),
        "current_values": proposal.get("current_values") or {},
        "proposed_updates": proposal.get("proposed_updates") or {},
        "before_and_after": proposal.get("before_and_after") or {},
        "improvement_type": proposal.get("improvement_type"),
        "target_fields": proposal.get("target_fields") or [],
        "approved_fields": proposal.get("approved_fields") or {},
        "field_reasons": proposal.get("field_reasons") or {},
        "explanations": proposal.get("explanations") or [],
        "evidence": proposal.get("evidence") or {},
        "verification_result": proposal.get("verification_result"),
        "verification_error": proposal.get("verification_error"),
        "field_results": proposal.get("field_results") or {},
        "mutation_fields": proposal.get("mutation_fields") or [],
        "mutation_result": proposal.get("mutation_result"),
        "mutation_error": proposal.get("mutation_error"),
        "mutation_errors": proposal.get("mutation_errors") or [],
        "updated_product": proposal.get("updated_product"),
        "observed_product": proposal.get("observed_product"),
        "approved_at": proposal.get("approved_at"),
        "verified_at": proposal.get("verified_at"),
        "shopify_update_started_at": proposal.get("shopify_update_started_at"),
        "preview_url": proposal.get("preview_url"),
        "generated_image": proposal.get("generated_image"),
        "thumbnail_url": proposal.get("thumbnail_url") or (proposal.get("proposed_updates") or {}).get("media", {}).get("thumbnail_url"),
    }


def get_proposal_details(
    proposal_ids: list[str] | str,
    *,
    product_id: str | None = None,
    prefer_rejected: bool = False,
    shop_domain: str | None = None,
    application_id: str | None = None,
    proposal_collection=None,
) -> dict[str, Any]:
    """Return saved proposal content, selecting from conversation-linked IDs and store."""
    if isinstance(proposal_ids, str):
        proposal_ids = [proposal_ids]

    object_ids = []
    seen = set()
    for proposal_id in proposal_ids:
        try:
            object_id = ObjectId(str(proposal_id))
        except (InvalidId, TypeError):
            continue
        if object_id not in seen:
            seen.add(object_id)
            object_ids.append(object_id)
    if not object_ids:
        return {
            "proposal": None,
            "message": "No saved proposal record was found for this conversation.",
            "ambiguous": False,
        }

    _, store = _resolve_client_and_store(shop_domain=shop_domain)
    collection = proposal_collection if proposal_collection is not None else _get_default_collection()
    query: dict[str, Any] = {
        "_id": {"$in": object_ids},
        "store": store,
    }
    if application_id is not None:
        query["application_id"] = str(application_id).strip()
    if product_id:
        query["product_id"] = product_id

    proposals = list(collection.find(query))
    if not proposals:
        return {
            "proposal": None,
            "message": (
                "I could not retrieve a saved proposal for that product "
                "from this conversation."
            ),
            "ambiguous": False,
        }

    def recency(proposal):
        value = (
            proposal.get("updated_at")
            or proposal.get("rejected_at")
            or proposal.get("created_at")
        )
        return value.isoformat() if hasattr(value, "isoformat") else str(value or "")

    proposals.sort(key=recency, reverse=True)
    if prefer_rejected:
        rejected = [
            proposal for proposal in proposals
            if proposal.get("approval_status") == "rejected"
        ]
        if rejected:
            proposals = rejected
    if len(proposals) > 1 and not product_id:
        product_ids = {
            proposal.get("product_id")
            for proposal in proposals
        }
        if len(product_ids) > 1:
            return {
                "proposal": None,
                "message": (
                    "I found proposals for multiple products. Please specify "
                    "the product title so I can show the correct proposal."
                ),
                "ambiguous": True,
            }

    proposal = proposals[0]
    return {
        "proposal": {
            "proposal_id": str(proposal["_id"]),
            "product_id": proposal.get("product_id"),
            "product_title": proposal.get("product_title"),
            "approval_status": proposal.get("approval_status", "unknown"),
            "proposal_version": proposal.get("proposal_version"),
            "current_values": proposal.get("current_values") or {},
            "proposed_updates": proposal.get("proposed_updates") or {},
            "before_and_after": proposal.get("before_and_after") or {},
            "improvement_type": proposal.get("improvement_type"),
            "target_fields": proposal.get("target_fields") or [],
            "field_reasons": proposal.get("field_reasons") or {},
            "explanations": proposal.get("explanations") or [],
            "evidence": proposal.get("evidence") or {},
            "created_at": proposal.get("created_at"),
            "rejected_at": proposal.get("rejected_at"),
            "approved_at": proposal.get("approved_at"),
            "verified_at": proposal.get("verified_at"),
            "verification_result": proposal.get("verification_result"),
            "mutation_fields": proposal.get("mutation_fields") or [],
            "shopify_update_started_at": proposal.get("shopify_update_started_at"),
        },
        "message": "",
        "ambiguous": False,
    }
