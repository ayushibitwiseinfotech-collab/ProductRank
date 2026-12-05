"""
Targeted tests for Phase 1 fixes:
1. Structured chat response persistence and restoration after refresh (Bug 1).
2. Intent preservation during research confirmation (Bug 2).
3. Separation of description and SEO generation (Bug 2).
4. Prevention of trivial fallback descriptions from being presented as improvements (Bug 2).
"""

import pytest
from unittest.mock import AsyncMock, Mock
from bson import ObjectId

from app.agent.recommender import (
    is_meaningful_description_improvement,
    prepare_description_proposal,
)
from app.api.v1.agent_chat_helpers import _answer_catalog_issue_request


# ---------------------------------------------------------------------------
# 1. Bug 1: Structured chat response persistence
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_answer_catalog_issue_persists_structured_data(monkeypatch):
    """Verify that _answer_catalog_issue_request saves the structured data payload."""
    saved_messages = []

    def mock_save_message(*args, **kwargs):
        saved_messages.append({"args": args, "kwargs": kwargs})
        return "msg-123"

    fake_report = {
        "audit_id": "audit-999",
        "results": [
            {
                "product_id": "gid://shopify/Product/1",
                "title": "Plant 1",
                "issues": ["missing_image"],
                "missing_fields": ["images"],
            }
        ],
        "total_products": 1,
        "ready_products": 0,
        "products_with_issues": 1,
        "missing_image_count": 1,
        "missing_description_count": 0,
    }

    mock_audit_tool = AsyncMock(return_value=fake_report)
    import app.api.v1.agent_chat as chat_facade
    monkeypatch.setattr(chat_facade, "audit_catalog_tool", mock_audit_tool)
    monkeypatch.setattr(chat_facade, "create_task", lambda **k: "task-test-999")
    monkeypatch.setattr(chat_facade, "update_task", lambda *a, **k: None)
    monkeypatch.setattr(chat_facade, "save_message", mock_save_message)
    monkeypatch.setattr("app.api.v1.agent_chat_helpers.audit_catalog_tool", mock_audit_tool)
    monkeypatch.setattr("app.api.v1.agent_chat_helpers.create_task", lambda **k: "task-test-999")
    monkeypatch.setattr("app.api.v1.agent_chat_helpers.update_task", lambda *a, **k: None)
    monkeypatch.setattr("app.api.v1.agent_chat_helpers.save_message", mock_save_message)

    conv_id = str(ObjectId())
    resp = await _answer_catalog_issue_request(
        message="Find products with missing images",
        conversation_id=conv_id,
        intent="catalog_issue_filter",
        application_id="app-1",
        shopify_client=Mock(),
        shop_domain="test.myshopify.com",
    )

    assert resp["status"] in {"completed", "partial"}
    assert resp["result"]["audit_id"] == "audit-999"

    # Verify agent message was saved with data=result
    agent_saves = [
        s for s in saved_messages
        if len(s["args"]) >= 2 and s["args"][1] == "agent"
    ]
    assert len(agent_saves) == 1
    # Check that data argument was passed and contains the structured audit summary
    assert "data" in agent_saves[0]["kwargs"]
    assert agent_saves[0]["kwargs"]["data"]["audit_id"] == "audit-999"
    assert "audit_summary" in agent_saves[0]["kwargs"]["data"]


