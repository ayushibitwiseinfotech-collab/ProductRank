
"""
Central Shopify authentication manager.

Responsibilities:
1. Exchange Client ID and Client Secret for an Admin API token.
2. Cache the token in application memory.
3. Read Shopify's actual expires_in value.
4. Renew the token before it expires.
5. Prevent multiple simultaneous token requests.
6. Retry authentication after an HTTP 401 response.
"""

from __future__ import annotations

import asyncio
from time import monotonic
from typing import Any

import httpx


class ShopifyAuthManager:

    def __init__(
        self,
        shop_domain: str,
        client_id: str,
        client_secret: str,
        refresh_buffer_seconds: int = 300,
    ):

        if not shop_domain or not client_id or not client_secret:
            raise ValueError(
                "Shopify store domain, Client ID and Client Secret "
                "are required."
            )

        shop_domain = shop_domain.strip().lower()

        if (
            not shop_domain.endswith(".myshopify.com")
            or "://" in shop_domain
            or "/" in shop_domain
        ):
            raise ValueError("Invalid Shopify store domain.")

        self.shop_domain = shop_domain
        self.client_id = client_id.strip()
        self.client_secret = client_secret

        self.token_url = (
            f"https://{self.shop_domain}"
            "/admin/oauth/access_token"
        )

        self.refresh_buffer_seconds = max(
            0,
            refresh_buffer_seconds,
        )

        self.access_token: str | None = None
        self.expires_at = 0.0
        self.granted_scopes = ""

        self.lock = asyncio.Lock()

    # -----------------------------------------
    # CHECK TOKEN EXPIRATION
    # -----------------------------------------

    def is_token_valid(self):

        if not self.access_token:
            return False

        remaining = self.expires_at - monotonic()

        return remaining > self.refresh_buffer_seconds

    # -----------------------------------------
    # GET ACCESS TOKEN
    # -----------------------------------------

    async def get_access_token(self) -> str:

        if self.is_token_valid():
            return self.access_token

        async with self.lock:

            # Check again after acquiring the lock.
            if self.is_token_valid():
                return self.access_token

            return await self._request_new_token()

    # -----------------------------------------
    # GENERATE NEW ACCESS TOKEN
    # -----------------------------------------

    async def _request_new_token(self) -> str:

        payload = {
            "grant_type": "client_credentials",
            "client_id": self.client_id,
            "client_secret": self.client_secret,
        }

        try:

            async with httpx.AsyncClient(
                timeout=30
            ) as client:

                response = await client.post(
                    self.token_url,
                    data=payload,
                    headers={
                        "Accept": "application/json",
                        "Content-Type": (
                            "application/x-www-form-urlencoded"
                        ),
                    },
                )

        except httpx.RequestError as exc:

            raise RuntimeError(
                "Could not connect to Shopify authentication service. "
                "Check your internet connection and store domain."
            ) from exc

        if response.status_code != 200:

            try:
                error_data: Any = response.json()
            except ValueError:
                error_data = response.text[:1000]

            raise RuntimeError(
                "Shopify authentication failed: "
                f"HTTP {response.status_code}: {error_data}"
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise RuntimeError(
                "Shopify returned an invalid token response."
            ) from exc

        token = data.get("access_token")
        expires_in = data.get("expires_in")

        if not isinstance(token, str) or not token:
            raise RuntimeError(
                "Shopify did not return an access token."
            )

        try:
            expires_in = int(expires_in)
        except (TypeError, ValueError) as exc:
            raise RuntimeError(
                "Shopify returned an invalid token expiration value."
            ) from exc

        if expires_in <= 0:
            raise RuntimeError(
                "Shopify returned an invalid token lifetime."
            )

        # Store token securely in application memory.
        self.access_token = token

        # Use Shopify's actual expiration time.
        self.expires_at = monotonic() + expires_in

        self.granted_scopes = str(data.get("scope", ""))

        return token

    # -----------------------------------------
    # INVALIDATE EXPIRED OR REJECTED TOKEN
    # -----------------------------------------

    async def invalidate(self, rejected_token: str):

        async with self.lock:

            # Do not clear a newer token that another
            # request may already have generated.
            if self.access_token == rejected_token:

                self.access_token = None
                self.expires_at = 0.0


class MerchantTokenAuthProvider:
    """
    Authentication adapter for independent merchant stores using offline OAuth tokens
    or client credentials tokens.
    Provides the same get_access_token/invalidate interface as ShopifyAuthManager.
    Supports auto-renewal when client credentials are provided for the store.
    """

    def __init__(
        self,
        access_token: str,
        shop_domain: str | None = None,
        application_id: str | None = None,
        client_id: str | None = None,
        client_secret: str | None = None,
    ):
        if not access_token or not isinstance(access_token, str) or not access_token.strip():
            raise ValueError("A valid non-empty Shopify merchant access token is required.")
        self._access_token = access_token.strip()
        self.shop_domain = (shop_domain or "").strip().lower()
        self.application_id = (application_id or "").strip()
        self.client_id = (client_id or "").strip()
        self.client_secret = client_secret or ""
        self._lock = asyncio.Lock()

    async def get_access_token(self) -> str:
        return self._access_token

    async def invalidate(self, rejected_token: str) -> None:
        """
        Invalidation hook for rejected merchant tokens.
        If client credentials are configured, requests a new access token from Shopify,
        encrypts it, and updates the MongoDB connection record.
        """
        async with self._lock:
            # If token was already renewed by another concurrent call, keep new token
            if self._access_token != rejected_token:
                return

            if self.shop_domain and self.client_id and self.client_secret:
                try:
                    token_url = f"https://{self.shop_domain}/admin/oauth/access_token"
                    payload = {
                        "grant_type": "client_credentials",
                        "client_id": self.client_id,
                        "client_secret": self.client_secret,
                    }
                    async with httpx.AsyncClient(timeout=30) as client:
                        resp = await client.post(
                            token_url,
                            data=payload,
                            headers={
                                "Accept": "application/json",
                                "Content-Type": "application/x-www-form-urlencoded",
                            },
                        )
                    if resp.status_code == 200:
                        data = resp.json()
                        new_token = data.get("access_token")
                        if new_token and isinstance(new_token, str):
                            self._access_token = new_token
                            from datetime import datetime, timezone
                            from app.shopify.token_encryption import encrypt_token
                            from app.repositories.shopify_connections import connection_collection
                            encrypted = encrypt_token(new_token)
                            update_fields = {
                                "encrypted_access_token": encrypted,
                                "status": "active",
                                "verification_status": "verified",
                                "verification_error": None,
                                "updated_at": datetime.now(timezone.utc),
                            }
                            if "scope" in data:
                                raw_scopes = str(data["scope"])
                                update_fields["scopes"] = [s.strip() for s in raw_scopes.split(",") if s.strip()]
                            if self.application_id:
                                connection_collection.update_one(
                                    {"application_id": self.application_id, "shop_domain": self.shop_domain},
                                    {"$set": update_fields},
                                )
                            return
                except Exception as exc:
                    import logging
                    logging.getLogger(__name__).warning("Failed to auto-renew merchant token: %s", exc)

            # If renewal not possible or failed, mark connection as needing attention
            if self.application_id and self.shop_domain:
                try:
                    from datetime import datetime, timezone
                    from app.repositories.shopify_connections import connection_collection
                    connection_collection.update_one(
                        {"application_id": self.application_id, "shop_domain": self.shop_domain},
                        {
                            "$set": {
                                "status": "attention_needed",
                                "verification_status": "failed",
                                "verification_error": "Shopify API HTTP 401: Unauthorized access token.",
                                "updated_at": datetime.now(timezone.utc),
                            }
                        },
                    )
                except Exception:
                    pass

    def __repr__(self) -> str:
        return "<MerchantTokenAuthProvider token=***>"

