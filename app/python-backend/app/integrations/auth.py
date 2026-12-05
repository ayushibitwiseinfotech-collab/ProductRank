
from fastapi import Header, HTTPException, status

from app.integrations.registry import verify_api_key
from app.repositories.application_registry import (
    get_active_application,
    get_credential_by_key_id,
)


def authenticate_application(
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict:
    """
    Authenticate an external application using its API key or Shopify App Bridge session token.

    Returns the application's identity and allowed permissions.
    """
    if not x_api_key:
        if authorization and authorization.strip():
            token_str = authorization.strip()
            if token_str.lower().startswith("bearer "):
                token_str = token_str[7:].strip()
            from app.integrations.merchant_context import verify_shopify_session_token
            from app.repositories.shopify_connections import connection_collection
            payload = verify_shopify_session_token(token_str)
            shop_domain = payload["shop_domain"]
            connection = connection_collection.find_one(
                {"shop_domain": shop_domain, "status": "active"}
            )
            if not connection or not connection.get("application_id"):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Store '{shop_domain}' has not authorized this application or its connection is inactive.",
                )
            application = get_active_application(connection["application_id"])
            if not application:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Application is inactive.",
                )
            return {
                "application_id": application["application_id"],
                "name": application["name"],
                "permissions": application["permissions"],
                "connection_types": application["connection_types"],
                "shop_domain": shop_domain,
            }

        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing API key.",
        )

    parts = x_api_key.split("_", 2)

    if len(parts) != 3 or parts[0] != "cra":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key.",
        )

    key_id = parts[1]

    credential = get_credential_by_key_id(key_id)

    if not credential:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or inactive API key.",
        )

    if not verify_api_key(
        x_api_key,
        credential.get("key_hash", ""),
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key.",
        )

    application = get_active_application(
        credential["application_id"]
    )

    if not application:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Application is inactive.",
        )

    return {
        "application_id": application["application_id"],
        "name": application["name"],
        "permissions": application["permissions"],
        "connection_types": application["connection_types"],
    }

def require_permission(application: dict, required_permission: str):
    """
    Check whether an authenticated application has a permission.
    """
    permissions = application.get("permissions", [])

    if required_permission not in permissions:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Missing required permission: {required_permission}",
        )

    return application
