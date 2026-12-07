
from types import SimpleNamespace

from bson import ObjectId
import pytest
from fastapi.testclient import TestClient
from app.integrations import merchant_context
from app.integrations.auth import authenticate_application
from app.integrations.merchant_context import StoreContext
from app.main import app
from app.api.v1 import agent_chat
from app.agent.confirmation import _safe_failure_detail
from app.repositories import workflow_state


class _InMemoryCollection:
    """Minimal in-memory MongoDB collection replacement for isolated tests."""

    def __init__(self):
        self.docs: list[dict] = []

    @staticmethod
    def _matches(doc: dict, query: dict) -> bool:
        for key, value in query.items():
            if key == "$or" and isinstance(value, list):
                if not any(_InMemoryCollection._matches(doc, sub) for sub in value):
                    return False
            elif isinstance(value, dict):
                if "$in" in value:
                    if doc.get(key) not in value["$in"]:
                        return False
                elif "$exists" in value:
                    exists = key in doc
                    if exists != bool(value["$exists"]):
                        return False
                elif doc.get(key) != value:
                    return False
            elif doc.get(key) != value:
                return False
        return True

    def insert_one(self, doc: dict):
        stored = dict(doc)
        if "_id" not in stored:
            stored["_id"] = ObjectId()
        self.docs.append(stored)
        return SimpleNamespace(inserted_id=stored["_id"])

    def find_one(self, query: dict, *args, **kwargs):
        for doc in self.docs:
            if self._matches(doc, query):
                return dict(doc)
        return None

    def find(self, query: dict | None = None, *args, **kwargs):
        query = query or {}
        matched = [dict(doc) for doc in self.docs if self._matches(doc, query)]

        class _Cursor:
            def __init__(self, items):
                self._items = items

            def sort(self, *s_args, **s_kwargs):
                return self

            def skip(self, n):
                self._items = self._items[n:]
                return self

            def limit(self, n):
                self._items = self._items[:n]
                return self

            def __iter__(self):
                return iter(self._items)

        return _Cursor(matched)

    def update_one(self, query: dict, update: dict):
        for doc in self.docs:
            if self._matches(doc, query):
                if "$set" in update:
                    doc.update(update["$set"])
                return SimpleNamespace(matched_count=1, modified_count=1)
        return SimpleNamespace(matched_count=0, modified_count=0)


client = TestClient(app)


@pytest.fixture(autouse=True)
def authenticated_test_application(monkeypatch):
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

    orig_resolve = merchant_context.resolve_store_context

    def _fake_resolve_store_context(**kwargs):
        if (
            kwargs.get("application") is None
            and not kwargs.get("session_token")
            and not kwargs.get("x_api_key")
        ):
            return orig_resolve(**kwargs)
        return StoreContext(
            application_id="security-test-app",
            shop_domain="ayusplash.myshopify.com",
            shopify_client=SimpleNamespace(),
            connection={
                "shop_domain": "ayusplash.myshopify.com",
                "status": "active",
            },
            store_profile={},
            auth_type="api_key",
        )

    monkeypatch.setattr(
        merchant_context,
        "resolve_store_context",
        _fake_resolve_store_context,
    )
    monkeypatch.setattr(
        workflow_state,
        "conversation_collection",
        _InMemoryCollection(),
    )
    monkeypatch.setattr(
        workflow_state,
        "message_collection",
        _InMemoryCollection(),
    )
    monkeypatch.setattr(
        workflow_state,
        "task_collection",
        _InMemoryCollection(),
    )

    yield

    app.dependency_overrides.pop(authenticate_application, None)
@pytest.mark.parametrize(
    "message",
    [
        "Change the product price to 100",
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


def test_sku_update_without_product_does_not_mutate_shopify():
    response = client.post(
        "/api/v1/agent-chat/message",
        json={"message": "Update the SKU to NEW-SKU"},
    )

    assert response.status_code == 200

    data = response.json()

    assert data["status"] == "product_lookup_failed"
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