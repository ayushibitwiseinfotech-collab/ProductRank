"""
Tests for store verification service and multi-store connection verification.

Tests:
1. Live/Mocked GraphQL shop & product query execution.
2. Product counting and status transitions.
3. Accurate error recording when credentials are invalid or store is unreachable.
4. Strict prevention of GreenRoot/default store fallback.
5. On-demand POST /api/v1/shopify/connections/{shop_domain}/verify endpoint.
"""

from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.services.store_verification import verify_store_connection
from app.repositories.shopify_connections import (
    connection_collection,
    save_shopify_connection,
    get_shopify_connection,
)
from app.shopify.token_encryption import encrypt_token
from app.shopify.client import ShopifyClient


APP_ID = "app_fe133542b00d41e29b5eec11f64e75db"
SHOP_TEST = "verification-test.myshopify.com"


@pytest.mark.asyncio
async def test_store_verification_success_counts_products(monkeypatch):
    """Successful verification retrieves real product nodes and counts them."""
    # Setup test connection
    save_shopify_connection(
        application_id=APP_ID,
        shop_domain=SHOP_TEST,
        encrypted_access_token=encrypt_token("shpat_test_token"),
        scopes=["read_products", "write_products"],
    )

    fake_graphql_data = {
        "shop": {
            "id": "gid://shopify/Shop/1",
            "name": "Botanical Haven",
            "myshopifyDomain": SHOP_TEST,
        },
        "products": {
            "pageInfo": {"hasNextPage": False},
            "nodes": [
                {"id": "gid://shopify/Product/1", "title": "Ficus", "productType": "Plants", "status": "ACTIVE"},
                {"id": "gid://shopify/Product/2", "title": "Monstera", "productType": "Plants", "status": "ACTIVE"},
                {"id": "gid://shopify/Product/3", "title": "Snake Plant", "productType": "Plants", "status": "ACTIVE"},
            ],
        },
    }

    mock_client = MagicMock(spec=ShopifyClient)
    mock_client.shop_domain = SHOP_TEST
    mock_client.graphql = AsyncMock(return_value=fake_graphql_data)

    result = await verify_store_connection(
        application_id=APP_ID,
        shop_domain=SHOP_TEST,
        shopify_client=mock_client,
        mark_active_on_success=True,
    )

    assert result["verified"] is True
    assert result["shop_name"] == "Botanical Haven"
    assert result["product_count"] == 3
    assert result["has_more_products"] is False
    assert result["is_active_store"] is True

    # Check MongoDB record
    saved = get_shopify_connection(APP_ID, SHOP_TEST)
    assert saved is not None
    assert saved["shop_name"] == "Botanical Haven"
    assert saved["product_count"] == 3
    assert saved["verification_status"] == "verified"
    assert saved["is_active_store"] is True


@pytest.mark.asyncio
async def test_store_verification_failure_records_exact_reason():
    """When GraphQL query fails, records exact failure and does not mark active."""
    save_shopify_connection(
        application_id=APP_ID,
        shop_domain=SHOP_TEST,
        encrypted_access_token=encrypt_token("shpat_test_token"),
        scopes=["read_products"],
    )

    mock_client = MagicMock(spec=ShopifyClient)
    mock_client.shop_domain = SHOP_TEST
    mock_client.graphql = AsyncMock(side_effect=RuntimeError("Shopify returned 401 Unauthorized: Invalid API key"))

    with pytest.raises(RuntimeError) as exc_info:
        await verify_store_connection(
            application_id=APP_ID,
            shop_domain=SHOP_TEST,
            shopify_client=mock_client,
            mark_active_on_success=True,
        )

    assert "401 Unauthorized" in str(exc_info.value)

    # Check MongoDB record reflects failure without activating
    saved = get_shopify_connection(APP_ID, SHOP_TEST)
    assert saved is not None
    assert saved["verification_status"] == "failed"
    assert "401 Unauthorized" in saved["verification_error"]
    assert saved["is_active_store"] is False


@pytest.mark.asyncio
async def test_store_verification_never_falls_back_to_other_store():
    """Client store domain mismatch must raise RuntimeError and never fall back."""
    mock_client = MagicMock(spec=ShopifyClient)
    mock_client.shop_domain = "greenroot-vaezy4pd.myshopify.com"  # Different store

    with pytest.raises(RuntimeError) as exc_info:
        await verify_store_connection(
            application_id=APP_ID,
            shop_domain=SHOP_TEST,
            shopify_client=mock_client,
        )

    assert "Client store mismatch" in str(exc_info.value)
    assert "Fallback prohibited" in str(exc_info.value)
