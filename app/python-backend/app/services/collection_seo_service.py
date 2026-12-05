"""Collection-level SEO proposal, approval, Shopify verification, and Undo service.

Persists all Before & After records in the existing `audit_history` collection
with `record_type = "collection_optimization"`. Never mutates products.
"""

from __future__ import annotations

from datetime import datetime, timezone
import html
import re
from typing import Any
from uuid import uuid4

from bson import ObjectId
from bson.errors import InvalidId
from pymongo import DESCENDING

from app.db.mongodb import audit_history_collection
from app.schemas.shopify_connection import normalize_shop_domain

RECORD_TYPE_COLLECTION_OPT = "collection_optimization"

SUPPORTED_COLLECTION_OPT_FIELDS = frozenset({
    "title",
    "descriptionHtml",
    "seo_title",
    "seo_description",
    "handle",
})


def _strip_html(value: Any) -> str:
    if not value:
        return ""
    text = html.unescape(str(value))
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _extract_collection_snapshot(col: dict[str, Any]) -> dict[str, Any]:
    seo = col.get("seo") if isinstance(col.get("seo"), dict) else {}
    image = col.get("image") if isinstance(col.get("image"), dict) else {}
    products_count = (
        (col.get("productsCount") or {}).get("count")
        if isinstance(col.get("productsCount"), dict)
        else col.get("products_count")
    )
    return {
        "id": str(col.get("id") or ""),
        "title": str(col.get("title") or "").strip(),
        "handle": str(col.get("handle") or "").strip(),
        "description": _strip_html(col.get("description") or col.get("descriptionHtml") or ""),
        "descriptionHtml": str(col.get("descriptionHtml") or col.get("description") or "").strip(),
        "seo_title": str(seo.get("title") or "").strip(),
        "seo_description": str(seo.get("description") or "").strip(),
        "image_url": str(image.get("url") or "").strip(),
        "image_alt": str(image.get("altText") or "").strip(),
        "updated_at": str(col.get("updatedAt") or ""),
        "products_count": int(products_count or 0),
        "is_automated": bool(col.get("ruleSet")),
    }


def compute_collection_seo_status(seo_title: str | None, seo_description: str | None) -> str:
    has_title = bool(str(seo_title or "").strip())
    has_desc = bool(str(seo_description or "").strip())
    if has_title and has_desc:
        return "Optimized"
    if has_title or has_desc:
        return "Needs attention"
    return "Missing SEO"


def _generate_collection_field_proposals(
    snapshot: dict[str, Any],
    target_fields: list[str],
    instructions: str = "",
) -> dict[str, str]:
    title = snapshot.get("title") or "Collection"
    desc_plain = snapshot.get("description") or ""
    extra = str(instructions or "").strip()
    proposed: dict[str, str] = {}

    for field in target_fields:
        if field == "title":
            proposed["title"] = snapshot["title"] or title
        elif field == "descriptionHtml":
            base_desc = (
                desc_plain
                if len(desc_plain) >= 35
                else f"<p>Explore our curated {title} collection, featuring quality selections crafted for everyday needs.</p>"
            )
            if extra and extra.lower() not in base_desc.lower():
                base_desc = f"<p>{_strip_html(base_desc)} {extra}</p>"
            elif not base_desc.startswith("<"):
                base_desc = f"<p>{base_desc}</p>"
            proposed["descriptionHtml"] = base_desc
        elif field == "seo_title":
            candidate = f"{title} | Shop Curated Collection"
            if extra and len(candidate) + len(extra) + 3 <= 65:
                candidate = f"{title} — {extra}"
            proposed["seo_title"] = candidate[:70].strip()
        elif field == "seo_description":
            summary = desc_plain[:110].strip() if desc_plain else f"Browse {title} products selected for quality and value."
            if extra and len(summary) + len(extra) + 2 <= 155:
                summary = f"{summary} {extra}".strip()
            proposed["seo_description"] = summary[:160].strip()
        elif field == "handle":
            slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
            proposed["handle"] = slug or snapshot.get("handle") or "collection"

    return proposed


