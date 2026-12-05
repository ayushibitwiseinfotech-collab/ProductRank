"""
Unit and integration tests for ShopifyStagedUploadService.

Verifies:
- File existence, size bounds (0 bytes to 20MB), and MIME validation.
- GraphQL stagedUploadsCreate mutation input construction and response handling.
- GraphQL userErrors and top-level error raising (StagedUploadShopifyError).
- Multipart HTTP upload to staged target endpoint.
- Network and HTTP error handling (StagedUploadNetworkError).
- Complete orchestration via stage_image().
- Leakage protection: ensures signatures and tokens are masked.
"""

from __future__ import annotations

import io
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from app.services.image_generation.config import config
from app.services.image_generation.staged_uploads import (
    ShopifyStagedUploadService,
    StagedUploadError,
    StagedUploadNetworkError,
    StagedUploadShopifyError,
    StagedUploadValidationError,
)


@pytest.fixture
def uploader() -> ShopifyStagedUploadService:
    """Fixture providing a default ShopifyStagedUploadService instance."""
    return ShopifyStagedUploadService(timeout_seconds=5.0)


@pytest.fixture
def valid_webp_file(tmp_path: Path) -> Path:
    """Create a temporary valid dummy webp file."""
    file_path = tmp_path / "product_hero.webp"
    file_path.write_bytes(b"RIFF\x1a\x00\x00\x00WEBPVP8 \x0e\x00\x00\x00\x00\x00\x00\x00\x01\x00\x01\x00")
    return file_path


# ---------------------------------------------------------------------------
# File Validation Tests
# ---------------------------------------------------------------------------

def test_validate_file_missing_path(uploader: ShopifyStagedUploadService, tmp_path: Path) -> None:
    """Non-existent file raises StagedUploadValidationError."""
    with pytest.raises(StagedUploadValidationError) as exc:
        uploader.validate_file(tmp_path / "nonexistent.webp")
    assert "does not exist" in str(exc.value)


def test_validate_file_zero_bytes(uploader: ShopifyStagedUploadService, tmp_path: Path) -> None:
    """0-byte file raises StagedUploadValidationError."""
    empty_file = tmp_path / "empty.webp"
    empty_file.write_bytes(b"")
    with pytest.raises(StagedUploadValidationError) as exc:
        uploader.validate_file(empty_file)
    assert "empty (0 bytes)" in str(exc.value)


def test_validate_file_exceeds_max_size(uploader: ShopifyStagedUploadService, tmp_path: Path) -> None:
    """File exceeding MAX_FILE_SIZE_BYTES raises StagedUploadValidationError."""
    large_file = tmp_path / "large.webp"
    with open(large_file, "wb") as f:
        f.seek(config.MAX_FILE_SIZE_BYTES + 1024)
        f.write(b"x")
    with pytest.raises(StagedUploadValidationError) as exc:
        uploader.validate_file(large_file)
    assert "exceeds Shopify maximum limit" in str(exc.value)


def test_validate_file_unsupported_mime(uploader: ShopifyStagedUploadService, tmp_path: Path) -> None:
    """Unsupported extension (.txt or .gif) raises StagedUploadValidationError."""
    text_file = tmp_path / "image.txt"
    text_file.write_bytes(b"not an image")
    with pytest.raises(StagedUploadValidationError) as exc:
        uploader.validate_file(text_file)
    assert "Unsupported image format" in str(exc.value)


def test_validate_file_supported_formats(uploader: ShopifyStagedUploadService, tmp_path: Path) -> None:
    """Supported formats (.webp, .jpg, .jpeg, .png) validate successfully."""
    for ext, expected_mime in [
        (".webp", "image/webp"),
        (".jpg", "image/jpeg"),
        (".jpeg", "image/jpeg"),
        (".png", "image/png"),
    ]:
        f = tmp_path / f"test{ext}"
        f.write_bytes(b"header_bytes")
        path, size, mime = uploader.validate_file(f)
        assert path == f.resolve()
        assert size == len(b"header_bytes")
        assert mime == expected_mime


