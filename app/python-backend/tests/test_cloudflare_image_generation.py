import asyncio
import base64
from unittest.mock import AsyncMock

import httpx
import pytest
from bson import ObjectId
from pydantic import SecretStr

from app.cloudflare_image_generation import image_generator
from app.services import generated_image_storage


# ---------------------------------------------------------
# CLOUDFLARE IMAGE GENERATION TESTS
# ---------------------------------------------------------

def configure_cloudflare_credentials(monkeypatch):
    monkeypatch.setattr(
        image_generator.settings,
        "CLOUDFLARE_ACCOUNT_ID",
        "test-account-id",
    )
    monkeypatch.setattr(
        image_generator.settings,
        "CLOUDFLARE_API_TOKEN",
        SecretStr("test-api-token"),
    )


def mock_cloudflare_response(monkeypatch, response):
    original_async_client = httpx.AsyncClient

    def create_mock_client(**kwargs):
        transport = httpx.MockTransport(
            lambda request: response
        )
        return original_async_client(
            transport=transport,
            **kwargs,
        )

    monkeypatch.setattr(
        image_generator.httpx,
        "AsyncClient",
        create_mock_client,
    )


def test_cloudflare_generation_returns_base64_image(monkeypatch):
    configure_cloudflare_credentials(monkeypatch)

    expected_image = base64.b64encode(
        b"fake-png-image-data"
    ).decode("ascii")

    mock_cloudflare_response(
        monkeypatch,
        httpx.Response(
            200,
            json={
                "success": True,
                "result": {
                    "image": expected_image,
                },
            },
        ),
    )

    result = asyncio.run(
        image_generator.generate_image_free(
            "Create a strawberry smoothie product image."
        )
    )

    assert result == expected_image
    assert base64.b64decode(result) == b"fake-png-image-data"


def test_cloudflare_generation_rejects_empty_prompt():
    with pytest.raises(ValueError, match="image-generation prompt"):
        asyncio.run(
            image_generator.generate_image_free("   ")
        )


def test_cloudflare_generation_rejects_long_prompt():
    prompt = "A" * (
        image_generator.MAX_PROMPT_LENGTH + 1
    )

    with pytest.raises(ValueError, match="must not exceed"):
        asyncio.run(
            image_generator.generate_image_free(prompt)
        )


def test_cloudflare_generation_rejects_missing_credentials(monkeypatch):
    monkeypatch.setattr(
        image_generator.settings,
        "CLOUDFLARE_ACCOUNT_ID",
        "",
    )
    monkeypatch.setattr(
        image_generator.settings,
        "CLOUDFLARE_API_TOKEN",
        SecretStr(""),
    )

    with pytest.raises(ValueError, match="credentials are missing"):
        asyncio.run(
            image_generator.generate_image_free(
                "Create a product image."
            )
        )


@pytest.mark.parametrize(
    "status_code, expected_message",
    [
        (401, "rejected the API credentials"),
        (403, "rejected the API credentials"),
        (429, "rate limit reached"),
        (500, "HTTP 500"),
        (503, "HTTP 503"),
    ],
)
def test_cloudflare_generation_handles_http_errors(
    monkeypatch,
    status_code,
    expected_message,
):
    configure_cloudflare_credentials(monkeypatch)

    mock_cloudflare_response(
        monkeypatch,
        httpx.Response(status_code),
    )

    with pytest.raises(RuntimeError, match=expected_message):
        asyncio.run(
            image_generator.generate_image_free(
                "Create a product image."
            )
        )


def test_cloudflare_generation_rejects_failed_response(monkeypatch):
    configure_cloudflare_credentials(monkeypatch)

    mock_cloudflare_response(
        monkeypatch,
        httpx.Response(
            200,
            json={
                "success": False,
                "errors": [{"message": "Generation failed"}],
            },
        ),
    )

    with pytest.raises(RuntimeError, match="could not generate"):
        asyncio.run(
            image_generator.generate_image_free(
                "Create a product image."
            )
        )


def test_cloudflare_generation_rejects_missing_image(monkeypatch):
    configure_cloudflare_credentials(monkeypatch)

    mock_cloudflare_response(
        monkeypatch,
        httpx.Response(
            200,
            json={
                "success": True,
                "result": {},
            },
        ),
    )

    with pytest.raises(RuntimeError, match="empty image"):
        asyncio.run(
            image_generator.generate_image_free(
                "Create a product image."
            )
        )


