"""
Store business profile repository.

Responsibilities:
- Manage store-specific business context, industry classification, merchant preferences, and rules.
- Maintain strict multi-tenant isolation via (application_id, shop_domain).
- Support any industry (nursery, jewellery, fashion, electronics, beauty, etc.) dynamically.
- Distinguish catalog-derived category suggestions ("suggested") from merchant-confirmed categories ("confirmed").
- Prevent hardcoded category or business assumptions in the core agent.
"""

from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import Any

from pymongo import ASCENDING

from app.db.mongodb import database
from app.schemas.shopify_connection import normalize_shop_domain

logger = logging.getLogger(__name__)

store_profile_collection = database["store_profiles"]


def current_time() -> datetime:
    return datetime.now(timezone.utc)


def ensure_store_profile_indexes() -> None:
    """Create unique and lookup indexes for store_profiles."""
    store_profile_collection.create_index(
        [
            ("application_id", ASCENDING),
            ("shop_domain", ASCENDING),
        ],
        unique=True,
        name="unique_application_shop_profile",
    )
    store_profile_collection.create_index(
        [("shop_domain", ASCENDING)],
        name="shop_profile_domain_idx",
    )


def _safe_profile_dict(doc: dict[str, Any] | None) -> dict[str, Any] | None:
    if not doc:
        return None
    safe = dict(doc)
    safe.pop("_id", None)
    return safe


def get_store_profile(
    application_id: str,
    shop_domain: str,
) -> dict[str, Any] | None:
    """
    Retrieve the business profile for an authenticated application and store.
    Enforces application and store scoping.
    """
    if not application_id or not shop_domain:
        return None

    app_id = str(application_id).strip()
    norm_shop = normalize_shop_domain(shop_domain)

    doc = store_profile_collection.find_one(
        {
            "application_id": app_id,
            "shop_domain": norm_shop,
        },
        {"_id": 0},
    )
    return _safe_profile_dict(doc)


def save_store_profile(
    application_id: str,
    shop_domain: str,
    *,
    business_name: str | None = None,
    business_category: str | None = None,
    category_status: str = "confirmed",
    product_categories: list[str] | None = None,
    merchant_preferences: dict[str, Any] | None = None,
    rules: list[str] | None = None,
) -> dict[str, Any]:
    """
    Save or update a store's business profile.
    `category_status` must be either 'suggested' (derived from catalog) or 'confirmed' (merchant validated).
    """
    if not application_id or not str(application_id).strip():
        raise ValueError("application_id is required.")
    if not shop_domain or not str(shop_domain).strip():
        raise ValueError("shop_domain is required.")

    app_id = str(application_id).strip()
    norm_shop = normalize_shop_domain(shop_domain)
    now = current_time()

    valid_category_status = "confirmed" if category_status == "confirmed" else "suggested"

    update_fields: dict[str, Any] = {
        "updated_at": now,
        "category_status": valid_category_status,
    }

    if business_name is not None:
        update_fields["business_name"] = str(business_name).strip()
    if business_category is not None:
        update_fields["business_category"] = str(business_category).strip()
    if product_categories is not None:
        update_fields["product_categories"] = [
            str(c).strip() for c in product_categories if str(c).strip()
        ]
    if merchant_preferences is not None:
        update_fields["merchant_preferences"] = dict(merchant_preferences)
    if rules is not None:
        update_fields["rules"] = [
            str(r).strip() for r in rules if str(r).strip()
        ]

    doc = store_profile_collection.find_one_and_update(
        {
            "application_id": app_id,
            "shop_domain": norm_shop,
        },
        {
            "$set": update_fields,
            "$setOnInsert": {
                "application_id": app_id,
                "shop_domain": norm_shop,
                "created_at": now,
            },
        },
        upsert=True,
        return_document=True,
    )
    return _safe_profile_dict(doc) or {}


def derive_store_profile_from_catalog(
    application_id: str,
    shop_domain: str,
    catalog_products: list[dict[str, Any]],
    *,
    shop_name: str | None = None,
) -> dict[str, Any]:
    """
    Derive a store profile dynamically from live Shopify catalog products.
    The derived category is marked as 'suggested' until confirmed or edited by the merchant.
    Works for any industry (nursery, jewellery, fashion, electronics, beauty, etc.).
    """
    existing = get_store_profile(application_id, shop_domain)
    if existing and existing.get("category_status") == "confirmed":
        return existing

    categories: list[str] = []
    product_types: list[str] = []
    vendors: list[str] = []

    for product in catalog_products or []:
        if not isinstance(product, dict):
            continue
        cat = product.get("category")
        if isinstance(cat, dict) and cat.get("name"):
            categories.append(str(cat["name"]).strip())
        elif isinstance(cat, dict) and cat.get("fullName"):
            categories.append(str(cat["fullName"]).strip())

        ptype = product.get("productType")
        if ptype and str(ptype).strip():
            product_types.append(str(ptype).strip())

        vendor = product.get("vendor")
        if vendor and str(vendor).strip():
            vendors.append(str(vendor).strip())

    # De-duplicate preserving order
    unique_categories = list(dict.fromkeys(categories))
    unique_types = list(dict.fromkeys(product_types))

    derived_category = ""
    if unique_categories:
        derived_category = unique_categories[0]
    elif unique_types:
        derived_category = unique_types[0]
    else:
        derived_category = "General Retail"

    all_product_cats = list(dict.fromkeys(unique_categories + unique_types))[:20]

    return save_store_profile(
        application_id=application_id,
        shop_domain=shop_domain,
        business_name=shop_name or existing.get("business_name") if existing else (shop_name or shop_domain.split(".")[0].replace("-", " ").title()),
        business_category=existing.get("business_category") if existing and existing.get("business_category") else derived_category,
        category_status="suggested" if not (existing and existing.get("category_status") == "confirmed") else "confirmed",
        product_categories=all_product_cats or (existing.get("product_categories") if existing else []),
        merchant_preferences=existing.get("merchant_preferences", {}) if existing else {},
        rules=existing.get("rules", []) if existing else [],
    )


def confirm_merchant_category(
    application_id: str,
    shop_domain: str,
    category: str,
) -> dict[str, Any]:
    """Explicitly confirm or correct the business category by the merchant."""
    return save_store_profile(
        application_id=application_id,
        shop_domain=shop_domain,
        business_category=category,
        category_status="confirmed",
    )
