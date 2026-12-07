
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from app.integrations import merchant_context
from app.integrations.auth import authenticate_application
from app.integrations.merchant_context import StoreContext
from app.main import app
from app.api.v1 import agent_chat


client = TestClient(app)


@pytest.fixture(autouse=True)
def authenticated_test_application(monkeypatch):
    app.dependency_overrides[authenticate_application] = lambda: {
        "application_id": "error-test-app",
        "name": "Error Test Application",
        "connection_types": ["rest"],
        "permissions": [
            "catalog:read",
            "audit:read",
            "proposals:read",
            "proposals:write",
            "tasks:read",
            "tasks:confirm",
        ],
    }

    monkeypatch.setattr(
        merchant_context,
        "resolve_store_context",
        lambda **kwargs: StoreContext(
            application_id="error-test-app",
            shop_domain="ayusplash.myshopify.com",
            shopify_client=SimpleNamespace(),
            connection={
                "shop_domain": "ayusplash.myshopify.com",
                "status": "active",
            },
            store_profile={},
            auth_type="api_key",
        ),
    )

    yield

    app.dependency_overrides.pop(authenticate_application, None)
def test_empty_message_returns_validation_error():
    response = client.post(
        "/api/v1/agent-chat/message",
        json={"message": ""},
    )
    assert response.status_code == 422


def test_message_over_limit_returns_validation_error():
    response = client.post(
        "/api/v1/agent-chat/message",
        json={"message": "x" * 5001},
    )
    assert response.status_code == 422


def test_missing_confirmation_task_id_is_rejected():
    response = client.post(
        "/api/v1/agent-chat/confirm",
        json={"approved": True},
    )
    assert response.status_code == 422


def test_invalid_confirmation_task_id_is_rejected():
    response = client.post(
        "/api/v1/agent-chat/confirm",
        json={
            "task_id": "invalid",
            "approved": True,
        },
    )
    assert response.status_code == 422


def test_confirmation_requires_boolean_approval():
    response = client.post(
        "/api/v1/agent-chat/confirm",
        json={
            "task_id": "507f1f77bcf86cd799439011",
            "approved": "not-a-boolean",
        },
    )
    assert response.status_code == 422


def test_invalid_research_request_is_rejected():
    response = client.post(
        "/api/v1/agent-chat/research-test",
        json={"product_id": ""},
    )
    assert response.status_code == 422


def test_unknown_conversation_returns_not_found(monkeypatch):
    def fake_get_messages(conversation_id, limit=20, application_id=None):
        raise ValueError("Conversation not found.")

    monkeypatch.setattr(
        agent_chat,
        "get_conversation_messages",
        fake_get_messages,
    )

    response = client.get(
        "/api/v1/agent-chat/conversations/"
        "unknown-conversation/messages"
    )

    assert response.status_code == 404


def test_agent_internal_error_returns_safe_message(monkeypatch):
    def fake_create_conversation():
        return "test-conversation"

    def fake_classify_message(message):
        return "normal_request"

    async def fake_run_agent(*args, **kwargs):
        raise RuntimeError(
            "Internal provider failure"
        )

    monkeypatch.setattr(
        agent_chat,
        "create_conversation",
        fake_create_conversation,
    )
    monkeypatch.setattr(
        agent_chat,
        "classify_message",
        fake_classify_message,
    )
    monkeypatch.setattr(
        agent_chat,
        "run_merchant_agent",
        fake_run_agent,
    )

    response = client.post(
        "/api/v1/agent-chat/message",
        json={"message": "Please inspect my catalog"},
    )

    assert response.status_code == 500
    assert response.json()["detail"] == (
        "Unable to process your request right now. "
        "Please try again."
    )
    assert "Internal provider failure" not in response.text


def test_confirmation_internal_error_returns_safe_message(monkeypatch):
    async def fake_confirmation(**kwargs):
        raise RuntimeError("Private internal error")

    monkeypatch.setattr(
        agent_chat,
        "confirm_merchant_task",
        fake_confirmation,
    )

    response = client.post(
        "/api/v1/agent-chat/confirm",
        json={
            "task_id": "507f1f77bcf86cd799439011",
            "approved": True,
        },
    )

    assert response.status_code == 500
    assert "Private internal error" not in response.text


def test_health_endpoint_returns_expected_structure():
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "healthy"


def test_agent_health_endpoint_returns_expected_structure():
    response = client.get("/api/v1/agent/health")

    assert response.status_code == 200
    data = response.json()

    assert "status" in data
    assert "mongodb_connected" in data