def _to_shopify_collection_updates(fields: dict[str, Any]) -> dict[str, Any]:
    updates: dict[str, Any] = {}
    seo_payload: dict[str, str] = {}

    for k, v in (fields or {}).items():
        if k == "title":
            updates["title"] = str(v or "").strip()
        elif k == "descriptionHtml":
            updates["descriptionHtml"] = str(v or "")
        elif k == "handle":
            updates["handle"] = str(v or "").strip().lower()
        elif k == "seo_title":
            seo_payload["title"] = str(v or "").strip()
        elif k == "seo_description":
            seo_payload["description"] = str(v or "").strip()

    if seo_payload:
        updates["seo"] = seo_payload
    return updates


def _serialize_audit_record(doc: dict[str, Any]) -> dict[str, Any]:
    out = dict(doc)
    out["audit_id"] = str(out.pop("_id"))
    for dt_key in ("created_at", "updated_at", "restored_at"):
        if isinstance(out.get(dt_key), datetime):
            out[dt_key] = out[dt_key].isoformat()
    return out


async def propose_collection_seo(
    *,
    collection_ids: list[str],
    target_fields: list[str],
    shopify_client: Any,
    application_id: str,
    shop_domain: str,
    instructions: str = "",
    audit_col=None,
) -> list[dict[str, Any]]:
    """Capture original Shopify values and persist pending collection SEO proposals."""
    if not shopify_client:
        raise RuntimeError("Shopify store connection is unavailable.")
    clean_fields = [f for f in (target_fields or []) if f in SUPPORTED_COLLECTION_OPT_FIELDS]
    if not clean_fields:
        raise ValueError("Select at least one valid collection field to optimize.")
    if not collection_ids:
        raise ValueError("Select at least one Shopify collection.")

    col = audit_col if audit_col is not None else audit_history_collection
    norm_shop = normalize_shop_domain(shop_domain)
    now = datetime.now(timezone.utc)
    records: list[dict[str, Any]] = []

    for cid in dict.fromkeys(str(x).strip() for x in collection_ids if str(x).strip()):
        live_col = await shopify_client.get_collection_by_id(cid)
        original = _extract_collection_snapshot(live_col)
        proposed = _generate_collection_field_proposals(original, clean_fields, instructions)
        op_id = str(uuid4())

        doc = {
            "record_type": RECORD_TYPE_COLLECTION_OPT,
            "operation_id": op_id,
            "store": norm_shop,
            "shop_domain": norm_shop,
            "application_id": str(application_id),
            "collection_id": original["id"],
            "collection_title": original["title"],
            "collection_handle": original["handle"],
            "target_fields": list(clean_fields),
            "changed_fields": list(proposed.keys()),
            "failed_fields": [],
            "original_values": original,
            "proposed_values": proposed,
            "approved_values": {},
            "verified_values": {},
            "approval_status": "pending",
            "shopify_mutation_status": "not_started",
            "verification_status": "not_verified",
            "restoration_status": "not_applicable",
            "error": None,
            "created_at": now,
            "updated_at": now,
        }
        inserted_id = col.insert_one(doc).inserted_id
        doc["_id"] = inserted_id
        records.append(_serialize_audit_record(doc))

    return records


