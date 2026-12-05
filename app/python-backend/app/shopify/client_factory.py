"""
Shopify client factory for multi-tenant merchant store access.

Responsibilities:
- Resolve and instantiate ShopifyClient instances for authenticated applications.
- Enforce strict application ownership: credentials can only be accessed by the
  authorized application that owns the connection.
- Validate store domain formatting.
- Decrypt access tokens securely in backend memory.
- Safely reject missing, inactive, or disconnected store connections.
- Ensure in-memory client caching maintains complete store/application credential isolation.
- Never log or leak access tokens or encryption keys.
"""

from __future__ import annotations

import logging
from typing import Any

from app.core.config import settings
from app.repositories.shopify_connections import get_shopify_connection_record
from app.schemas.shopify_connection import normalize_shop_domain
from app.shopify.auth import MerchantTokenAuthProvider
from app.shopify.client import ShopifyClient
from app.shopify.token_encryption import decrypt_token


logger = logging.getLogger(__name__)

# Cache structure: (application_id, normalized_shop) -> (ShopifyClient, encrypted_token_fingerprint)
_client_cache: dict[tuple[str, str], tuple[ShopifyClient, str]] = {}


def clear_client_cache() -> None:
    """Clear all cached store clients from memory."""
    _client_cache.clear()


def evict_store_client(application_id: str, shop_domain: str) -> bool:
    """
    Evict a specific application/store client from the cache.
    Useful when a store disconnects or credentials rotate.
    """
    if not application_id or not shop_domain:
        return False
    try:
        norm_shop = normalize_shop_domain(shop_domain)
    except ValueError:
        return False

    key = (str(application_id).strip(), norm_shop)
    return _client_cache.pop(key, None) is not None


def get_shopify_client_for_store(
    application_id: str,
    shop_domain: str,
    *,
    use_cache: bool = True,
) -> ShopifyClient:
    """
    Generate or retrieve a secure ShopifyClient for an authenticated application and store.

    Parameters:
    - application_id: The authenticated external application ID.
    - shop_domain: The merchant's Shopify store domain (e.g. 'merchant.myshopify.com').
    - use_cache: Whether to reuse a cached client instance for the same credentials.

    Security & Validation:
    - Rejects empty or invalid application IDs.
    - Rejects invalid shop domains.
    - Verifies ownership in MongoDB (application_id + shop_domain).
    - Rejects missing or non-active connections (disconnected, inactive).
    - Decrypts token in memory without logging.
    - Prevents cross-tenant credential reuse or fallback.

    Raises:
    - ValueError: For invalid parameters, missing connection, or cross-tenant access.
    - RuntimeError: For inactive/disconnected stores or token decryption failure.
    """
    if not application_id or not isinstance(application_id, str) or not application_id.strip():
        raise ValueError("A valid application_id is required to resolve a Shopify client.")

    app_id = application_id.strip()

    # 1. Validate shop domain format
    normalized_shop = normalize_shop_domain(shop_domain)

    # 2. Retrieve connection document bound to this application
    connection = get_shopify_connection_record(
        application_id=app_id,
        shop_domain=normalized_shop,
    )

    if not connection:
        logger.warning(
            "Access denied: No Shopify connection found for store '%s' under application '%s'.",
            normalized_shop,
            app_id,
        )
        raise ValueError(
            f"No connection found for application '{app_id}' and store '{normalized_shop}'."
        )

    # 3. Check connection status
    status = connection.get("status")
    if status != "active":
        # Evict from cache if previously cached
        evict_store_client(app_id, normalized_shop)
        raise RuntimeError(
            f"Shopify connection for store '{normalized_shop}' is {status or 'inactive'}. "
            "Please reconnect the store."
        )

    encrypted_token = connection.get("encrypted_access_token")
    if not encrypted_token or not isinstance(encrypted_token, str):
        raise RuntimeError(
            f"No access token stored for connected store '{normalized_shop}'."
        )

    # 4. Check client cache if enabled
    cache_key = (app_id, normalized_shop)
    if use_cache and cache_key in _client_cache:
        cached_client, cached_enc_token = _client_cache[cache_key]
        if cached_enc_token == encrypted_token:
            return cached_client
        # Token changed, evict stale client
        _client_cache.pop(cache_key, None)

    # 5. Decrypt token in backend memory
    decrypted_token = decrypt_token(encrypted_token)

    # 6. Instantiate store client with injected merchant auth provider and auto-renewal credentials
    client_id = connection.get("client_id") or (
        settings.SHOPIFY_CLIENT_ID if normalized_shop.lower() == settings.SHOPIFY_STORE_DOMAIN.lower() else None
    )
    client_secret = connection.get("client_secret") or (
        settings.SHOPIFY_CLIENT_SECRET.get_secret_value() if normalized_shop.lower() == settings.SHOPIFY_STORE_DOMAIN.lower() else None
    )

    auth = MerchantTokenAuthProvider(
        access_token=decrypted_token,
        shop_domain=normalized_shop,
        application_id=app_id,
        client_id=client_id,
        client_secret=client_secret,
    )

    client = ShopifyClient(
        shop_domain=normalized_shop,
        auth=auth,
    )

    # 7. Cache client instance
    if use_cache:
        _client_cache[cache_key] = (client, encrypted_token)

    return client
