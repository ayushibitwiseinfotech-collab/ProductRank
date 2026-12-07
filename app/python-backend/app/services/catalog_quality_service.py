"""Store-wide SKU, Weight, and Variant Management service (Phases 2, 3, and 4).

Persists all audit/proposal jobs in the existing `audit_history` collection
with record types:
- `sku_audit_job`
- `weight_audit_job`
- `variant_proposal_job`

Never invents weights, prices, barcodes, or inventory quantities.
Never mutates Shopify without explicit merchant approval, and verifies every
applied update through Shopify read-back.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import itertools
import json
import math
import re
from typing import Any
from uuid import uuid4

from bson import ObjectId
from bson.errors import InvalidId
from pymongo import DESCENDING

from app.catalog_expansion.reliability.guards import BulkBatchTracker
from app.db.mongodb import audit_history_collection
from app.schemas.shopify_connection import normalize_shop_domain

RECORD_TYPE_SKU_JOB = "sku_audit_job"
RECORD_TYPE_WEIGHT_JOB = "weight_audit_job"
RECORD_TYPE_VARIANT_JOB = "variant_proposal_job"
RECORD_TYPE_VARIANT_REJECTION = "variant_recommendation_rejection"

VARIANT_RECOMMENDATION_STATUSES = frozenset({
    "scanning",
    "analyzed",
    "recommendations_generated",
    "awaiting_approval",
    "approved",
    "rejected",
})
VARIANT_SHOPIFY_STATUSES = frozenset({
    "ready_to_apply",
    "applying",
    "applied",
    "verified",
    "failed",
    "verification_pending",
})

ALLOWED_WEIGHT_UNITS = frozenset({"GRAMS", "KILOGRAMS", "OUNCES", "POUNDS"})
_VALID_SKU_RE = re.compile(r"^[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*$")


def _extract_variants(product: dict[str, Any]) -> list[dict[str, Any]]:
    raw = product.get("variants")
    if isinstance(raw, dict):
        return [v for v in (raw.get("nodes") or raw.get("edges") or []) if isinstance(v, dict)]
    if isinstance(raw, list):
        return [v for v in raw if isinstance(v, dict)]
    return []


def _extract_weight(variant: dict[str, Any]) -> tuple[Any, str | None]:
    inv = variant.get("inventoryItem")
    if isinstance(inv, dict):
        meas = inv.get("measurement")
        if isinstance(meas, dict):
            w = meas.get("weight")
            if isinstance(w, dict):
                return w.get("value"), w.get("unit")
    if "weight" in variant or "weightUnit" in variant:
        return variant.get("weight"), variant.get("weightUnit")
    return None, None


def _is_valid_sku(sku: str) -> bool:
    return bool(sku and len(sku) <= 64 and _VALID_SKU_RE.fullmatch(sku))


def _safe_positive_float(val: Any) -> float | None:
    try:
        num = float(str(val).strip())
        return num if math.isfinite(num) and num > 0 else None
    except (TypeError, ValueError):
        return None


def _sku_invalid_reason(sku: str) -> str | None:
    if not sku:
        return None
    if len(sku) > 64:
        return "SKU exceeds maximum length of 64 characters."
    if not _VALID_SKU_RE.fullmatch(sku):
        return "SKU contains unsupported characters or spaces (only letters, numbers, hyphens, and underscores are allowed)."
    return None


def _sku_prefix(product: dict[str, Any]) -> str:
    handle = str(product.get("handle") or product.get("title") or "PROD")
    tokens = [re.sub(r"[^A-Za-z0-9]", "", t).upper() for t in re.split(r"[\s\-_]+", handle) if t]
    tokens = [t[:4] for t in tokens if t][:2]
    prefix = "-".join(tokens) if tokens else "PR"
    return prefix[:16]


def _numeric_tail(gid: str) -> str:
    tail = str(gid or "").rstrip("/").split("/")[-1]
    digits = re.sub(r"\D", "", tail)
    return digits[-6:] if digits else "001"


def _generate_unique_sku(product: dict[str, Any], variant_idx: int, used_lower: set[str]) -> str:
    prefix = _sku_prefix(product)
    prod_code = _numeric_tail(str(product.get("id") or ""))
    seq = variant_idx + 1
    while True:
        candidate = f"{prefix}-{prod_code}-{seq:02d}"
        if candidate.lower() not in used_lower:
            used_lower.add(candidate.lower())
            return candidate
        seq += 1


def _load_quality_job(
    job_id: str,
    *,
    record_type: str,
    shop_domain: str,
    application_id: str,
    col: Any,
) -> tuple[ObjectId, dict[str, Any]]:
    try:
        oid = ObjectId(job_id)
    except (InvalidId, TypeError) as exc:
        raise ValueError(f"Invalid job ID: {job_id}") from exc
    norm_shop = normalize_shop_domain(shop_domain)
    doc = col.find_one({
        "_id": oid,
        "record_type": record_type,
        "store": norm_shop,
        "application_id": str(application_id),
    })
    if not doc:
        raise ValueError(f"Job not found: {job_id}")
    return oid, doc


# ---------------------------------------------------------------------------
# PHASE 2: STORE-WIDE SKU MANAGEMENT
# ---------------------------------------------------------------------------

async def _fetch_all_store_products(shopify_client: Any) -> list[dict[str, Any]]:
    """Fetch every product across all pages from ShopifyClient (never truncated at 50)."""
    if hasattr(shopify_client, "scan_all_products"):
        scan_res = await shopify_client.scan_all_products()
        if isinstance(scan_res, dict):
            return list(scan_res.get("products") or [])
        if isinstance(scan_res, list):
            return scan_res
    if hasattr(shopify_client, "get_all_products"):
        return list(await shopify_client.get_all_products() or [])
    return list(await shopify_client.get_products(limit=250) or [])


async def scan_store_skus(
    *,
    shopify_client: Any,
    application_id: str,
    shop_domain: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Scan all Shopify products/variants for missing, duplicate, or invalid SKUs and generate unique suggestions."""
    if not shopify_client:
        raise ValueError("Shopify client is required.")
    col = audit_col if audit_col is not None else audit_history_collection
    norm_shop = normalize_shop_domain(shop_domain)

    products = await _fetch_all_store_products(shopify_client)

    sku_occurrences: dict[str, int] = {}
    used_lower: set[str] = set()
    for prod in products:
        for var in _extract_variants(prod):
            raw_sku = str(var.get("sku") or "").strip()
            if raw_sku:
                lower = raw_sku.lower()
                sku_occurrences[lower] = sku_occurrences.get(lower, 0) + 1
                used_lower.add(lower)

    items: list[dict[str, Any]] = []
    all_variants: list[dict[str, Any]] = []
    seen_first_duplicate: set[str] = set()

    for prod in products:
        pid = str(prod.get("id") or "")
        ptitle = str(prod.get("title") or "Product")
        variants = _extract_variants(prod)
        for v_idx, var in enumerate(variants):
            vid = str(var.get("id") or "")
            raw_sku = str(var.get("sku") or "").strip()
            barcode_val = str(var.get("barcode") or "").strip()
            inv_qty = var.get("inventoryQuantity")
            lower_sku = raw_sku.lower() if raw_sku else ""
            dup_count = sku_occurrences.get(lower_sku, 0) if lower_sku else 0
            is_dup_group = dup_count > 1

            issue_type = None
            invalid_reason = None
            if not raw_sku:
                issue_type = "missing"
            elif not _is_valid_sku(raw_sku):
                issue_type = "invalid"
                invalid_reason = _sku_invalid_reason(raw_sku)
            elif is_dup_group:
                if lower_sku in seen_first_duplicate:
                    issue_type = "duplicate"
                else:
                    # Keep first occurrence; flag subsequent duplicates for replacement
                    seen_first_duplicate.add(lower_sku)

            if issue_type:
                suggested = _generate_unique_sku(prod, v_idx, used_lower)
                entry = {
                    "item_id": vid or f"{pid}:{v_idx}",
                    "product_id": pid,
                    "product_title": ptitle,
                    "variant_id": vid,
                    "variant_title": str(var.get("title") or "Default Title"),
                    "barcode": barcode_val,
                    "inventory_quantity": inv_qty,
                    "issue_type": issue_type,
                    "invalid_reason": invalid_reason,
                    "duplicate_group": lower_sku if is_dup_group else None,
                    "duplicate_count": dup_count if is_dup_group else 1,
                    "before_sku": raw_sku,
                    "after_sku": suggested,
                    "approval_status": "pending",
                    "verification_status": "pending",
                    "verified_at": None,
                    "error": None,
                }
                items.append(entry)
                all_variants.append(dict(entry))
            else:
                all_variants.append({
                    "item_id": vid or f"{pid}:{v_idx}",
                    "product_id": pid,
                    "product_title": ptitle,
                    "variant_id": vid,
                    "variant_title": str(var.get("title") or "Default Title"),
                    "barcode": barcode_val,
                    "inventory_quantity": inv_qty,
                    "issue_type": None,
                    "invalid_reason": None,
                    "duplicate_group": lower_sku if is_dup_group else None,
                    "duplicate_count": dup_count if is_dup_group else 1,
                    "before_sku": raw_sku,
                    "after_sku": raw_sku,
                    "approval_status": "not_needed",
                    "verification_status": "valid_unmodified",
                    "verified_at": None,
                    "error": None,
                })

    total_products = len({str(p.get("id") or idx) for idx, p in enumerate(products)})
    counts = _recompute_sku_counts(items, len(all_variants), all_variants=all_variants, total_products=total_products)
    product_groups = _group_sku_variants_by_product(all_variants)

    now = datetime.now(timezone.utc)
    job_doc = {
        "record_type": RECORD_TYPE_SKU_JOB,
        "operation_id": f"skuaudit_{uuid4().hex[:12]}",
        "application_id": str(application_id),
        "store": norm_shop,
        "status": "awaiting_approval" if items else "completed",
        "counts": counts,
        "items": items,
        "all_variants": all_variants,
        "product_groups": product_groups,
        "scanned_at": now.isoformat(),
        "created_at": now,
        "updated_at": now,
    }
    res = col.insert_one(job_doc)
    job_doc["job_id"] = str(res.inserted_id)
    job_doc["_id"] = job_doc["job_id"]
    return job_doc