def test_cloudflare_generation_rejects_invalid_json(monkeypatch):
    configure_cloudflare_credentials(monkeypatch)

    mock_cloudflare_response(
        monkeypatch,
        httpx.Response(
            200,
            content=b"not-json",
        ),
    )

    with pytest.raises(RuntimeError, match="unexpected response format"):
        asyncio.run(
            image_generator.generate_image_free(
                "Create a product image."
            )
        )


# ---------------------------------------------------------
# MONGODB GRIDFS STORAGE TESTS
# ---------------------------------------------------------

class FakeGridFSBucket:
    def __init__(self, database, bucket_name):
        self.database = database
        self.bucket_name = bucket_name
        self.metadata = None
        self.uploaded_bytes = None
        self.download_file = None

    def upload_from_stream(
        self,
        filename,
        stream,
        metadata=None,
    ):
        self.uploaded_bytes = stream.read()
        self.metadata = metadata
        return ObjectId("507f1f77bcf86cd799439011")

    def open_download_stream(self, object_id):
        if self.download_file is None:
            raise AssertionError("No mocked download file configured.")

        return self.download_file


def test_gridfs_storage_saves_image_and_ownership_metadata(monkeypatch):
    bucket = FakeGridFSBucket(None, "generated_chat_images")

    monkeypatch.setattr(
        generated_image_storage,
        "GridFSBucket",
        lambda database, bucket_name: bucket,
    )

    image_bytes = b"fake-image-data"

    image_id = generated_image_storage.store_generated_image(
        image_bytes,
        application_id="application-123",
        shop_domain="HTTPS://AYUSPLASH.MYSHOPIFY.COM/",
        conversation_id="conversation-456",
        prompt="Create a strawberry smoothie image.",
        content_type="image/png",
    )

    assert image_id == "507f1f77bcf86cd799439011"
    assert bucket.uploaded_bytes == image_bytes

    assert bucket.metadata == {
        "application_id": "application-123",
        "shop_domain": "ayusplash.myshopify.com",
        "conversation_id": "conversation-456",
        "prompt": "Create a strawberry smoothie image.",
        "content_type": "image/png",
    }


@pytest.mark.parametrize(
    "image_bytes, ownership, content_type, expected_message",
    [
        (
            b"",
            {
                "application_id": "app",
                "shop_domain": "ayusplash.myshopify.com",
                "conversation_id": "conversation",
            },
            "image/png",
            "empty generated image",
        ),
        (
            b"image",
            {
                "application_id": "",
                "shop_domain": "ayusplash.myshopify.com",
                "conversation_id": "conversation",
            },
            "image/png",
            "ownership information",
        ),
        (
            b"image",
            {
                "application_id": "app",
                "shop_domain": "ayusplash.myshopify.com",
                "conversation_id": "conversation",
            },
            "text/plain",
            "content type",
        ),
    ],
)
def test_gridfs_storage_rejects_invalid_input(
    image_bytes,
    ownership,
    content_type,
    expected_message,
):
    with pytest.raises(ValueError, match=expected_message):
        generated_image_storage.store_generated_image(
            image_bytes,
            **ownership,
            prompt="Test image",
            content_type=content_type,
        )


def test_gridfs_retrieval_opens_valid_image(monkeypatch):
    bucket = FakeGridFSBucket(None, "generated_chat_images")
    expected_file = object()
    bucket.download_file = expected_file

    monkeypatch.setattr(
        generated_image_storage,
        "GridFSBucket",
        lambda database, bucket_name: bucket,
    )

    image_file = generated_image_storage.open_generated_image(
        "507f1f77bcf86cd799439011"
    )

    assert image_file is expected_file


def test_gridfs_retrieval_rejects_invalid_image_id():
    with pytest.raises(ValueError, match="not found"):
        generated_image_storage.open_generated_image(
            "invalid-image-id"
        )


# ---------------------------------------------------------
# IMAGE FORMAT DETECTION TESTS
# ---------------------------------------------------------

@pytest.mark.parametrize(
    "image_bytes, expected_type, expected_extension",
    [
        (b"\xff\xd8\xff\xe0jpeg-data", "image/jpeg", ".jpg"),
        (b"\x89PNG\r\n\x1a\npng-data", "image/png", ".png"),
        (b"RIFF\x00\x00\x00\x00WEBPwebp-data", "image/webp", ".webp"),
        (b"GIF89a-gif-data", "image/gif", ".gif"),
    ],
)
def test_detect_generated_image_format(
    image_bytes,
    expected_type,
    expected_extension,
):
    content_type, extension = (
        generated_image_storage.detect_image_format(image_bytes)
    )

    assert content_type == expected_type
    assert extension == expected_extension


