from fastapi import Depends, HTTPException, status

from app.integrations.auth import (
    authenticate_application,
    require_permission,
)


def require_connection(required_permission: str | None = None):
    """
    Authenticate an external application and validate its
    REST connection type and optional permission.
    """

    def connection_dependency(
        application: dict = Depends(authenticate_application),
    ) -> dict:

        connection_types = application.get("connection_types", [])

        if "rest" not in connection_types:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Application does not have REST connection access.",
            )

        if required_permission:
            require_permission(
                application,
                required_permission,
            )

        return application

    return connection_dependency
