import pytest
from bson import ObjectId
from unittest.mock import AsyncMock, Mock

from app.agent.intent_router import classify_message
from app.agent.catalog.issue_report import build_issue_report
from app.api.v1.agent_chat_helpers import _answer_catalog_issue_request
from app.repositories import workflow_state


@pytest.mark.parametrize(
    "phrase",
    [
        "Show only product names",
        "Display product titles only",
        "List product names",
        "Hide all details",
        "Only show titles",
    ],
)
def test_names_only_intent_classification(phrase):
    assert classify_message(phrase) == "catalog_issue_list"


def test_build_issue_report_preserves_86_results_and_display_mode():
    products = [
        {
            "product_id": f"gid://shopify/Product/{i}",
            "title": f"Product {i}",
            "readiness_score": 45,
            "issue_count": 1,
            "is_ready": False,
            "issues": [
                {
                    "field": "description",
                    "issue": "Description is missing.",
                    "action": "Add description.",
                }
            ],
            "fields": [],
        }
        for i in range(1, 87)
    ]
    report = {
        "results": products,
        "scanned_count": 86,
        "total_count": 86,
        "scan_complete": True,
        "pagination_complete": True,
        "pages_fetched": 2,
        "progress_percent": 100,
    }

    detailed = build_issue_report(report, "catalog_issue_list", "Audit my catalog")
    assert detailed["display_mode"] == "detailed"
    assert detailed["total_inspected"] == 86
    assert detailed["matching_count"] == 86
    assert len(detailed["audit_results"]) == 86

    names_only = build_issue_report(report, "catalog_issue_list", "Show only product names")
    assert names_only["display_mode"] == "names_only"
    assert names_only["total_inspected"] == 86
    assert len(names_only["audit_results"]) == 86


@pytest.mark.asyncio
async def test_names_only_followup_reuses_previous_audit_without_rescan(monkeypatch):
    cached_products = [
        {
            "product_id": "gid://shopify/Product/1",
            "title": "Classic Coca Cola Soda",
            "readiness_score": 50,
            "issue_count": 1,
            "is_ready": False,
            "issues": [{"field": "seo_title", "issue": "SEO title is missing."}],
            "fields": [],
        }
    ]
    latest_task_doc = {
        "_id": ObjectId(),
        "status": "completed",
        "result": {
            "audit_id": "audit-cached-1",
            "catalog_summary": {
                "scanned_count": 86,
                "total_count": 86,
                "scan_complete": True,
                "pagination_complete": True,
                "pages_fetched": 2,
                "progress_percent": 100,
            },
            "audit_results": cached_products,
            "candidates": cached_products,
        },
    }

    mock_audit_tool = AsyncMock(side_effect=AssertionError("Should NOT re-scan Shopify catalog!"))
    import app.api.v1.agent_chat as chat_facade
    monkeypatch.setattr(chat_facade, "audit_catalog_tool", mock_audit_tool)
    monkeypatch.setattr(chat_facade, "create_task", lambda **k: "task-followup-1")
    monkeypatch.setattr(chat_facade, "update_task", lambda *a, **k: None)
    monkeypatch.setattr(chat_facade, "save_message", lambda *a, **k: "msg-1")
    monkeypatch.setattr("app.api.v1.agent_chat_helpers.audit_catalog_tool", mock_audit_tool)
    monkeypatch.setattr("app.api.v1.agent_chat_helpers.create_task", lambda **k: "task-followup-1")
    monkeypatch.setattr("app.api.v1.agent_chat_helpers.update_task", lambda *a, **k: None)
    monkeypatch.setattr("app.api.v1.agent_chat_helpers.save_message", lambda *a, **k: "msg-1")
    monkeypatch.setattr("app.agent.task_manager.get_latest_task", lambda *a, **k: latest_task_doc)

    resp = await _answer_catalog_issue_request(
        message="Show only product names",
        conversation_id=str(ObjectId()),
        intent="catalog_issue_list",
        application_id="app-1",
        shopify_client=Mock(),
        shop_domain="test.myshopify.com",
    )

    assert resp["status"] == "completed"
    assert resp["result"]["display_mode"] == "names_only"
    assert resp["result"]["audit_id"] == "audit-cached-1"
    assert len(resp["result"]["audit_results"]) == 1
    assert mock_audit_tool.await_count == 0


def test_get_conversation_messages_does_not_attach_audit_result_to_merchant_message():
    task_id = str(ObjectId())
    conv_id = "conv-dedup-test"
    shop = "test-dedup.myshopify.com"

    mock_task_doc = {
        "_id": ObjectId(task_id),
        "status": "completed",
        "result": {
            "task_type": "catalog_issue_list",
            "message": "I found 86 products with issues out of 86 products inspected.",
            "audit_results": [{"product_id": "p1", "title": "P1"}],
        },
    }

    merchant_msg_doc = {
        "_id": ObjectId(),
        "task_id": task_id,
        "conversation_id": conv_id,
        "store": shop,
        "role": "merchant",
        "content": "Audit my catalog",
        "created_at": "2026-11-27T10:00:00Z",
    }
    agent_msg_doc = {
        "_id": ObjectId(),
        "task_id": task_id,
        "conversation_id": conv_id,
        "store": shop,
        "role": "agent",
        "content": "I found 86 products with issues out of 86 products inspected.",
        "created_at": "2026-11-27T10:00:05Z",
    }

    class MockCollection:
        def __init__(self, docs):
            self.docs = docs

        def find(self, *args, **kwargs):
            return self

        def sort(self, *args, **kwargs):
            return self

        def limit(self, *args, **kwargs):
            # get_conversation_messages queries desc then reverses; return reversed so reverse() gives chronological
            return list(reversed(self.docs))

        def find_one(self, query, *args, **kwargs):
            for d in self.docs:
                if d.get("_id") == query.get("_id"):
                    return d
            return None

    orig_msg_col = workflow_state.message_collection
    orig_task_col = workflow_state.task_collection
    orig_validate = workflow_state.validate_conversation
    try:
        workflow_state.message_collection = MockCollection([merchant_msg_doc, agent_msg_doc])
        workflow_state.task_collection = MockCollection([mock_task_doc])
        workflow_state.validate_conversation = lambda *a, **k: None

        messages = workflow_state.get_conversation_messages(conv_id, shop_domain=shop)
        assert len(messages) == 2

        merchant_out = messages[0]
        agent_out = messages[1]

        assert merchant_out["role"] == "merchant"
        assert "result" not in merchant_out
        assert merchant_out.get("data") is None

        assert agent_out["role"] == "agent"
        assert agent_out["result"]["audit_results"][0]["title"] == "P1"
    finally:
        workflow_state.message_collection = orig_msg_col
        workflow_state.task_collection = orig_task_col
        workflow_state.validate_conversation = orig_validate