def test_workflow_state_message_restoration_recovers_task_result():
    """Verify get_conversation_messages populates result and data from task when missing."""
    from app.repositories import workflow_state

    task_id = str(ObjectId())
    conv_id = "conv-restore-test"
    shop = "test-restore.myshopify.com"

    mock_task_doc = {
        "_id": ObjectId(task_id),
        "status": "completed",
        "result": {
            "task_type": "audit_catalog",
            "message": "Found 2 products missing images.",
            "audit_summary": {"total_products": 59, "missing_images": 2},
            "candidates": [{"product_id": "p1", "title": "Palm"}],
        },
    }

    mock_message_doc = {
        "_id": ObjectId(),
        "task_id": task_id,
        "conversation_id": conv_id,
        "store": shop,
        "role": "agent",
        "content": "Found 2 products missing images.",
        "created_at": "2026-11-20T10:00:00Z",
        # data is intentionally None/absent (Bug 1 state)
    }

    class MockCollection:
        def __init__(self, docs):
            self.docs = docs

        def find(self, *args, **kwargs):
            return self

        def sort(self, *args, **kwargs):
            return self

        def limit(self, *args, **kwargs):
            return list(self.docs)

        def find_one(self, query, *args, **kwargs):
            for d in self.docs:
                if d.get("_id") == query.get("_id"):
                    return d
            return None

    # Monkeypatch collections for this test
    orig_msg_col = workflow_state.message_collection
    orig_task_col = workflow_state.task_collection
    try:
        workflow_state.message_collection = MockCollection([mock_message_doc])
        workflow_state.task_collection = MockCollection([mock_task_doc])

        # Validate function dummy
        orig_validate = workflow_state.validate_conversation
        workflow_state.validate_conversation = lambda *a, **k: None

        messages = workflow_state.get_conversation_messages(conv_id, shop_domain=shop)

        assert len(messages) == 1
        restored = messages[0]
        # Data and result must be recovered from task
        assert restored["data"] is not None
        assert restored["result"] is not None
        assert restored["result"]["audit_summary"]["total_products"] == 59
        assert restored["result"]["candidates"][0]["title"] == "Palm"
    finally:
        workflow_state.message_collection = orig_msg_col
        workflow_state.task_collection = orig_task_col
        workflow_state.validate_conversation = orig_validate


# ---------------------------------------------------------------------------
# 2. Bug 2: Intent preservation during research confirmation
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_confirmation_preserves_merchant_intent_and_fields(monkeypatch):
    """Verify confirm_merchant_task extracts and forwards improvement_type and target_fields."""
    from app.agent.confirmation import confirm_merchant_task

    captured_kwargs = {}

    async def fake_create_proposal(product_id, **kwargs):
        captured_kwargs.update(kwargs)
        captured_kwargs["product_id"] = product_id
        return {
            "proposal_id": "prop-123",
            "product_id": product_id,
            "product_title": "Areca Palm - Small",
            "approval_status": "pending",
            "research_status": "completed",
            "evidence_status": "shopify_data_only",
            "current_values": {"descriptionHtml": "<p>Old</p>"},
            "proposed_updates": {"descriptionHtml": "<p>New improved description</p>"},
            "evidence": {},
            "research": {},
            "missing_information": [],
            "explanations": ["Updated description."],
            "field_reasons": {"descriptionHtml": "Improved readability."},
            "audit": {},
        }

    mock_task = {
        "_id": "507f1f77bcf86cd799439011",
        "conversation_id": "conv-palm-1",
        "store": "greenroot.myshopify.com",
        "status": "awaiting_research_permission",
        "merchant_message": "Improve description for Areca Palm - Small",
        "plan": {
            "task_type": "improve_catalog",
            "scope": "specific_product",
            "improvement_type": "description",
            "target_fields": ["descriptionHtml"],
        },
        "result": {
            "description_candidates": [
                {"product_id": "gid://shopify/Product/123", "product_title": "Areca Palm - Small"}
            ],
            "current_candidate_index": 0,
        },
    }

    monkeypatch.setattr("app.agent.confirmation.get_task", Mock(return_value=mock_task))
    monkeypatch.setattr("app.agent.confirmation.transition_task", Mock(return_value=mock_task))
    monkeypatch.setattr("app.agent.confirmation.create_description_proposal", fake_create_proposal)

    result = await confirm_merchant_task(
        task_id="507f1f77bcf86cd799439011",
        approved=True,
        application_id="app-1",
        shop_domain="greenroot.myshopify.com",
    )

    assert result["status"] == "awaiting_proposal_approval"
    # Ensure merchant intent was NOT lost:
    assert captured_kwargs.get("improvement_type") == "description"
    assert captured_kwargs.get("target_fields") == ["descriptionHtml"]
    assert captured_kwargs.get("message") == "Improve description for Areca Palm - Small"