def _group_sku_variants_by_product(all_variants: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group variant SKU records under their parent Shopify product without losing variant references."""
    grouped: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for v in all_variants:
        pid = str(v.get("product_id") or "")
        if pid not in grouped:
            order.append(pid)
            grouped[pid] = {
                "product_id": pid,
                "product_title": str(v.get("product_title") or "Product"),
                "variants": [],
                "variant_count": 0,
                "issue_count": 0,
                "total_inventory": 0,
                "has_inventory": False,
            }
        g = grouped[pid]
        g["variants"].append(v)
        g["variant_count"] += 1
        inv = v.get("inventory_quantity")
        if isinstance(inv, (int, float)):
            g["total_inventory"] += int(inv)
            g["has_inventory"] = True
        if v.get("issue_type") and v.get("verification_status") != "verified":
            g["issue_count"] += 1

    result: list[dict[str, Any]] = []
    for pid in order:
        g = grouped[pid]
        vs = g["variants"]
        if any(v.get("verification_status") == "verification_pending" for v in vs):
            g["sku_status"] = "verification_pending"
        elif any(v.get("verification_status") in {"failed", "verification_required"} for v in vs):
            g["sku_status"] = "failed"
        elif any(v.get("issue_type") == "invalid" and v.get("verification_status") != "verified" for v in vs):
            g["sku_status"] = "invalid"
        elif any((v.get("issue_type") == "duplicate" or v.get("duplicate_group")) and v.get("verification_status") != "verified" for v in vs):
            g["sku_status"] = "duplicate"
        elif any(v.get("issue_type") == "missing" and v.get("verification_status") != "verified" for v in vs):
            g["sku_status"] = "missing"
        elif any(v.get("verification_status") == "verified" for v in vs):
            g["sku_status"] = "verified"
        else:
            g["sku_status"] = "valid"
        result.append(g)
    return result


def _recompute_sku_counts(
    items: list[dict[str, Any]],
    total_variants: int,
    *,
    all_variants: list[dict[str, Any]] | None = None,
    total_products: int | None = None,
) -> dict[str, int]:
    """Recompute SKU issue, verification, and product-level counters from canonical job data."""
    missing = 0
    duplicate = 0
    invalid = 0
    proposals_pending = 0
    verified = 0
    verification_pending = 0
    failed = 0
    for it in items:
        v_status = it.get("verification_status")
        a_status = it.get("approval_status")
        issue = it.get("issue_type")
        if v_status == "verified":
            verified += 1
        else:
            if issue == "missing":
                missing += 1
            elif issue == "duplicate":
                duplicate += 1
            elif issue == "invalid":
                invalid += 1
        if a_status == "pending":
            proposals_pending += 1
        if v_status == "verification_pending":
            verification_pending += 1
        elif v_status in {"failed", "verification_required"}:
            failed += 1

    av_list = all_variants if all_variants is not None else items
    groups = _group_sku_variants_by_product(av_list) if av_list else []
    prod_count = total_products if total_products is not None else len(groups)
    valid_variants = sum(1 for v in av_list if not v.get("issue_type") and v.get("verification_status") == "valid_unmodified")
    return {
        "total_products": int(prod_count),
        "total_variants": int(total_variants),
        "missing": missing,
        "duplicate": duplicate,
        "invalid": invalid,
        "valid": valid_variants,
        "proposals_pending": proposals_pending,
        "verified": verified,
        "verification_pending": verification_pending,
        "failed": failed,
        "products_with_missing": sum(1 for g in groups if any(v.get("issue_type") == "missing" and v.get("verification_status") != "verified" for v in g["variants"])),
        "products_with_duplicate": sum(1 for g in groups if any((v.get("issue_type") == "duplicate" or v.get("duplicate_group")) and v.get("verification_status") != "verified" for v in g["variants"])),
        "products_with_invalid": sum(1 for g in groups if any(v.get("issue_type") == "invalid" and v.get("verification_status") != "verified" for v in g["variants"])),
        "products_with_valid": sum(1 for g in groups if all(not v.get("issue_type") and not v.get("duplicate_group") for v in g["variants"])),
        "products_verified": sum(1 for g in groups if any(v.get("verification_status") == "verified" for v in g["variants"])),
        "products_verification_pending": sum(1 for g in groups if any(v.get("verification_status") == "verification_pending" for v in g["variants"])),
        "products_failed": sum(1 for g in groups if any(v.get("verification_status") in {"failed", "verification_required"} for v in g["variants"])),
    }


async def apply_sku_proposals(
    *,
    job_id: str,
    approved: bool,
    approved_items: list[dict[str, Any]] | None = None,
    apply_all: bool = False,
    shopify_client: Any,
    application_id: str,
    shop_domain: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Re-check store-wide collisions, apply approved SKU updates, and verify via Shopify read-back."""
    if not approved:
        raise ValueError("Explicit merchant approval is required before updating Shopify SKUs.")
    if not shopify_client:
        raise ValueError("Shopify client is required.")

    col = audit_col if audit_col is not None else audit_history_collection
    oid, job = _load_quality_job(
        job_id,
        record_type=RECORD_TYPE_SKU_JOB,
        shop_domain=shop_domain,
        application_id=application_id,
        col=col,
    )
    items = list(job.get("items") or [])

    selected_map: dict[str, str] = {}
    if apply_all:
        for it in items:
            if it.get("approval_status") == "pending" and it.get("variant_id"):
                selected_map[str(it["variant_id"])] = str(it.get("after_sku") or "").strip()
    else:
        for entry in approved_items or []:
            if isinstance(entry, dict) and entry.get("variant_id"):
                vid = str(entry["variant_id"]).strip()
                sku_val = str(entry.get("after_sku") or "").strip()
                if sku_val:
                    selected_map[vid] = sku_val

    if not selected_map:
        raise ValueError("Select at least one SKU proposal to approve and apply.")

    # Check intra-batch collisions first
    batch_skus: dict[str, str] = {}
    for vid, sku in selected_map.items():
        if not _is_valid_sku(sku):
            raise ValueError(f"Invalid SKU '{sku}' for variant {vid}.")
        low = sku.lower()
        if low in batch_skus:
            raise ValueError(f"Duplicate SKU '{sku}' in selected batch.")
        batch_skus[low] = vid

    # Group by product and re-check store-wide collisions before mutating
    by_product: dict[str, list[dict[str, Any]]] = {}
    for it in items:
        vid = str(it.get("variant_id") or "")
        if vid not in selected_map:
            continue
        if it.get("approval_status") == "approved" and it.get("verification_status") == "verified":
            raise ValueError(f"Variant {vid} SKU update has already been approved and verified.")
        candidate_sku = selected_map[vid]
        it["after_sku"] = candidate_sku
        find_fn = getattr(shopify_client, "find_variants_by_sku", None)
        if callable(find_fn):
            matches = await find_fn(candidate_sku)
            for m in matches or []:
                if str(m.get("id") or "") != vid:
                    it["approval_status"] = "failed"
                    it["verification_status"] = "failed"
                    it["error"] = f"SKU collision: '{candidate_sku}' is already used by variant {m.get('id')}."
                    break
            if it.get("approval_status") == "failed":
                continue
        by_product.setdefault(str(it["product_id"]), []).append(it)

    tracker = BulkBatchTracker()
    for pid, prod_items in by_product.items():
        variant_updates = [
            {"variant_id": it["variant_id"], "after_sku": it["after_sku"]}
            for it in prod_items
        ]
        try:
            mut_res = await shopify_client.update_product_variant_quality(
                pid,
                variant_updates,
                return_response=True,
            )
            u_errs = (mut_res or {}).get("user_errors") or []
            g_errs = (mut_res or {}).get("graphql_errors") or []
            if u_errs or g_errs:
                raise RuntimeError(f"Shopify errors: {u_errs or g_errs}")

            saved_prod = await shopify_client.get_product_by_id(pid)
            saved_by_vid = {str(v.get("id") or ""): str(v.get("sku") or "").strip() for v in _extract_variants(saved_prod)}
            for it in prod_items:
                vid = str(it["variant_id"])
                if saved_by_vid.get(vid) == it["after_sku"]:
                    verified_now = datetime.now(timezone.utc).isoformat()
                    it.setdefault("original_before_sku", it.get("before_sku", ""))
                    it["approval_status"] = "approved"
                    it["verification_status"] = "verified"
                    it["before_sku"] = saved_by_vid[vid]
                    it["verified_at"] = verified_now
                    it["error"] = None
                    col.insert_one({
                        "record_type": "sku_verification_audit",
                        "store": normalize_shop_domain(shop_domain),
                        "application_id": str(application_id),
                        "job_id": str(oid),
                        "product_id": str(it.get("product_id") or ""),
                        "variant_id": vid,
                        "before_sku": it.get("original_before_sku", ""),
                        "after_sku": it["after_sku"],
                        "verified_sku": saved_by_vid[vid],
                        "verified_at": verified_now,
                    })
                    tracker.record_success(vid)
                else:
                    it["approval_status"] = "approved"
                    it["verification_status"] = "verification_pending"
                    it["error"] = f"Read-back mismatch: expected '{it['after_sku']}', got '{saved_by_vid.get(vid, '')}'."
                    tracker.record_failure(vid, it["error"])
        except Exception as exc:
            for it in prod_items:
                it["approval_status"] = "failed"
                it["verification_status"] = "failed"
                it["error"] = str(exc)
                tracker.record_failure(str(it["variant_id"]), exc)

    all_variants = list(job.get("all_variants") or [])
    items_by_vid = {str(it.get("variant_id") or ""): it for it in items if it.get("variant_id")}
    for av_idx, av in enumerate(all_variants):
        vid = str(av.get("variant_id") or "")
        if vid in items_by_vid:
            all_variants[av_idx] = dict(items_by_vid[vid])

    total_variants = int((job.get("counts") or {}).get("total_variants", len(all_variants) or len(items)))
    total_products = int((job.get("counts") or {}).get("total_products", 0)) or None
    counts = _recompute_sku_counts(items, total_variants, all_variants=all_variants, total_products=total_products)
    product_groups = _group_sku_variants_by_product(all_variants) if all_variants else _group_sku_variants_by_product(items)
    verified_count = counts["verified"]
    pending_verif_count = counts["verification_pending"]
    failed_count = counts["failed"] + pending_verif_count
    if counts["failed"] == 0 and pending_verif_count == 0 and counts["missing"] == 0 and counts["duplicate"] == 0 and counts["invalid"] == 0 and verified_count > 0:
        job_status = "completed"
    elif pending_verif_count > 0 and counts["failed"] == 0 and verified_count == 0:
        job_status = "verification_pending"
    elif verified_count > 0:
        job_status = "partially_completed"
    else:
        job_status = "verification_failed"

    now = datetime.now(timezone.utc)
    col.update_one(
        {"_id": oid},
        {"$set": {"items": items, "all_variants": all_variants, "product_groups": product_groups, "counts": counts, "status": job_status, "updated_at": now}},
    )
    job["items"] = items
    job["all_variants"] = all_variants
    job["product_groups"] = product_groups
    job["counts"] = counts
    job["status"] = job_status
    job["job_id"] = str(oid)
    job["_id"] = str(oid)
    return {
        "job_id": str(oid),
        "status": job_status,
        "verified_count": verified_count,
        "verification_pending_count": pending_verif_count,
        "failed_count": failed_count,
        "tracker": tracker.summary(),
        "job": job,
    }


def reject_sku_proposals(
    *,
    job_id: str,
    variant_ids: list[str],
    application_id: str,
    shop_domain: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Reject selected SKU suggestions without mutating Shopify."""
    col = audit_col if audit_col is not None else audit_history_collection
    oid, job = _load_quality_job(
        job_id,
        record_type=RECORD_TYPE_SKU_JOB,
        shop_domain=shop_domain,
        application_id=application_id,
        col=col,
    )
    target_ids = {str(v).strip() for v in (variant_ids or []) if str(v).strip()}
    if not target_ids:
        raise ValueError("Select at least one SKU suggestion to reject.")

    items = list(job.get("items") or [])
    rejected_count = 0
    for it in items:
        vid = str(it.get("variant_id") or "")
        if vid in target_ids and it.get("verification_status") != "verified":
            it["approval_status"] = "rejected"
            it["verification_status"] = "rejected"
            rejected_count += 1
    if rejected_count == 0:
        raise ValueError("No eligible SKU suggestions found to reject.")

    all_variants = list(job.get("all_variants") or [])
    items_by_vid = {str(it.get("variant_id") or ""): it for it in items if it.get("variant_id")}
    for av_idx, av in enumerate(all_variants):
        vid = str(av.get("variant_id") or "")
        if vid in items_by_vid:
            all_variants[av_idx] = dict(items_by_vid[vid])

    total_variants = int((job.get("counts") or {}).get("total_variants", len(all_variants) or len(items)))
    total_products = int((job.get("counts") or {}).get("total_products", 0)) or None
    counts = _recompute_sku_counts(items, total_variants, all_variants=all_variants, total_products=total_products)
    product_groups = _group_sku_variants_by_product(all_variants) if all_variants else _group_sku_variants_by_product(items)

    now = datetime.now(timezone.utc)
    col.update_one(
        {"_id": oid},
        {"$set": {"items": items, "all_variants": all_variants, "product_groups": product_groups, "counts": counts, "updated_at": now}},
    )
    job["items"] = items
    job["all_variants"] = all_variants
    job["product_groups"] = product_groups
    job["counts"] = counts
    job["job_id"] = str(oid)
    job["_id"] = str(oid)
    return {"job": job, "rejected_count": rejected_count}


def get_quality_job(
    *,
    job_id: str,
    job_type: str = "sku",
    shop_domain: str,
    application_id: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Load a full quality job (with items, all_variants, product_groups) scoped to shop and application."""
    col = audit_col if audit_col is not None else audit_history_collection
    type_map = {
        "sku": RECORD_TYPE_SKU_JOB,
        "weight": RECORD_TYPE_WEIGHT_JOB,
        "variant": RECORD_TYPE_VARIANT_JOB,
    }
    rec_type = type_map.get(job_type, RECORD_TYPE_SKU_JOB)
    oid, doc = _load_quality_job(
        job_id,
        record_type=rec_type,
        shop_domain=shop_domain,
        application_id=application_id,
        col=col,
    )
    doc["job_id"] = str(oid)
    doc["_id"] = str(oid)
    return doc


async def verify_sku_proposals_readback(
    *,
    job_id: str,
    variant_ids: list[str] | None = None,
    shopify_client: Any,
    application_id: str,
    shop_domain: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Safely retry Shopify read-back verification for verification_pending SKUs without repeating mutations."""
    if not shopify_client:
        raise ValueError("Shopify client is required.")
    col = audit_col if audit_col is not None else audit_history_collection
    oid, job = _load_quality_job(
        job_id,
        record_type=RECORD_TYPE_SKU_JOB,
        shop_domain=shop_domain,
        application_id=application_id,
        col=col,
    )
    items = list(job.get("items") or [])
    filter_ids = {str(v).strip() for v in (variant_ids or []) if str(v).strip()}
    by_product: dict[str, list[dict[str, Any]]] = {}
    for it in items:
        vid = str(it.get("variant_id") or "")
        if filter_ids and vid not in filter_ids:
            continue
        if it.get("verification_status") in {"verification_pending", "verification_required"}:
            by_product.setdefault(str(it["product_id"]), []).append(it)

    if not by_product:
        raise ValueError("No verification-pending SKU items found to verify.")

    tracker = BulkBatchTracker()
    for pid, prod_items in by_product.items():
        saved_prod = await shopify_client.get_product_by_id(pid)
        saved_by_vid = {str(v.get("id") or ""): str(v.get("sku") or "").strip() for v in _extract_variants(saved_prod)}
        for it in prod_items:
            vid = str(it["variant_id"])
            if saved_by_vid.get(vid) == it["after_sku"]:
                verified_now = datetime.now(timezone.utc).isoformat()
                it.setdefault("original_before_sku", it.get("before_sku", ""))
                it["approval_status"] = "approved"
                it["verification_status"] = "verified"
                it["before_sku"] = saved_by_vid[vid]
                it["verified_at"] = verified_now
                it["error"] = None
                col.insert_one({
                    "record_type": "sku_verification_audit",
                    "store": normalize_shop_domain(shop_domain),
                    "application_id": str(application_id),
                    "job_id": str(oid),
                    "product_id": str(it.get("product_id") or ""),
                    "variant_id": vid,
                    "before_sku": it.get("original_before_sku", ""),
                    "after_sku": it["after_sku"],
                    "verified_sku": saved_by_vid[vid],
                    "verified_at": verified_now,
                })
                tracker.record_success(vid)
            else:
                it["verification_status"] = "verification_pending"
                it["error"] = f"Read-back mismatch: expected '{it['after_sku']}', got '{saved_by_vid.get(vid, '')}'."
                tracker.record_failure(vid, it["error"])

    all_variants = list(job.get("all_variants") or [])
    items_by_vid = {str(it.get("variant_id") or ""): it for it in items if it.get("variant_id")}
    for av_idx, av in enumerate(all_variants):
        vid = str(av.get("variant_id") or "")
        if vid in items_by_vid:
            all_variants[av_idx] = dict(items_by_vid[vid])

    total_variants = int((job.get("counts") or {}).get("total_variants", len(all_variants) or len(items)))
    total_products = int((job.get("counts") or {}).get("total_products", 0)) or None
    counts = _recompute_sku_counts(items, total_variants, all_variants=all_variants, total_products=total_products)
    product_groups = _group_sku_variants_by_product(all_variants) if all_variants else _group_sku_variants_by_product(items)
    verified_count = counts["verified"]
    pending_verif_count = counts["verification_pending"]
    failed_count = counts["failed"] + pending_verif_count
    if counts["failed"] == 0 and pending_verif_count == 0 and counts["missing"] == 0 and counts["duplicate"] == 0 and counts["invalid"] == 0 and verified_count > 0:
        job_status = "completed"
    elif pending_verif_count > 0 and verified_count == 0:
        job_status = "verification_pending"
    elif verified_count > 0:
        job_status = "partially_completed"
    else:
        job_status = "verification_failed"

    now = datetime.now(timezone.utc)
    col.update_one(
        {"_id": oid},
        {"$set": {"items": items, "all_variants": all_variants, "product_groups": product_groups, "counts": counts, "status": job_status, "updated_at": now}},
    )
    job["items"] = items
    job["all_variants"] = all_variants
    job["product_groups"] = product_groups
    job["counts"] = counts
    job["status"] = job_status
    job["job_id"] = str(oid)
    job["_id"] = str(oid)
    return {
        "job_id": str(oid),
        "status": job_status,
        "verified_count": verified_count,
        "verification_pending_count": pending_verif_count,
        "failed_count": failed_count,
        "tracker": tracker.summary(),
        "job": job,
    }


def reject_sku_proposals(
    *,
    job_id: str,
    variant_ids: list[str],
    application_id: str,
    shop_domain: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Reject selected SKU suggestions without mutating Shopify."""
    col = audit_col if audit_col is not None else audit_history_collection
    oid, job = _load_quality_job(
        job_id,
        record_type=RECORD_TYPE_SKU_JOB,
        shop_domain=shop_domain,
        application_id=application_id,
        col=col,
    )
    target_ids = {str(v).strip() for v in (variant_ids or []) if str(v).strip()}
    if not target_ids:
        raise ValueError("Select at least one SKU suggestion to reject.")

    items = list(job.get("items") or [])
    rejected_count = 0
    for it in items:
        vid = str(it.get("variant_id") or "")
        if vid in target_ids and it.get("verification_status") != "verified":
            it["approval_status"] = "rejected"
            it["verification_status"] = "rejected"
            rejected_count += 1
    if rejected_count == 0:
        raise ValueError("No eligible SKU suggestions found to reject.")

    all_variants = list(job.get("all_variants") or [])
    items_by_vid = {str(it.get("variant_id") or ""): it for it in items if it.get("variant_id")}
    for av_idx, av in enumerate(all_variants):
        vid = str(av.get("variant_id") or "")
        if vid in items_by_vid:
            all_variants[av_idx] = dict(items_by_vid[vid])

    total_variants = int((job.get("counts") or {}).get("total_variants", len(all_variants) or len(items)))
    total_products = int((job.get("counts") or {}).get("total_products", 0)) or None
    counts = _recompute_sku_counts(items, total_variants, all_variants=all_variants, total_products=total_products)
    product_groups = _group_sku_variants_by_product(all_variants) if all_variants else _group_sku_variants_by_product(items)

    now = datetime.now(timezone.utc)
    col.update_one(
        {"_id": oid},
        {"$set": {"items": items, "all_variants": all_variants, "product_groups": product_groups, "counts": counts, "updated_at": now}},
    )
    job["items"] = items
    job["all_variants"] = all_variants
    job["product_groups"] = product_groups
    job["counts"] = counts
    job["job_id"] = str(oid)
    job["_id"] = str(oid)
    return {"job": job, "rejected_count": rejected_count}


def get_quality_job(
    *,
    job_id: str,
    job_type: str = "sku",
    shop_domain: str,
    application_id: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Load a full quality job (with items, all_variants, product_groups) scoped to shop and application."""
    col = audit_col if audit_col is not None else audit_history_collection
    type_map = {
        "sku": RECORD_TYPE_SKU_JOB,
        "weight": RECORD_TYPE_WEIGHT_JOB,
        "variant": RECORD_TYPE_VARIANT_JOB,
    }
    rec_type = type_map.get(job_type, RECORD_TYPE_SKU_JOB)
    oid, doc = _load_quality_job(
        job_id,
        record_type=rec_type,
        shop_domain=shop_domain,
        application_id=application_id,
        col=col,
    )
    doc["job_id"] = str(oid)
    doc["_id"] = str(oid)
    return doc


# ---------------------------------------------------------------------------
# PHASE 3: STORE-WIDE WEIGHT MANAGEMENT
# ---------------------------------------------------------------------------

def _classify_weight(raw_val: Any, raw_unit: Any) -> tuple[str | None, float | None, str | None]:
    if raw_val is None or str(raw_val).strip() == "":
        return "missing", None, None
    try:
        num = float(str(raw_val).strip())
    except (TypeError, ValueError):
        return "invalid", None, None
    if not math.isfinite(num):
        return "invalid", None, None
    if num < 0:
        return "negative", num, str(raw_unit or "")
    if num == 0:
        return "zero", num, str(raw_unit or "")
    unit = str(raw_unit or "").upper()
    if unit not in ALLOWED_WEIGHT_UNITS:
        return "invalid", num, str(raw_unit or "")
    return None, num, unit


def _group_weight_variants_by_product(all_variants: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group weight records under their parent Shopify product with mutually-exclusive primary classification."""
    grouped: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for v in all_variants:
        pid = str(v.get("product_id") or "")
        if pid not in grouped:
            order.append(pid)
            grouped[pid] = {
                "product_id": pid,
                "product_title": str(v.get("product_title") or "Product"),
                "product_image_url": str(v.get("product_image_url") or ""),
                "variants": [],
                "variant_ids": [],
                "variant_count": 0,
                "issue_count": 0,
            }
        g = grouped[pid]
        if not g.get("product_image_url") and v.get("product_image_url"):
            g["product_image_url"] = str(v["product_image_url"])
        g["variants"].append(v)
        if v.get("variant_id"):
            g["variant_ids"].append(str(v["variant_id"]))
        g["variant_count"] += 1
        if v.get("issue_type") in {"missing", "zero", "negative", "invalid"} and v.get("verification_status") != "verified":
            g["issue_count"] += 1

    result: list[dict[str, Any]] = []
    for pid in order:
        g = grouped[pid]
        vs = g["variants"]
        # Mutually-exclusive primary product bucket so buckets sum cleanly to total_products
        if any(v.get("issue_type") == "zero" and v.get("verification_status") != "verified" for v in vs):
            g["weight_status"] = "zero"
        elif any(v.get("issue_type") == "negative" and v.get("verification_status") != "verified" for v in vs):
            g["weight_status"] = "negative"
        elif any(v.get("issue_type") == "invalid" and v.get("verification_status") != "verified" for v in vs):
            g["weight_status"] = "invalid"
        elif any(v.get("issue_type") == "missing" and v.get("verification_status") != "verified" for v in vs):
            g["weight_status"] = "missing"
        elif any(v.get("verification_status") == "verified" for v in vs):
            g["weight_status"] = "verified"
        else:
            g["weight_status"] = "valid"

        # Pick representative product-level display fields (prioritizing the primary issue or first variant)
        rep = next(
            (v for v in vs if v.get("issue_type") == g["weight_status"] and v.get("verification_status") != "verified"),
            vs[0] if vs else {},
        )
        g["before_weight"] = rep.get("before_weight")
        g["after_weight"] = rep.get("after_weight")
        g["approval_status"] = (
            "pending"
            if any(v.get("approval_status") == "pending" for v in vs)
            else rep.get("approval_status", "not_needed")
        )
        g["verification_status"] = g["weight_status"] if g["weight_status"] == "verified" else rep.get("verification_status", "not_applicable")
        g["error"] = next((v.get("error") for v in vs if v.get("error")), None)
        g["issue_variant_ids"] = [
            str(v.get("variant_id"))
            for v in vs
            if v.get("variant_id") and v.get("issue_type") in {"missing", "zero", "negative", "invalid"} and v.get("verification_status") != "verified"
        ]
        result.append(g)
    return result


def _recompute_weight_counts(
    items: list[dict[str, Any]],
    all_variants: list[dict[str, Any]],
    total_products: int | None = None,
) -> tuple[dict[str, int], list[dict[str, Any]]]:
    groups = _group_weight_variants_by_product(all_variants if all_variants else items)
    prod_total = int(total_products) if total_products is not None else len(groups)
    p_zero = sum(1 for g in groups if g["weight_status"] == "zero")
    p_missing = sum(1 for g in groups if g["weight_status"] == "missing")
    p_negative = sum(1 for g in groups if g["weight_status"] == "negative")
    p_invalid = sum(1 for g in groups if g["weight_status"] == "invalid")
    p_verified = sum(1 for g in groups if g["weight_status"] == "verified")
    p_valid = sum(1 for g in groups if g["weight_status"] == "valid")
    # Remaining products = products not in zero-weight or verified (i.e. missing + negative + invalid + valid)
    p_remaining = p_missing + p_negative + p_invalid + p_valid

    counts = {
        "total_products": prod_total,
        "total_variants": len(all_variants) if all_variants else len(items),
        "missing": sum(1 for it in items if it.get("issue_type") == "missing" and it.get("verification_status") != "verified"),
        "zero": sum(1 for it in items if it.get("issue_type") == "zero" and it.get("verification_status") != "verified"),
        "negative": sum(1 for it in items if it.get("issue_type") == "negative" and it.get("verification_status") != "verified"),
        "invalid": sum(1 for it in items if it.get("issue_type") == "invalid" and it.get("verification_status") != "verified"),
        "valid": sum(1 for v in all_variants if v.get("issue_type") == "valid"),
        "verified": sum(1 for it in items if it.get("verification_status") == "verified"),
        "failed": sum(1 for it in items if it.get("verification_status") in {"failed", "verification_required"}),
        "products_zero_weight": p_zero,
        "products_missing_weight": p_missing,
        "products_negative_weight": p_negative,
        "products_invalid_weight": p_invalid,
        "products_verified": p_verified,
        "products_valid": p_valid,
        "products_remaining": p_remaining,
    }
    return counts, groups


async def scan_store_weights(
    *,
    shopify_client: Any,
    application_id: str,
    shop_domain: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Detect missing, zero, negative, and invalid weights across the store. Never invents weights."""
    if not shopify_client:
        raise ValueError("Shopify client is required.")
    col = audit_col if audit_col is not None else audit_history_collection
    norm_shop = normalize_shop_domain(shop_domain)

    products = await _fetch_all_store_products(shopify_client)

    items: list[dict[str, Any]] = []
    all_variants: list[dict[str, Any]] = []
    counts = {"total_variants": 0, "missing": 0, "zero": 0, "negative": 0, "invalid": 0, "verified": 0}

    seen_prod_ids: set[str] = set()
    for prod in products:
        pid = str(prod.get("id") or "")
        if pid:
            if pid in seen_prod_ids:
                continue
            seen_prod_ids.add(pid)
        ptitle = str(prod.get("title") or "Product")
        featured = prod.get("featuredImage") if isinstance(prod.get("featuredImage"), dict) else {}
        images_nodes = ((prod.get("images") or {}).get("nodes") or []) if isinstance(prod.get("images"), dict) else []
        pimage = str(featured.get("url") or (images_nodes[0].get("url") if images_nodes and isinstance(images_nodes[0], dict) else "") or "").strip()
        for v_idx, var in enumerate(_extract_variants(prod)):
            counts["total_variants"] += 1
            vid = str(var.get("id") or "")
            raw_val, raw_unit = _extract_weight(var)
            issue_type, parsed_val, parsed_unit = _classify_weight(raw_val, raw_unit)
            inv_qty = var.get("inventoryQuantity")
            if issue_type:
                counts[issue_type] += 1
                entry = {
                    "item_id": vid or f"{pid}:{v_idx}",
                    "product_id": pid,
                    "product_title": ptitle,
                    "product_image_url": pimage,
                    "variant_id": vid,
                    "variant_title": str(var.get("title") or "Default Title"),
                    "sku": str(var.get("sku") or "").strip(),
                    "inventory_quantity": inv_qty,
                    "issue_type": issue_type,
                    "before_weight": {"value": parsed_val, "unit": parsed_unit} if parsed_val is not None else None,
                    "after_weight": None,  # Merchant must provide actual packaged weight
                    "approval_status": "awaiting_merchant_weight",
                    "verification_status": "not_applicable",
                    "error": None,
                }
                items.append(entry)
                all_variants.append(dict(entry))
            else:
                all_variants.append({
                    "item_id": vid or f"{pid}:{v_idx}",
                    "product_id": pid,
                    "product_title": ptitle,
                    "product_image_url": pimage,
                    "variant_id": vid,
                    "variant_title": str(var.get("title") or "Default Title"),
                    "sku": str(var.get("sku") or "").strip(),
                    "inventory_quantity": inv_qty,
                    "issue_type": "valid",
                    "before_weight": {"value": parsed_val, "unit": parsed_unit} if parsed_val is not None else None,
                    "after_weight": None,
                    "approval_status": "not_needed",
                    "verification_status": "valid_unmodified",
                    "error": None,
                })

    total_products = len({str(p.get("id") or idx) for idx, p in enumerate(products)})
    counts, product_groups = _recompute_weight_counts(items, all_variants, total_products=total_products)

    now = datetime.now(timezone.utc)
    job_doc = {
        "record_type": RECORD_TYPE_WEIGHT_JOB,
        "operation_id": f"weightaudit_{uuid4().hex[:12]}",
        "application_id": str(application_id),
        "store": norm_shop,
        "status": "awaiting_merchant_input" if items else "completed",
        "counts": counts,
        "items": items,
        "all_variants": all_variants,
        "product_groups": product_groups,
        "scanned_at": now.isoformat(),
        "created_at": now,
        "updated_at": now,
    }
    res = col.insert_one(job_doc)
    job_doc["job_id"] = str(res.inserted_id)
    job_doc["_id"] = job_doc["job_id"]
    return job_doc


def submit_weight_proposals(
    *,
    job_id: str,
    weight_entries: list[dict[str, Any]],
    application_id: str,
    shop_domain: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Validate merchant-supplied packaged weights & units and create pending Before/After proposals."""
    col = audit_col if audit_col is not None else audit_history_collection
    oid, job = _load_quality_job(
        job_id,
        record_type=RECORD_TYPE_WEIGHT_JOB,
        shop_domain=shop_domain,
        application_id=application_id,
        col=col,
    )
    if not weight_entries:
        raise ValueError("Provide at least one variant weight measurement.")

    entries_by_vid: dict[str, dict[str, Any]] = {}
    for entry in weight_entries:
        if not isinstance(entry, dict) or not entry.get("variant_id"):
            raise ValueError("Each weight entry requires variant_id, value, and unit.")
        vid = str(entry["variant_id"]).strip()
        unit = str(entry.get("unit") or "").upper()
        if unit not in ALLOWED_WEIGHT_UNITS:
            raise ValueError(f"Invalid weight unit '{entry.get('unit')}' for variant {vid}.")
        try:
            num = float(str(entry.get("value")).strip())
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid numeric weight value for variant {vid}.") from exc
        if not math.isfinite(num) or num <= 0:
            raise ValueError(f"Packaged weight must be greater than zero for variant {vid}.")
        entries_by_vid[vid] = {"value": round(num, 4), "unit": unit}

    items = list(job.get("items") or [])
    proposed_count = 0
    for it in items:
        vid = str(it.get("variant_id") or "")
        if vid in entries_by_vid:
            it["after_weight"] = entries_by_vid[vid]
            it["approval_status"] = "pending"
            it["verification_status"] = "pending"
            it["error"] = None
            proposed_count += 1

    if proposed_count == 0:
        raise ValueError("None of the supplied variant IDs matched this weight audit job.")

    now = datetime.now(timezone.utc)
    col.update_one(
        {"_id": oid},
        {"$set": {"items": items, "status": "awaiting_approval", "updated_at": now}},
    )
    job["items"] = items
    job["status"] = "awaiting_approval"
    job["job_id"] = str(oid)
    job["_id"] = str(oid)
    return {"job": job, "proposed_count": proposed_count}


async def apply_weight_proposals(
    *,
    job_id: str,
    approved: bool,
    approved_variant_ids: list[str] | None = None,
    shopify_client: Any,
    application_id: str,
    shop_domain: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Apply approved merchant-measured weights and verify via Shopify read-back."""
    if not approved:
        raise ValueError("Explicit merchant approval is required before updating Shopify weights.")
    if not shopify_client:
        raise ValueError("Shopify client is required.")

    col = audit_col if audit_col is not None else audit_history_collection
    oid, job = _load_quality_job(
        job_id,
        record_type=RECORD_TYPE_WEIGHT_JOB,
        shop_domain=shop_domain,
        application_id=application_id,
        col=col,
    )
    items = list(job.get("items") or [])
    selected_set = {str(v).strip() for v in (approved_variant_ids or []) if str(v).strip()}

    by_product: dict[str, list[dict[str, Any]]] = {}
    for it in items:
        vid = str(it.get("variant_id") or "")
        if selected_set and vid not in selected_set:
            continue
        if it.get("approval_status") != "pending" or not isinstance(it.get("after_weight"), dict):
            continue
        by_product.setdefault(str(it["product_id"]), []).append(it)

    if not by_product:
        raise ValueError("No pending merchant-supplied weight proposals are ready to apply.")

    tracker = BulkBatchTracker()
    for pid, prod_items in by_product.items():
        variant_updates = [
            {"variant_id": it["variant_id"], "after_weight": it["after_weight"]}
            for it in prod_items
        ]
        try:
            mut_res = await shopify_client.update_product_variant_quality(
                pid,
                variant_updates,
                return_response=True,
            )
            u_errs = (mut_res or {}).get("user_errors") or []
            g_errs = (mut_res or {}).get("graphql_errors") or []
            if u_errs or g_errs:
                raise RuntimeError(f"Shopify errors: {u_errs or g_errs}")

            saved_prod = await shopify_client.get_product_by_id(pid)
            saved_weights = {
                str(v.get("id") or ""): _extract_weight(v)
                for v in _extract_variants(saved_prod)
            }
            for it in prod_items:
                vid = str(it["variant_id"])
                exp = it["after_weight"]
                obs_val, obs_unit = saved_weights.get(vid, (None, None))
                if (
                    obs_val is not None
                    and abs(float(obs_val) - float(exp["value"])) <= 1e-3
                    and str(obs_unit or "").upper() == str(exp["unit"]).upper()
                ):
                    it["approval_status"] = "approved"
                    it["verification_status"] = "verified"
                    it["before_weight"] = {"value": float(obs_val), "unit": str(obs_unit).upper()}
                    it["error"] = None
                    tracker.record_success(vid)
                else:
                    it["approval_status"] = "approved"
                    it["verification_status"] = "verification_required"
                    it["error"] = f"Weight read-back mismatch: expected {exp}, got {obs_val} {obs_unit}."
                    tracker.record_failure(vid, it["error"])
        except Exception as exc:
            for it in prod_items:
                it["approval_status"] = "failed"
                it["verification_status"] = "failed"
                it["error"] = str(exc)
                tracker.record_failure(str(it["variant_id"]), exc)

    verified_count = sum(1 for it in items if it.get("verification_status") == "verified")
    failed_count = sum(1 for it in items if it.get("verification_status") in {"failed", "verification_required"})
    job_status = (
        "completed"
        if failed_count == 0 and verified_count > 0
        else ("partially_completed" if verified_count > 0 else "verification_failed")
    )
    all_variants = list(job.get("all_variants") or [])
    items_by_vid = {str(it.get("variant_id") or ""): it for it in items if it.get("variant_id")}
    for av_idx, av in enumerate(all_variants):
        vid = str(av.get("variant_id") or "")
        if vid in items_by_vid:
            all_variants[av_idx] = dict(items_by_vid[vid])

    total_products = int((job.get("counts") or {}).get("total_products", 0)) or None
    counts, product_groups = _recompute_weight_counts(items, all_variants, total_products=total_products)
    counts["failed"] = failed_count
    counts["verified"] = verified_count

    now = datetime.now(timezone.utc)
    col.update_one(
        {"_id": oid},
        {"$set": {"items": items, "all_variants": all_variants, "product_groups": product_groups, "counts": counts, "status": job_status, "updated_at": now}},
    )
    job["items"] = items
    job["all_variants"] = all_variants
    job["product_groups"] = product_groups
    job["counts"] = counts
    job["status"] = job_status
    job["job_id"] = str(oid)
    job["_id"] = str(oid)
    return {
        "job_id": str(oid),
        "status": job_status,
        "verified_count": verified_count,
        "failed_count": failed_count,
        "tracker": tracker.summary(),
        "job": job,
    }


# ---------------------------------------------------------------------------
# PHASE 4: VARIANT MANAGEMENT
# ---------------------------------------------------------------------------

def _variant_combo_key(selected_options: list[dict[str, Any]]) -> tuple[tuple[str, str], ...]:
    pairs: list[tuple[str, str]] = []
    for o in selected_options or []:
        if not isinstance(o, dict):
            continue
        if "optionName" in o:
            opt_name = str(o.get("optionName") or "").strip().lower()
            opt_val = str(o.get("name") or o.get("value") or "").strip().lower()
        else:
            opt_name = str(o.get("name") or "").strip().lower()
            opt_val = str(o.get("value") or "").strip().lower()
        if opt_name and opt_val:
            pairs.append((opt_name, opt_val))
    return tuple(sorted(pairs))


def _combo_key_str(selected_options: list[dict[str, Any]]) -> str:
    return "|".join(f"{k}={v}" for k, v in _variant_combo_key(selected_options))


def _format_combo_label(option_values: list[dict[str, str]]) -> str:
    return " / ".join(
        f"{str(o.get('optionName') or o.get('name') or '').strip()}: {str(o.get('name') or o.get('value') or '').strip()}"
        for o in (option_values or [])
    )


def _extract_existing_combinations(product: dict[str, Any]) -> set[tuple[tuple[str, str], ...]]:
    combos: set[tuple[tuple[str, str], ...]] = set()
    for var in _extract_variants(product):
        sel = var.get("selectedOptions") or []
        if sel:
            combos.add(_variant_combo_key(sel))
    return combos


def _product_variant_fingerprint(product: dict[str, Any]) -> str:
    payload = {
        "title": str(product.get("title") or "").strip(),
        "description": str(product.get("descriptionHtml") or product.get("description") or "").strip(),
        "product_type": str(product.get("productType") or "").strip(),
        "tags": sorted(str(t).strip() for t in (product.get("tags") or [])),
        "options": product.get("options") or [],
        "variants": [
            {
                "title": str(v.get("title") or "").strip(),
                "selectedOptions": v.get("selectedOptions") or [],
            }
            for v in _extract_variants(product)
        ],
    }
    raw = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _detect_missing_option_combinations(product: dict[str, Any]) -> list[list[dict[str, str]]]:
    raw_options = [o for o in (product.get("options") or []) if isinstance(o, dict) and o.get("name") and o.get("values")]
    if not raw_options:
        # Derive option names & values from variants[*].selectedOptions when options is omitted
        opt_map: dict[str, list[str]] = {}
        for var in _extract_variants(product):
            for sel in var.get("selectedOptions") or []:
                if not isinstance(sel, dict):
                    continue
                oname = str(sel.get("name") or "").strip()
                oval = str(sel.get("value") or "").strip()
                if oname and oval and not (oname.lower() == "title" and oval.lower() == "default title"):
                    vals = opt_map.setdefault(oname, [])
                    if oval not in vals:
                        vals.append(oval)
        raw_options = [{"name": k, "values": v} for k, v in opt_map.items()]

    options = [
        o
        for o in raw_options
        if not (
            str(o.get("name") or "").strip().lower() == "title"
            and [str(v).strip().lower() for v in (o.get("values") or [])] == ["default title"]
        )
    ]
    if not options:
        return []
    # Single-option products only have missing combinations if option.values contains unused values
    if len(options) == 1 and len(options[0].get("values") or []) <= 1:
        return []

    existing = _extract_existing_combinations(product)
    value_lists = [
        [(str(opt["name"]).strip(), str(val).strip()) for val in opt["values"] if str(val).strip()]
        for opt in options
    ]
    missing: list[list[dict[str, str]]] = []
    for combo in itertools.product(*value_lists):
        key = tuple(sorted((k.lower(), v.lower()) for k, v in combo))
        if key not in existing:
            missing.append([{"optionName": k, "name": v} for k, v in combo])
        if len(missing) >= 100:
            break
    return missing


_SIZE_MEASURE_RE = re.compile(r"\b(\d+(?:\.\d+)?\s*(?:ml|l|g|mg|kg|oz|lb))\b", re.IGNORECASE)
_NUTRITION_SERVING_CONTEXT_RE = re.compile(
    r"\b(protein|sugar|fat|carbs?|carbohydrates?|fib(?:er|re)|sodium|calories|kcal|bcaa|creatine|"
    r"caffeine|vitamins?|minerals?|per\s+serving|serving\s+size|nutriti(?:on|onal)|macros?|"
    r"net\s+(?:weight|wt)|drained\s+weight|dosage|dose|per\s+100\s*(?:g|ml)|contains)\b",
    re.IGNORECASE,
)
_PACK_RE = re.compile(r"\b(pack\s+of\s+\d+|\d+\s*[- ]?pack)\b", re.IGNORECASE)
_APPAREL_SIZE_RE = re.compile(r"\b(small|medium|large|xl|xxl)\b", re.IGNORECASE)
_FLAVOR_LIST_RE = re.compile(
    r"\b(?:flavou?rs?|available\s+in)\s*[:\-]?\s*([A-Za-z][A-Za-z\s,&/]+)",
    re.IGNORECASE,
)
_KNOWN_FLAVORS = frozenset({
    "vanilla", "chocolate", "strawberry", "mango", "banana", "coffee", "caramel",
    "mint", "lemon", "lime", "orange", "berry", "mixed berry", "unflavored", "natural",
    "kesar", "badam", "pistachio", "cardamom", "rose", "matcha", "mocha", "hazelnut",
})


def _is_package_size_context(text: str, start: int, end: int) -> bool:
    """Return True only when a measurement is not nutritional, serving-size, or net-weight metadata."""
    win_start = max(0, start - 45)
    win_end = min(len(text), end + 45)
    window = text[win_start:win_end]
    return not bool(_NUTRITION_SERVING_CONTEXT_RE.search(window))


def _analyze_single_variant_recommendations(product: dict[str, Any]) -> list[dict[str, Any]]:
    """Generate evidence-backed variant recommendations for single-variant products, distinguishing package sizes from nutritional/serving/net-weight metrics."""
    variants = _extract_variants(product)
    if len(variants) != 1:
        return []
    v0 = variants[0]
    existing_opt_vals = {
        str(o.get("value") or "").strip().lower()
        for o in (v0.get("selectedOptions") or [])
        if str(o.get("value") or "").strip()
    }
    title = str(product.get("title") or "").strip()
    desc_raw = str(product.get("descriptionHtml") or product.get("description") or "")
    desc_clean = re.sub(r"<[^>]+>", " ", desc_raw)
    tags_text = " ".join(str(t) for t in (product.get("tags") or []))
    ptype = str(product.get("productType") or "").strip()
    text_blob = f"{title} . {desc_clean} . {tags_text} . {ptype}"

    recommendations: list[dict[str, Any]] = []
    seen_vals: set[str] = set()

    # 1. Package size measurements (strictly excluding nutritional, serving size, and net weight metrics)
    package_measures: list[str] = []
    for m in _SIZE_MEASURE_RE.finditer(text_blob):
        if not _is_package_size_context(text_blob, m.start(), m.end()):
            continue
        norm = re.sub(r"\s+", "", m.group(1))
        if norm.lower() not in {x.lower() for x in package_measures}:
            package_measures.append(norm)
    if len(package_measures) >= 2:
        for val in package_measures[:6]:
            if val.lower() in existing_opt_vals:
                continue
            if val.lower() not in seen_vals:
                seen_vals.add(val.lower())
                recommendations.append({
                    "category": "package_size",
                    "optionValues": [{"optionName": "Size", "name": val}],
                    "reason": f"Product metadata lists multiple package sizes ({', '.join(package_measures[:4])}), distinct from nutritional or serving measurements.",
                    "evidence": f"Detected multiple package-size values in non-nutritional context: {', '.join(package_measures[:4])}.",
                    "confidence": "medium",
                })
        if recommendations:
            return recommendations

    # 2. Pack quantity options
    packs: list[str] = []
    for m in _PACK_RE.finditer(text_blob):
        val = " ".join(m.group(1).split()).title()
        if val.lower() not in {x.lower() for x in packs}:
            packs.append(val)
    if len(packs) >= 2:
        for val in packs[:5]:
            if val.lower() not in existing_opt_vals and val.lower() not in seen_vals:
                seen_vals.add(val.lower())
                recommendations.append({
                    "category": "pack_quantity",
                    "optionValues": [{"optionName": "Pack", "name": val}],
                    "reason": f"Product copy mentions multiple pack quantities ({', '.join(packs[:4])}).",
                    "evidence": f"Detected pack quantity options: {', '.join(packs[:4])}.",
                    "confidence": "medium",
                })
        if recommendations:
            return recommendations

    # 3. Product flavor options
    flavors_found: list[str] = []
    for m in _FLAVOR_LIST_RE.finditer(text_blob):
        snippet = m.group(1)[:80]
        for token in re.split(r"[,/&]|\band\b", snippet, flags=re.IGNORECASE):
            cleaned = token.strip().strip(".")
            if cleaned.lower() in _KNOWN_FLAVORS and cleaned.lower() not in {x.lower() for x in flavors_found}:
                flavors_found.append(cleaned.title())
    if len(flavors_found) >= 2:
        for val in flavors_found[:6]:
            if val.lower() not in existing_opt_vals and val.lower() not in seen_vals:
                seen_vals.add(val.lower())
                recommendations.append({
                    "category": "flavor",
                    "optionValues": [{"optionName": "Flavor", "name": val}],
                    "reason": f"Product copy lists multiple flavors ({', '.join(flavors_found[:4])}).",
                    "evidence": f"Detected flavor list in product description/tags: {', '.join(flavors_found[:4])}.",
                    "confidence": "medium",
                })
        if recommendations:
            return recommendations

    # 4. Apparel size options
    found_apparel: list[str] = []
    for m in _APPAREL_SIZE_RE.finditer(text_blob):
        val = m.group(1).upper() if m.group(1).lower() in {"xl", "xxl"} else m.group(1).capitalize()
        if val.lower() not in {x.lower() for x in found_apparel}:
            found_apparel.append(val)
    if len(found_apparel) >= 2:
        for val in found_apparel[:6]:
            if val.lower() not in existing_opt_vals and val.lower() not in seen_vals:
                seen_vals.add(val.lower())
                recommendations.append({
                    "category": "apparel_size",
                    "optionValues": [{"optionName": "Size", "name": val}],
                    "reason": f"Product copy lists multiple apparel sizes ({', '.join(found_apparel[:4])}).",
                    "evidence": f"Detected apparel sizes in product metadata: {', '.join(found_apparel[:4])}.",
                    "confidence": "medium",
                })
    return recommendations


def _is_default_only_product(options: list[dict[str, Any]], existing_variants: list[dict[str, Any]]) -> bool:
    """Return True when a Shopify product has only the auto-maintained Default Title variant."""
    if len(existing_variants) != 1:
        return False
    only_var = existing_variants[0]
    raw_title = str(only_var.get("title") or "").strip().lower()
    opts = [
        o for o in (only_var.get("optionValues") or [])
        if str(o.get("name") or "").strip().lower() != "default title"
    ]
    meaningful_opts = [
        o for o in (options or [])
        if isinstance(o, dict)
        and not (
            str(o.get("name") or "").strip().lower() == "title"
            and [str(v).strip().lower() for v in (o.get("values") or [])] in (["default title"], [])
        )
    ]
    return (raw_title == "default title" or not opts) and not meaningful_opts


def _recompute_variant_job_state(
    items: list[dict[str, Any]],
    *,
    scan_session_id: str | None = None,
) -> tuple[dict[str, int], str, str | None]:
    total_recs = 0
    awaiting = 0
    approved = 0
    rejected = 0
    verified = 0
    failed = 0
    verification_pending = 0
    ready_to_apply = 0
    created = 0

    # Deduplicate items by product_id to prevent duplicate product rows
    seen_pids: set[str] = set()
    deduped_items: list[dict[str, Any]] = []
    for item in items:
        pid = str(item.get("product_id") or "").strip()
        if pid:
            if pid in seen_pids:
                continue
            seen_pids.add(pid)
        deduped_items.append(item)
    if len(deduped_items) != len(items):
        items[:] = deduped_items

    for item in items:
        item_pid = str(item.get("product_id") or "").strip()
        raw_recs = item.get("recommended_variants") or []
        # Filter out stale or orphaned recommendations that do not match this product or scan session
        recs = [
            r for r in raw_recs
            if (not r.get("product_id") or str(r.get("product_id")) == item_pid)
            and (not scan_session_id or not r.get("scan_session_id") or str(r.get("scan_session_id")) == str(scan_session_id))
        ]
        if len(recs) != len(raw_recs):
            item["recommended_variants"] = recs

        total_recs += len(recs)
        item["opportunity_count"] = len(recs)
        item["eligible_for_recommendations"] = bool(recs)
        rec_statuses = [str(r.get("recommendation_status") or "awaiting_approval") for r in recs]
        shop_statuses = [r.get("shopify_status") for r in recs if r.get("shopify_status")]

        for r in recs:
            rs = r.get("recommendation_status")
            ss = r.get("shopify_status")
            if rs == "awaiting_approval":
                awaiting += 1
            elif rs == "approved":
                approved += 1
            elif rs == "rejected":
                rejected += 1
            if ss in {"applied", "verified", "verification_pending"}:
                created += 1
            if ss == "verified":
                verified += 1
            elif ss == "failed":
                failed += 1
            elif ss == "verification_pending":
                verification_pending += 1
            elif ss == "ready_to_apply":
                ready_to_apply += 1

        if recs:
            if all(s == "rejected" for s in rec_statuses):
                item["recommendation_status"] = "rejected"
            elif any(s == "approved" for s in rec_statuses):
                item["recommendation_status"] = "approved"
            else:
                item["recommendation_status"] = "awaiting_approval"
        else:
            item["recommendation_status"] = "no_recommendations"

        if "verification_pending" in shop_statuses:
            item["shopify_status"] = "verification_pending"
        elif "failed" in shop_statuses and "verified" not in shop_statuses:
            item["shopify_status"] = "failed"
        elif "verified" in shop_statuses and not any(s in {"ready_to_apply", "applying"} for s in shop_statuses):
            item["shopify_status"] = "verified"
        elif "ready_to_apply" in shop_statuses:
            item["shopify_status"] = "ready_to_apply"

    if not items or total_recs == 0:
        job_rec_status = "analyzed"
    elif awaiting > 0:
        job_rec_status = "awaiting_approval"
    elif approved > 0:
        job_rec_status = "approved"
    else:
        job_rec_status = "rejected"

    if verification_pending > 0:
        job_shop_status: str | None = "verification_pending"
    elif failed > 0 and verified == 0:
        job_shop_status = "failed"
    elif verified > 0 and ready_to_apply == 0:
        job_shop_status = "verified"
    elif ready_to_apply > 0:
        job_shop_status = "ready_to_apply"
    else:
        job_shop_status = None

    eligible_products = sum(1 for it in items if bool(it.get("recommended_variants")))
    products_with_existing_variants = sum(
        1 for it in items if (it.get("existing_variant_count") or len(it.get("existing_variants") or [])) > 0
    )
    single_variant_products = sum(
        1 for it in items if (it.get("existing_variant_count") or len(it.get("existing_variants") or [])) == 1
    )
    no_opp_products = sum(1 for it in items if not (it.get("recommended_variants") or []))
    needs_review_count = sum(
        1 for it in items
        if not (it.get("recommended_variants") or []) and it.get("eligibility_status") == "needs_review"
    )

    counts = {
        "products_scanned": len(items),
        "products_with_existing_variants": products_with_existing_variants,
        "single_variant_products": single_variant_products,
        "products_no_additional_opportunities": no_opp_products,
        "needs_review": needs_review_count,
        "eligible_products": eligible_products,
        "opportunities": eligible_products,
        "recommendations": total_recs,
        "awaiting_approval": awaiting,
        "approved": approved,
        "rejected": rejected,
        "ready_to_apply": ready_to_apply,
        "created": created,
        "verified": verified,
        "failed": failed,
        "verification_pending": verification_pending,
    }
    return counts, job_rec_status, job_shop_status


async def scan_variant_opportunities(
    *,
    shopify_client: Any,
    application_id: str,
    shop_domain: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Scan Shopify products and generate evidence-backed AI variant recommendations without inventing commercial data."""
    if not shopify_client:
        raise ValueError("Shopify client is required.")
    col = audit_col if audit_col is not None else audit_history_collection
    norm_shop = normalize_shop_domain(shop_domain)

    products = await _fetch_all_store_products(shopify_client)

    # Load previously rejected recommendations so they are not repeatedly presented unless product changed
    rejection_docs = list(
        col.find({
            "record_type": RECORD_TYPE_VARIANT_REJECTION,
            "store": norm_shop,
            "application_id": str(application_id),
        })
    )
    rejected_keys = {
        (str(d.get("product_id") or ""), str(d.get("combo_key") or ""), str(d.get("product_fingerprint") or ""))
        for d in rejection_docs
    }

    scan_session_id = f"varaudit_{uuid4().hex[:12]}"
    items: list[dict[str, Any]] = []
    for prod in products:
        pid = str(prod.get("id") or "")
        ptitle = str(prod.get("title") or "Product")
        variants = _extract_variants(prod)
        options = prod.get("options") or []
        fingerprint = _product_variant_fingerprint(prod)

        existing_variants = []
        for v in variants:
            w_val, w_unit = _extract_weight(v)
            existing_variants.append({
                "variant_id": str(v.get("id") or ""),
                "title": str(v.get("title") or ""),
                "sku": str(v.get("sku") or ""),
                "price": str(v.get("price") or ""),
                "inventory_quantity": v.get("inventoryQuantity"),
                "weight": {"value": w_val, "unit": w_unit} if w_val is not None else None,
                "optionValues": [
                    {"optionName": str(o.get("name") or ""), "name": str(o.get("value") or "")}
                    for o in (v.get("selectedOptions") or [])
                ],
            })
        existing_combos = [ev["optionValues"] for ev in existing_variants]
        is_default_only = _is_default_only_product(options, existing_variants)

        raw_recs: list[dict[str, Any]] = []
        missing_combos = _detect_missing_option_combinations(prod)
        if missing_combos:
            opt_names = [str(o.get("name") or "").strip() for o in options if isinstance(o, dict) and o.get("name")]
            for combo in missing_combos:
                raw_recs.append({
                    "optionValues": combo,
                    "reason": "Missing combination in existing Shopify option matrix.",
                    "evidence": (
                        f"Existing options ({', '.join(opt_names)}) define additional combinations, "
                        f"but {_format_combo_label(combo)} does not exist."
                    ),
                    "evidence_source": "Shopify product options",
                    "confidence": "high",
                })
        else:
            for srec in _analyze_single_variant_recommendations(prod):
                srec.setdefault("evidence_source", "Product title, description, and tags")
                raw_recs.append(srec)

        recommended_variants: list[dict[str, Any]] = []
        for rec in raw_recs:
            # Never recommend a duplicate Default Title variant
            if any(
                str(o.get("name") or "").strip().lower() == "default title"
                for o in (rec.get("optionValues") or [])
                if isinstance(o, dict)
            ):
                continue
            ckey = _combo_key_str(rec["optionValues"])
            if (pid, ckey, fingerprint) in rejected_keys:
                continue
            recommended_variants.append({
                "recommendation_id": f"rec_{uuid4().hex[:10]}",
                "scan_session_id": scan_session_id,
                "application_id": str(application_id),
                "shop_domain": norm_shop,
                "product_id": pid,
                "category": rec.get("category") or "missing_combination",
                "combo_key": ckey,
                "optionValues": rec["optionValues"],
                "reason": rec["reason"],
                "evidence": rec["evidence"],
                "evidence_source": rec.get("evidence_source") or "Verified product metadata",
                "confidence": rec["confidence"],
                "recommendation_status": "awaiting_approval",
                "shopify_status": None,
                "merchant_confirmation_requirements": [
                    "price",
                    "sku",
                    "barcode",
                    "weight",
                    "inventory_quantity",
                ],
                "commercial_fields": {},
                "error": None,
            })

        desc_plain = re.sub(r"<[^>]+>", " ", str(prod.get("descriptionHtml") or prod.get("description") or "")).strip()
        if recommended_variants:
            elig_status = "eligible"
            elig_reason = recommended_variants[0]["reason"]
        else:
            if len(variants) > 1 or len([o for o in options if isinstance(o, dict) and str(o.get("name") or "").lower() != "title"]) > 0:
                elig_status = "no_additional_opportunities"
                elig_reason = "Existing variant combinations appear complete."
            elif len(desc_plain) < 15:
                elig_status = "needs_review"
                elig_reason = "Insufficient product information."
            else:
                elig_status = "no_additional_opportunities"
                elig_reason = "No additional opportunities — No supporting evidence."

        proposed_opt_names = list(dict.fromkeys(
            str(o.get("optionName") or "").strip()
            for r in recommended_variants
            for o in (r.get("optionValues") or [])
            if isinstance(o, dict) and str(o.get("optionName") or "").strip()
        ))
        proposed_opt_vals = list(dict.fromkeys(
            _format_combo_label(r.get("optionValues") or [])
            for r in recommended_variants
        ))

        items.append({
            "scan_session_id": scan_session_id,
            "application_id": str(application_id),
            "shop_domain": norm_shop,
            "product_id": pid,
            "product_title": ptitle,
            "product_type": str(prod.get("productType") or ""),
            "product_description": desc_plain,
            "product_handle": str(prod.get("handle") or ""),
            "product_fingerprint": fingerprint,
            "existing_options": options,
            "existing_variants": existing_variants,
            "existing_variant_count": len(existing_variants),
            "is_single_variant": len(existing_variants) == 1,
            "is_default_only": is_default_only,
            "has_meaningful_variants": not is_default_only and len(existing_variants) > 0,
            "existing_combinations": existing_combos,
            "recommended_variants": recommended_variants,
            "opportunity_count": len(recommended_variants),
            "eligible_for_recommendations": bool(recommended_variants),
            "eligibility_status": elig_status,
            "eligibility_reason": elig_reason,
            "evidence_source": recommended_variants[0]["evidence_source"] if recommended_variants else "Product metadata",
            "proposed_option_names": proposed_opt_names,
            "proposed_option_values": proposed_opt_vals,
            "reason": recommended_variants[0]["reason"] if recommended_variants else elig_reason,
            "evidence": recommended_variants[0]["evidence"] if recommended_variants else elig_reason,
            "confidence": recommended_variants[0]["confidence"] if recommended_variants else "none",
            "required_merchant_fields": [
                "price",
                "sku",
                "barcode",
                "weight",
                "inventory_quantity",
            ],
            "proposed_variants": [],
            "recommendation_status": "awaiting_approval" if recommended_variants else "no_recommendations",
            "shopify_status": None,
            "approval_status": "awaiting_merchant_confirmation" if recommended_variants else "not_applicable",
            "verification_status": "not_applicable",
            "error": None,
        })

    counts, job_rec_status, job_shop_status = _recompute_variant_job_state(items, scan_session_id=scan_session_id)
    now = datetime.now(timezone.utc)
    job_doc = {
        "record_type": RECORD_TYPE_VARIANT_JOB,
        "operation_id": scan_session_id,
        "scan_session_id": scan_session_id,
        "application_id": str(application_id),
        "store": norm_shop,
        "status": "awaiting_approval" if counts["opportunities"] > 0 else "completed",
        "recommendation_status": job_rec_status,
        "shopify_status": job_shop_status,
        "counts": counts,
        "items": items,
        "scanned_at": now.isoformat(),
        "created_at": now,
        "updated_at": now,
    }
    res = col.insert_one(job_doc)
    job_doc["job_id"] = str(res.inserted_id)
    job_doc["_id"] = job_doc["job_id"]
    return job_doc


def decide_variant_recommendations(
    *,
    job_id: str,
    action: str,
    recommendation_ids: list[str] | None = None,
    product_id: str | None = None,
    select_all_eligible: bool = False,
    edited_option_values: list[dict[str, Any]] | None = None,
    application_id: str,
    shop_domain: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Approve, reject, or edit AI-generated variant recommendations before commercial confirmation/apply."""
    col = audit_col if audit_col is not None else audit_history_collection
    oid, job = _load_quality_job(
        job_id,
        record_type=RECORD_TYPE_VARIANT_JOB,
        shop_domain=shop_domain,
        application_id=application_id,
        col=col,
    )
    norm_action = str(action or "").strip().lower()
    if norm_action not in {"approve", "reject", "edit"}:
        raise ValueError("Action must be one of: approve, reject, edit.")

    items = list(job.get("items") or [])
    target_ids = {str(rid) for rid in (recommendation_ids or []) if rid}
    now = datetime.now(timezone.utc)
    updated_count = 0

    for item in items:
        if product_id and str(item.get("product_id")) != str(product_id):
            continue
        existing_keys = {
            _variant_combo_key(combo)
            for combo in (item.get("existing_combinations") or [])
        }
        recs = item.get("recommended_variants") or []
        for rec in recs:
            rid = str(rec.get("recommendation_id") or "")
            matches = (
                (select_all_eligible and rec.get("recommendation_status") == "awaiting_approval")
                or (rid in target_ids)
                or (product_id and not target_ids and rec.get("recommendation_status") == "awaiting_approval")
            )
            if not matches:
                continue

            if norm_action == "edit":
                if not isinstance(edited_option_values, list) or not edited_option_values:
                    raise ValueError("edited_option_values is required for edit action.")
                new_key = _variant_combo_key(edited_option_values)
                if not new_key:
                    raise ValueError("Edited optionValues cannot be empty.")
                if new_key in existing_keys:
                    raise ValueError("Edited option combination already exists on the Shopify product.")
                other_keys = {
                    _variant_combo_key(other.get("optionValues") or [])
                    for other in recs
                    if str(other.get("recommendation_id")) != rid
                }
                if new_key in other_keys:
                    raise ValueError("Edited option combination duplicates another recommendation.")
                rec["optionValues"] = [
                    {
                        "optionName": str(o.get("optionName") or o.get("name") or "").strip(),
                        "name": str(o.get("name") or o.get("value") or "").strip(),
                    }
                    for o in edited_option_values
                ]
                rec["combo_key"] = _combo_key_str(rec["optionValues"])
                updated_count += 1
            elif norm_action == "approve":
                rec["recommendation_status"] = "approved"
                if rec.get("commercial_fields"):
                    rec["shopify_status"] = "ready_to_apply"
                updated_count += 1
            elif norm_action == "reject":
                rec["recommendation_status"] = "rejected"
                rec["shopify_status"] = None
                col.insert_one({
                    "record_type": RECORD_TYPE_VARIANT_REJECTION,
                    "store": normalize_shop_domain(shop_domain),
                    "application_id": str(application_id),
                    "product_id": str(item.get("product_id") or ""),
                    "combo_key": str(rec.get("combo_key") or ""),
                    "product_fingerprint": str(item.get("product_fingerprint") or ""),
                    "rejected_at": now,
                })
                updated_count += 1

    if updated_count == 0:
        raise ValueError("No matching variant recommendations found for this decision.")

    counts, job_rec_status, job_shop_status = _recompute_variant_job_state(
        items,
        scan_session_id=job.get("scan_session_id"),
    )
    counts["products_scanned"] = int((job.get("counts") or {}).get("products_scanned", len(items)))
    col.update_one(
        {"_id": oid},
        {
            "$set": {
                "items": items,
                "counts": counts,
                "recommendation_status": job_rec_status,
                "shopify_status": job_shop_status,
                "updated_at": now,
            }
        },
    )
    job["items"] = items
    job["counts"] = counts
    job["recommendation_status"] = job_rec_status
    job["shopify_status"] = job_shop_status
    job["job_id"] = str(oid)
    job["_id"] = str(oid)
    return {"job": job, "updated_count": updated_count}


def add_manual_variant_proposal(
    *,
    job_id: str,
    product_id: str,
    option_values: list[dict[str, Any]],
    commercial_fields: dict[str, Any] | None = None,
    application_id: str,
    shop_domain: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Add a manual variant proposal to a scanned product without mutating Shopify."""
    col = audit_col if audit_col is not None else audit_history_collection
    oid, job = _load_quality_job(
        job_id,
        record_type=RECORD_TYPE_VARIANT_JOB,
        shop_domain=shop_domain,
        application_id=application_id,
        col=col,
    )
    items = list(job.get("items") or [])
    target = next((it for it in items if str(it.get("product_id")) == str(product_id)), None)
    if target is None:
        raise ValueError("Target product not found in variant job.")

    cleaned_opts = [
        {
            "optionName": str(o.get("optionName") or "").strip(),
            "name": str(o.get("name") or "").strip(),
        }
        for o in (option_values or [])
        if isinstance(o, dict) and str(o.get("optionName") or "").strip() and str(o.get("name") or "").strip()
    ]
    if not cleaned_opts:
        raise ValueError("At least one option name and value is required.")
    if any(o["name"].lower() == "default title" for o in cleaned_opts):
        raise ValueError("Cannot propose a duplicate Default Title variant.")

    new_key = _variant_combo_key(cleaned_opts)
    existing_keys = {_variant_combo_key(c) for c in (target.get("existing_combinations") or [])}
    if new_key in existing_keys:
        raise ValueError("This option combination already exists on the Shopify product.")
    recs = list(target.get("recommended_variants") or [])
    if any(_variant_combo_key(r.get("optionValues") or []) == new_key for r in recs):
        raise ValueError("This option combination is already in proposed variants.")

    comm = dict(commercial_fields or {})
    price_val = str(comm.get("price") or "").strip()
    if price_val:
        try:
            if float(price_val) < 0:
                raise ValueError("negative")
        except ValueError as exc:
            raise ValueError("Price must be a valid non-negative number.") from exc

    rec_doc = {
        "recommendation_id": f"rec_{uuid4().hex[:10]}",
        "scan_session_id": job.get("scan_session_id"),
        "application_id": str(application_id),
        "shop_domain": normalize_shop_domain(shop_domain),
        "product_id": str(product_id),
        "category": "manual",
        "combo_key": _combo_key_str(cleaned_opts),
        "optionValues": cleaned_opts,
        "reason": "Merchant-added variant proposal.",
        "evidence": "Manually entered by merchant.",
        "evidence_source": "Merchant input",
        "confidence": "merchant",
        "recommendation_status": "awaiting_approval",
        "shopify_status": None,
        "merchant_confirmation_requirements": [
            "price",
            "sku",
            "barcode",
            "weight",
            "inventory_quantity",
        ],
        "commercial_fields": {
            "price": price_val,
            "compare_at_price": str(comm.get("compare_at_price") or "").strip(),
            "cost": str(comm.get("cost") or "").strip(),
            "sku": str(comm.get("sku") or "").strip(),
            "barcode": str(comm.get("barcode") or "").strip(),
            "tracked": bool(comm.get("tracked", comm.get("inventory_quantity") not in (None, ""))),
            "physical_product": bool(comm.get("physical_product", True)),
            "weight_value": comm.get("weight_value"),
            "weight_unit": str(comm.get("weight_unit") or "GRAMS").strip().upper(),
            "dimensions": comm.get("dimensions") if isinstance(comm.get("dimensions"), dict) else None,
            "inventory_quantity": comm.get("inventory_quantity"),
        } if any(comm.get(k) not in (None, "") for k in ("price", "compare_at_price", "cost", "sku", "barcode", "weight_value", "inventory_quantity")) else {},
        "error": None,
    }
    recs.append(rec_doc)
    target["recommended_variants"] = recs

    counts, job_rec_status, job_shop_status = _recompute_variant_job_state(
        items,
        scan_session_id=job.get("scan_session_id"),
    )
    now = datetime.now(timezone.utc)
    col.update_one(
        {"_id": oid},
        {
            "$set": {
                "items": items,
                "counts": counts,
                "recommendation_status": job_rec_status,
                "shopify_status": job_shop_status,
                "updated_at": now,
            }
        },
    )
    job["items"] = items
    job["counts"] = counts
    job["recommendation_status"] = job_rec_status
    job["shopify_status"] = job_shop_status
    job["job_id"] = str(oid)
    job["_id"] = str(oid)
    return {"job": job, "recommendation": rec_doc}


def remove_variant_proposal(
    *,
    job_id: str,
    product_id: str,
    recommendation_id: str,
    application_id: str,
    shop_domain: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Remove an unapproved variant proposal from a scanned product."""
    col = audit_col if audit_col is not None else audit_history_collection
    oid, job = _load_quality_job(
        job_id,
        record_type=RECORD_TYPE_VARIANT_JOB,
        shop_domain=shop_domain,
        application_id=application_id,
        col=col,
    )
    items = list(job.get("items") or [])
    target = next((it for it in items if str(it.get("product_id")) == str(product_id)), None)
    if target is None:
        raise ValueError("Target product not found in variant job.")

    recs = list(target.get("recommended_variants") or [])
    to_remove = next((r for r in recs if str(r.get("recommendation_id")) == str(recommendation_id)), None)
    if to_remove is None:
        raise ValueError("Variant proposal not found.")
    if to_remove.get("recommendation_status") == "approved" or to_remove.get("shopify_status") in {"verified", "verification_pending", "applied"}:
        raise ValueError("Only unapproved variant proposals can be removed.")

    target["recommended_variants"] = [r for r in recs if str(r.get("recommendation_id")) != str(recommendation_id)]
    counts, job_rec_status, job_shop_status = _recompute_variant_job_state(
        items,
        scan_session_id=job.get("scan_session_id"),
    )
    now = datetime.now(timezone.utc)
    col.update_one(
        {"_id": oid},
        {
            "$set": {
                "items": items,
                "counts": counts,
                "recommendation_status": job_rec_status,
                "shopify_status": job_shop_status,
                "updated_at": now,
            }
        },
    )
    job["items"] = items
    job["counts"] = counts
    job["recommendation_status"] = job_rec_status
    job["shopify_status"] = job_shop_status
    job["job_id"] = str(oid)
    job["_id"] = str(oid)
    return {"job": job}


async def auto_generate_variant_suggestions_for_product(
    *,
    job_id: str,
    product_id: str,
    shopify_client: Any,
    application_id: str,
    shop_domain: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Re-analyze a scanned product using verified Shopify info and add any missing supported variant suggestions without inventing commercial fields or mutating Shopify."""
    if not shopify_client:
        raise ValueError("Shopify client is required.")
    col = audit_col if audit_col is not None else audit_history_collection
    oid, job = _load_quality_job(
        job_id,
        record_type=RECORD_TYPE_VARIANT_JOB,
        shop_domain=shop_domain,
        application_id=application_id,
        col=col,
    )
    items = list(job.get("items") or [])
    target = next((it for it in items if str(it.get("product_id")) == str(product_id)), None)
    if target is None:
        raise ValueError("Target product not found in variant job.")

    live_prod = await shopify_client.get_product_by_id(product_id)
    if not isinstance(live_prod, dict) or not live_prod.get("id"):
        raise ValueError("Could not load product from Shopify.")

    raw_recs = _detect_missing_option_combinations(live_prod)
    candidates: list[dict[str, Any]] = []
    if raw_recs:
        for combo in raw_recs:
            candidates.append({
                "optionValues": combo,
                "reason": "Missing combination in existing Shopify option matrix.",
                "evidence": f"Existing Shopify options define {_format_combo_label(combo)}.",
                "evidence_source": "Shopify product options",
                "confidence": "high",
            })
    else:
        for srec in _analyze_single_variant_recommendations(live_prod):
            srec.setdefault("evidence_source", "Product title, description, and tags")
            candidates.append(srec)

    existing_keys = {_variant_combo_key(c) for c in (target.get("existing_combinations") or [])}
    recs = list(target.get("recommended_variants") or [])
    seen_rec_keys = {_variant_combo_key(r.get("optionValues") or []) for r in recs}

    added_count = 0
    for rec in candidates:
        if any(str(o.get("name") or "").strip().lower() == "default title" for o in (rec.get("optionValues") or []) if isinstance(o, dict)):
            continue
        k = _variant_combo_key(rec["optionValues"])
        if not k or k in existing_keys or k in seen_rec_keys:
            continue
        seen_rec_keys.add(k)
        recs.append({
            "recommendation_id": f"rec_{uuid4().hex[:10]}",
            "scan_session_id": job.get("scan_session_id"),
            "application_id": str(application_id),
            "shop_domain": normalize_shop_domain(shop_domain),
            "product_id": str(product_id),
            "category": rec.get("category") or "auto_verified",
            "combo_key": _combo_key_str(rec["optionValues"]),
            "optionValues": rec["optionValues"],
            "reason": rec["reason"],
            "evidence": rec["evidence"],
            "evidence_source": rec.get("evidence_source") or "Verified product metadata",
            "confidence": rec.get("confidence") or "medium",
            "recommendation_status": "awaiting_approval",
            "shopify_status": None,
            "merchant_confirmation_requirements": [
                "price",
                "sku",
                "barcode",
                "weight",
                "inventory_quantity",
            ],
            "commercial_fields": {},
            "error": None,
        })
        added_count += 1

    target["recommended_variants"] = recs
    counts, job_rec_status, job_shop_status = _recompute_variant_job_state(
        items,
        scan_session_id=job.get("scan_session_id"),
    )
    now = datetime.now(timezone.utc)
    col.update_one(
        {"_id": oid},
        {
            "$set": {
                "items": items,
                "counts": counts,
                "recommendation_status": job_rec_status,
                "shopify_status": job_shop_status,
                "updated_at": now,
            }
        },
    )
    job["items"] = items
    job["counts"] = counts
    job["recommendation_status"] = job_rec_status
    job["shopify_status"] = job_shop_status
    job["job_id"] = str(oid)
    job["_id"] = str(oid)
    return {
        "job": job,
        "added_count": added_count,
        "message": (
            f"Added {added_count} evidence-backed variant suggestion(s). Confirm Price, SKU, and commercial fields before approval."
            if added_count > 0
            else "No additional verified variant opportunities were found in this product's metadata."
        ),
    }


def prepare_variant_proposal(
    *,
    job_id: str,
    product_id: str,
    variants_spec: list[dict[str, Any]],
    application_id: str,
    shop_domain: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Validate merchant-confirmed commercial fields ONLY after merchant chooses to approve/prepare recommendations."""
    col = audit_col if audit_col is not None else audit_history_collection
    oid, job = _load_quality_job(
        job_id,
        record_type=RECORD_TYPE_VARIANT_JOB,
        shop_domain=shop_domain,
        application_id=application_id,
        col=col,
    )
    if not variants_spec:
        raise ValueError("Provide at least one complete variant specification.")

    items = list(job.get("items") or [])
    target_item = next((it for it in items if str(it.get("product_id")) == str(product_id)), None)
    if not target_item:
        raise ValueError(f"Product {product_id} not found in variant job {job_id}.")

    existing_keys = {
        _variant_combo_key(combo)
        for combo in (target_item.get("existing_combinations") or [])
    }
    seen_new_keys: set[tuple[tuple[str, str], ...]] = set()
    validated_specs: list[dict[str, Any]] = []
    recs_by_id = {str(r.get("recommendation_id")): r for r in (target_item.get("recommended_variants") or [])}

    for idx, spec in enumerate(variants_spec):
        if not isinstance(spec, dict):
            raise ValueError(f"Variant #{idx + 1} must be an object.")
        opt_vals = spec.get("optionValues")
        if not isinstance(opt_vals, list) or not opt_vals:
            raise ValueError(f"Variant #{idx + 1} requires explicit optionValues.")
        combo_key = _variant_combo_key(opt_vals)
        if not combo_key:
            raise ValueError(f"Variant #{idx + 1} optionValues cannot be empty.")
        if combo_key in existing_keys or combo_key in seen_new_keys:
            raise ValueError(f"Duplicate variant combination at #{idx + 1}: already exists.")
        seen_new_keys.add(combo_key)

        if "price" not in spec or spec["price"] in (None, ""):
            raise ValueError(f"Variant #{idx + 1} requires merchant-confirmed price.")
        price_val = float(str(spec["price"]).strip())
        if not math.isfinite(price_val) or price_val < 0:
            raise ValueError(f"Variant #{idx + 1} price must be non-negative.")

        sku_val = str(spec.get("sku") or "").strip()
        if not _is_valid_sku(sku_val):
            raise ValueError(f"Variant #{idx + 1} requires a valid merchant-confirmed SKU.")

        if "barcode" not in spec:
            raise ValueError(f"Variant #{idx + 1} requires explicit barcode confirmation.")
        barcode_val = str(spec.get("barcode") or "").strip()

        weight = spec.get("weight")
        if not isinstance(weight, dict):
            raise ValueError(f"Variant #{idx + 1} requires merchant-confirmed weight.")
        unit = str(weight.get("unit") or "").upper()
        if unit not in ALLOWED_WEIGHT_UNITS:
            raise ValueError(f"Variant #{idx + 1} has invalid weight unit.")
        w_val = float(str(weight.get("value")).strip())
        if not math.isfinite(w_val) or w_val <= 0:
            raise ValueError(f"Variant #{idx + 1} weight must be greater than zero.")

        if "inventory_quantity" not in spec or spec["inventory_quantity"] in (None, ""):
            raise ValueError(f"Variant #{idx + 1} requires explicit inventory_quantity.")
        inv_qty = int(spec["inventory_quantity"])
        if inv_qty < 0:
            raise ValueError(f"Variant #{idx + 1} inventory_quantity cannot be negative.")

        cleaned = {
            "recommendation_id": spec.get("recommendation_id"),
            "optionValues": [
                {"optionName": str(o["optionName"]).strip(), "name": str(o["name"]).strip()}
                for o in opt_vals
            ],
            "price": f"{price_val:.2f}",
            "sku": sku_val,
            "barcode": barcode_val,
            "weight": {"value": w_val, "unit": unit},
            "inventory_quantity": inv_qty,
            "inventory_policy": str(spec.get("inventory_policy") or "DENY").upper(),
        }
        validated_specs.append(cleaned)

        rec_id = str(spec.get("recommendation_id") or "")
        matched_rec = recs_by_id.get(rec_id) or next(
            (r for r in recs_by_id.values() if _variant_combo_key(r.get("optionValues") or []) == combo_key),
            None,
        )
        if matched_rec is not None:
            matched_rec["optionValues"] = cleaned["optionValues"]
            matched_rec["combo_key"] = _combo_key_str(cleaned["optionValues"])
            matched_rec["commercial_fields"] = {k: v for k, v in cleaned.items() if k not in {"optionValues", "recommendation_id"}}
            matched_rec["recommendation_status"] = "approved"
            matched_rec["shopify_status"] = "ready_to_apply"
            matched_rec["error"] = None

    target_item["proposed_variants"] = validated_specs
    target_item["recommendation_status"] = "approved"
    target_item["shopify_status"] = "ready_to_apply"
    target_item["approval_status"] = "pending"
    target_item["verification_status"] = "pending"
    target_item["error"] = None

    counts, job_rec_status, job_shop_status = _recompute_variant_job_state(items)
    counts["products_scanned"] = int((job.get("counts") or {}).get("products_scanned", len(items)))
    now = datetime.now(timezone.utc)
    col.update_one(
        {"_id": oid},
        {
            "$set": {
                "items": items,
                "counts": counts,
                "status": "ready_to_apply",
                "recommendation_status": job_rec_status,
                "shopify_status": job_shop_status,
                "updated_at": now,
            }
        },
    )
    job["items"] = items
    job["counts"] = counts
    job["status"] = "ready_to_apply"
    job["recommendation_status"] = job_rec_status
    job["shopify_status"] = job_shop_status
    job["job_id"] = str(oid)
    job["_id"] = str(oid)
    return {"job": job, "item": target_item}


async def auto_prepare_variant_proposal(
    *,
    job_id: str,
    product_id: str,
    shopify_client: Any,
    application_id: str,
    shop_domain: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Prepare auto-create variant specs for approved recommendations using only reliable existing data + collision-checked SKUs."""
    if not shopify_client:
        raise ValueError("Shopify client is required.")
    col = audit_col if audit_col is not None else audit_history_collection
    oid, job = _load_quality_job(
        job_id,
        record_type=RECORD_TYPE_VARIANT_JOB,
        shop_domain=shop_domain,
        application_id=application_id,
        col=col,
    )
    items = list(job.get("items") or [])
    target_item = next((it for it in items if str(it.get("product_id")) == str(product_id)), None)
    if not target_item:
        raise ValueError(f"Product {product_id} not found in variant job {job_id}.")

    approved_recs = [
        r
        for r in (target_item.get("recommended_variants") or [])
        if r.get("recommendation_status") == "approved" and r.get("shopify_status") != "verified"
    ]
    if not approved_recs:
        raise ValueError("Approve at least one recommendation before running Auto-Create.")

    # Collect existing SKUs on the product and check global collisions via find_variants_by_sku
    existing_variants = target_item.get("existing_variants") or []
    used_lower = {
        str(ev.get("sku") or "").strip().lower()
        for ev in existing_variants
        if str(ev.get("sku") or "").strip()
    }
    # Only auto-fill price if every existing variant on the product shares one consistent positive price
    distinct_prices = {
        str(ev.get("price") or "").strip()
        for ev in existing_variants
        if str(ev.get("price") or "").strip()
        and _safe_positive_float(ev.get("price")) is not None
    }
    reliable_price = next(iter(distinct_prices)) if len(distinct_prices) == 1 else ""

    find_sku_fn = getattr(shopify_client, "find_variants_by_sku", None)
    prod_stub = {"id": product_id, "title": target_item.get("product_title") or "PROD"}

    draft_specs: list[dict[str, Any]] = []
    missing_fields_by_rec: dict[str, list[str]] = {}
    base_idx = len(existing_variants)

    for idx, rec in enumerate(approved_recs):
        candidate_sku = _generate_unique_sku(prod_stub, base_idx + idx, used_lower)
        if callable(find_sku_fn):
            while await find_sku_fn(candidate_sku):
                candidate_sku = _generate_unique_sku(prod_stub, base_idx + idx + 1, used_lower)

        missing_fields = []
        if not reliable_price:
            missing_fields.append("price")
        # Never invent barcode, packaged weight, or inventory_quantity
        missing_fields.extend(["barcode", "weight", "inventory_quantity"])
        missing_fields_by_rec[rec["recommendation_id"]] = missing_fields

        draft_specs.append({
            "recommendation_id": rec["recommendation_id"],
            "optionValues": rec["optionValues"],
            "sku": candidate_sku,
            "price": reliable_price,
            "barcode": "",
            "weight": {"value": "", "unit": "GRAMS"},
            "inventory_quantity": "",
            "missing_required_fields": missing_fields,
        })

    return {
        "job_id": str(oid),
        "product_id": product_id,
        "draft_variants": draft_specs,
        "missing_fields_by_rec": missing_fields_by_rec,
        "reliable_price_prefilled": bool(reliable_price),
    }


async def apply_variant_proposal(
    *,
    job_id: str,
    product_id: str | None = None,
    approved_product_ids: list[str] | None = None,
    approved: bool,
    shopify_client: Any,
    application_id: str,
    shop_domain: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Create explicitly approved variants on Shopify after live duplicate & SKU check, then verify via read-back."""
    if not approved:
        raise ValueError("Explicit merchant approval is required before creating Shopify variants.")
    if not shopify_client:
        raise ValueError("Shopify client is required.")

    col = audit_col if audit_col is not None else audit_history_collection
    oid, job = _load_quality_job(
        job_id,
        record_type=RECORD_TYPE_VARIANT_JOB,
        shop_domain=shop_domain,
        application_id=application_id,
        col=col,
    )
    items = list(job.get("items") or [])
    target_pids = (
        {str(pid) for pid in approved_product_ids if pid}
        if approved_product_ids is not None
        else ({str(product_id)} if product_id else set())
    )
    if not target_pids:
        raise ValueError("Provide product_id or approved_product_ids to apply.")

    targets = [it for it in items if str(it.get("product_id")) in target_pids]
    if not targets:
        raise ValueError(f"No matching products found in variant job {job_id}.")

    find_sku_fn = getattr(shopify_client, "find_variants_by_sku", None)
    tracker = BulkBatchTracker()
    verified_count = 0
    failed_count = 0
    pending_count = 0

    for target_item in targets:
        pid = str(target_item.get("product_id"))
        proposed_variants = target_item.get("proposed_variants") or []
        if target_item.get("recommendation_status") != "approved" or not proposed_variants:
            target_item["shopify_status"] = "failed"
            target_item["verification_status"] = "failed"
            target_item["error"] = "Variant recommendation must be approved with confirmed commercial fields before apply."
            failed_count += 1
            tracker.record_failure(pid, target_item["error"])
            if len(targets) == 1:
                col.update_one({"_id": oid}, {"$set": {"items": items, "updated_at": datetime.now(timezone.utc)}})
                raise ValueError(target_item["error"])
            continue

        # Never repeat mutation if already verified or verification_pending
        if target_item.get("shopify_status") in {"verified", "verification_pending"}:
            continue

        target_item["shopify_status"] = "applying"
        try:
            # Re-check live Shopify product to prevent duplicate combinations or SKUs
            live_before = await shopify_client.get_product_by_id(pid)
            live_combos = _extract_existing_combinations(live_before)
            for spec in proposed_variants:
                if _variant_combo_key(spec["optionValues"]) in live_combos:
                    raise ValueError("One or more proposed variant combinations already exist on Shopify.")
                if callable(find_sku_fn):
                    sku_matches = await find_sku_fn(spec["sku"])
                    if sku_matches:
                        raise ValueError(f"SKU '{spec['sku']}' is already used by another variant in the store.")

            # Resolve primary Shopify location_id for inventoryQuantities if not already present
            default_location_id = None
            if hasattr(shopify_client, "graphql") and any(
                "inventory_quantity" in s and not s.get("location_id") for s in proposed_variants
            ):
                try:
                    loc_data = await shopify_client.graphql("query { locations(first: 1) { nodes { id } } }")
                    loc_nodes = ((loc_data or {}).get("locations") or {}).get("nodes") or []
                    if loc_nodes and loc_nodes[0].get("id"):
                        default_location_id = str(loc_nodes[0]["id"])
                except Exception:
                    default_location_id = None

            specs_to_create = [
                ({**s, "location_id": default_location_id} if (default_location_id and not s.get("location_id")) else s)
                for s in proposed_variants
            ]

            mut_res = await shopify_client.create_product_variants(
                pid,
                specs_to_create,
                return_response=True,
            )
            u_errs = (mut_res or {}).get("user_errors") or []
            g_errs = (mut_res or {}).get("graphql_errors") or []
            if u_errs or g_errs:
                raise ValueError(f"Shopify errors: {u_errs or g_errs}")

            target_item["shopify_status"] = "applied"
            # Read-back verification
            live_after = await shopify_client.get_product_by_id(pid)
            after_combos = _extract_existing_combinations(live_after)
            after_skus = {str(v.get("sku") or "").strip() for v in _extract_variants(live_after)}
            missing_after = [
                spec["sku"]
                for spec in proposed_variants
                if _variant_combo_key(spec["optionValues"]) not in after_combos or spec["sku"] not in after_skus
            ]
            recs_by_key = {
                _variant_combo_key(r.get("optionValues") or []): r
                for r in (target_item.get("recommended_variants") or [])
            }
            if missing_after:
                target_item["shopify_status"] = "verification_pending"
                target_item["approval_status"] = "approved"
                target_item["verification_status"] = "verification_pending"
                target_item["error"] = f"Read-back did not confirm variant SKUs: {', '.join(missing_after)}"
                for spec in proposed_variants:
                    rec = recs_by_key.get(_variant_combo_key(spec["optionValues"]))
                    if rec:
                        rec["shopify_status"] = "verification_pending"
                pending_count += 1
                tracker.record_failure(pid, target_item["error"])
            else:
                target_item["shopify_status"] = "verified"
                target_item["approval_status"] = "approved"
                target_item["verification_status"] = "verified"
                target_item["error"] = None
                for spec in proposed_variants:
                    rec = recs_by_key.get(_variant_combo_key(spec["optionValues"]))
                    if rec:
                        rec["shopify_status"] = "verified"
                col.insert_one({
                    "record_type": "variant_creation_audit",
                    "store": normalize_shop_domain(shop_domain),
                    "application_id": str(application_id),
                    "job_id": str(oid),
                    "product_id": pid,
                    "created_variants": proposed_variants,
                    "verified": True,
                    "created_at": datetime.now(timezone.utc),
                })
                verified_count += 1
                tracker.record_success(pid)
        except Exception as exc:
            target_item["shopify_status"] = "failed"
            target_item["approval_status"] = "failed"
            target_item["verification_status"] = "failed"
            target_item["error"] = str(exc)
            for rec in (target_item.get("recommended_variants") or []):
                if rec.get("recommendation_status") == "approved" and rec.get("shopify_status") in {"ready_to_apply", "applying", None}:
                    rec["shopify_status"] = "failed"
            failed_count += 1
            tracker.record_failure(pid, str(exc))
            if len(targets) == 1:
                counts, job_rec_status, job_shop_status = _recompute_variant_job_state(items)
                col.update_one(
                    {"_id": oid},
                    {
                        "$set": {
                            "items": items,
                            "counts": counts,
                            "recommendation_status": job_rec_status,
                            "shopify_status": job_shop_status,
                            "updated_at": datetime.now(timezone.utc),
                        }
                    },
                )
                raise ValueError(str(exc)) from exc

    counts, job_rec_status, job_shop_status = _recompute_variant_job_state(items)
    counts["products_scanned"] = int((job.get("counts") or {}).get("products_scanned", len(items)))
    if pending_count > 0:
        job_status = "verification_pending"
    elif failed_count > 0 and verified_count == 0:
        job_status = "failed"
    elif failed_count > 0:
        job_status = "partial_success"
    else:
        job_status = "completed"

    now = datetime.now(timezone.utc)
    col.update_one(
        {"_id": oid},
        {
            "$set": {
                "items": items,
                "counts": counts,
                "status": job_status,
                "recommendation_status": job_rec_status,
                "shopify_status": job_shop_status,
                "updated_at": now,
            }
        },
    )
    job["items"] = items
    job["counts"] = counts
    job["status"] = job_status
    job["recommendation_status"] = job_rec_status
    job["shopify_status"] = job_shop_status
    job["job_id"] = str(oid)
    job["_id"] = str(oid)
    return {
        "job_id": str(oid),
        "status": job_status,
        "verified": verified_count > 0 and failed_count == 0 and pending_count == 0,
        "verified_count": verified_count,
        "failed_count": failed_count,
        "verification_pending_count": pending_count,
        "tracker": tracker.summary(),
        "item": targets[0] if len(targets) == 1 else None,
        "job": job,
    }


def list_quality_jobs(
    *,
    job_type: str | None = None,
    shop_domain: str,
    application_id: str,
    limit: int = 20,
    audit_col: Any = None,
) -> list[dict[str, Any]]:
    col = audit_col if audit_col is not None else audit_history_collection
    norm_shop = normalize_shop_domain(shop_domain)
    type_map = {
        "sku": RECORD_TYPE_SKU_JOB,
        "weight": RECORD_TYPE_WEIGHT_JOB,
        "variant": RECORD_TYPE_VARIANT_JOB,
    }
    if job_type and job_type in type_map:
        rec_filter: Any = type_map[job_type]
    else:
        rec_filter = {"$in": [RECORD_TYPE_SKU_JOB, RECORD_TYPE_WEIGHT_JOB, RECORD_TYPE_VARIANT_JOB]}

    docs = list(
        col.find(
            {
                "record_type": rec_filter,
                "store": norm_shop,
                "application_id": str(application_id),
            },
            {"items": 0},
        )
        .sort("created_at", DESCENDING)
        .limit(max(1, min(limit, 50)))
    )
    for d in docs:
        d["job_id"] = str(d.get("_id", ""))
        d["_id"] = d["job_id"]
    return docs
