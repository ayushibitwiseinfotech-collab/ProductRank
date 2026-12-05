"""
Shopify OAuth and merchant connection routes.

Responsibilities:
- Initiate merchant OAuth authorization.
- Validate store domains and generate cryptographically signed anti-CSRF state tokens.
- Handle OAuth callback with Shopify HMAC signature verification.
- Enforce state expiration, matching shop domain, and application binding.
- Safely exchange temporary authorization code for an offline merchant access token.
- Encrypt tokens before storing in the database.
- Provide safe endpoints to inspect and disconnect connections without exposing secrets.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
from time import time
from typing import Any
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse

from app.core.config import settings
from app.integrations.auth import authenticate_application
from app.repositories.shopify_connections import (
    disconnect_shopify_connection,
    get_active_store,
    get_shopify_connection,
    get_shopify_connection_record,
    list_shopify_connections,
    save_shopify_connection,
    set_active_store,
)
from app.schemas.shopify_connection import (
    ShopifyConnectionListResponse,
    ShopifyConnectionResponse,
    ShopifyDisconnectRequest,
    ShopifyInstallRequest,
    ShopifyInstallResponse,
    normalize_shop_domain,
)
from app.shopify.client_factory import evict_store_client
from app.shopify.token_encryption import encrypt_token, is_encryption_configured


logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/shopify",
    tags=["Shopify OAuth Connections"],
)

STATE_EXPIRATION_SECONDS = 900  # 15 minutes


def _get_signing_key() -> bytes:
    """Retrieve secret key for signing OAuth state tokens."""
    secret = settings.SHOPIFY_CLIENT_SECRET.get_secret_value()
    if not secret:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Shopify client secret is not configured.",
        )
    return secret.encode("utf-8")


def generate_oauth_state(
    application_id: str,
    shop_domain: str,
    merchant_id: str | None = None,
    frontend_origin: str | None = None,
) -> str:
    """
    Generate a tamper-proof signed state token containing application and shop context.
    """
    payload = {
        "app_id": application_id,
        "shop": shop_domain,
        "merchant_id": merchant_id,
        "frontend_origin": frontend_origin,
        "ts": int(time()),
        "nonce": secrets.token_hex(16),
    }
    raw_json = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    encoded_payload = base64.urlsafe_b64encode(raw_json).decode("utf-8")

    signature = hmac.new(
        _get_signing_key(),
        encoded_payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    return f"{encoded_payload}.{signature}"


def verify_oauth_state(state: str) -> dict[str, Any]:
    """
    Verify signature and expiration of an OAuth state token.

    Raises HTTPException with 400 Bad Request on failure.
    """
    if not state or "." not in state:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid OAuth state parameter format.",
        )

    encoded_payload, provided_signature = state.split(".", 1)

    expected_signature = hmac.new(
        _get_signing_key(),
        encoded_payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(expected_signature, provided_signature):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tampered or invalid OAuth state signature.",
        )

    try:
        raw_json = base64.urlsafe_b64decode(encoded_payload.encode("utf-8")).decode("utf-8")
        payload = json.loads(raw_json)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Malformed OAuth state payload.",
        ) from exc

    timestamp = payload.get("ts", 0)
    if time() - timestamp > STATE_EXPIRATION_SECONDS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="OAuth state parameter has expired. Please initiate connection again.",
        )

    return payload


def verify_shopify_hmac(params: dict[str, str], client_secret: str) -> bool:
    """
    Verify Shopify HMAC signature according to official Shopify documentation.
    """
    received_hmac = params.get("hmac")
    if not received_hmac or not client_secret:
        return False

    filtered_params = {
        k: v for k, v in params.items()
        if k not in {"hmac", "signature"}
    }
    # Sort lexicographically by key
    sorted_pairs = sorted(filtered_params.items(), key=lambda x: x[0])
    message = "&".join(f"{k}={v}" for k, v in sorted_pairs)

    computed_hmac = hmac.new(
        client_secret.encode("utf-8"),
        message.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    return hmac.compare_digest(computed_hmac.lower(), received_hmac.lower())


@router.post(
    "/oauth/authorize",
    response_model=ShopifyInstallResponse,
    status_code=status.HTTP_200_OK,
)
async def initiate_shopify_oauth(
    request_data: ShopifyInstallRequest,
    req: Request,
    application: dict = Depends(authenticate_application),
):
    """
    Initiate the Shopify OAuth installation flow.

    Authenticates the requesting application, verifies store domain,
    generates anti-CSRF state bound to the application, and returns
    the official Shopify authorization URL.
    For configured stores with client credentials, also attempts immediate
    direct reconnection and live verification.
    """
    if not is_encryption_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Token encryption is not configured. Set SHOPIFY_TOKEN_ENCRYPTION_KEY in .env.",
        )

    client_id = settings.SHOPIFY_CLIENT_ID
    if not client_id:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="SHOPIFY_CLIENT_ID is not configured.",
        )

    shop = request_data.shop
    app_id = application["application_id"]

    origin = req.headers.get("origin")
    referer = req.headers.get("referer")
    ref_origin = None
    if referer:
        try:
            from urllib.parse import urlparse
            p = urlparse(referer)
            if p.scheme and p.netloc:
                ref_origin = f"{p.scheme}://{p.netloc}"
        except Exception:
            pass

    resolved_frontend_origin = request_data.frontend_origin or origin or ref_origin

    state = generate_oauth_state(
        application_id=app_id,
        shop_domain=shop,
        merchant_id=request_data.merchant_id,
        frontend_origin=resolved_frontend_origin,
    )

    redirect_uri = (
        request_data.redirect_uri
        or settings.SHOPIFY_REDIRECT_URI
        or str(req.url_for("shopify_oauth_callback"))
    )

    query_params = {
        "client_id": client_id,
        "scope": settings.SHOPIFY_SCOPES,
        "redirect_uri": redirect_uri,
        "state": state,
    }

    authorization_url = f"https://{shop}/admin/oauth/authorize?{urlencode(query_params)}"

    reconnected = False
    reconnect_message = None
    client_secret_val = settings.SHOPIFY_CLIENT_SECRET.get_secret_value()
    is_primary_store = shop.lower() == settings.SHOPIFY_STORE_DOMAIN.lower()

    conn_rec = get_shopify_connection_record(app_id, shop)
    stored_client_id = (conn_rec or {}).get("client_id")
    stored_client_secret = (conn_rec or {}).get("client_secret")

    effective_client_id = stored_client_id or (client_id if is_primary_store else None)
    effective_client_secret = stored_client_secret or (client_secret_val if is_primary_store else None)

    if effective_client_id and effective_client_secret:
        try:
            token_url = f"https://{shop}/admin/oauth/access_token"
            payload = {
                "grant_type": "client_credentials",
                "client_id": effective_client_id,
                "client_secret": effective_client_secret,
            }
            async with httpx.AsyncClient(timeout=15) as http_client:
                resp = await http_client.post(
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
                if new_token:
                    encrypted_token = encrypt_token(new_token)
                    scopes = data.get("scope", "")
                    save_shopify_connection(
                        application_id=app_id,
                        shop_domain=shop,
                        encrypted_access_token=encrypted_token,
                        scopes=scopes,
                        merchant_id=request_data.merchant_id,
                    )
                    evict_store_client(app_id, shop)
                    from app.services.store_verification import verify_store_connection
                    await verify_store_connection(
                        application_id=app_id,
                        shop_domain=shop,
                        mark_active_on_success=True,
                    )
                    reconnected = True
                    reconnect_message = f"Store '{shop}' reconnected and verified successfully."
        except Exception as exc:
            logger.warning("Direct client credentials reconnection failed: %s", exc)

    return {
        "authorization_url": authorization_url,
        "shop": shop,
        "state": state,
        "reconnected": reconnected,
        "message": reconnect_message,
    }


@router.get(
    "/oauth/callback",
    name="shopify_oauth_callback",
    status_code=status.HTTP_200_OK,
)
async def shopify_oauth_callback(
    request: Request,
    shop: str = Query(...),
    code: str = Query(...),
    hmac: str = Query(...),
    state: str = Query(...),
):
    """
    Shopify OAuth callback handler.

    1. Validates the shop domain format.
    2. Validates Shopify HMAC signature using client_secret.
    3. Validates and decodes signed state token (prevents CSRF and replay).
    4. Exchanges temporary authorization code for permanent offline access token.
    5. Encrypts the token using Fernet before MongoDB persistence.
    6. Saves connection with application ownership binding.
    """
    if not is_encryption_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Token encryption is not configured. Connection cannot be securely saved.",
        )

    # 1. Normalize and validate shop domain
    try:
        shop_domain = normalize_shop_domain(shop)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid shop domain: {exc}",
        ) from exc

    # 2. Verify Shopify HMAC
    query_dict = dict(request.query_params)
    client_secret = settings.SHOPIFY_CLIENT_SECRET.get_secret_value()
    if not verify_shopify_hmac(query_dict, client_secret):
        logger.warning(
            "Shopify OAuth callback HMAC verification failed",
            extra={"shop": shop_domain},
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Shopify signature verification failed.",
        )

    # 3. Verify state and extract contextual application binding
    state_payload = verify_oauth_state(state)
    expected_shop = state_payload.get("shop")
    if expected_shop != shop_domain:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Shop domain in callback does not match the authorization state.",
        )

    application_id = state_payload.get("app_id")
    if not application_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing application identity in OAuth state.",
        )
    merchant_id = state_payload.get("merchant_id")

    # 4. Exchange code for access token with Shopify
    token_exchange_url = f"https://{shop_domain}/admin/oauth/access_token"
    exchange_payload = {
        "client_id": settings.SHOPIFY_CLIENT_ID,
        "client_secret": client_secret,
        "code": code,
    }

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                token_exchange_url,
                json=exchange_payload,
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
            )
    except httpx.RequestError as exc:
        logger.error("Failed to connect to Shopify during code exchange: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to communicate with Shopify token exchange endpoint.",
        ) from exc

    if resp.status_code != 200:
        logger.error("Shopify token exchange rejected with status %s", resp.status_code)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Shopify rejected authorization code exchange (HTTP {resp.status_code}).",
        )

    data = resp.json()
    access_token = data.get("access_token")
    granted_scopes = data.get("scope", "")

    if not access_token or not isinstance(access_token, str):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Shopify did not return a valid access token.",
        )

    # 5. Encrypt token before database persistence
    encrypted_token = encrypt_token(access_token)

    # 6. Save connection record in MongoDB
    saved_connection = save_shopify_connection(
        application_id=application_id,
        shop_domain=shop_domain,
        encrypted_access_token=encrypted_token,
        scopes=granted_scopes,
        merchant_id=merchant_id,
    )

    # 7. Perform read-only Admin GraphQL verification and count real products
    from app.services.store_verification import verify_store_connection
    verification_info = None
    verification_error = None
    try:
        verification_info = await verify_store_connection(
            application_id=application_id,
            shop_domain=shop_domain,
            mark_active_on_success=True,
        )
    except Exception as exc:
        verification_error = str(exc)
        logger.error(
            "Live store verification failed after OAuth for %s: %s",
            shop_domain,
            verification_error,
        )

    accept_header = request.headers.get("accept", "")
    if "text/html" in accept_header and "application/json" not in accept_header:
        from fastapi.responses import RedirectResponse
        from urllib.parse import quote
        raw_frontend = (
            state_payload.get("frontend_origin")
            or (settings.CORS_ORIGINS.split(",")[0].strip() if settings.CORS_ORIGINS else "http://localhost:5173")
        )
        frontend_base = str(raw_frontend).strip().rstrip("/")
        if verification_error:
            err_param = quote(verification_error)
            return RedirectResponse(
                url=f"{frontend_base}/?connected_shop={shop_domain}&status=failed&error={err_param}",
                status_code=status.HTTP_302_FOUND,
            )
        prod_count = verification_info.get("product_count", 0) if verification_info else 0
        shop_name = verification_info.get("shop_name", shop_domain) if verification_info else shop_domain
        return RedirectResponse(
            url=f"{frontend_base}/?connected_shop={shop_domain}&status=success&product_count={prod_count}&shop_name={quote(shop_name)}",
            status_code=status.HTTP_302_FOUND,
        )

    if verification_error:
        return {
            "success": True,
            "message": f"Shopify store '{shop_domain}' connected (verification error: {verification_error}).",
            "error": verification_error,
            "connection": get_shopify_connection(application_id, shop_domain) or saved_connection,
        }

    return {
        "success": True,
        "message": f"Shopify store '{shop_domain}' successfully connected and verified ({verification_info.get('product_count', 0)} products found).",
        "verification": verification_info,
        "connection": verification_info.get("connection") or get_shopify_connection(application_id, shop_domain) or saved_connection,
    }


@router.get(
    "/connections",
    response_model=ShopifyConnectionListResponse,
    status_code=status.HTTP_200_OK,
)
def list_merchant_connections(
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    application: dict = Depends(authenticate_application),
):
    """
    List all Shopify merchant connections belonging to the calling application.
    """
    connections = list_shopify_connections(
        application_id=application["application_id"],
        status=status_filter,
        limit=limit,
    )
    return {
        "success": True,
        "count": len(connections),
        "connections": connections,
    }


@router.get(
    "/connections/{shop_domain}",
    response_model=ShopifyConnectionResponse,
    status_code=status.HTTP_200_OK,
)
def get_merchant_connection(
    shop_domain: str,
    application: dict = Depends(authenticate_application),
):
    """
    Get connection details and status for a specific merchant store.
    """
    try:
        normalized_shop = normalize_shop_domain(shop_domain)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    conn = get_shopify_connection(
        application_id=application["application_id"],
        shop_domain=normalized_shop,
    )
    if not conn:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Store '{normalized_shop}' is not connected for this application.",
        )
    return conn


@router.post(
    "/connections/{shop_domain}/disconnect",
    response_model=ShopifyConnectionResponse,
    status_code=status.HTTP_200_OK,
)
def disconnect_merchant_connection(
    shop_domain: str,
    application: dict = Depends(authenticate_application),
):
    """
    Disconnect a merchant's store connection.
    """
    try:
        normalized_shop = normalize_shop_domain(shop_domain)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    conn = disconnect_shopify_connection(
        application_id=application["application_id"],
        shop_domain=normalized_shop,
    )
    if not conn:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Store '{normalized_shop}' not found for this application.",
        )
    evict_store_client(application["application_id"], normalized_shop)
    return conn


@router.post(
    "/connections/{shop_domain}/active",
    response_model=ShopifyConnectionResponse,
    status_code=status.HTTP_200_OK,
)
def set_active_merchant_store(
    shop_domain: str,
    application: dict = Depends(authenticate_application),
):
    """
    Set a connected store as the Active Store for the application.
    """
    try:
        normalized_shop = normalize_shop_domain(shop_domain)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    try:
        updated = set_active_store(
            application_id=application["application_id"],
            shop_domain=normalized_shop,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    return updated


@router.post(
    "/connections/{shop_domain}/verify",
    status_code=status.HTTP_200_OK,
)
async def verify_merchant_connection(
    shop_domain: str,
    application: dict = Depends(authenticate_application),
):
    """
    Verify a connected store on demand using read-only Admin GraphQL.
    Counts real products, verifies store credentials, and updates verification status.
    """
    try:
        normalized_shop = normalize_shop_domain(shop_domain)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    from app.services.store_verification import verify_store_connection
    try:
        result = await verify_store_connection(
            application_id=application["application_id"],
            shop_domain=normalized_shop,
            mark_active_on_success=True,
        )
        return {
            "success": True,
            **result,
        }
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Store verification failed: {exc}",
        )


@router.get(
    "/active-store",
    response_model=ShopifyConnectionResponse | None,
    status_code=status.HTTP_200_OK,
)
def get_active_merchant_store(
    application: dict = Depends(authenticate_application),
):
    """
    Retrieve the current Active Store for the calling application.
    """
    active = get_active_store(application["application_id"])
    return active


@router.post(
    "/webhooks/app/uninstalled",
    status_code=status.HTTP_200_OK,
)
async def handle_shopify_app_uninstalled(
    request: Request,
):
    """
    Shopify webhook: app/uninstalled.
    Verifies X-Shopify-Hmac-Sha256 and marks store as disconnected.
    """
    client_secret = settings.SHOPIFY_CLIENT_SECRET.get_secret_value()
    hmac_header = request.headers.get("X-Shopify-Hmac-Sha256")
    shop_header = request.headers.get("X-Shopify-Shop-Domain")

    if not hmac_header or not shop_header or not client_secret:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing HMAC signature or shop domain header.",
        )

    body_bytes = await request.body()
    computed_hmac = base64.b64encode(
        hmac.new(client_secret.encode("utf-8"), body_bytes, hashlib.sha256).digest()
    ).decode("utf-8")

    if not hmac.compare_digest(computed_hmac, hmac_header):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Shopify webhook HMAC signature.",
        )

    try:
        normalized_shop = normalize_shop_domain(shop_header)
    except ValueError:
        normalized_shop = shop_header.strip().lower()

    from app.repositories.shopify_connections import connection_collection, current_time
    now = current_time()
    connection_collection.update_many(
        {"shop_domain": normalized_shop},
        {
            "$set": {
                "status": "disconnected",
                "is_active_store": False,
                "disconnected_at": now,
                "updated_at": now,
            }
        },
    )

    from app.shopify.client_factory import _client_cache
    keys_to_evict = [k for k in list(_client_cache.keys()) if k[1] == normalized_shop]
    for k in keys_to_evict:
        _client_cache.pop(k, None)

    return {"success": True, "message": f"Store '{normalized_shop}' marked as disconnected."}
