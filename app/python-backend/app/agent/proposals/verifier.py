"""
Proposal verifier module.

Responsibilities:
- Proposal validation, comparison, and pre-mutation verification.
- Read-back comparison of Shopify live fields against approved updates.
- Tag case-insensitive set comparisons.
- Read-only proposal update reconciliation (verify_proposal_update).
- Lifecycle status evaluation and action context validation.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import re
from typing import Any

from bson import ObjectId
from bson.errors import InvalidId

from app.schemas.shopify_connection import normalize_shop_domain


def _normalize_comparable_value(value: Any) -> Any:
    if value is None:
        return ""
    return value


def _normalize_description_whitespace(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def _variant_key(value: Any) -> str:
    return str(value or "").strip().rstrip("/").split("/")[-1]


def _weight_values_match(actual: Any, expected: Any) -> bool:
    if actual is None or expected is None:
        return actual is None and expected is None
    if not isinstance(actual, dict) or not isinstance(expected, dict):
        return False
    if str(actual.get("unit") or "").upper() != str(expected.get("unit") or "").upper():
        return False
    try:
        return Decimal(str(actual.get("value"))) == Decimal(str(expected.get("value")))
    except (InvalidOperation, TypeError, ValueError):
        return False


def invalidate_audit_cache_for_product(saved_product: dict, resolved_store: str) -> None:
    """Refresh/invalidate cached catalog audit records after a verified Shopify product update."""
    try:
        from app.agent.audit_summary import summarize_catalog_results
        from app.agent.auditor import audit_product
        from app.db.mongodb import audit_collection

        prod_id = saved_product.get("id")
        if not prod_id or audit_collection is None:
            return

        fresh_audit = audit_product(saved_product)
        now = datetime.now(timezone.utc)
        audit_collection.update_many(
            {
                "record_type": "catalog_audit",
                "store": resolved_store,
                "results.product_id": prod_id,
            },
            {
                "$set": {
                    "results.$[elem]": fresh_audit,
                    "stale": True,
                    "invalidated_at": now,
                    "updated_at": now,
                }
            },
            array_filters=[{"elem.product_id": prod_id}],
        )
        if hasattr(audit_collection, "find"):
            for doc in list(
                audit_collection.find(
                    {
                        "record_type": "catalog_audit",
                        "store": resolved_store,
                        "results.product_id": prod_id,
                    },
                    {"_id": 1, "results": 1},
                )
                .limit(5)
                .max_time_ms(20000)
            ):
                results_list = doc.get("results") or []
                if results_list:
                    summary = summarize_catalog_results(results_list)
                    audit_collection.update_one(
                        {
                            "_id": doc["_id"],
                            "record_type": "catalog_audit",
                        },
                        {
                            "$set": {
                                **summary,
                                "stale": False,
                                "updated_at": now,
                            }
                        },
                    )
        audit_collection.update_many(
            {
                "record_type": "catalog_audit",
                "store": resolved_store,
                "products.id": prod_id,
            },
            {
                "$set": {
                    "products.$[elem]": fresh_audit,
                    "stale": True,
                    "updated_at": now,
                }
            },
            array_filters=[{"elem.id": prod_id}],
        )
    except Exception:
        pass


def _normalize_shopify_product_id(shopify_client: Any, product_id: str) -> str:
    normalize = getattr(shopify_client, "normalize_product_id", None)
    return normalize(product_id) if callable(normalize) else product_id


def _compare_approved_fields(product: dict[str, Any], updates: dict[str, Any]) -> dict[str, Any]:
    """Return a read-back result for every field in the approved payload."""
    seo = product.get("seo")
    seo = seo if isinstance(seo, dict) else {}
    comparisons: dict[str, Any] = {}

    for field, expected in updates.items():
        if field == "seo":
            seo_updates = expected if isinstance(expected, dict) else {}
            for seo_field, expected_value in seo_updates.items():
                key = f"seo.{seo_field}"
                actual_value = seo.get(seo_field)
                matched = (
                    _normalize_comparable_value(actual_value)
                    == _normalize_comparable_value(expected_value)
                )
                comparisons[key] = {
                    "status": "successful" if matched else "failed",
                    "expected": expected_value,
                    "actual": actual_value,
                }
            continue

        if field == "media":
            media_item = expected if isinstance(expected, dict) else (expected[0] if isinstance(expected, list) and expected else {})
            exp_alt = str(media_item.get("altText") or media_item.get("alt") or "").strip().casefold()
            exp_url = str(media_item.get("url") or media_item.get("originalSource") or "").strip()

            existing_imgs = []
            featured = product.get("featuredImage")
            if featured and isinstance(featured, dict):
                existing_imgs.append(featured)
            imgs_nodes = (product.get("images") or {}).get("nodes", [])
            if isinstance(imgs_nodes, list):
                existing_imgs.extend(imgs_nodes)
            media_nodes = (product.get("media") or {}).get("nodes", [])
            if isinstance(media_nodes, list):
                for m in media_nodes:
                    if isinstance(m, dict) and m.get("image"):
                        existing_imgs.append(m["image"])

            matched = False
            for img in existing_imgs:
                if not isinstance(img, dict):
                    continue
                act_alt = str(img.get("altText") or img.get("alt") or "").strip().casefold()
                act_url = str(img.get("url") or "").strip()
                if (exp_alt and act_alt == exp_alt) or (exp_url and (exp_url in act_url or act_url in exp_url)):
                    matched = True
                    break

            media_status = "READY" if matched else None
            is_processing = False
            failed_error = None

            if not matched and isinstance(media_nodes, list):
                for m in media_nodes:
                    if not isinstance(m, dict):
                        continue
                    m_status = str(m.get("status") or "").upper()
                    m_img = m.get("image") or {}
                    m_alt = str(m.get("alt") or m_img.get("altText") or "").strip().casefold()
                    m_url = str(m_img.get("url") or "").strip()

                    is_candidate = (
                        (exp_alt and m_alt == exp_alt)
                        or (exp_url and (exp_url in m_url or m_url in exp_url))
                        or (len(media_nodes) == 1)
                    )
                    if is_candidate:
                        if m_status == "READY":
                            matched = True
                            media_status = "READY"
                            break
                        elif m_status in ("UPLOADED", "PROCESSING"):
                            is_processing = True
                            media_status = m_status
                        elif m_status == "FAILED":
                            media_status = "FAILED"
                            failed_error = m.get("error") or "Shopify media processing failed."
                            break

            if matched:
                status_str = "successful"
            elif is_processing:
                status_str = "processing"
            else:
                status_str = "failed"

            comparisons["media"] = {
                "status": status_str,
                "media_status": media_status,
                "expected": expected,
                "actual": existing_imgs[0] if existing_imgs else (media_nodes[0] if media_nodes else None),
            }
            if failed_error:
                comparisons["media"]["error"] = failed_error
            continue

        if field == "image_alt_text":
            alt_items = expected if isinstance(expected, list) else []
            media_nodes = (product.get("media") or {}).get("nodes", []) or []
            imgs_nodes = (product.get("images") or {}).get("nodes", []) or []
            featured = product.get("featuredImage") or {}
            by_media_id = {
                str(m.get("id") or "").strip(): str(
                    m.get("alt") or (m.get("image") or {}).get("altText") or ""
                ).strip()
                for m in media_nodes
                if isinstance(m, dict) and m.get("id")
            }
            by_url = {
                str((m.get("image") or {}).get("url") or "").strip(): str(
                    m.get("alt") or (m.get("image") or {}).get("altText") or ""
                ).strip()
                for m in media_nodes
                if isinstance(m, dict) and (m.get("image") or {}).get("url")
            }
            for img in imgs_nodes:
                if isinstance(img, dict) and img.get("url") and img["url"] not in by_url:
                    by_url[str(img["url"]).strip()] = str(img.get("altText") or "").strip()
            if isinstance(featured, dict) and featured.get("url") and featured["url"] not in by_url:
                by_url[str(featured["url"]).strip()] = str(featured.get("altText") or "").strip()

            all_matched = bool(alt_items)
            actual_alts = []
            for item in alt_items:
                if not isinstance(item, dict):
                    continue
                mid = str(item.get("media_id") or "").strip()
                url = str(item.get("image_url") or "").strip()
                exp_alt = str(item.get("after_alt") or "").strip()
                act_alt = (
                    by_media_id.get(mid)
                    if mid
                    else by_url.get(url, "")
                )
                actual_alts.append({"media_id": mid, "image_url": url, "altText": act_alt})
                if str(act_alt or "").casefold() != exp_alt.casefold():
                    all_matched = False

            comparisons["image_alt_text"] = {
                "status": "successful" if all_matched else "failed",
                "expected": alt_items,
                "actual": actual_alts,
            }
            continue

        if field == "sku":
            variant_nodes = (product.get("variants") or {}).get("nodes", []) or []
            by_variant_id = {
                _variant_key(variant.get("id")): variant
                for variant in variant_nodes
                if isinstance(variant, dict) and variant.get("id")
            }
            sku_items = expected if isinstance(expected, list) else []
            all_matched = bool(sku_items)
            actual_skus = []
            for item in sku_items:
                if not isinstance(item, dict):
                    all_matched = False
                    continue
                variant_id = _variant_key(item.get("variant_id"))
                variant = by_variant_id.get(variant_id)
                expected_sku = str(item.get("after_sku") or "").strip()
                actual_sku = (
                    str(variant.get("sku") or "").strip()
                    if variant else None
                )
                actual_skus.append({
                    "variant_id": item.get("variant_id"),
                    "sku": actual_sku,
                })
                if actual_sku is None or actual_sku.casefold() != expected_sku.casefold():
                    all_matched = False
            comparisons["sku"] = {
                "status": "successful" if all_matched else "failed",
                "expected": expected,
                "actual": actual_skus,
            }
            continue

        if field == "weight":
            variant_nodes = (product.get("variants") or {}).get("nodes", []) or []
            by_variant_id = {
                _variant_key(variant.get("id")): variant
                for variant in variant_nodes
                if isinstance(variant, dict) and variant.get("id")
            }
            weight_items = expected if isinstance(expected, list) else []
            all_matched = bool(weight_items)
            actual_weights = []
            for item in weight_items:
                if not isinstance(item, dict):
                    all_matched = False
                    continue
                variant_id = _variant_key(item.get("variant_id"))
                variant = by_variant_id.get(variant_id)
                actual_weight = (
                    ((variant.get("inventoryItem") or {}).get("measurement") or {})
                    .get("weight")
                    if variant else None
                )
                expected_weight = item.get("after_weight")
                actual_weights.append({
                    "variant_id": item.get("variant_id"),
                    "weight": actual_weight,
                })
                if not variant or not _weight_values_match(
                    actual_weight, expected_weight
                ):
                    all_matched = False
            comparisons["weight"] = {
                "status": "successful" if all_matched else "failed",
                "expected": expected,
                "actual": actual_weights,
            }
            continue

        if field == "price":
            raw_variants = (expected.get("variants") if isinstance(expected, dict) else expected) or []
            prod_variants = (product.get("variants") or {}).get("nodes", []) or []
            by_vid = {
                str(v.get("id") or "").strip(): str(v.get("price") or "").strip()
                for v in prod_variants
                if isinstance(v, dict) and v.get("id")
            }
            all_matched = bool(raw_variants)
            actual_prices = []
            for item in raw_variants:
                if not isinstance(item, dict):
                    continue
                raw_vid = str(item.get("variant_id") or item.get("id") or "").strip()
                vid = f"gid://shopify/ProductVariant/{raw_vid}" if raw_vid.isdigit() else raw_vid
                exp_raw = item.get("after_price", item.get("price"))
                act_raw = by_vid.get(vid, "")
                actual_prices.append({"variant_id": vid, "price": act_raw})
                try:
                    if f"{float(act_raw):.2f}" != f"{float(exp_raw):.2f}":
                        all_matched = False
                except (TypeError, ValueError):
                    if str(act_raw).strip() != str(exp_raw).strip():
                        all_matched = False

            comparisons["price"] = {
                "status": "successful" if all_matched else "failed",
                "expected": expected,
                "actual": actual_prices,
            }
            continue

        actual_value = product.get(field)
        if field == "tags":
            expected_normalized = sorted(
                str(tag).strip().casefold() for tag in (expected or [])
            )
            actual_normalized = sorted(
                str(tag).strip().casefold() for tag in (actual_value or [])
            )
            matched = expected_normalized == actual_normalized
        elif field == "descriptionHtml":
            matched = (
                _normalize_description_whitespace(actual_value)
                == _normalize_description_whitespace(expected)
            )
        else:
            matched = (
                _normalize_comparable_value(actual_value)
                == _normalize_comparable_value(expected)
            )
        comparisons[field] = {
            "status": "successful" if matched else "failed",
            "expected": expected,
            "actual": actual_value,
        }

    return comparisons


def _comparison_failure_message(comparisons: dict[str, Any]) -> str | None:
    failed = []
    for field, result in comparisons.items():
        st = result.get("status")
        if st == "failed":
            if field == "media" and result.get("error"):
                failed.append(f"media ({result['error']})")
            else:
                failed.append(field)
        elif st == "processing":
            failed.append("media (still processing in Shopify)")
    if not failed:
        return None
    return "Shopify read-back did not match approved field(s): " + ", ".join(failed)


def _proposal_matches_shopify_product(
    product: dict[str, Any],
    updates: dict[str, Any],
) -> tuple[bool, str | None]:
    """
    Compare only fields included in the approved proposal.
    Tags are compared as case-insensitive sets because Shopify may
    return tags in a different order.
    """
    if not isinstance(updates, dict) or not updates:
        return False, "Approved proposal contains no fields."
    comparisons = _compare_approved_fields(product, updates)
    failure = _comparison_failure_message(comparisons)
    return failure is None, failure


def _resolve_proposal_store(shop_domain: Any, shopify_client: Any, settings: Any) -> str:
    if shop_domain and isinstance(shop_domain, str):
        try:
            return normalize_shop_domain(shop_domain)
        except ValueError:
            return str(shop_domain).strip().lower()
    shop = getattr(shopify_client, "shop_domain", None)
    if shop and isinstance(shop, str):
        try:
            return normalize_shop_domain(shop)
        except ValueError:
            return str(shop).strip().lower()
    return settings.SHOPIFY_STORE_DOMAIN


def _flatten_approved_fields(updates: dict[str, Any]) -> dict[str, Any]:
    flattened = {}
    for field, value in updates.items():
        if field == "seo" and isinstance(value, dict):
            flattened.update({
                f"seo.{seo_field}": seo_value
                for seo_field, seo_value in value.items()
            })
        else:
            flattened[field] = value
    return flattened


def proposal_lifecycle_status(proposal: dict[str, Any]) -> str:
    lifecycle_status = proposal.get("lifecycle_status")
    if lifecycle_status:
        return lifecycle_status
    status = proposal.get("approval_status", "unknown")
    if status == "approved" and proposal.get("verification_result") == "matched":
        return "verified"
    if status == "update_started":
        return "mutation_in_progress"
    if status == "approving":
        return "approved"
    return status


def _is_task_associated_with_proposal(proposal: dict[str, Any], task_id: str | None) -> bool:
    if not task_id:
        return True
    task_id_str = str(task_id).strip()
    if not task_id_str or task_id_str in {"None", "null", "undefined", "all"}:
        return True
    prop_task_id = str(proposal.get("task_id") or "").strip()
    if prop_task_id and prop_task_id == task_id_str:
        return True
    prop_job_id = str(proposal.get("job_id") or "").strip()
    if prop_job_id and prop_job_id == task_id_str:
        return True

    # MongoDB task and bulk job verification
    try:
        from app.db.mongodb import database
        prop_id_str = str(proposal.get("_id") or proposal.get("proposal_id") or "").strip()

        # 1. Check agent_tasks collection
        task_query: dict[str, Any] = {"task_id": task_id_str}
        try:
            task_query = {"$or": [{"task_id": task_id_str}, {"_id": ObjectId(task_id_str)}, {"_id": task_id_str}]}
        except Exception:
            pass
        task_doc = database["agent_tasks"].find_one(task_query)
        if task_doc:
            task_store = task_doc.get("store") or task_doc.get("shop_domain")
            prop_store = proposal.get("store") or proposal.get("shop_domain")
            if task_store and prop_store and task_store != prop_store:
                return False

            res = task_doc.get("result") or {}
            if (
                res.get("current_proposal_id") == prop_id_str
                or res.get("proposal_id") == prop_id_str
                or prop_id_str in [str(p) for p in res.get("proposal_ids", [])]
                or any(isinstance(p, dict) and str(p.get("proposal_id") or p.get("_id")) == prop_id_str for p in res.get("proposals", []))
            ):
                return True
            if res.get("job_id") and (res.get("job_id") == prop_job_id or res.get("job_id") == prop_task_id):
                return True
            if res.get("superseded_by_task_id") == prop_task_id or task_doc.get("superseded_by") == prop_task_id:
                return True

        # 2. Check bulk_jobs collection
        job_query: dict[str, Any] = {"task_id": task_id_str}
        try:
            job_query = {"$or": [{"task_id": task_id_str}, {"_id": ObjectId(task_id_str)}, {"_id": task_id_str}, {"job_id": task_id_str}]}
        except Exception:
            pass
        job_doc = database["bulk_jobs"].find_one(job_query)
        if job_doc:
            job_store = job_doc.get("store") or job_doc.get("shop_domain")
            prop_store = proposal.get("store") or proposal.get("shop_domain")
            if job_store and prop_store and job_store != prop_store:
                return False
            if prop_id_str in [str(p) for p in job_doc.get("proposal_ids", [])]:
                return True
            if any(isinstance(p, dict) and str(p.get("proposal_id") or p.get("_id")) == prop_id_str for p in job_doc.get("proposals", [])):
                return True
    except Exception:
        pass

    return False


def _validate_proposal_action_context(
    proposal: dict[str, Any],
    proposal_id: str | ObjectId,
    *,
    task_id: str | None = None,
    product_id: str | None = None,
    proposal_version: int | None = None,
    approved_fields: dict[str, Any] | None = None,
) -> None:
    if task_id and not _is_task_associated_with_proposal(proposal, task_id):
        raise ValueError("Proposal task does not match this action.")
    if product_id and proposal.get("product_id") != product_id:
        raise ValueError("Proposal product does not match this action.")
    if (
        proposal_version is not None
        and proposal.get("proposal_version", 1) != proposal_version
    ):
        raise ValueError("Proposal version changed; refresh before acting.")
    if approved_fields is not None and (
        proposal.get("proposed_updates") or {}
    ) != approved_fields:
        raise ValueError("Approved fields changed; refresh before acting.")
    if str(proposal.get("_id")) != str(proposal_id):
        raise ValueError("Proposal ID does not match this action.")


async def verify_proposal_update(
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
) -> dict[str, Any]:
    """
    Reconcile an update whose result may be uncertain.
    This function only reads Shopify; it never retries a mutation.
    """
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

    status = proposal.get("approval_status")
    lifecycle_status = proposal_lifecycle_status(proposal)
    if lifecycle_status == "verified" and status == "approved":
        return {
            "message": "This proposal was already approved and verified.",
            "approval_status": "approved",
            "lifecycle_status": "verified",
            "verified": True,
            "idempotent": True,
            "product": proposal.get("updated_product"),
            "field_results": proposal.get("field_results", {}),
            "undo_snapshot_id": proposal.get("undo_snapshot_id"),
            "restoration_status": (
                "restored_and_verified"
                if proposal.get("is_restoration")
                else proposal.get("restoration_status") or "available_to_undo"
            ),
        }

    if not (
        (status == "update_started" and lifecycle_status == "mutation_in_progress")
        or (
            status == "verification_required"
            and lifecycle_status == "verification_required"
        )
    ):
        raise ValueError(
            f"Proposal cannot be reconciled from status "
            f"'{lifecycle_status}'."
        )

    product_id = proposal.get("product_id")
    updates = proposal.get("proposed_updates") or {}
    if not product_id or not updates:
        raise ValueError("Proposal is missing its product ID or approved fields.")
    snapshot = proposal.get("approval_snapshot")
    if snapshot and (
        snapshot.get("proposal_id") != str(proposal_id)
        or snapshot.get("product_id") != product_id
        or snapshot.get("proposal_version")
        != proposal.get("proposal_version", 1)
        or snapshot.get("fields") != updates
    ):
        reason = (
            "The proposal identity, version, product ID, or approved fields "
            "changed after the Shopify mutation began."
        )
        field_results = {
            key: {"status": "unverified", "expected": value}
            for key, value in _flatten_approved_fields(updates).items()
        }
        proposal_collection.update_one(
            {**proposal_filter, "approval_status": status},
            {"$set": {
                "approval_status": "verification_required",
                "lifecycle_status": "verification_required",
                "verification_result": "unverified",
                "verification_error": reason,
                "field_results": field_results,
                "verification_attempted_at": datetime.now(timezone.utc),
            }},
        )
        return {
            "message": reason,
            "approval_status": "verification_required",
            "lifecycle_status": "verification_required",
            "verified": False,
            "field_results": field_results,
        }

    try:
        product = await shopify_client.get_product_by_id(product_id)
    except Exception as exc:
        field_results = {
            key: {"status": "unverified", "expected": value}
            for key, value in _flatten_approved_fields(updates).items()
        }
        proposal_collection.update_one(
            {**proposal_filter, "approval_status": status},
            {"$set": {
                "approval_status": "verification_required",
                "lifecycle_status": "verification_required",
                "verification_result": "unverified",
                "verification_error": str(exc),
                "field_results": field_results,
                "verification_attempted_at": datetime.now(timezone.utc),
            }},
        )
        return {
            "message": f"Shopify read-back failed; no mutation was retried: {exc}",
            "approval_status": "verification_required",
            "lifecycle_status": "verification_required",
            "verified": False,
            "field_results": field_results,
        }

    expected_product_gid = _normalize_shopify_product_id(
        shopify_client,
        product_id,
    )
    if not isinstance(product, dict) or product.get("id") != expected_product_gid:
        reason = "Shopify read-back did not return the exact proposal product."
        field_results = {
            key: {"status": "unverified", "expected": value}
            for key, value in _flatten_approved_fields(updates).items()
        }
        proposal_collection.update_one(
            {**proposal_filter, "approval_status": status},
            {"$set": {
                "approval_status": "verification_required",
                "lifecycle_status": "verification_required",
                "verification_result": "unverified",
                "verification_error": reason,
                "field_results": field_results,
                "verification_attempted_at": datetime.now(timezone.utc),
            }},
        )
        return {
            "message": reason,
            "approval_status": "verification_required",
            "lifecycle_status": "verification_required",
            "verified": False,
            "field_results": field_results,
        }

    reconcile_updates = dict(updates)
    comparisons = _compare_approved_fields(product, reconcile_updates)
    mismatch_reason = _comparison_failure_message(comparisons)
    matches = mismatch_reason is None

    if matches:
        saved = proposal_collection.update_one(
            {
                **proposal_filter,
                "approval_status": status,
            },
            {
                "$set": {
                    "approval_status": "approved",
                    "lifecycle_status": "verified",
                    "updated_product": product,
                    "verified_at": datetime.now(timezone.utc),
                    "verification_result": "matched",
                    "field_results": comparisons,
                }
            },
        )
        if saved.modified_count != 1:
            return {
                "message": (
                    "Shopify values match, but the verified approval state "
                    "could not be persisted. Reconcile again; no mutation "
                    "will be retried."
                ),
                "approval_status": "verification_required",
                "verified": False,
                "field_results": comparisons,
                "product": product,
            }
        invalidate_audit_cache_for_product(product, resolved_store)
        undo_snapshot_id = proposal.get("undo_snapshot_id")
        try:
            from app.repositories.undo_snapshots import (
                create_undo_snapshot,
                mark_undo_restoration_result,
            )
            if proposal.get("is_restoration") and undo_snapshot_id:
                mark_undo_restoration_result(
                    str(undo_snapshot_id),
                    restoration_proposal_id=str(proposal_id),
                    status="restored_and_verified",
                    shop_domain=resolved_store,
                    application_id=application_id,
                )
            elif not proposal.get("is_restoration") and not undo_snapshot_id:
                snap = create_undo_snapshot(
                    shop_domain=resolved_store,
                    application_id=application_id,
                    product_id=str(product_id),
                    product_title=product.get("title") or proposal.get("product_title") or "",
                    product_handle=product.get("handle") or "",
                    original_values=proposal.get("current_values") or {},
                    proposed_values=updates,
                    applied_values=updates,
                    proposal_id=str(proposal_id),
                    approval_reference=str(proposal_id),
                    verification_status="verified",
                )
                undo_snapshot_id = snap.get("snapshot_id")
                if undo_snapshot_id:
                    proposal_collection.update_one(
                        proposal_filter,
                        {"$set": {"undo_snapshot_id": undo_snapshot_id}},
                    )
        except Exception as undo_exc:
            import logging
            logging.getLogger(__name__).warning(
                "Could not persist Undo snapshot during verification for %s: %s",
                proposal_id,
                undo_exc,
            )
        return {
            "message": "Shopify values match the approved proposal. Update verified.",
            "approval_status": "approved",
            "lifecycle_status": "verified",
            "verified": True,
            "product": product,
            "field_results": comparisons,
            "undo_snapshot_id": undo_snapshot_id,
            "is_restoration": bool(proposal.get("is_restoration")),
            "restoration_status": (
                "restored_and_verified"
                if proposal.get("is_restoration")
                else "available_to_undo"
            ),
        }

    saved = proposal_collection.update_one(
        {
            **proposal_filter,
            "approval_status": status,
        },
        {
            "$set": {
                "approval_status": "verification_failed",
                "lifecycle_status": "verification_failed",
                "verification_result": "mismatch",
                "verification_error": mismatch_reason,
                "observed_product": product,
                "verified_at": datetime.now(timezone.utc),
                "field_results": comparisons,
            }
        },
    )
    if saved.modified_count != 1:
        return {
            "message": (
                "Shopify values do not match the approved proposal, but the "
                "verification failure could not be persisted. No mutation "
                "was retried."
            ),
            "approval_status": "verification_required",
            "lifecycle_status": "verification_required",
            "verified": False,
            "detail": mismatch_reason,
            "product": product,
            "field_results": comparisons,
        }

    return {
        "message": (
            "Shopify values do not fully match the approved proposal. "
            "No automatic retry was performed. Review the saved mutation "
            "response and field-by-field read-back before taking further action."
        ),
        "approval_status": "verification_failed",
        "lifecycle_status": "verification_failed",
        "verified": False,
        "detail": mismatch_reason,
        "product": product,
        "field_results": comparisons,
    }

