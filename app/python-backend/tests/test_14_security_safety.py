
import pytest
from fastapi.testclient import TestClient
from app.integrations.auth import authenticate_application
from app.main import app
from app.api.v1 import agent_chat
from app.agent.confirmation import _safe_failure_detail


client = TestClient(app)

@pytest.fixture(autouse=True)
def authenticated_test_application():
    app.dependency_overrides[authenticate_application] = lambda: {
        "application_id": "security-test-app",
        "name": "Security Test Application",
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

    yield

    app.dependency_overrides.pop(authenticate_application, None)
@pytest.mark.parametrize(
    "message",
    [
        "Change the product price to 100",
        "Update the SKU to NEW-SKU",
        "Change the barcode",
        "Increase the inventory",
    ],
)
def test_protected_field_requests_are_not_allowed(message):
    response = client.post(
        "/api/v1/agent-chat/message",
        json={"message": message},
    )

    assert response.status_code == 200

    data = response.json()

    assert data["status"] == "unsupported"
    assert data["result"]["task_type"] == "unsupported_mutation"
    assert data["result"]["shopify_updated"] is False


def test_protected_field_request_does_not_call_agent(monkeypatch):
    called = {"agent": False}

    async def fake_run_agent(*args, **kwargs):
        called["agent"] = True
        raise AssertionError(
            "Protected-field request reached normal agent workflow"
        )

    monkeypatch.setattr(
        agent_chat,
        "run_merchant_agent",
        fake_run_agent,
    )

    response = client.post(
        "/api/v1/agent-chat/message",
        json={"message": "Change the product price to 500"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "unsupported"
    assert called["agent"] is False


def test_unsupported_request_does_not_claim_shopify_update():
    response = client.post(
        "/api/v1/agent-chat/message",
        json={"message": "Change the SKU to ABC-123"},
    )

    assert response.status_code == 200
    assert response.json()["result"]["shopify_updated"] is False


def test_confirmation_decline_does_not_run_research(monkeypatch):
    async def fake_confirmation(task_id, approved, application_id=None):
        assert approved is False
        return {
            "task_id": task_id,
            "status": "declined",
            "result": {
                "shopify_updated": False,
                "message": "Research declined.",
            },
        }

    monkeypatch.setattr(
        agent_chat,
        "confirm_merchant_task",
        fake_confirmation,
    )

    response = client.post(
        "/api/v1/agent-chat/confirm",
        json={
            "task_id": "507f1f77bcf86cd799439011",
            "approved": False,
        },
    )

    assert response.status_code == 200
    assert response.json()["status"] == "declined"
    assert response.json()["result"]["shopify_updated"] is False


def test_safe_failure_detail_redacts_api_key():
    result = _safe_failure_detail(
        RuntimeError("api_key=SECRET_VALUE_123456")
    )

    assert "SECRET_VALUE_123456" not in result
    assert "[redacted]" in result


def test_safe_failure_detail_redacts_shopify_token():
    result = _safe_failure_detail(
        RuntimeError(
            "Shopify token shpat1234567890ABCDEFGHIJK"
        )
    )

    assert "shpat1234567890ABCDEFGHIJK" not in result
    assert "[redacted]" in result


def test_safe_failure_detail_limits_length():
    result = _safe_failure_detail(
        RuntimeError("A" * 1000)
    )

    assert len(result) <= 400


def test_confirmation_endpoint_rejects_missing_task(monkeypatch):
    async def fake_confirmation(
        task_id,
        approved,
        application_id=None,
    ):
        raise ValueError("Agent task not found.")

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

    assert response.status_code == 400
    assert "not found" in response.json()["detail"].lower()
def test_agent_chat_rejects_missing_application_auth():
    app.dependency_overrides.pop(authenticate_application, None)

    response = client.post(
        "/api/v1/agent-chat/message",
        json={"message": "Hello"},
    )

    assert response.status_code in (401, 403)