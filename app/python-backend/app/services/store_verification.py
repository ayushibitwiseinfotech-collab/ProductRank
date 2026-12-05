"""
Store verification service.

Responsibilities:
- Verifies newly connected and existing Shopify merchant stores via read-only Admin GraphQL.
- Retrieves real shop identity (shop name, canonical myshopify domain) and live product catalog data.
- Counts real products returned without mutating anything.
- Enforces strict tenant isolation: creates ShopifyClient strictly for the target store and application.
- Never falls back to default store or GreenRoot credentials.
- Persists verification result (shop_name, product_count, verification_status, verified_at, verification_error).
- Marks store active ONLY after successful live verification.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from app.repositories.shopify_connections import (
    connection_collection,
    get_shopify_connection,
    get_shopify_connection_record,
    _safe_connection_dict,
)
from app.schemas.shopify_connection import normalize_shop_domain
from app.shopify.client import ShopifyClient
from app.shopify.client_factory import get_shopify_client_for_store, clear_client_cache


logger = logging.getLogger(__name__)

VERIFY_SHOP_AND_CATALOG_QUERY = """
query VerifyShopAndCatalog {
  shop {
    id
    name
    myshopifyDomain
    primaryDomain {
      url
      host
    }
    plan {
      displayName
      partnerDevelopment
    }
  }
  products(first: 250) {
    pageInfo {
      hasNextPage
    }
    nodes {
      id
      title
      productType
      status
      totalInventory
    }
  }
}
"""


async def verify_store_connection(
    application_id: str,
    shop_domain: str,
    shopify_client: ShopifyClient | None = None,
    mark_active_on_success: bool = True,
) -> dict[str, Any]:
    """
    Verify a connected Shopify store using read-only Admin GraphQL queries.

    1. Uses the specific store's credentials (never falls back to GreenRoot or another store).
    2. Performs read-only GraphQL query for shop details and product list.
    3. Counts returned products.
    4. Updates MongoDB connection record with verification details and product count.
    5. Marks it active only on successful verification (if mark_active_on_success is True).
    6. If verification fails, records the exact error and leaves it unverified.
    """
    if not application_id or not str(application_id).strip():
        raise ValueError("application_id is required for store verification.")
    if not shop_domain or not str(shop_domain).strip():
        raise ValueError("shop_domain is required for store verification.")

    app_id = str(application_id).strip()
    norm_shop = normalize_shop_domain(shop_domain)
    now = datetime.now(timezone.utc)

    # 1. Resolve store client strictly bound to this application and store
    client = shopify_client
    if client is None:
        try:
            client = get_shopify_client_for_store(app_id, norm_shop, use_cache=False)
        except Exception as exc:
            err_msg = f"Failed to instantiate Shopify client for {norm_shop}: {exc}"
            logger.warning(err_msg)
            # Record verification failure in connection record
            connection_collection.update_one(
                {"application_id": app_id, "shop_domain": norm_shop},
                {
                    "$set": {
                        "verification_status": "failed",
                        "verification_error": str(exc),
                        "status": "attention_needed",
                        "is_active_store": False,
                        "updated_at": now,
                    }
                },
            )
            raise ValueError(err_msg) from exc

    # Strict isolation check: verify client shop domain matches target shop
    if client.shop_domain.lower() != norm_shop.lower():
        raise RuntimeError(
            f"Client store mismatch: client belongs to '{client.shop_domain}', "
            f"but verification requested for '{norm_shop}'. Fallback prohibited."
        )

    # 2. Perform read-only Admin GraphQL query
    try:
        data = await client.graphql(VERIFY_SHOP_AND_CATALOG_QUERY)
    except Exception as exc:
        error_detail = str(exc)
        logger.error(
            "GraphQL verification failed for store %s under application %s: %s",
            norm_shop,
            app_id,
            error_detail,
        )
        connection_collection.update_one(
            {"application_id": app_id, "shop_domain": norm_shop},
            {
                "$set": {
                    "verification_status": "failed",
                    "verification_error": error_detail,
                    "status": "attention_needed",
                    "is_active_store": False,
                    "updated_at": now,
                }
            },
        )
        raise RuntimeError(
            f"Shopify verification failed for '{norm_shop}': {error_detail}"
        ) from exc

    shop_data = data.get("shop") or {}
    products_data = data.get("products") or {}
    products_nodes = products_data.get("nodes") or []

    shop_name = shop_data.get("name") or norm_shop
    canonical_domain = shop_data.get("myshopifyDomain") or norm_shop
    product_count = len(products_nodes)
    has_more = bool(products_data.get("pageInfo", {}).get("hasNextPage", False))

    # 3. Update MongoDB connection record on successful verification
    update_doc: dict[str, Any] = {
        "shop_name": shop_name,
        "canonical_domain": canonical_domain,
        "product_count": product_count,
        "has_more_products": has_more,
        "verification_status": "verified",
        "verification_error": None,
        "verified_at": now,
        "status": "active",
        "updated_at": now,
    }

    if mark_active_on_success:
        # Mark all other stores for this application as inactive
        connection_collection.update_many(
            {"application_id": app_id, "shop_domain": {"$ne": norm_shop}},
            {"$set": {"is_active_store": False, "updated_at": now}},
        )
        update_doc["is_active_store"] = True

    updated_conn = connection_collection.find_one_and_update(
        {"application_id": app_id, "shop_domain": norm_shop},
        {"$set": update_doc},
        return_document=True,
    )

    logger.info(
        "Store %s successfully verified for application %s: %s products found.",
        norm_shop,
        app_id,
        product_count,
    )

    return {
        "verified": True,
        "shop_domain": norm_shop,
        "shop_name": shop_name,
        "canonical_domain": canonical_domain,
        "product_count": product_count,
        "has_more_products": has_more,
        "status": "active",
        "is_active_store": bool(update_doc.get("is_active_store", False)),
        "verified_at": now.isoformat(),
        "connection": _safe_connection_dict(updated_conn) if updated_conn else None,
    }
