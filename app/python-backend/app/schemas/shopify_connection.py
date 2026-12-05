"""
Schemas for Shopify merchant connection management.

Responsibilities:
- Validate Shopify store domains.
- Define request and response models for OAuth installation and connection status.
- Ensure sensitive credentials (like access tokens and secrets) are NEVER
  exposed in response models.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator


# Standard Shopify myshopify.com domain pattern
SHOPIFY_DOMAIN_PATTERN = re.compile(
    r"^[a-zA-Z0-9][a-zA-Z0-9\-]*\.myshopify\.com$"
)


def normalize_shop_domain(domain: str) -> str:
    """
    Clean and validate a Shopify store domain.

    Strips scheme, trailing slashes, and whitespace, and converts to lowercase.
    """
    if not domain or not isinstance(domain, str):
        raise ValueError("Shop domain must be a non-empty string.")

    cleaned = domain.strip().lower()
    cleaned = re.sub(r"^https?://", "", cleaned)
    cleaned = cleaned.rstrip("/")

    if "/" in cleaned:
        raise ValueError("Shop domain must not contain paths or slashes.")

    if not cleaned.endswith(".myshopify.com"):
        raise ValueError("Shop domain must end with '.myshopify.com'.")

    if not SHOPIFY_DOMAIN_PATTERN.match(cleaned):
        raise ValueError(
            "Invalid Shopify store domain format. It must match '<subdomain>.myshopify.com' "
            "with letters, numbers, and hyphens."
        )

    return cleaned


class ShopifyInstallRequest(BaseModel):
    """Request payload or parameters to initiate Shopify OAuth installation."""

    shop: str = Field(
        ...,
        description="The merchant's Shopify store domain (e.g. store.myshopify.com).",
        min_length=4,
        max_length=120,
    )
    merchant_id: str | None = Field(
        default=None,
        description="Optional external merchant identifier.",
        max_length=100,
    )
    redirect_uri: str | None = Field(
        default=None,
        description="Optional custom OAuth callback redirect URI.",
        max_length=500,
    )
    frontend_origin: str | None = Field(
        default=None,
        description="Optional frontend origin URL to return to after authorization.",
        max_length=500,
    )

    @field_validator("shop")
    @classmethod
    def validate_shop(cls, value: str) -> str:
        return normalize_shop_domain(value)


class ShopifyInstallResponse(BaseModel):
    """Safe response with the authorization redirect URL."""

    authorization_url: str
    shop: str
    state: str
    reconnected: bool = False
    message: str | None = None


class ShopifyCallbackQuery(BaseModel):
    """Parameters sent back by Shopify on OAuth callback."""

    code: str = Field(..., min_length=1)
    hmac: str = Field(..., min_length=1)
    shop: str = Field(..., min_length=1)
    state: str = Field(..., min_length=1)
    timestamp: str | int | None = None
    host: str | None = None

    @field_validator("shop")
    @classmethod
    def validate_shop(cls, value: str) -> str:
        return normalize_shop_domain(value)


class ShopifyConnectionResponse(BaseModel):
    """
    Safe public response schema for a merchant's Shopify connection.

    CRITICAL: Never expose plaintext or encrypted tokens here.
    """

    application_id: str
    merchant_id: str | None = None
    shop_domain: str
    scopes: list[str] = Field(default_factory=list)
    status: Literal["active", "inactive", "disconnected", "attention_needed"]
    is_active_store: bool = False
    shop_name: str | None = None
    canonical_domain: str | None = None
    product_count: int | None = None
    has_more_products: bool | None = None
    verification_status: str | None = None
    verification_error: str | None = None
    verified_at: datetime | None = None
    connected_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class SetActiveStoreRequest(BaseModel):
    """Request to set a connected store as the active store."""

    shop_domain: str = Field(..., min_length=4, max_length=120)

    @field_validator("shop_domain")
    @classmethod
    def validate_shop(cls, value: str) -> str:
        return normalize_shop_domain(value)


class ShopifyConnectionListResponse(BaseModel):
    """List response for application-owned merchant connections."""

    success: bool = True
    count: int
    connections: list[ShopifyConnectionResponse]


class ShopifyDisconnectRequest(BaseModel):
    """Request to disconnect a Shopify store."""

    shop_domain: str = Field(..., min_length=4, max_length=120)

    @field_validator("shop_domain")
    @classmethod
    def validate_shop(cls, value: str) -> str:
        return normalize_shop_domain(value)