async def apply_collection_seo(
    *,
    audit_id: str,
    approved: bool,
    approved_fields: dict[str, Any],
    shopify_client: Any,
    application_id: str,
    shop_domain: str,
    audit_col=None,
) -> dict[str, Any]:
    """Apply explicitly approved collection fields and verify saved Shopify values."""
    if not approved:
        raise ValueError("Explicit merchant approval is required before updating Shopify.")
    if not shopify_client:
        raise RuntimeError("Shopify store connection is unavailable.")

    col = audit_col if audit_col is not None else audit_history_collection
    norm_shop = normalize_shop_domain(shop_domain)

    try:
        oid = ObjectId(str(audit_id).strip())
    except (InvalidId, TypeError):
        raise ValueError("Collection optimization record not found.") from None

    record = col.find_one({
        "_id": oid,
        "record_type": RECORD_TYPE_COLLECTION_OPT,
        "store": norm_shop,
        "application_id": str(application_id),
    })
    if not record:
        raise ValueError("Collection optimization record not found.")

    allowed_fields = set(record.get("target_fields") or [])
    sanitized_approved = {
        k: v for k, v in (approved_fields or {}).items()
        if k in allowed_fields and k in SUPPORTED_COLLECTION_OPT_FIELDS
    }
    if not sanitized_approved:
        raise ValueError("Select at least one approved collection field to apply.")

    shopify_updates = _to_shopify_collection_updates(sanitized_approved)
    collection_id = record["collection_id"]
    now = datetime.now(timezone.utc)

    # Ensure we pass both seo.title and seo.description when updating only one so Shopify doesn't clear the other
    if "seo" in shopify_updates:
        orig = record.get("original_values") or {}
        if "title" not in shopify_updates["seo"]:
            shopify_updates["seo"]["title"] = orig.get("seo_title") or ""
        if "description" not in shopify_updates["seo"]:
            shopify_updates["seo"]["description"] = orig.get("seo_description") or ""

    claim = col.update_one(
        {
            "_id": oid,
            "shopify_mutation_status": {"$in": ["not_started", "failed"]},
        },
        {
            "$set": {
                "approval_status": "approved",
                "approved_values": sanitized_approved,
                "shopify_mutation_status": "in_progress",
                "updated_at": now,
            }
        },
    )
    if getattr(claim, "matched_count", 1) == 0:
        raise ValueError(
            "This collection optimization has already been applied or is currently in progress."
        )

    try:
        mutation_res = await shopify_client.update_collection_fields(
            collection_id,
            shopify_updates,
            return_response=True,
        )
    except Exception as exc:
        col.update_one(
            {"_id": oid},
            {
                "$set": {
                    "shopify_mutation_status": "failed",
                    "verification_status": "failed",
                    "failed_fields": list(sanitized_approved.keys()),
                    "error": str(exc),
                    "updated_at": datetime.now(timezone.utc),
                }
            },
        )
        raise RuntimeError(f"Shopify collectionUpdate failed: {exc}") from exc

    graphql_errors = (mutation_res or {}).get("graphql_errors") or []
    user_errors = (mutation_res or {}).get("user_errors") or []
    if graphql_errors or user_errors:
        err_msgs = [
            str(e.get("message") or e)
            for e in (graphql_errors + user_errors)
            if isinstance(e, dict)
        ] or ["Shopify rejected the collection update."]
        err_text = "; ".join(err_msgs)
        col.update_one(
            {"_id": oid},
            {
                "$set": {
                    "shopify_mutation_status": "failed",
                    "verification_status": "failed",
                    "failed_fields": list(sanitized_approved.keys()),
                    "error": err_text,
                    "updated_at": datetime.now(timezone.utc),
                }
            },
        )
        raise ValueError(err_text)

    # Read back saved values from Shopify to verify
    try:
        verified_raw = await shopify_client.get_collection_by_id(collection_id)
        verified_snapshot = _extract_collection_snapshot(verified_raw)
    except Exception as exc:
        col.update_one(
            {"_id": oid},
            {
                "$set": {
                    "shopify_mutation_status": "applied",
                    "verification_status": "verification_required",
                    "error": f"Mutation completed, but live verification failed: {exc}",
                    "updated_at": datetime.now(timezone.utc),
                }
            },
        )
        updated_doc = col.find_one({"_id": oid})
        return _serialize_audit_record(updated_doc)

    # Compare every approved field against live Shopify read-back
    mismatched: list[str] = []
    for k, expected in sanitized_approved.items():
        actual = verified_snapshot.get(k, "")
        if k == "descriptionHtml":
            if _strip_html(actual) != _strip_html(expected):
                mismatched.append(k)
        elif str(actual).strip() != str(expected).strip():
            mismatched.append(k)

    verification_status = "verification_required" if mismatched else "verified"
    restoration_status = "available_to_undo" if not mismatched else "not_applicable"

    col.update_one(
        {"_id": oid},
        {
            "$set": {
                "shopify_mutation_status": "applied",
                "verification_status": verification_status,
                "verified_values": verified_snapshot,
                "changed_fields": list(sanitized_approved.keys()),
                "failed_fields": mismatched,
                "restoration_status": restoration_status,
                "error": (
                    f"Verification mismatch on: {', '.join(mismatched)}"
                    if mismatched
                    else None
                ),
                "updated_at": datetime.now(timezone.utc),
            }
        },
    )
    updated_doc = col.find_one({"_id": oid})
    return _serialize_audit_record(updated_doc)


