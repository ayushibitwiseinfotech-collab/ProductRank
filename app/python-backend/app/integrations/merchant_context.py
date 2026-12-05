"""
Shopify merchant context resolution and embedded-app authentication.

Responsibilities:
- Cryptographically verify Shopify App Bridge embedded session-token JWTs (HS256 with SHOPIFY_CLIENT_SECRET).
- Validate token claims: signature, expiration, audience (SHOPIFY_CLIENT_ID), and destination shop.
- Validate external application API keys (X-API-Key) paired with merchant store domain (X-Shop-Domain).
- Enforce that the store has an active, authorized connection in MongoDB.
- Instantiate and provide the store-specific ShopifyClient via client factory.
- Retrieve the store-specific business profile and rules.
- Prevent cross-store access, unauthorized fallback, or spoofing of store identity.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import logging
import time
from typing import Any
from urllib.parse import urlparse

from fastapi import Depends, Header, HTTPException, Query, Request, status

from app.core.config import settings
from app.integrations.auth import authenticate_application, require_permission
from app.repositories.shopify_connections import (
    connection_collection,
    get_shopify_connection,
    get_shopify_connection_record,
)
from app.repositories.store_profiles import (
    get_store_profile,
    save_store_profile,
)
from app.schemas.shopify_connection import normalize_shop_domain
from app.shopify.client import ShopifyClient
from app.shopify.client_factory import get_shopify_client_for_store

logger = logging.getLogger(__name__)


@dataclass
class StoreContext:
    """Encapsulates the validated multi-store identity, client, connection, and profile."""
    application_id: str
    shop_domain: str
    shopify_client: ShopifyClient
    connection: dict[str, Any]
    store_profile: dict[str, Any] = field(default_factory=dict)
    merchant_id: str | None = None
    auth_type: str = "session_token"  # "session_token" or "api_key"


def _pad_base64(val: str) -> str:
    """Pad a base64url string with '=' to a multiple of 4."""
    return val + "=" * (-len(val) % 4)


def create_shopify_session_token(
    shop_domain: str,
    *,
    client_id: str | None = None,
    client_secret: str | None = None,
    user_id: str | None = None,
    exp_seconds: int = 60,
) -> str:
    """
    Generate a valid signed Shopify Session Token JWT for testing or token issuance.
    Signed with HS256 using client_secret.
    """
    secret = client_secret or settings.SHOPIFY_CLIENT_SECRET.get_secret_value()
    app_client_id = client_id or settings.SHOPIFY_CLIENT_ID
    norm_shop = normalize_shop_domain(shop_domain)
    now = time.time()

    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "iss": f"https://{norm_shop}/admin",
        "dest": f"https://{norm_shop}",
        "aud": app_client_id,
        "sub": str(user_id or "merchant-user-1"),
        "exp": int(now + exp_seconds),
        "nbf": int(now - 1),
        "iat": int(now),
        "jti": base64.urlsafe_b64encode(hashlib.sha256(str(now).encode()).digest()[:16]).decode().rstrip("="),
    }

    h_b64 = base64.urlsafe_b64encode(
        json.dumps(header, separators=(",", ":")).encode("utf-8")
    ).decode("utf-8").rstrip("=")
    p_b64 = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":")).encode("utf-8")
    ).decode("utf-8").rstrip("=")

    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    signature = base64.urlsafe_b64encode(
        hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    ).decode("utf-8").rstrip("=")

    return f"{h_b64}.{p_b64}.{signature}"


def verify_shopify_session_token(
    token: str,
    *,
    leeway_seconds: int = 10,
) -> dict[str, Any]:
    """
    Verify and decode a Shopify App Bridge Session Token (JWT).

    Validates:
    - JWT format (3 dot-separated parts)
    - Algorithm is HS256
    - Cryptographic signature using SHOPIFY_CLIENT_SECRET
    - Token is not expired and is active (exp, nbf)
    - Audience strictly matches SHOPIFY_CLIENT_ID

    Returns decoded claims dict with normalized 'shop_domain'.
    Raises HTTPException(401) on any verification failure.
    """
    if not token or not isinstance(token, str):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Shopify session token.",
        )

    parts = token.strip().split(".")
    if len(parts) != 3:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Shopify session token format.",
        )

    header_b64, payload_b64, signature_b64 = parts

    # 1. Decode header
    try:
        header_bytes = base64.urlsafe_b64decode(_pad_base64(header_b64))
        header = json.loads(header_bytes.decode("utf-8"))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Malformed session token header.",
        ) from exc

    if header.get("alg") != "HS256":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Unsupported session token algorithm: {header.get('alg')}.",
        )

    # 2. Verify signature
    client_secret = settings.SHOPIFY_CLIENT_SECRET.get_secret_value()
    if not client_secret:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Shopify client secret is not configured.",
        )

    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    expected_sig = hmac.new(
        client_secret.encode("utf-8"),
        signing_input,
        hashlib.sha256,
    ).digest()

    try:
        actual_sig = base64.urlsafe_b64decode(_pad_base64(signature_b64))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Malformed session token signature.",
        ) from exc

    if not hmac.compare_digest(expected_sig, actual_sig):
        logger.warning("Shopify session token signature verification failed.")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Shopify session token signature.",
        )

    # 3. Decode payload
    try:
        payload_bytes = base64.urlsafe_b64decode(_pad_base64(payload_b64))
        payload = json.loads(payload_bytes.decode("utf-8"))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Malformed session token payload.",
        ) from exc

    now = time.time()

    # 4. Check expiration
    exp = payload.get("exp")
    if exp is not None:
        try:
            if now > float(exp) + leeway_seconds:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Shopify session token has expired. Please refresh the page.",
                )
        except (ValueError, TypeError) as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token expiration timestamp.",
            ) from exc

    # 5. Check not-before
    nbf = payload.get("nbf")
    if nbf is not None:
        try:
            if now < float(nbf) - leeway_seconds:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Shopify session token is not active yet.",
                )
        except (ValueError, TypeError) as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token not-before timestamp.",
            ) from exc

    # 6. Check audience
    aud = payload.get("aud")
    expected_aud = settings.SHOPIFY_CLIENT_ID
    if not aud or str(aud) != str(expected_aud):
        logger.warning(
            "Session token audience mismatch: expected '%s', got '%s'",
            expected_aud,
            aud,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session token audience does not match this Shopify application.",
        )

    # 7. Extract and normalize destination shop domain
    dest = payload.get("dest")
    if not dest:
        dest = payload.get("iss")
    if not dest:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing destination shop in session token.",
        )

    # Extract hostname from URL if URL was passed (e.g. https://store.myshopify.com)
    if "://" in str(dest):
        parsed = urlparse(str(dest))
        raw_shop = parsed.netloc or parsed.path
    else:
        raw_shop = str(dest)

    try:
        shop_domain = normalize_shop_domain(raw_shop)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid shop domain in session token: {exc}",
        ) from exc

    payload["shop_domain"] = shop_domain
    return payload


def resolve_store_context(
    *,
    session_token: str | None = None,
    x_api_key: str | None = None,
    requested_shop_domain: str | None = None,
    required_permission: str | None = None,
    allow_legacy_fallback: bool = False,
    application: dict | None = None,
) -> StoreContext:
    """
    Resolve and validate a StoreContext for an incoming request.

    Priority:
    1. Shopify App Bridge Session Token (Authorization: Bearer <jwt>)
    2. External Application API Key (X-API-Key) + Shop Domain (X-Shop-Domain)
    3. Explicit legacy single-store fallback ONLY when allow_legacy_fallback is True.

    Never falls back to GreenRoot on multi-store requests.
    """
    from app.integrations.auth import require_permission

    # -------------------------------------------------------------
    # 1. Shopify App Bridge Session Token
    # -------------------------------------------------------------
    if session_token and session_token.strip():
        token_str = session_token.strip()
        if token_str.lower().startswith("bearer "):
            token_str = token_str[7:].strip()

        payload = verify_shopify_session_token(token_str)
        shop_domain = payload["shop_domain"]
        merchant_user_id = payload.get("sub")

        # Find the active connection record in MongoDB for this shop
        connection = connection_collection.find_one(
            {"shop_domain": shop_domain, "status": "active"}
        )
        if not connection:
            logger.warning("No active Shopify connection found for store '%s'", shop_domain)
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"Store '{shop_domain}' has not authorized this application "
                    "or its connection is inactive. Please install or reconnect the app."
                ),
            )

        application_id = connection.get("application_id")
        if not application_id:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Connection record is missing application identity.",
            )

        # Enforce application permissions for Shopify session-token requests too.
        if required_permission:
            from app.repositories.application_registry import get_active_application

            application = get_active_application(application_id)

            if not application:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Application is inactive.",
                )

            require_permission(application, required_permission)

        client = get_shopify_client_for_store(application_id, shop_domain)
        profile = get_store_profile(application_id, shop_domain) or {}

        return StoreContext(
            application_id=application_id,
            shop_domain=shop_domain,
            shopify_client=client,
            connection=connection,
            store_profile=profile,
            merchant_id=connection.get("merchant_id") or merchant_user_id,
            auth_type="session_token",
        )

    # -------------------------------------------------------------
    # 2. External Application API Key / App Identity + Shop Domain
    # -------------------------------------------------------------
    if (x_api_key and x_api_key.strip()) or application:
        if application:
            app_dict = application
        else:
            app_dict = authenticate_application(x_api_key.strip())
        application_id = app_dict["application_id"]

        if required_permission:
            require_permission(app_dict, required_permission)

        if not requested_shop_domain or not str(requested_shop_domain).strip():
            if not allow_legacy_fallback:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="A target store domain (X-Shop-Domain header or active store selection) is required.",
                )
            # Check for explicitly selected or sole active store
            from app.repositories.shopify_connections import get_active_store
            try:
                active_store_record = get_active_store(application_id)
            except Exception:
                active_store_record = None
            if active_store_record and active_store_record.get("shop_domain"):
                target_shop = active_store_record["shop_domain"]
            else:
                target_shop = settings.SHOPIFY_STORE_DOMAIN
        else:
            try:
                target_shop = normalize_shop_domain(requested_shop_domain)
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Invalid shop domain: {exc}",
                ) from exc

        # Verify active connection exists for (application_id, target_shop)
        conn_record = get_shopify_connection_record(application_id, target_shop)
        if not conn_record:
            # If legacy fallback allowed and matches greenroot, allow if connection exists or legacy mode
            if allow_legacy_fallback and target_shop == settings.SHOPIFY_STORE_DOMAIN:
                from app.shopify.access import shopify_client
                return StoreContext(
                    application_id=application_id,
                    shop_domain=target_shop,
                    shopify_client=shopify_client,
                    connection={"shop_domain": target_shop, "status": "active"},
                    store_profile=get_store_profile(application_id, target_shop) or {},
                    auth_type="api_key",
                )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"No connection found for application '{application_id}' and store '{target_shop}'.",
            )

        if conn_record.get("status") != "active":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Shopify connection for store '{target_shop}' is {conn_record.get('status') or 'inactive'}.",
            )

        client = get_shopify_client_for_store(application_id, target_shop)
        profile = get_store_profile(application_id, target_shop) or {}

        return StoreContext(
            application_id=application_id,
            shop_domain=target_shop,
            shopify_client=client,
            connection=conn_record,
            store_profile=profile,
            merchant_id=conn_record.get("merchant_id"),
            auth_type="api_key",
        )

    # -------------------------------------------------------------
    # 3. Unauthenticated requests must always be rejected
    # -------------------------------------------------------------
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Shopify store authentication required. Provide an App Bridge session token or API key.",
    )


def require_store_context(
    required_permission: str | None = None,
    *,
    allow_legacy_fallback: bool = False,
):
    """
    FastAPI dependency yielding a validated StoreContext.
    Rejects missing, expired, or cross-store contexts on multi-store endpoints.
    """
    async def dependency(
        request: Request,
        authorization: str | None = Header(default=None, alias="Authorization"),
        x_api_key: str | None = Header(default=None, alias="X-API-Key"),
        x_shop_domain: str | None = Header(default=None, alias="X-Shop-Domain"),
        shop: str | None = Query(default=None),
    ) -> StoreContext:
        requested_shop = x_shop_domain or shop

        app_override = None
        if hasattr(request, "app") and hasattr(request.app, "dependency_overrides"):
            override_fn = request.app.dependency_overrides.get(authenticate_application)
            if override_fn:
                try:
                    import inspect
                    if inspect.iscoroutinefunction(override_fn):
                        app_override = await override_fn()
                    else:
                        app_override = override_fn()
                except Exception:
                    app_override = None

        force_strict = request.headers.get("x-require-store-context") == "true" or request.headers.get("X-Require-Store-Context") == "true"
        effective_legacy_fallback = False if force_strict else allow_legacy_fallback

        import asyncio

        return await asyncio.to_thread(
            resolve_store_context,
            session_token=authorization,
            x_api_key=x_api_key,
            requested_shop_domain=requested_shop,
            required_permission=required_permission,
            allow_legacy_fallback=effective_legacy_fallback,
            application=app_override,
        )

    return dependency
