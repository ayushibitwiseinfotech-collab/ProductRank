"""Shopify staged-upload compatibility service.

This module handles Shopify staged file uploads. It does not generate
images or integrate itself into the active agent workflow.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import httpx

from app.services.image_generation.config import config


logger = logging.getLogger(__name__)


class StagedUploadError(Exception):
    """Base exception for staged-upload failures."""


class StagedUploadValidationError(StagedUploadError):
    """Raised when an image file fails validation."""


class StagedUploadShopifyError(StagedUploadError):
    """Raised when Shopify rejects staged-upload creation."""


class StagedUploadNetworkError(StagedUploadError):
    """Raised when uploading a file to its staged destination fails."""


class ShopifyStagedUploadService:
    """Validate files and upload them through Shopify staged targets."""

    def __init__(self, timeout_seconds: float = 30.0) -> None:
        self.timeout_seconds = timeout_seconds

    def validate_file(
        self,
        file_path: str | Path,
    ) -> tuple[Path, int, str]:
        """Validate an image and return its path, size, and MIME type."""

        path = Path(file_path).expanduser()

        if not path.exists() or not path.is_file():
            raise StagedUploadValidationError(
                f"Image file does not exist: {path}"
            )

        size = path.stat().st_size

        if size == 0:
            raise StagedUploadValidationError(
                "Image file is empty (0 bytes)."
            )

        if size > config.MAX_FILE_SIZE_BYTES:
            raise StagedUploadValidationError(
                "Image file exceeds Shopify maximum limit "
                f"of {config.MAX_FILE_SIZE_BYTES} bytes."
            )

        mime_type = config.SUPPORTED_IMAGE_FORMATS.get(
            path.suffix.lower()
        )

        if not mime_type:
            raise StagedUploadValidationError(
                f"Unsupported image format: {path.suffix or 'unknown'}"
            )

        return path.resolve(), size, mime_type

    async def create_staged_upload_target(
        self,
        shopify_client: Any,
        filename: str,
        file_size: int,
        mime_type: str,
    ) -> dict[str, Any]:
        """Request a temporary upload destination from Shopify."""

        mutation = """
        mutation stagedUploadsCreate($input: [StagedUploadInput!]!) {
          stagedUploadsCreate(input: $input) {
            stagedTargets {
              url
              resourceUrl
              parameters {
                name
                value
              }
            }
            userErrors {
              field
              message
            }
          }
        }
        """

        variables = {
            "input": [
                {
                    "filename": filename,
                    "mimeType": mime_type,
                    "resource": "IMAGE",
                    "httpMethod": "POST",
                    "fileSize": str(file_size),
                }
            ]
        }

        try:
            response = await shopify_client.graphql(
                mutation,
                variables,
            )
        except Exception as exc:
            logger.warning(
                "Shopify staged-upload request failed (%s).",
                type(exc).__name__,
            )
            raise StagedUploadShopifyError(
                "Shopify staged-upload request failed."
            ) from None

        if not isinstance(response, dict):
            raise StagedUploadShopifyError(
                "Shopify returned an invalid staged-upload response."
            )

        errors = response.get("errors") or []

        if errors:
            messages = [
                str(item.get("message", "GraphQL error"))
                for item in errors
                if isinstance(item, dict)
            ]
            raise StagedUploadShopifyError(
                "; ".join(messages) or "Shopify GraphQL request failed."
            )

        # ShopifyClient.graphql() returns the inner GraphQL data
        # by default, but include_response=True returns the full
        # GraphQL envelope. Support both response formats.
        graphql_data = (
            response.get("data")
            if "data" in response
            else response
        )

        payload = (
            (graphql_data or {}).get("stagedUploadsCreate")
            or {}
        )

        user_errors = payload.get("userErrors") or []

        if user_errors:
            messages = [
                str(item.get("message", "Unknown Shopify user error"))
                for item in user_errors
                if isinstance(item, dict)
            ]
            raise StagedUploadShopifyError(
                "Shopify userErrors: "
                + ("; ".join(messages) or "Upload target rejected.")
            )

        targets = payload.get("stagedTargets") or []

        if not targets or not isinstance(targets[0], dict):
            raise StagedUploadShopifyError(
                "Shopify did not return a staged upload target."
            )

        target = targets[0]

        if not target.get("url") or not target.get("resourceUrl"):
            raise StagedUploadShopifyError(
                "Shopify returned an incomplete staged upload target."
            )

        return target

    async def upload_file_to_target(
        self,
        staged_target: dict[str, Any],
        file_path: str | Path,
        mime_type: str,
    ) -> None:
        """Upload the image as multipart form data."""

        path = Path(file_path)

        target_url = staged_target.get("url")
        parameters = staged_target.get("parameters") or []

        if not target_url:
            raise StagedUploadValidationError(
                "Staged upload target is missing its destination URL."
            )

        form_data: dict[str, str] = {}

        for parameter in parameters:
            if (
                isinstance(parameter, dict)
                and parameter.get("name") is not None
                and parameter.get("value") is not None
            ):
                form_data[str(parameter["name"])] = str(
                    parameter["value"]
                )

        try:
            async with httpx.AsyncClient(
                timeout=self.timeout_seconds
            ) as client:
                with path.open("rb") as image_file:
                    response = await client.post(
                        target_url,
                        data=form_data,
                        files={
                            "file": (
                                path.name,
                                image_file,
                                mime_type,
                            )
                        },
                    )

            if response.status_code not in (200, 201, 204):
                raise StagedUploadNetworkError(
                    "Staged image upload failed with "
                    f"status code {response.status_code}."
                )

        except StagedUploadNetworkError:
            raise
        except httpx.HTTPError as exc:
            logger.warning(
                "Staged image upload network failure (%s).",
                type(exc).__name__,
            )
            raise StagedUploadNetworkError(
                "Staged image upload failed due to a network error."
            ) from None
        except OSError:
            raise StagedUploadNetworkError(
                "Unable to read the image file for upload."
            ) from None

    async def stage_image(
        self,
        shopify_client: Any,
        file_path: str | Path,
    ) -> dict[str, Any]:
        """Validate, create a target, upload the image, and return metadata."""

        path, file_size, mime_type = self.validate_file(file_path)

        target = await self.create_staged_upload_target(
            shopify_client=shopify_client,
            filename=path.name,
            file_size=file_size,
            mime_type=mime_type,
        )

        await self.upload_file_to_target(
            staged_target=target,
            file_path=path,
            mime_type=mime_type,
        )

        return {
            "resourceUrl": target["resourceUrl"],
            "targetUrl": target["url"],
            "filename": path.name,
            "mime_type": mime_type,
            "file_size": file_size,
        }

    async def stage_image_bytes(
        self,
        shopify_client: Any,
        image_bytes: bytes,
        filename: str,
        mime_type: str,
    ) -> dict[str, Any]:
        """Same as stage_image() but accepts raw bytes (no disk I/O).

        Used for images stored in GridFS/MongoDB where writing to a temp
        file is undesirable.
        """
        if not image_bytes:
            raise StagedUploadValidationError("Image bytes are empty.")

        file_size = len(image_bytes)

        if file_size > config.MAX_FILE_SIZE_BYTES:
            raise StagedUploadValidationError(
                "Image file exceeds Shopify maximum limit "
                f"of {config.MAX_FILE_SIZE_BYTES} bytes."
            )

        if mime_type not in config.SUPPORTED_IMAGE_FORMATS.values():
            raise StagedUploadValidationError(
                f"Unsupported image format: {mime_type}"
            )

        target = await self.create_staged_upload_target(
            shopify_client=shopify_client,
            filename=filename,
            file_size=file_size,
            mime_type=mime_type,
        )

        target_url = target.get("url")
        parameters = target.get("parameters") or []

        if not target_url:
            raise StagedUploadValidationError(
                "Staged upload target is missing its destination URL."
            )

        form_data: dict[str, str] = {}
        for parameter in parameters:
            if (
                isinstance(parameter, dict)
                and parameter.get("name") is not None
                and parameter.get("value") is not None
            ):
                form_data[str(parameter["name"])] = str(parameter["value"])

        try:
            async with httpx.AsyncClient(
                timeout=self.timeout_seconds
            ) as client:
                response = await client.post(
                    target_url,
                    data=form_data,
                    files={
                        "file": (filename, image_bytes, mime_type)
                    },
                )
            if response.status_code not in (200, 201, 204):
                raise StagedUploadNetworkError(
                    "Staged image upload failed with "
                    f"status code {response.status_code}."
                )
        except StagedUploadNetworkError:
            raise
        except httpx.HTTPError as exc:
            logger.warning(
                "Staged image upload network failure (%s).",
                type(exc).__name__,
            )
            raise StagedUploadNetworkError(
                "Staged image upload failed due to a network error."
            ) from None

        return {
            "resourceUrl": target["resourceUrl"],
            "targetUrl": target["url"],
            "filename": filename,
            "mime_type": mime_type,
            "file_size": file_size,
        }
