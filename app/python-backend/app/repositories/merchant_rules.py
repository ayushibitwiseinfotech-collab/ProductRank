"""
Merchant rules repository.

Responsibilities:
- Manage natural-language merchant guidelines and rules.
- Strictly isolate rules by (application_id, shop_domain).
- Provide CRUD and enable/disable (toggle) functionality.
- Support dynamic application without hardcoding any industry-specific rules.
"""

from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import Any

from bson import ObjectId
from bson.errors import InvalidId
from pymongo import ASCENDING, ReturnDocument

from app.db.mongodb import database
from app.schemas.shopify_connection import normalize_shop_domain

logger = logging.getLogger(__name__)

merchant_rule_collection = database["merchant_rules"]


def current_time() -> datetime:
    return datetime.now(timezone.utc)


def ensure_merchant_rule_indexes() -> None:
    """Create indexes for merchant_rules collection."""
    merchant_rule_collection.create_index(
        [
            ("application_id", ASCENDING),
            ("shop_domain", ASCENDING),
            ("is_active", ASCENDING),
        ],
        name="lookup_active_rules_by_store",
    )
    merchant_rule_collection.create_index(
        [
            ("application_id", ASCENDING),
            ("shop_domain", ASCENDING),
            ("created_at", ASCENDING),
        ],
        name="lookup_all_rules_by_store",
    )


def _safe_rule_dict(doc: dict[str, Any] | None) -> dict[str, Any] | None:
    if not doc:
        return None
    safe = dict(doc)
    safe["rule_id"] = str(safe.pop("_id"))
    return safe


def _parse_rule_id(rule_id: str) -> ObjectId:
    if not isinstance(rule_id, str) or not rule_id.strip():
        raise ValueError("Invalid rule ID.")
    try:
        return ObjectId(rule_id.strip())
    except (InvalidId, TypeError) as exc:
        raise ValueError("Invalid rule ID.") from exc


def create_merchant_rule(
    application_id: str,
    shop_domain: str,
    rule_text: str,
    *,
    category: str = "general",
    is_active: bool = True,
) -> dict[str, Any]:
    """Create a natural-language rule scoped to an authenticated store."""
    if not application_id or not str(application_id).strip():
        raise ValueError("application_id is required.")
    if not shop_domain or not str(shop_domain).strip():
        raise ValueError("shop_domain is required.")
    clean_text = (rule_text or "").strip()
    if not clean_text:
        raise ValueError("rule_text cannot be empty.")

    app_id = str(application_id).strip()
    norm_shop = normalize_shop_domain(shop_domain)
    now = current_time()

    # Prevent duplicate rules within the same store (case-insensitive)
    existing = merchant_rule_collection.find({
        "application_id": app_id,
        "shop_domain": norm_shop,
    })
    clean_lower = clean_text.casefold()
    for item in existing:
        if (item.get("rule_text") or "").strip().casefold() == clean_lower:
            raise ValueError("A rule with this exact guideline already exists for your store.")

    doc = {
        "application_id": app_id,
        "shop_domain": norm_shop,
        "rule_text": clean_text,
        "category": (category or "general").strip().lower(),
        "is_active": bool(is_active),
        "created_at": now,
        "updated_at": now,
    }

    result = merchant_rule_collection.insert_one(doc)
    doc["_id"] = result.inserted_id
    return _safe_rule_dict(doc) or {}


def list_merchant_rules(
    application_id: str,
    shop_domain: str,
    *,
    active_only: bool = False,
) -> list[dict[str, Any]]:
    """List all rules or active-only rules for an authenticated store."""
    if not application_id or not shop_domain:
        return []

    app_id = str(application_id).strip()
    norm_shop = normalize_shop_domain(shop_domain)

    query: dict[str, Any] = {
        "application_id": app_id,
        "shop_domain": norm_shop,
    }
    if active_only:
        query["is_active"] = True

    cursor = merchant_rule_collection.find(query).sort("created_at", ASCENDING)
    return [_safe_rule_dict(doc) for doc in cursor if doc]


def get_merchant_rule(
    application_id: str,
    shop_domain: str,
    rule_id: str,
) -> dict[str, Any] | None:
    """Retrieve a single rule, strictly enforcing store ownership."""
    oid = _parse_rule_id(rule_id)
    app_id = str(application_id).strip()
    norm_shop = normalize_shop_domain(shop_domain)

    doc = merchant_rule_collection.find_one({
        "_id": oid,
        "application_id": app_id,
        "shop_domain": norm_shop,
    })
    return _safe_rule_dict(doc)


def update_merchant_rule(
    application_id: str,
    shop_domain: str,
    rule_id: str,
    *,
    rule_text: str | None = None,
    category: str | None = None,
    is_active: bool | None = None,
) -> dict[str, Any] | None:
    """Update rule text, category, or active status."""
    oid = _parse_rule_id(rule_id)
    app_id = str(application_id).strip()
    norm_shop = normalize_shop_domain(shop_domain)

    updates: dict[str, Any] = {"updated_at": current_time()}
    if rule_text is not None:
        clean_text = rule_text.strip()
        if not clean_text:
            raise ValueError("rule_text cannot be empty.")
        updates["rule_text"] = clean_text
    if category is not None:
        updates["category"] = category.strip().lower()
    if is_active is not None:
        updates["is_active"] = bool(is_active)

    doc = merchant_rule_collection.find_one_and_update(
        {
            "_id": oid,
            "application_id": app_id,
            "shop_domain": norm_shop,
        },
        {"$set": updates},
        return_document=ReturnDocument.AFTER,
    )
    return _safe_rule_dict(doc)


def delete_merchant_rule(
    application_id: str,
    shop_domain: str,
    rule_id: str,
) -> bool:
    """Delete a rule scoped to the authenticated store."""
    oid = _parse_rule_id(rule_id)
    app_id = str(application_id).strip()
    norm_shop = normalize_shop_domain(shop_domain)

    res = merchant_rule_collection.delete_one({
        "_id": oid,
        "application_id": app_id,
        "shop_domain": norm_shop,
    })
    return res.deleted_count > 0


def toggle_merchant_rule(
    application_id: str,
    shop_domain: str,
    rule_id: str,
    is_active: bool,
) -> dict[str, Any] | None:
    """Enable or disable a rule without deleting it."""
    return update_merchant_rule(
        application_id,
        shop_domain,
        rule_id,
        is_active=is_active,
    )


def get_active_rules(
    application_id: str,
    shop_domain: str,
) -> list[str]:
    """Return active rule strings with category context for prompt generation."""
    rules = list_merchant_rules(application_id, shop_domain, active_only=True)
    formatted = []
    for r in rules:
        if not r or not r.get("rule_text"):
            continue
        cat = (r.get("category") or "general").strip()
        text = r["rule_text"].strip()
        if cat and cat.lower() != "general":
            formatted.append(f"[{cat.replace('_', ' ').title()}] {text}")
        else:
            formatted.append(text)
    return formatted