# ---------------------------------------------------------------------------
# Staged Upload Target Creation Tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_create_staged_upload_target_success(
    uploader: ShopifyStagedUploadService, valid_webp_file: Path
) -> None:
    """ShopifyClient returning valid stagedTargets parses cleanly."""
    mock_shopify = MagicMock()
    mock_shopify.graphql = AsyncMock(
        return_value={
            "data": {
                "stagedUploadsCreate": {
                    "stagedTargets": [
                        {
                            "url": "https://shopify-staged-uploads.storage.googleapis.com",
                            "resourceUrl": "https://shopify-staged-uploads.storage.googleapis.com/tmp/product_hero.webp",
                            "parameters": [
                                {"name": "key", "value": "tmp/product_hero.webp"},
                                {"name": "GoogleAccessId", "value": "test-access-id"},
                            ],
                        }
                    ],
                    "userErrors": [],
                }
            }
        }
    )

    target = await uploader.create_staged_upload_target(
        shopify_client=mock_shopify,
        filename=valid_webp_file.name,
        file_size=valid_webp_file.stat().st_size,
        mime_type="image/webp",
    )

    assert target["url"] == "https://shopify-staged-uploads.storage.googleapis.com"
    assert target["resourceUrl"].endswith("product_hero.webp")
    assert len(target["parameters"]) == 2

    # Verify GraphQL call structure
    mock_shopify.graphql.assert_awaited_once()
    args, kwargs = mock_shopify.graphql.call_args
    assert "stagedUploadsCreate" in args[0]
    variables = args[1]
    input_item = variables["input"][0]
    assert input_item["filename"] == "product_hero.webp"
    assert input_item["mimeType"] == "image/webp"
    assert input_item["resource"] == "IMAGE"
    assert input_item["httpMethod"] == "POST"


@pytest.mark.asyncio
async def test_create_staged_upload_target_normalized_graphql_response(
    uploader: ShopifyStagedUploadService,
    valid_webp_file: Path,
) -> None:
    """Accept the inner data object returned by ShopifyClient.graphql()."""
    mock_shopify = MagicMock()
    mock_shopify.graphql = AsyncMock(
        return_value={
            "stagedUploadsCreate": {
                "stagedTargets": [
                    {
                        "url": "https://shopify-staged-uploads.storage.googleapis.com",
                        "resourceUrl": "https://shopify-staged-uploads.storage.googleapis.com/tmp/normalized.webp",
                        "parameters": [
                            {"name": "key", "value": "tmp/normalized.webp"},
                        ],
                    }
                ],
                "userErrors": [],
            }
        }
    )

    target = await uploader.create_staged_upload_target(
        shopify_client=mock_shopify,
        filename=valid_webp_file.name,
        file_size=valid_webp_file.stat().st_size,
        mime_type="image/webp",
    )

    assert target["resourceUrl"].endswith("normalized.webp")
    assert target["url"].startswith("https://")
    assert target["parameters"][0]["name"] == "key"
    mock_shopify.graphql.assert_awaited_once()


@pytest.mark.asyncio
async def test_create_staged_upload_target_user_errors(uploader: ShopifyStagedUploadService) -> None:
    """Shopify mutation userErrors raises StagedUploadShopifyError."""
    mock_shopify = MagicMock()
    mock_shopify.graphql = AsyncMock(
        return_value={
            "data": {
                "stagedUploadsCreate": {
                    "stagedTargets": [],
                    "userErrors": [
                        {"field": ["input", "fileSize"], "message": "File size exceeds allowed limits."}
                    ],
                }
            }
        }
    )

    with pytest.raises(StagedUploadShopifyError) as exc:
        await uploader.create_staged_upload_target(
            shopify_client=mock_shopify,
            filename="test.webp",
            file_size=50000000,
            mime_type="image/webp",
        )
    assert "userErrors" in str(exc.value)
    assert "File size exceeds allowed limits" in str(exc.value)


@pytest.mark.asyncio
async def test_create_staged_upload_target_graphql_errors(uploader: ShopifyStagedUploadService) -> None:
    """Top-level GraphQL errors raise StagedUploadShopifyError."""
    mock_shopify = MagicMock()
    mock_shopify.graphql = AsyncMock(
        return_value={
            "errors": [{"message": "Access denied for stagedUploadsCreate"}],
            "data": None,
        }
    )

    with pytest.raises(StagedUploadShopifyError) as exc:
        await uploader.create_staged_upload_target(
            shopify_client=mock_shopify,
            filename="test.webp",
            file_size=1024,
            mime_type="image/webp",
        )
    assert "Access denied" in str(exc.value)


