"""Configured shared Shopify API client for application services."""

from app.core.config import settings
from app.shopify.client import ShopifyClient
from app.shopify.client_factory import get_shopify_client_for_store


# Shared single-store client for existing workflows (backward compatibility)
shopify_client = ShopifyClient(
    shop_domain=settings.SHOPIFY_STORE_DOMAIN,
)