@pytest.mark.parametrize(
    "image_bytes",
    [
        b"",
        b"unsupported-image-data",
        b"<html>not an image</html>",
    ],
)
def test_detect_generated_image_format_rejects_unsupported_data(image_bytes):
    with pytest.raises(ValueError, match="unsupported image format|empty"):
        generated_image_storage.detect_image_format(image_bytes)


# ---------------------------------------------------------
# AGENT CHAT INTEGRATION TEST
# ---------------------------------------------------------

def test_agent_chat_generation_decodes_and_stores_image(monkeypatch):
    from app.agent.workflows import merchant_request

    image_bytes = b"\xff\xd8\xff\xe0mocked-cloudflare-jpeg"
    encoded_image = base64.b64encode(image_bytes).decode("ascii")

    generated = AsyncMock(return_value=encoded_image)
    stored = {}

    def fake_store(image_data, **kwargs):
        stored["image_bytes"] = image_data
        stored.update(kwargs)
        return "507f1f77bcf86cd799439011"

    monkeypatch.setattr(
        merchant_request,
        "generate_image_free",
        generated,
    )

    monkeypatch.setattr(
        generated_image_storage,
        "store_generated_image",
        fake_store,
    )

    saved_messages = []

    async def no_op_async(*args, **kwargs):
        return {}

    result = asyncio.run(
        merchant_request.run_merchant_request(
            "Create an image of a strawberry smoothie.",
            conversation_id="conversation-456",
            application_id="application-123",
            shop_domain="ayusplash.myshopify.com",
            validate_conversation_fn=lambda *args, **kwargs: None,
            classify_message_fn=lambda message: None,
            save_message_fn=lambda *args, **kwargs: saved_messages.append(
                (args, kwargs)
            ),
            create_conversation_fn=lambda: "conversation-456",
            extract_product_limit_fn=lambda *args, **kwargs: 5,
            answer_catalog_suggestions_fn=no_op_async,
            is_selected_products_proposal_request_fn=lambda *args: False,
            get_latest_task_fn=lambda *args, **kwargs: None,
            get_conversation_tasks_fn=lambda *args, **kwargs: [],
            get_proposal_status_fn=no_op_async,
            get_proposal_details_fn=no_op_async,
            selected_candidates_from_suggestion_task_fn=lambda *args, **kwargs: [],
            start_selected_products_proposal_workflow_fn=no_op_async,
            get_active_task_fn=lambda *args, **kwargs: None,
            task_result_fn=lambda task: task.get("result") or {},
            handle_active_task_fn=no_op_async,
            get_conversation_messages_fn=lambda *args, **kwargs: [],
            understand_merchant_request_fn=no_op_async,
            normalize_message_fn=lambda message: message.strip().lower(),
            create_task_fn=lambda *args, **kwargs: "task",
            supersede_stale_research_task_fn=lambda *args, **kwargs: None,
            update_task_fn=lambda *args, **kwargs: None,
            audit_catalog_tool_fn=no_op_async,
            prioritize_description_products_fn=lambda results: [],
            inspect_product_tool_fn=no_op_async,
            get_suggestions_tool_fn=no_op_async,
            search_products_by_name_fn=no_op_async,
            transition_task_fn=lambda *args, **kwargs: None,
            create_shopify_facts_proposal_fn=no_op_async,
        )
    )

    generated.assert_awaited_once_with(
        "Create an image of a strawberry smoothie."
    )

    assert stored["image_bytes"] == image_bytes
    assert stored["application_id"] == "application-123"
    assert stored["shop_domain"] == "ayusplash.myshopify.com"
    assert stored["conversation_id"] == "conversation-456"
    assert stored["content_type"] == "image/jpeg"

    assert result["result"]["image"]["content_type"] == "image/jpeg"

    assert result["status"] == "completed"
    assert result["result"]["task_type"] == "actual_image_generation_completed"

    assert result["result"]["image"]["id"] == (
        "507f1f77bcf86cd799439011"
    )

    assert result["result"]["image"]["url"] == (
        "/api/v1/agent-chat/generated-images/"
        "507f1f77bcf86cd799439011"
    )

    assert result["result"]["shopify_updated"] is False
    assert len(saved_messages) == 2


# ---------------------------------------------------------
# IMAGE PREVIEW ENDPOINT SECURITY TESTS
# ---------------------------------------------------------

