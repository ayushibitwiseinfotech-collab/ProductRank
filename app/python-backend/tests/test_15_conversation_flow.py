
import asyncio
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from app.integrations import merchant_context
from app.integrations.auth import authenticate_application
from app.integrations.merchant_context import StoreContext
from app.main import app
from app.api.v1 import agent_chat
from app.schemas.agent import AgentMessageRequest


client = TestClient(app)


@pytest.fixture(autouse=True)
def authenticated_test_application(monkeypatch):
    app.dependency_overrides[authenticate_application] = lambda: {
        "application_id": "conversation-test-app",
        "name": "Conversation Test Application",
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
            application_id="conversation-test-app",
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
# ---------------------------------------------------------
# Shared test helper
# ---------------------------------------------------------

def mock_conversation_storage(
    monkeypatch,
    conversation_id="507f1f77bcf86cd799439011",
):
    """
    Prevent conversation tests from writing to real MongoDB.
    Use a valid MongoDB ObjectId-style conversation ID.
    """

    monkeypatch.setattr(
        agent_chat,
        "save_message",
        lambda *args, **kwargs: None,
    )

    return conversation_id


# ---------------------------------------------------------
# 1. Greeting creates a new conversation
# ---------------------------------------------------------

def test_greeting_creates_conversation(monkeypatch):
    conversation_id = mock_conversation_storage(monkeypatch)

    monkeypatch.setattr(
        agent_chat,
        "create_conversation",
        lambda application_id=None: conversation_id
    )

    monkeypatch.setattr(
        agent_chat,
        "classify_message",
        lambda message: "greeting",
    )

    response = client.post(
        "/api/v1/agent-chat/message",
        json={"message": "Hello"},
    )

    assert response.status_code == 200

    data = response.json()

    assert data["conversation_id"] == conversation_id
    assert data["status"] == "conversation"
    assert "Hello! I am ProductRank AI" in data["result"]["message"]


def test_catalog_product_count_chat_uses_live_catalog_workflow(monkeypatch):
    calls = {}

    async def answer_catalog_request(message, conversation_id, intent, application_id, **kwargs):
        calls.update({
            "message": message,
            "conversation_id": conversation_id,
            "intent": intent,
            "application_id": application_id,
            **kwargs,
        })
        return {"status": "completed", "result": {"product_count": 57}}

    monkeypatch.setattr(
        agent_chat,
        "create_conversation",
        lambda application_id=None, shop_domain=None: "catalog-count-conversation",
    )
    monkeypatch.setattr(
        agent_chat,
        "classify_message",
        lambda message: "catalog_product_count",
    )
    monkeypatch.setattr(
        agent_chat,
        "_answer_catalog_issue_request",
        answer_catalog_request,
    )

    context = StoreContext(
        application_id="conversation-test-app",
        shop_domain="greenroot-vaezy4pd.myshopify.com",
        shopify_client=None,
        connection={},
    )
    response = asyncio.run(agent_chat.send_agent_message(
        AgentMessageRequest(message="How many products are in my Store?"),
        context,
    ))

    assert response["result"]["product_count"] == 57
    assert calls["intent"] == "catalog_product_count"
    assert calls["shopify_client"] is None
    assert calls["shop_domain"] == context.shop_domain


def test_catalog_audit_chat_uses_agent_workflow(monkeypatch):
    calls = {}

    async def run_agent(message, **kwargs):
        calls["message"] = message
        calls.update(kwargs)
        return {"status": "completed", "result": {"task_type": "audit_catalog"}}

    monkeypatch.setattr(
        agent_chat,
        "create_conversation",
        lambda application_id=None, shop_domain=None: "catalog-audit-conversation",
    )
    monkeypatch.setattr(agent_chat, "classify_message", lambda message: "catalog_audit")
    monkeypatch.setattr(agent_chat, "run_merchant_agent", run_agent)

    context = StoreContext(
        application_id="conversation-test-app",
        shop_domain="greenroot-vaezy4pd.myshopify.com",
        shopify_client=None,
        connection={},
    )
    response = asyncio.run(agent_chat.send_agent_message(
        AgentMessageRequest(message="Audit my catalog."),
        context,
    ))

    assert response["result"]["task_type"] == "audit_catalog"
    assert calls["message"] == "Audit my catalog."
    assert calls["shop_domain"] == context.shop_domain


def test_catalog_improvement_chat_uses_approval_gated_agent_workflow(monkeypatch):
    calls = {}

    async def run_agent(message, **kwargs):
        calls["message"] = message
        calls.update(kwargs)
        return {
            "status": "awaiting_research_permission",
            "plan": {
                "task_type": "improve_catalog",
                "requires_merchant_approval": True,
            },
            "result": {"approval_required": True, "shopify_updated": False},
        }

    monkeypatch.setattr(
        agent_chat,
        "create_conversation",
        lambda application_id=None, shop_domain=None: "catalog-improvement-conversation",
    )
    monkeypatch.setattr(agent_chat, "classify_message", lambda message: "catalog_improvement")
    monkeypatch.setattr(agent_chat, "run_merchant_agent", run_agent)

    context = StoreContext(
        application_id="conversation-test-app",
        shop_domain="greenroot-vaezy4pd.myshopify.com",
        shopify_client=None,
        connection={},
    )
    response = asyncio.run(agent_chat.send_agent_message(
        AgentMessageRequest(
            message="Improve descriptions for products with low readiness scores."
        ),
        context,
    ))

    assert response["status"] == "awaiting_research_permission"
    assert response["plan"]["requires_merchant_approval"] is True
    assert response["result"]["shopify_updated"] is False
    assert calls["shop_domain"] == context.shop_domain


# ---------------------------------------------------------
# 2. Existing conversation is reused
# ---------------------------------------------------------

def test_existing_conversation_is_reused(monkeypatch):
    conversation_id = "507f1f77bcf86cd799439012"

    mock_conversation_storage(monkeypatch)

    calls = {
        "created": 0,
        "validated": [],
    }

    def fake_create():
        calls["created"] += 1
        return "507f1f77bcf86cd799439013"

    def fake_validate(received_conversation_id, application_id=None):
        calls["validated"].append(received_conversation_id)
        return True

    monkeypatch.setattr(
        agent_chat,
        "create_conversation",
        fake_create,
    )

    monkeypatch.setattr(
        agent_chat,
        "validate_conversation",
        fake_validate,
    )

    monkeypatch.setattr(
        agent_chat,
        "classify_message",
        lambda message: "greeting",
    )

    response = client.post(
        "/api/v1/agent-chat/message",
        json={
            "message": "Hello again",
            "conversation_id": conversation_id,
        },
    )

    assert response.status_code == 200

    assert response.json()["conversation_id"] == conversation_id

    assert calls["created"] == 0
    assert calls["validated"] == [conversation_id]


# ---------------------------------------------------------
# 3. New message without ID creates a conversation
# ---------------------------------------------------------

def test_new_message_without_id_creates_new_conversation(monkeypatch):
    conversation_id = "507f1f77bcf86cd799439014"

    mock_conversation_storage(monkeypatch)

    calls = {
        "count": 0,
    }

    def fake_create(application_id=None):
        calls["count"] += 1
        return conversation_id

    monkeypatch.setattr(
        agent_chat,
        "create_conversation",
        fake_create,
    )

    monkeypatch.setattr(
        agent_chat,
        "classify_message",
        lambda message: "greeting",
    )

    response = client.post(
        "/api/v1/agent-chat/message",
        json={"message": "Hi"},
    )

    assert response.status_code == 200
    assert response.json()["conversation_id"] == conversation_id
    assert calls["count"] == 1


# ---------------------------------------------------------
# 4. Invalid existing conversation is rejected
# ---------------------------------------------------------

def test_invalid_existing_conversation_is_rejected(monkeypatch):
    mock_conversation_storage(monkeypatch)

    def fake_validate(conversation_id, application_id=None):
        raise ValueError("Conversation not found.")

    monkeypatch.setattr(
        agent_chat,
        "validate_conversation",
        fake_validate,
    )

    response = client.post(
        "/api/v1/agent-chat/message",
        json={
            "message": "Show my catalog issues",
            "conversation_id": "507f1f77bcf86cd799439015",
        },
    )

    assert response.status_code == 400


# ---------------------------------------------------------
# 5. Greeting must not start an agent task
# ---------------------------------------------------------

def test_greeting_does_not_start_agent_task(monkeypatch):
    conversation_id = "507f1f77bcf86cd799439016"

    mock_conversation_storage(monkeypatch)

    calls = {
        "agent": 0,
    }

    monkeypatch.setattr(
        agent_chat,
        "create_conversation",
        lambda application_id=None: conversation_id,
    )

    monkeypatch.setattr(
        agent_chat,
        "classify_message",
        lambda message: "greeting",
    )

    async def fake_run_agent(*args, **kwargs):
        calls["agent"] += 1

    monkeypatch.setattr(
        agent_chat,
        "run_merchant_agent",
        fake_run_agent,
    )

    response = client.post(
        "/api/v1/agent-chat/message",
        json={"message": "Hello"},
    )

    assert response.status_code == 200
    assert calls["agent"] == 0


# ---------------------------------------------------------
# 6. Conversation history returns messages
# ---------------------------------------------------------

def test_conversation_history_returns_messages(monkeypatch):
    conversation_id = "507f1f77bcf86cd799439017"

    expected_messages = [
        {
            "role": "merchant",
            "content": "Find Hanging Pot",
        },
        {
            "role": "agent",
            "content": "I found Hanging Pot.",
        },
    ]

    monkeypatch.setattr(
        agent_chat,
        "get_conversation_messages",
        lambda conversation_id, limit=20, application_id=None, **kwargs: expected_messages,
    )

    monkeypatch.setattr(
        agent_chat,
        "validate_conversation",
        lambda conversation_id, application_id=None, **kwargs: True,
    )

    response = client.get(
        f"/api/v1/agent-chat/conversations/"
        f"{conversation_id}/messages"
    )

    assert response.status_code == 200

    data = response.json()

    assert data["conversation_id"] == conversation_id
    assert data["messages"] == expected_messages


# ---------------------------------------------------------
# 7. History limit is passed to storage
# ---------------------------------------------------------

def test_history_limit_is_passed_to_storage(monkeypatch):
    conversation_id = "507f1f77bcf86cd799439018"

    calls = {}

    def fake_messages(conversation_id, limit=20, application_id=None, **kwargs):
        calls["conversation_id"] = conversation_id
        calls["limit"] = limit
        return []

    monkeypatch.setattr(
        agent_chat,
        "get_conversation_messages",
        fake_messages,
    )

    response = client.get(
        f"/api/v1/agent-chat/conversations/"
        f"{conversation_id}/messages?limit=5"
    )

    assert response.status_code == 200
    assert calls["conversation_id"] == conversation_id
    assert calls["limit"] == 5


# ---------------------------------------------------------
# 8. Declining research confirmation is not approval
# ---------------------------------------------------------

def test_research_confirmation_decline_is_not_an_approval(monkeypatch):

    async def fake_confirmation(task_id, approved, application_id=None):
        assert approved is False

        return {
            "task_id": task_id,
            "status": "declined",
            "result": {
                "shopify_updated": False,
                "approval_required": True,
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
            "task_id": "507f1f77bcf86cd799439019",
            "approved": False,
        },
    )

    assert response.status_code == 200
    assert response.json()["status"] == "declined"
    assert response.json()["result"]["shopify_updated"] is False


def test_confirm_merchant_task_handles_awaiting_proposal_approval_approved(monkeypatch):
    async def fake_confirmation(task_id, approved, application_id=None, shop_domain=None, shopify_client=None):
        assert approved is True
        return {
            "task_id": task_id,
            "status": "completed",
            "result": {
                "message": "Proposal for Grand Duke of Tuscany has been approved and applied to Shopify.",
                "proposal_id": "6afd7f2d8746cc28e90ce9cd",
                "proposal_status": "approved",
                "shopify_updated": True,
                "approval_required": True,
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
            "task_id": "507f1f77bcf86cd799439019",
            "approved": True,
        },
    )

    assert response.status_code == 200
    assert response.json()["status"] == "completed"
    assert response.json()["result"]["shopify_updated"] is True
    assert "Grand Duke of Tuscany" in response.json()["result"]["message"]
