"""
Undo Snapshots & Secure Restoration Repository.

Responsibilities:
- Persist immutable pre-mutation product snapshots after verified Shopify updates.
- Never overwrite original snapshots during subsequent mutations.
- Preview Previous Details vs. live Shopify Current Details for changed fields only.
- Detect external Shopify modifications before restoration.
- Prepare a new pending restoration proposal that goes through the existing
  merchant approval, proposal hash, Ed25519 signature, and live read-back workflow.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import logging
from typing import Any

from bson import ObjectId
from bson.errors import InvalidId
from pymongo import DESCENDING

from app.db.mongodb import audit_history_collection, proposal_collection
from app.schemas.shopify_connection import normalize_shop_domain

logger = logging.getLogger(__name__)

# Backward-compatible name; Undo records live in audit_history.
undo_snapshot_collection = audit_history_collection


def _normalize_numeric_id(value: Any) -> str:
    return str(value or "").strip().rstrip("/").split("/")[-1]


def _extract_field_map(product_or_values: dict[str, Any] | None, changed_fields: list[str]) -> dict[str, Any]:
    """Extract only the changed fields from either a Shopify product or a flat current_values dict."""
    src = product_or_values or {}
    seo_obj = src.get("seo") if isinstance(src.get("seo"), dict) else {}
    out: dict[str, Any] = {}

    for field in changed_fields:
        if field == "seo":
            out["seo_title"] = src.get("seo_title") if "seo_title" in src else (seo_obj.get("title") or "")
            out["seo_description"] = (
                src.get("seo_description")
                if "seo_description" in src
                else (seo_obj.get("description") or "")
            )
        elif field in {"seo_title", "seo_description"}:
            sub_key = "title" if field == "seo_title" else "description"
            out[field] = src.get(field) if field in src else (seo_obj.get(sub_key) or "")
        elif field == "tags":
            raw_tags = src.get("tags") or []
            out["tags"] = list(raw_tags) if isinstance(raw_tags, list) else [str(raw_tags)]
        elif field == "price":
            if "variant_prices" in src and isinstance(src.get("variant_prices"), list):
                out["price"] = deepcopy(src["variant_prices"])
            elif isinstance(src.get("variants"), dict):
                out["price"] = [
                    {
                        "variant_id": v.get("id"),
                        "title": v.get("title"),
                        "price": str(v.get("price") or ""),
                    }
                    for v in (src["variants"].get("nodes") or [])
                    if isinstance(v, dict)
                ]
            else:
                out["price"] = src.get("price") or ""
        elif field == "image_alt_text":
            if "image_alt_text" in src and isinstance(src.get("image_alt_text"), list):
                out["image_alt_text"] = deepcopy(src["image_alt_text"])
            elif isinstance(src.get("media"), dict):
                out["image_alt_text"] = [
                    {
                        "media_id": m.get("id") or "",
                        "image_url": (m.get("image") or {}).get("url") or "",
                        "before_alt": m.get("alt") or (m.get("image") or {}).get("altText") or "",
                    }
                    for m in (src["media"].get("nodes") or [])
                    if isinstance(m, dict)
                ]
            else:
                out["image_alt_text"] = []
        elif field in {"sku", "weight"}:
            if isinstance(src.get(field), list):
                out[field] = deepcopy(src[field])
            elif isinstance(src.get("variants"), dict):
                out[field] = []
                for variant in (src["variants"].get("nodes") or []):
                    if not isinstance(variant, dict):
                        continue
                    item = {
                        "variant_id": variant.get("id"),
                        "variant_title": variant.get("title"),
                    }
                    if field == "sku":
                        item["sku"] = str(variant.get("sku") or "").strip()
                    else:
                        item["weight"] = (
                            ((variant.get("inventoryItem") or {}).get("measurement") or {})
                            .get("weight")
                        )
                    out[field].append(item)
        else:
            out[field] = src.get(field) or ""
    return out


def _extract_applied_map(applied_updates: dict[str, Any] | None) -> dict[str, Any]:
    """Flatten applied_updates (expanding nested seo dict into seo_title / seo_description)."""
    out: dict[str, Any] = {}
    for k, v in (applied_updates or {}).items():
        if k == "seo" and isinstance(v, dict):
            if "title" in v:
                out["seo_title"] = v.get("title") or ""
            if "description" in v:
                out["seo_description"] = v.get("description") or ""
        elif k == "tags":
            out["tags"] = list(v) if isinstance(v, list) else [str(v)]
        elif k in {"sku", "weight"}:
            value_key = "after_sku" if k == "sku" else "after_weight"
            target_key = "sku" if k == "sku" else "weight"
            out[k] = [
                {
                    "variant_id": item.get("variant_id"),
                    "variant_title": item.get("variant_title"),
                    target_key: deepcopy(item.get(value_key)),
                }
                for item in (v or [])
                if isinstance(item, dict)
            ]
        else:
            out[k] = v
    return out


def _safe_snapshot_dict(doc: dict[str, Any] | None) -> dict[str, Any] | None:
    if not doc:
        return None
    safe = dict(doc)
    safe["snapshot_id"] = str(safe.pop("_id"))
    return safe


def _scope_query(shop_domain: str | None, application_id: str | None = None) -> dict[str, Any]:
    norm_shop = normalize_shop_domain(shop_domain) if shop_domain else ""
    query: dict[str, Any] = {"record_type": "product_undo"}
    if norm_shop:
        query["store"] = norm_shop
    if application_id is not None:
        query["application_id"] = str(application_id).strip()
    return query


def create_undo_snapshot(
    *,
    shop_domain: str,
    application_id: str | None,
    product_id: str,
    product_title: str,
    product_handle: str = "",
    original_values: dict[str, Any],
    proposed_values: dict[str, Any],
    applied_values: dict[str, Any],
    proposal_id: str,
    approval_reference: str | None = None,
    verification_status: str = "verified",
    snapshot_col=None,
) -> dict[str, Any]:
    """
    Create an immutable Undo snapshot after a verified Shopify mutation.
    Returns existing snapshot if one already exists for this proposal_id (idempotent).
    """
    if verification_status != "verified":
        raise ValueError("Undo snapshots can only be created for verified Shopify updates.")

    col = snapshot_col if snapshot_col is not None else undo_snapshot_collection
    norm_shop = normalize_shop_domain(shop_domain) if shop_domain else ""
    num_pid = _normalize_numeric_id(product_id)

    existing_filter: dict[str, Any] = {
        "record_type": "product_undo",
        "store": norm_shop,
        "proposal_id": str(proposal_id),
    }
    if application_id is not None:
        existing_filter["application_id"] = str(application_id).strip()

    existing = col.find_one(existing_filter)
    if existing:
        return _safe_snapshot_dict(existing) or {}

    flat_applied = _extract_applied_map(applied_values)
    changed_fields = list(flat_applied.keys())
    flat_original = _extract_field_map(original_values, list((applied_values or {}).keys()))
    # Ensure original keys match flat_applied keys
    filtered_original = {k: deepcopy(flat_original.get(k, "" if k != "tags" else [])) for k in changed_fields}

    now = datetime.now(timezone.utc)
    doc = {
        "record_type": "product_undo",
        "store": norm_shop,
        "application_id": str(application_id).strip() if application_id is not None else None,
        "product_id": str(product_id),
        "numeric_product_id": num_pid,
        "product_title": product_title or "Untitled Product",
        "product_handle": product_handle or "",
        "original_values": filtered_original,
        "proposed_values": deepcopy(_extract_applied_map(proposed_values)),
        "applied_values": deepcopy(flat_applied),
        "changed_fields": changed_fields,
        "proposal_id": str(proposal_id),
        "approval_reference": str(approval_reference or proposal_id),
        "verification_status": verification_status,
        "created_at": now,
        "restoration_status": "available_to_undo",
        "restorations": [],
    }
    res = col.insert_one(doc)
    doc["_id"] = res.inserted_id
    return _safe_snapshot_dict(doc) or {}


def get_undo_snapshot(
    snapshot_id: str,
    *,
    shop_domain: str,
    application_id: str | None = None,
    snapshot_col=None,
) -> dict[str, Any] | None:
    try:
        oid = ObjectId(str(snapshot_id).strip())
    except (InvalidId, TypeError) as exc:
        raise ValueError("Invalid Undo snapshot ID.") from exc

    col = snapshot_col if snapshot_col is not None else undo_snapshot_collection
    query = {"_id": oid, **_scope_query(shop_domain, application_id)}
    doc = col.find_one(query)
    return _safe_snapshot_dict(doc)


def list_undo_snapshots(
    *,
    shop_domain: str,
    application_id: str | None = None,
    product_id: str | None = None,
    limit: int = 50,
    snapshot_col=None,
) -> list[dict[str, Any]]:
    col = snapshot_col if snapshot_col is not None else undo_snapshot_collection
    query = _scope_query(shop_domain, application_id)
    if product_id:
        query["numeric_product_id"] = _normalize_numeric_id(product_id)

    cursor = col.find(query).sort("created_at", DESCENDING).limit(max(1, min(int(limit), 100))).max_time_ms(20000)
    return [_safe_snapshot_dict(d) for d in cursor if d]


def _values_equal(field: str, a: Any, b: Any) -> bool:
    if field == "tags":
        return sorted(str(x).strip().casefold() for x in (a or [])) == sorted(
            str(x).strip().casefold() for x in (b or [])
        )
    if field == "sku":
        def sku_map(items):
            return {
                _normalize_numeric_id(item.get("variant_id")):
                str(item.get("sku") or "").strip().casefold()
                for item in (items or [])
                if isinstance(item, dict)
            }
        return sku_map(a) == sku_map(b)
    if field == "weight":
        def weight_map(items):
            result = {}
            for item in (items or []):
                if not isinstance(item, dict):
                    continue
                weight = item.get("weight")
                if isinstance(weight, dict):
                    try:
                        value = str(Decimal(str(weight.get("value"))).normalize())
                    except (InvalidOperation, TypeError, ValueError):
                        value = str(weight.get("value"))
                    unit = str(weight.get("unit") or "").upper()
                    normalized_weight = (value, unit)
                else:
                    normalized_weight = None
                result[_normalize_numeric_id(item.get("variant_id"))] = normalized_weight
            return result
        return weight_map(a) == weight_map(b)
    return str(a or "").strip() == str(b or "").strip()


async def preview_undo_restoration(
    snapshot_id: str,
    *,
    shopify_client,
    shop_domain: str,
    application_id: str | None = None,
    snapshot_col=None,
) -> dict[str, Any]:
    """
    Fetch the live Shopify product and compare its current values with the snapshot's
    original_values (Previous Details) and applied_values (to detect external edits).
    """
    snapshot = get_undo_snapshot(
        snapshot_id,
        shop_domain=shop_domain,
        application_id=application_id,
        snapshot_col=snapshot_col,
    )
    if not snapshot:
        raise ValueError("Undo snapshot not found for this store.")

    live_product = await shopify_client.get_product_by_id(snapshot["product_id"])
    if not isinstance(live_product, dict) or not live_product.get("id"):
        raise RuntimeError("Could not retrieve live Shopify product for Undo preview.")

    changed_fields = snapshot.get("changed_fields") or []
    previous_details = snapshot.get("original_values") or {}
    applied_details = snapshot.get("applied_values") or {}
    current_details = _extract_field_map(live_product, changed_fields)

    conflict_fields = [
        f for f in changed_fields
        if not _values_equal(f, current_details.get(f), applied_details.get(f))
    ]

    return {
        "snapshot_id": snapshot["snapshot_id"],
        "product_id": snapshot["product_id"],
        "numeric_product_id": snapshot["numeric_product_id"],
        "product_title": live_product.get("title") or snapshot["product_title"],
        "product_handle": live_product.get("handle") or snapshot.get("product_handle") or "",
        "changed_fields": changed_fields,
        "previous_details": previous_details,
        "current_details": current_details,
        "applied_details": applied_details,
        "conflict_detected": len(conflict_fields) > 0,
        "conflict_fields": conflict_fields,
        "restoration_status": snapshot.get("restoration_status") or "available_to_undo",
        "proposal_id": snapshot.get("proposal_id"),
        "created_at": snapshot.get("created_at"),
    }


def _to_shopify_updates(changed_fields: list[str], previous_details: dict[str, Any]) -> dict[str, Any]:
    """Convert flat changed_fields + previous_details back into Shopify update_product_fields payload."""
    updates: dict[str, Any] = {}
    seo_payload: dict[str, Any] = {}
    for f in changed_fields:
        if f == "seo_title":
            seo_payload["title"] = previous_details.get("seo_title") or ""
        elif f == "seo_description":
            seo_payload["description"] = previous_details.get("seo_description") or ""
        elif f in {"title", "descriptionHtml", "productType", "tags"}:
            updates[f] = previous_details.get(f) if f != "tags" else list(previous_details.get("tags") or [])
        elif f == "price":
            prev_price = previous_details.get("price")
            if isinstance(prev_price, list) and prev_price:
                updates["price"] = [
                    {
                        "variant_id": item.get("variant_id") or item.get("id"),
                        "title": item.get("title"),
                        "after_price": item.get("before_price", item.get("price")),
                    }
                    for item in prev_price
                    if isinstance(item, dict)
                ]
        elif f == "image_alt_text":
            prev_alts = previous_details.get("image_alt_text")
            if isinstance(prev_alts, list) and prev_alts:
                updates["image_alt_text"] = [
                    {
                        "media_id": item.get("media_id"),
                        "image_url": item.get("image_url"),
                        "after_alt": item.get("before_alt", item.get("altText", "")),
                    }
                    for item in prev_alts
                    if isinstance(item, dict)
                ]
        elif f == "sku":
            updates["sku"] = [
                {
                    "variant_id": item.get("variant_id"),
                    "variant_title": item.get("variant_title"),
                    "after_sku": str(item.get("sku") or "").strip(),
                }
                for item in (previous_details.get("sku") or [])
                if isinstance(item, dict)
            ]
        elif f == "weight":
            updates["weight"] = [
                {
                    "variant_id": item.get("variant_id"),
                    "variant_title": item.get("variant_title"),
                    "after_weight": deepcopy(item.get("weight")),
                    "allow_invalid_weight_restore": True,
                }
                for item in (previous_details.get("weight") or [])
                if isinstance(item, dict)
            ]
    if seo_payload:
        updates["seo"] = seo_payload
    return updates


async def prepare_undo_restoration_proposal(
    snapshot_id: str,
    *,
    shopify_client,
    shop_domain: str,
    application_id: str | None = None,
    force_override: bool = False,
    snapshot_col=None,
    prop_col=None,
) -> dict[str, Any]:
    """
    Create a new pending restoration proposal requiring explicit merchant approval.
    Blocks automatic restoration if external Shopify changes are detected (unless
    merchant explicitly acknowledges after preview via force_override=True) or if
    a restoration is already in progress/completed.
    """
    col = snapshot_col if snapshot_col is not None else undo_snapshot_collection
    p_col = prop_col if prop_col is not None else proposal_collection

    preview = await preview_undo_restoration(
        snapshot_id,
        shopify_client=shopify_client,
        shop_domain=shop_domain,
        application_id=application_id,
        snapshot_col=col,
    )

    status = preview["restoration_status"]
    if status in {"restoring", "awaiting_approval"}:
        raise ValueError(
            "A restoration request is already pending or in progress for this change."
        )
    if status == "restored_and_verified":
        raise ValueError("This change has already been restored and verified on Shopify.")

    if preview["conflict_detected"] and not force_override:
        raise ValueError(
            "Restoration blocked: live Shopify values changed after the original update "
            f"({', '.join(preview['conflict_fields'])}). Review the updated preview and confirm before restoring."
        )

    restoration_updates = _to_shopify_updates(
        preview["changed_fields"],
        preview["previous_details"],
    )
    if not restoration_updates:
        raise ValueError("No restorable fields were found in this Undo snapshot.")
    for field in ("sku", "weight"):
        items = restoration_updates.get(field) or []
        current_items = {
            _normalize_numeric_id(item.get("variant_id")): item
            for item in (preview["current_details"].get(field) or [])
            if isinstance(item, dict)
        }
        for item in items:
            current_item = current_items.get(
                _normalize_numeric_id(item.get("variant_id"))
            )
            if current_item is None:
                raise ValueError(
                    f"Undo could not confirm the current {field} for a variant. "
                    "Refresh the preview before restoring."
                )
            before_key = "before_sku" if field == "sku" else "before_weight"
            current_key = "sku" if field == "sku" else "weight"
            item[before_key] = deepcopy(current_item.get(current_key))

    norm_shop = normalize_shop_domain(shop_domain) if shop_domain else ""
    now = datetime.now(timezone.utc)
    live_current = dict(preview["current_details"])
    proposal_doc = {
        "store": norm_shop,
        "application_id": str(application_id).strip() if application_id is not None else None,
        "product_id": preview["product_id"],
        "product_title": preview["product_title"],
        "improvement_type": "restoration",
        "target_fields": list(restoration_updates.keys()),
        "current_values": live_current,
        "proposed_updates": restoration_updates,
        "before_and_after": {
            f: {"before": live_current.get(f, ""), "after": restoration_updates[f]}
            for f in restoration_updates
        },
        "field_reasons": {
            f: "Restores original Shopify value from before the previous approved update."
            for f in restoration_updates
        },
        "explanations": [
            f"Restoration proposal created from Undo snapshot to restore {', '.join(preview['changed_fields'])}."
        ],
        "is_restoration": True,
        "undo_snapshot_id": snapshot_id,
        "original_proposal_id": preview.get("proposal_id"),
        "approval_status": "pending",
        "lifecycle_status": "pending",
        "proposal_version": 1,
        "created_at": now,
        "updated_at": now,
    }
    insert_res = p_col.insert_one(proposal_doc)
    restoration_proposal_id = str(insert_res.inserted_id)
    created = {**proposal_doc, "proposal_id": restoration_proposal_id}
    created.pop("_id", None)

    try:
        oid = ObjectId(str(snapshot_id).strip())
        claim = col.update_one(
            {
                "_id": oid,
                "restoration_status": {"$nin": ["awaiting_approval", "restoring", "restored_and_verified"]},
                **_scope_query(shop_domain, application_id),
            },
            {
                "$set": {"restoration_status": "awaiting_approval"},
                "$push": {
                    "restorations": {
                        "restoration_proposal_id": restoration_proposal_id,
                        "status": "awaiting_approval",
                        "created_at": datetime.now(timezone.utc),
                        "conflict_overridden": bool(preview["conflict_detected"] and force_override),
                    }
                },
            },
        )
        if getattr(claim, "matched_count", 1) == 0:
            p_col.delete_one({"_id": insert_res.inserted_id})
            raise ValueError("A restoration request is already pending or completed for this change.")
    except ValueError:
        raise
    except Exception:
        pass

    return {
        "proposal": created,
        "preview": preview,
        "restoration_status": "awaiting_approval",
    }


def mark_undo_restoration_result(
    snapshot_id: str,
    *,
    restoration_proposal_id: str,
    status: str,
    shop_domain: str,
    application_id: str | None = None,
    snapshot_col=None,
) -> None:
    col = snapshot_col if snapshot_col is not None else undo_snapshot_collection
    try:
        oid = ObjectId(str(snapshot_id).strip())
    except (InvalidId, TypeError):
        return

    col.update_one(
        {"_id": oid, **_scope_query(shop_domain, application_id)},
        {
            "$set": {
                "restoration_status": status,
                "last_restoration_proposal_id": str(restoration_proposal_id),
                "last_restored_at": datetime.now(timezone.utc),
            }
        },
    )