class FakeGeneratedImageFile:
    def __init__(
        self,
        metadata=None,
        image_bytes=b"mocked-generated-image",
    ):
        self.metadata = metadata or {}
        self.image_bytes = image_bytes
        self.closed = False
        self.read_called = False

    def read(self):
        self.read_called = True
        return self.image_bytes

    def close(self):
        self.closed = True


def call_image_preview(image_id, context):
    from app.api.v1 import agent_chat_routes

    return asyncio.run(
        agent_chat_routes.get_generated_chat_image(
            image_id=image_id,
            context=context,
        )
    )


def test_image_preview_allows_correct_application_and_store(monkeypatch):
    from types import SimpleNamespace

    fake_file = FakeGeneratedImageFile(
        metadata={
            "application_id": "application-123",
            "shop_domain": "ayusplash.myshopify.com",
            "content_type": "image/png",
        }
    )

    monkeypatch.setattr(
        generated_image_storage,
        "open_generated_image",
        lambda image_id: fake_file,
    )

    context = SimpleNamespace(
        application_id="application-123",
        shop_domain="HTTPS://AYUSPLASH.MYSHOPIFY.COM/",
    )

    response = call_image_preview(
        "507f1f77bcf86cd799439011",
        context,
    )

    assert response.status_code == 200
    assert response.body == b"mocked-generated-image"
    assert response.media_type == "image/png"
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["x-content-type-options"] == "nosniff"

    assert fake_file.read_called is True
    assert fake_file.closed is True


def test_image_preview_blocks_different_application(monkeypatch):
    from types import SimpleNamespace
    from fastapi import HTTPException

    fake_file = FakeGeneratedImageFile(
        metadata={
            "application_id": "another-application",
            "shop_domain": "ayusplash.myshopify.com",
            "content_type": "image/png",
        }
    )

    monkeypatch.setattr(
        generated_image_storage,
        "open_generated_image",
        lambda image_id: fake_file,
    )

    context = SimpleNamespace(
        application_id="application-123",
        shop_domain="ayusplash.myshopify.com",
    )

    with pytest.raises(HTTPException) as error:
        call_image_preview(
            "507f1f77bcf86cd799439011",
            context,
        )

    assert error.value.status_code == 404
    assert fake_file.read_called is False
    assert fake_file.closed is True


def test_image_preview_blocks_different_shopify_store(monkeypatch):
    from types import SimpleNamespace
    from fastapi import HTTPException

    fake_file = FakeGeneratedImageFile(
        metadata={
            "application_id": "application-123",
            "shop_domain": "another-store.myshopify.com",
            "content_type": "image/png",
        }
    )

    monkeypatch.setattr(
        generated_image_storage,
        "open_generated_image",
        lambda image_id: fake_file,
    )

    context = SimpleNamespace(
        application_id="application-123",
        shop_domain="ayusplash.myshopify.com",
    )

    with pytest.raises(HTTPException) as error:
        call_image_preview(
            "507f1f77bcf86cd799439011",
            context,
        )

    assert error.value.status_code == 404
    assert fake_file.read_called is False
    assert fake_file.closed is True


def test_image_preview_rejects_invalid_content_type(monkeypatch):
    from types import SimpleNamespace
    from fastapi import HTTPException

    fake_file = FakeGeneratedImageFile(
        metadata={
            "application_id": "application-123",
            "shop_domain": "ayusplash.myshopify.com",
            "content_type": "text/html",
        }
    )

    monkeypatch.setattr(
        generated_image_storage,
        "open_generated_image",
        lambda image_id: fake_file,
    )

    context = SimpleNamespace(
        application_id="application-123",
        shop_domain="ayusplash.myshopify.com",
    )

    with pytest.raises(HTTPException) as error:
        call_image_preview(
            "507f1f77bcf86cd799439011",
            context,
        )

    assert error.value.status_code == 404
    assert fake_file.read_called is False
    assert fake_file.closed is True


@pytest.mark.parametrize(
    "invalid_id",
    [
        "invalid-image-id",
        "507f1f77bcf86cd799439011",
    ],
)
def test_image_preview_returns_404_for_missing_or_invalid_image(
    monkeypatch,
    invalid_id,
):
    from types import SimpleNamespace
    from fastapi import HTTPException

    def missing_image(image_id):
        raise ValueError("Generated image was not found.")

    monkeypatch.setattr(
        generated_image_storage,
        "open_generated_image",
        missing_image,
    )

    context = SimpleNamespace(
        application_id="application-123",
        shop_domain="ayusplash.myshopify.com",
    )

    with pytest.raises(HTTPException) as error:
        call_image_preview(invalid_id, context)

    assert error.value.status_code == 404


