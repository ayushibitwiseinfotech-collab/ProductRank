"""
Shopify connections repository.

Responsibilities:
- Save and upsert merchant Shopify store connections.
- Securely store ONLY encrypted access tokens.
- Ensure strict multi-tenant application isolation: one application
  can never view or access another application's connection.
- Create unique and lookup indexes.
- Manage connection status (active, inactive, disconnected).
- Decrypt access tokens only on-demand inside trusted backend code.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pymongo import ASCENDING

from app.db.mongodb import database
from app.schemas.shopify_connection import normalize_shop_domain
from app.shopify.token_encryption import decrypt_token


connection_collection = database["shopify_connections"]


def current_time() -> datetime:
    """Return the current UTC time."""
    return datetime.now(timezone.utc)


def ensure_shopify_connection_indexes() -> None:
    """
    Create MongoDB indexes for the shopify_connections collection.

    Enforces uniqueness per (application_id, shop_domain) and supports
    fast lookups by application and status.
    """
    # 1. Unique index: one connection record per application and shop
    connection_collection.create_index(
        [
            ("application_id", ASCENDING),
            ("shop_domain", ASCENDING),
        ],
        unique=True,
        name="unique_application_shop",
    )

    # 2. Index for filtering connections by application and status
    connection_collection.create_index(
        [
            ("application_id", ASCENDING),
            ("status", ASCENDING),
        ],
        name="application_status_idx",
    )

    # 3. Index on shop_domain for administrative or webhook lookups
    connection_collection.create_index(
        [("shop_domain", ASCENDING)],
        name="shop_domain_idx",
    )

    # 4. Index on application active store lookup
    connection_collection.create_index(
        [
            ("application_id", ASCENDING),
            ("is_active_store", ASCENDING),
        ],
        name="application_active_store_idx",
    )


def _safe_connection_dict(doc: dict[str, Any] | None) -> dict[str, Any] | None:
    """
    Strip MongoDB _id and encrypted_access_token from connection dictionaries
    before exposing them to API layers or logs.
    """
    if not doc:
        return None

    safe_doc = dict(doc)
    safe_doc.pop("_id", None)
    safe_doc.pop("encrypted_access_token", None)

    # Ensure is_active_store is a boolean
    safe_doc["is_active_store"] = bool(safe_doc.get("is_active_store", False))

    # Normalize scopes to a list if stored as string or list
    scopes = safe_doc.get("scopes", [])
    if isinstance(scopes, str):
        safe_doc["scopes"] = [s.strip() for s in scopes.split(",") if s.strip()]
    elif isinstance(scopes, list):
        safe_doc["scopes"] = [str(s).strip() for s in scopes if str(s).strip()]
    else:
        safe_doc["scopes"] = []

    return safe_doc


def save_shopify_connection(
    application_id: str,
    shop_domain: str,
    encrypted_access_token: str,
    scopes: list[str] | str,
    merchant_id: str | None = None,
) -> dict[str, Any]:
    """
    Save or update a merchant's Shopify connection for an authorized application.

    Stores ONLY the encrypted access token.
    Enforces application ownership via composite unique key (application_id, shop_domain).
    """
    if not application_id or not str(application_id).strip():
        raise ValueError("application_id is required.")
    if not shop_domain or not str(shop_domain).strip():
        raise ValueError("shop_domain is required.")
    if not encrypted_access_token or not str(encrypted_access_token).strip():
        raise ValueError("encrypted_access_token is required.")

    shop_domain = normalize_shop_domain(shop_domain)
    application_id = str(application_id).strip()
    merchant_id_val = str(merchant_id).strip() if merchant_id else None

    # Format scopes as list of strings
    if isinstance(scopes, str):
        normalized_scopes = [s.strip() for s in scopes.split(",") if s.strip()]
    elif isinstance(scopes, list):
        normalized_scopes = [str(s).strip() for s in scopes if str(s).strip()]
    else:
        normalized_scopes = []

    now = current_time()

    # Determine if this should be the active store (if no other active store exists)
    existing_active = connection_collection.find_one({
        "application_id": application_id,
        "is_active_store": True,
        "status": "active",
    })
    should_be_active = (existing_active is None) or (existing_active.get("shop_domain") == shop_domain)

    update_fields: dict[str, Any] = {
        "encrypted_access_token": encrypted_access_token.strip(),
        "scopes": normalized_scopes,
        "status": "active",
        "updated_at": now,
        "connected_at": now,
    }
    if should_be_active:
        update_fields["is_active_store"] = True
    if merchant_id_val is not None:
        update_fields["merchant_id"] = merchant_id_val

    result = connection_collection.find_one_and_update(
        {
            "application_id": application_id,
            "shop_domain": shop_domain,
        },
        {
            "$set": update_fields,
            "$setOnInsert": {
                "application_id": application_id,
                "shop_domain": shop_domain,
                "merchant_id": merchant_id_val,
                "created_at": now,
            },
        },
        upsert=True,
        return_document=True,
    )

    return _safe_connection_dict(result) or {}


def get_shopify_connection(
    application_id: str,
    shop_domain: str,
) -> dict[str, Any] | None:
    """
    Retrieve safe connection details for an application and store.

    Never returns the access token. Enforces application ownership.
    """
    if not application_id or not shop_domain:
        return None

    application_id = str(application_id).strip()
    shop_domain = normalize_shop_domain(shop_domain)

    doc = connection_collection.find_one(
        {
            "application_id": application_id,
            "shop_domain": shop_domain,
        },
        {"_id": 0, "encrypted_access_token": 0},
    )

    return _safe_connection_dict(doc)


def get_shopify_connection_record(
    application_id: str,
    shop_domain: str,
) -> dict[str, Any] | None:
    """
    Internal backend helper to retrieve the full connection document
    including encrypted_access_token for a specific application.
    """
    if not application_id or not shop_domain:
        return None

    application_id = str(application_id).strip()
    shop_domain = normalize_shop_domain(shop_domain)

    doc = connection_collection.find_one(
        {
            "application_id": application_id,
            "shop_domain": shop_domain,
        },
        {"_id": 0},
    )
    return doc


def get_decrypted_access_token(
    application_id: str,
    shop_domain: str,
) -> str:
    """
    Retrieve and decrypt the access token for a merchant's store.

    Enforces that the caller application owns the connection.
    Only returns the token if the connection is active.
    Raises ValueError or RuntimeError if missing, inactive, or corrupted.
    """
    connection = get_shopify_connection_record(application_id, shop_domain)
    if not connection:
        raise ValueError(
            f"No connection found for application '{application_id}' and store '{shop_domain}'."
        )

    if connection.get("status") != "active":
        raise RuntimeError(
            f"Shopify connection for '{shop_domain}' is inactive ({connection.get('status')})."
        )

    encrypted_token = connection.get("encrypted_access_token")
    if not encrypted_token:
        raise RuntimeError(
            f"No access token stored for connection '{shop_domain}'."
        )

    return decrypt_token(encrypted_token)


def list_shopify_connections(
    application_id: str,
    status: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """
    List connections belonging to an authorized application.

    Ensures one application cannot view another application's connections.
    Never includes access tokens.
    """
    if not application_id:
        return []

    application_id = str(application_id).strip()
    safe_limit = max(1, min(int(limit), 200))

    query: dict[str, Any] = {"application_id": application_id}
    if status:
        query["status"] = status

    cursor = (
        connection_collection.find(
            query,
            {"_id": 0, "encrypted_access_token": 0},
        )
        .sort("updated_at", -1)
        .limit(safe_limit)
    )

    return [_safe_connection_dict(doc) for doc in cursor if doc]


def update_shopify_connection_status(
    application_id: str,
    shop_domain: str,
    status: str,
) -> dict[str, Any] | None:
    """
    Update the status of a merchant's connection (active, inactive, disconnected).
    """
    valid_statuses = {"active", "inactive", "disconnected"}
    if status not in valid_statuses:
        raise ValueError(f"Invalid status '{status}'. Must be one of {valid_statuses}.")

    application_id = str(application_id).strip()
    shop_domain = normalize_shop_domain(shop_domain)
    now = current_time()

    doc = connection_collection.find_one_and_update(
        {
            "application_id": application_id,
            "shop_domain": shop_domain,
        },
        {
            "$set": {
                "status": status,
                "updated_at": now,
            }
        },
        return_document=True,
        projection={"_id": 0, "encrypted_access_token": 0},
    )

    return _safe_connection_dict(doc)


def disconnect_shopify_connection(
    application_id: str,
    shop_domain: str,
) -> dict[str, Any] | None:
    """
    Mark a merchant's store connection as disconnected.
    """
    application_id = str(application_id).strip()
    shop_domain = normalize_shop_domain(shop_domain)
    now = current_time()

    doc = connection_collection.find_one_and_update(
        {
            "application_id": application_id,
            "shop_domain": shop_domain,
        },
        {
            "$set": {
                "status": "disconnected",
                "is_active_store": False,
                "disconnected_at": now,
                "updated_at": now,
            }
        },
        return_document=True,
        projection={"_id": 0, "encrypted_access_token": 0},
    )

    return _safe_connection_dict(doc)


def set_active_store(
    application_id: str,
    shop_domain: str,
) -> dict[str, Any]:
    """
    Mark a specific connected store as the Active Store for the application.
    Marks all other stores under this application as inactive (is_active_store=False).
    """
    if not application_id or not shop_domain:
        raise ValueError("application_id and shop_domain are required.")

    application_id = str(application_id).strip()
    shop_domain = normalize_shop_domain(shop_domain)

    # 1. Verify connection exists and is active
    conn = connection_collection.find_one({
        "application_id": application_id,
        "shop_domain": shop_domain,
    })
    if not conn:
        raise ValueError(
            f"No connection found for application '{application_id}' and store '{shop_domain}'."
        )

    if conn.get("status") != "active":
        raise RuntimeError(
            f"Cannot set inactive or disconnected store '{shop_domain}' as active store."
        )

    now = current_time()

    # 2. Deactivate all other stores for this application
    connection_collection.update_many(
        {
            "application_id": application_id,
            "shop_domain": {"$ne": shop_domain},
        },
        {"$set": {"is_active_store": False, "updated_at": now}},
    )

    # 3. Activate the target store
    updated = connection_collection.find_one_and_update(
        {
            "application_id": application_id,
            "shop_domain": shop_domain,
        },
        {"$set": {"is_active_store": True, "updated_at": now}},
        return_document=True,
        projection={"_id": 0, "encrypted_access_token": 0},
    )

    return _safe_connection_dict(updated) or {}


def get_active_store(application_id: str) -> dict[str, Any] | None:
    """
    Retrieve the current active store connection for an authorized application.
    If none is explicitly marked, but exactly one connection has status='active',
    it will automatically set that store as active and return it.
    """
    if not application_id:
        return None

    application_id = str(application_id).strip()

    try:
        # 1. Look for explicit is_active_store=True
        doc = connection_collection.find_one(
            {
                "application_id": application_id,
                "is_active_store": True,
                "status": "active",
            },
            {"_id": 0, "encrypted_access_token": 0},
        )
        if doc:
            return _safe_connection_dict(doc)

        # 2. Fallback: If only one active store exists, auto-promote it
        active_conns = list(
            connection_collection.find(
                {"application_id": application_id, "status": "active"},
                {"_id": 0, "encrypted_access_token": 0},
            ).limit(2)
        )
        if len(active_conns) == 1:
            single_shop = active_conns[0]["shop_domain"]
            return set_active_store(application_id, single_shop)
    except Exception as exc:
        logger.warning(f"Could not retrieve active store: {exc}")
        return None

    return None