# ---------------------------------------------------------------------------
# 3. Bug 2: Separation of description and SEO generation
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_description_and_seo_are_strictly_separated(monkeypatch):
    """Verify description request does NOT generate SEO, and SEO request does NOT generate description."""
    product = {
        "id": "gid://shopify/Product/100",
        "title": "Areca Palm - Small",
        "descriptionHtml": "<p>Add a small Areca Palm from Mira Nursery to your indoor space.</p>",
        "seo": {"title": "", "description": ""},
        "tags": ["indoor"],
        "productType": "Plants",
    }

    # Mock AI returning suggestions for BOTH description and SEO
    async def fake_suggestions(*args, **kwargs):
        return {
            "title_suggestion": "",
            "description_suggestion": "The Small Areca Palm from Mira Nursery is a lush indoor palm featuring feathery fronds. It purifies indoor air and thrives in bright, indirect light.",
            "product_type_suggestion": "",
            "category_suggestion": "",
            "tags_suggestion": [],
            "seo_title_suggestion": "Areca Palm - Small | Mira Nursery",
            "seo_description_suggestion": "Buy small Areca Palm indoor plant.",
            "missing_information": [],
            "explanations": [],
        }

    monkeypatch.setattr("app.agent.recommender.generate_product_suggestions", fake_suggestions)

    # 1. Merchant asks for DESCRIPTION ONLY
    prop_desc = await prepare_description_proposal(
        product,
        evidence={"validation_status": "shopify_data_only"},
        improvement_type="description",
        target_fields=["descriptionHtml"],
        message="Improve description for Areca Palm - Small",
    )

    assert "descriptionHtml" in prop_desc["proposed_updates"]
    # SEO MUST NOT be in proposed updates
    assert "seo" not in prop_desc["proposed_updates"]
    assert "seo_title" not in prop_desc["field_reasons"]
    assert "seo_description" not in prop_desc["field_reasons"]

    # 2. Merchant asks for SEO ONLY
    prop_seo = await prepare_description_proposal(
        product,
        evidence={"validation_status": "shopify_data_only"},
        improvement_type="seo",
        target_fields=["seo"],
        message="Improve SEO for Areca Palm - Small",
    )

    assert "seo" in prop_seo["proposed_updates"]
    # DescriptionHtml MUST NOT be in proposed updates
    assert "descriptionHtml" not in prop_seo["proposed_updates"]
    assert "descriptionHtml" not in prop_seo["field_reasons"]


# ---------------------------------------------------------------------------
# 4. Bug 2: Prevention of trivial fallback descriptions
# ---------------------------------------------------------------------------

def test_trivial_description_detector():
    """Verify that trivial rephrasings and minor word swaps are correctly rejected."""
    original = "Add a small Areca Palm from Mira Nursery to your indoor space."

    # Trivial capitalization / article swap (exact Bug 2 example)
    trivial_1 = "Add the Small Areca Palm from Mira Nursery to your indoor space."
    assert is_meaningful_description_improvement(original, trivial_1) is False

    # Minor article deletion
    trivial_2 = "Add small Areca Palm from Mira Nursery to your indoor space."
    assert is_meaningful_description_improvement(original, trivial_2) is False

    # Minor word reordering
    trivial_3 = "Add from Mira Nursery a small Areca Palm to your indoor space."
    assert is_meaningful_description_improvement(original, trivial_3) is False

    # Substantive improvement (adds meaningful customer-facing retail detail)
    meaningful = (
        "The Small Areca Palm from Mira Nursery brings tropical elegance to any indoor space. "
        "Featuring lush, feathery green fronds, it acts as a natural air purifier and flourishes "
        "in bright, indirect sunlight with moderate watering."
    )
    assert is_meaningful_description_improvement(original, meaningful) is True


@pytest.mark.asyncio
async def test_trivial_fallback_description_raises_error_and_is_not_proposed(monkeypatch):
    """Verify that when AI returns only a trivial edit, it is discarded and not presented as a proposal."""
    product = {
        "id": "gid://shopify/Product/100",
        "title": "Areca Palm - Small",
        "descriptionHtml": "<p>Add a small Areca Palm from Mira Nursery to your indoor space.</p>",
        "seo": {"title": "", "description": ""},
        "tags": [],
        "productType": "",
    }

    # AI returns the exact trivial rewording from Bug 2
    async def fake_trivial_suggestions(*args, **kwargs):
        return {
            "description_suggestion": "Add the Small Areca Palm from Mira Nursery to your indoor space.",
            "missing_information": [],
            "explanations": [],
        }

    monkeypatch.setattr("app.agent.recommender.generate_product_suggestions", fake_trivial_suggestions)

    # When description is the only field requested and it's trivial, prepare_description_proposal
    # must reject it rather than presenting it as a valid improvement
    with pytest.raises(ValueError, match="No safe field changes can be prepared"):
        await prepare_description_proposal(
            product,
            evidence={"validation_status": "shopify_data_only"},
            improvement_type="description",
            target_fields=["descriptionHtml"],
            message="Improve description for Areca Palm - Small",
        )