# ---------------------------------------------------------------------------
# Upload Binary to Target Tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_upload_file_to_target_success(
    uploader: ShopifyStagedUploadService, valid_webp_file: Path
) -> None:
    """HTTP 201 Created from storage destination completes successfully."""
    staged_target = {
        "url": "https://shopify-staged-uploads.storage.googleapis.com",
        "resourceUrl": "https://shopify-staged-uploads.storage.googleapis.com/tmp/test.webp",
        "parameters": [
            {"name": "key", "value": "tmp/test.webp"},
            {"name": "policy", "value": "policy_token"},
        ],
    }

    mock_response = MagicMock()
    mock_response.status_code = 201

    with patch("httpx.AsyncClient.post", new_callable=AsyncMock) as mock_post:
        mock_post.return_value = mock_response
        await uploader.upload_file_to_target(
            staged_target=staged_target,
            file_path=valid_webp_file,
            mime_type="image/webp",
        )
        mock_post.assert_awaited_once()
        call_kwargs = mock_post.call_args[1]
        assert call_kwargs["data"]["key"] == "tmp/test.webp"
        assert call_kwargs["data"]["policy"] == "policy_token"
        assert "file" in call_kwargs["files"]


@pytest.mark.asyncio
async def test_upload_file_to_target_http_error(
    uploader: ShopifyStagedUploadService, valid_webp_file: Path
) -> None:
    """HTTP 403 Forbidden raises StagedUploadNetworkError without leaking secrets."""
    staged_target = {
        "url": "https://shopify-staged-uploads.storage.googleapis.com",
        "resourceUrl": "https://shopify-staged-uploads.storage.googleapis.com/tmp/test.webp",
        "parameters": [{"name": "secret_key", "value": "super_secret_token_123"}],
    }

    mock_response = MagicMock()
    mock_response.status_code = 403

    with patch("httpx.AsyncClient.post", new_callable=AsyncMock) as mock_post:
        mock_post.return_value = mock_response
        with pytest.raises(StagedUploadNetworkError) as exc:
            await uploader.upload_file_to_target(
                staged_target=staged_target,
                file_path=valid_webp_file,
                mime_type="image/webp",
            )
        # Verify secret token is NOT leaked in the exception message
        assert "super_secret_token_123" not in str(exc.value)
        assert "status code 403" in str(exc.value)


# ---------------------------------------------------------------------------
# Complete Orchestration (stage_image) Test
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_stage_image_orchestration(
    uploader: ShopifyStagedUploadService, valid_webp_file: Path
) -> None:
    """stage_image validates, requests target, uploads binary, and returns resourceUrl."""
    mock_shopify = MagicMock()
    mock_shopify.graphql = AsyncMock(
        return_value={
            "data": {
                "stagedUploadsCreate": {
                    "stagedTargets": [
                        {
                            "url": "https://shopify-staged-uploads.storage.googleapis.com",
                            "resourceUrl": "https://shopify-staged-uploads.storage.googleapis.com/staged/product_hero.webp",
                            "parameters": [{"name": "key", "value": "staged/product_hero.webp"}],
                        }
                    ],
                    "userErrors": [],
                }
            }
        }
    )

    mock_http_resp = MagicMock()
    mock_http_resp.status_code = 200

    with patch("httpx.AsyncClient.post", new_callable=AsyncMock) as mock_post:
        mock_post.return_value = mock_http_resp

        result = await uploader.stage_image(
            shopify_client=mock_shopify,
            file_path=valid_webp_file,
        )

        assert result["resourceUrl"] == "https://shopify-staged-uploads.storage.googleapis.com/staged/product_hero.webp"
        assert result["targetUrl"] == "https://shopify-staged-uploads.storage.googleapis.com"
        assert result["filename"] == "product_hero.webp"
        assert result["mime_type"] == "image/webp"
        assert result["file_size"] == valid_webp_file.stat().st_size