async def undo_collection_seo(
    *,
    audit_id: str,
    approved: bool,
    force_override: bool,
    shopify_client: Any,
    application_id: str,
    shop_domain: str,
    audit_col=None,
) -> dict[str, Any]:
    """Restore only the fields changed by this collection optimization using captured original values."""
    if not approved:
        raise ValueError("Explicit merchant approval is required before restoring collection fields.")
    if not shopify_client:
        raise RuntimeError("Shopify store connection is unavailable.")

    col = audit_col if audit_col is not None else audit_history_collection
    norm_shop = normalize_shop_domain(shop_domain)

    try:
        oid = ObjectId(str(audit_id).strip())
    except (InvalidId, TypeError):
        raise ValueError("Collection optimization record not found.") from None

    record = col.find_one({
        "_id": oid,
        "record_type": RECORD_TYPE_COLLECTION_OPT,
        "store": norm_shop,
        "application_id": str(application_id),
    })
    if not record:
        raise ValueError("Collection optimization record not found.")

    if record.get("restoration_status") == "restored_and_verified":
        raise ValueError("This collection optimization has already been restored.")
    if record.get("restoration_status") != "available_to_undo":
        raise ValueError("Undo is only available for verified collection optimizations.")

    changed_fields = list(record.get("changed_fields") or [])
    original = record.get("original_values") or {}
    verified_before_undo = record.get("verified_values") or {}

    if not changed_fields:
        raise ValueError("No changed fields recorded for Undo.")

    # Conflict check against live Shopify
    live_raw = await shopify_client.get_collection_by_id(record["collection_id"])
    live_now = _extract_collection_snapshot(live_raw)
    conflicts = [
        f for f in changed_fields
        if str(live_now.get(f, "")).strip() != str(verified_before_undo.get(f, "")).strip()
    ]
    if conflicts and not force_override:
        raise ValueError(
            f"Collection fields changed externally since optimization ({', '.join(conflicts)}). "
            "Confirm override before restoring."
        )

    restore_fields = {f: original.get(f, "") for f in changed_fields}
    shopify_updates = _to_shopify_collection_updates(restore_fields)
    if "seo" in shopify_updates:
        if "title" not in shopify_updates["seo"]:
            shopify_updates["seo"]["title"] = live_now.get("seo_title") or ""
        if "description" not in shopify_updates["seo"]:
            shopify_updates["seo"]["description"] = live_now.get("seo_description") or ""

    claim = col.update_one(
        {"_id": oid, "restoration_status": {"$ne": "restored_and_verified"}},
        {"$set": {"restoration_status": "restoring", "updated_at": datetime.now(timezone.utc)}},
    )
    if getattr(claim, "matched_count", 1) == 0:
        raise ValueError("Restoration is already in progress or completed.")

    mutation_res = await shopify_client.update_collection_fields(
        record["collection_id"],
        shopify_updates,
        return_response=True,
    )
    if (mutation_res or {}).get("graphql_errors") or (mutation_res or {}).get("user_errors"):
        col.update_one(
            {"_id": oid},
            {"$set": {"restoration_status": "available_to_undo", "updated_at": datetime.now(timezone.utc)}},
        )
        raise ValueError("Shopify rejected the collection restoration.")

    restored_raw = await shopify_client.get_collection_by_id(record["collection_id"])
    restored_snap = _extract_collection_snapshot(restored_raw)

    col.update_one(
        {"_id": oid},
        {
            "$set": {
                "restoration_status": "restored_and_verified",
                "verified_values": restored_snap,
                "restored_at": datetime.now(timezone.utc),
                "updated_at": datetime.now(timezone.utc),
            }
        },
    )
    updated_doc = col.find_one({"_id": oid})
    return _serialize_audit_record(updated_doc)


def list_collection_optimizations(
    *,
    shop_domain: str,
    application_id: str,
    limit: int = 50,
    audit_col=None,
) -> list[dict[str, Any]]:
    col = audit_col if audit_col is not None else audit_history_collection
    norm_shop = normalize_shop_domain(shop_domain)
    docs = list(
        col.find(
            {
                "record_type": RECORD_TYPE_COLLECTION_OPT,
                "store": norm_shop,
                "application_id": str(application_id),
            },
            {
                "raw_response": 0,
                "mutation_response": 0,
                "observed_collection": 0,
            },
        )
        .sort("created_at", DESCENDING)
        .limit(max(1, min(limit, 100)))
        .max_time_ms(20000)
    )
    return [_serialize_audit_record(d) for d in docs]
