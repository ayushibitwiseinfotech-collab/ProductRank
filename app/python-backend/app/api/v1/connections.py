
import hmac

from fastapi import APIRouter, Depends, Header, HTTPException, status
from app.repositories.application_registry import (
    list_applications,
    update_application_status,
    add_application_permission,
)

from app.core.config import settings
from app.integrations.auth import (
    authenticate_application,
    require_permission,
)
from app.integrations.registry import (
    register_application,
    rotate_application_api_key,
)
from app.schemas.connections import (
    ApplicationRegistrationRequest,
    ApplicationStatusRequest,
)

router = APIRouter(
    prefix="/connections",
    tags=["External Application Connections"],
)


@router.get("/me")
def get_connected_application(
    application: dict = Depends(authenticate_application),
):
    """
    Return the identity and permissions of the authenticated app.
    """
    return {
        "success": True,
        "application": application,
    }


@router.get("/catalog-access")
def check_catalog_access(
    application: dict = Depends(authenticate_application),
):
    """
    Test whether the authenticated app has catalog read permission.
    """
    require_permission(application, "catalog:read")

    return {
        "success": True,
        "message": "Catalog read permission verified.",
        "application_id": application["application_id"],
    }


@router.post("/rotate-key")
def rotate_api_key(
    application: dict = Depends(authenticate_application),
):
    """
    Rotate the authenticated application's API key.

    The new plaintext API key is returned only once.
    The previous active API keys are revoked.
    """
    result = rotate_application_api_key(
        application["application_id"]
    )

    return {
        "success": True,
        "message": "API key rotated successfully.",
        "application_id": result["application_id"],
        "key_id": result["key_id"],
        "api_key": result["api_key"],
        "status": result["status"],
        "previous_keys_revoked": result["previous_keys_revoked"],
    }


@router.post("/register", status_code=status.HTTP_201_CREATED)
def register_external_application(
    request: ApplicationRegistrationRequest,
    x_agent_admin_key: str | None = Header(
        default=None,
        alias="X-Agent-Admin-Key",
    ),
):
    """
    Register an external application.

    Requires the administrator registration token.
    The generated API key is returned only once.
    """

    configured_token = (
        settings.AGENT_REGISTRATION_TOKEN.get_secret_value()
    )

    if not configured_token:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Application registration is not configured.",
        )

    if not x_agent_admin_key or not hmac.compare_digest(
        x_agent_admin_key,
        configured_token,
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid administrator credentials.",
        )

    result = register_application(request.model_dump())

    return {
        "success": True,
        "message": "Application registered successfully.",
        "application": result,
    }


def verify_admin_key(x_agent_admin_key: str | None):
    """Validate the administrator token for registry management."""
    configured_token = (
        settings.AGENT_REGISTRATION_TOKEN.get_secret_value()
    )

    if not configured_token:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Application administration is not configured.",
        )

    if not x_agent_admin_key or not hmac.compare_digest(
        x_agent_admin_key,
        configured_token,
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid administrator credentials.",
        )


@router.get("/applications")
def list_registered_applications(
    x_agent_admin_key: str | None = Header(
        default=None,
        alias="X-Agent-Admin-Key",
    ),
    limit: int = 100,
):
    """List registered applications without exposing credentials."""
    verify_admin_key(x_agent_admin_key)

    applications = list_applications(limit=limit)

    return {
        "success": True,
        "count": len(applications),
        "applications": applications,
    }


@router.patch("/applications/{application_id}/status")
def change_application_status(
    application_id: str,
    request: ApplicationStatusRequest,
    x_agent_admin_key: str | None = Header(
        default=None,
        alias="X-Agent-Admin-Key",
    ),
):
    """Activate or deactivate a registered application."""
    verify_admin_key(x_agent_admin_key)

    application = update_application_status(
        application_id,
        request.status,
    )

    if not application:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found.",
        )

    return {
        "success": True,
        "message": f"Application {request.status} successfully.",
        "application": application,
    }


@router.post("/applications/{application_id}/permissions/images-write")
def grant_images_write_permission(
    application_id: str,
    x_agent_admin_key: str | None = Header(
        default=None,
        alias="X-Agent-Admin-Key",
    ),
):
    """Grant images:write to one application after admin authentication."""
    verify_admin_key(x_agent_admin_key)

    application = add_application_permission(
        application_id,
        "images:write",
    )

    if not application:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Active application not found.",
        )

    return {
        "success": True,
        "message": "images:write permission granted.",
        "application": application,
    }
