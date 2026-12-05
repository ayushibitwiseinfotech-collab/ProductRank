
from copy import deepcopy
from unittest.mock import AsyncMock, Mock

import pytest

from app.agent.workflows import catalog_suggestions


CONVERSATION_ID = "conversation-test-001"
TASK_ID = "task-test-001"
SOURCE_TASK_ID = "source-task-001"


def make_audit_report():
    """Fake catalog audit containing real-shaped product records."""
    return {
        "results": [
            {
                "product_id": "gid://shopify/Product/101",
                "title": "Hanging Pot",
                "issue_count": 3,
                "issues": [
                    "Missing description",
                    "Missing SEO title",
                    "Missing image alt text",
                ],
                "is_ready": False,
            },
            {
                "product_id": "gid://shopify/Product/102",
                "title": "Hibiscus Plant",
                "issue_count": 1,
                "issues": ["Missing tags"],
                "is_ready": False,
            },
            {
                "product_id": "gid://shopify/Product/103",
                "title": "Silver Pots",
                "issue_count": 2,
                "issues": [
                    "Missing description",
                    "Missing SEO description",
                ],
                "is_ready": False,
            },
            {
                "product_id": "gid://shopify/Product/104",
                "title": "Ready Product",
                "issue_count": 0,
                "issues": [],
                "is_ready": True,
            },
        ]
    }


def make_suggestion_report(product_id):
    """Fake suggestions for one selected product."""
    return {
        "audit": {
            "product_id": product_id,
            "status": "completed",
        },
        "suggestions": {
            "description_suggestion": (
                "Improve the existing product description "
                "using only verified product information."
            ),
            "missing_information": [
                "Product material needs merchant confirmation."
            ],
            "explanations": [
                "The current product description needs improvement."
            ],
        },
    }


def make_task_callbacks():
    """Create isolated task, message and supersede callbacks."""
    created_tasks = []
    updated_tasks = []
    saved_messages = []
    superseded_tasks = []

    def create_task_fn(message, plan, conversation_id=None):
        created_tasks.append(
            {
                "message": message,
                "plan": deepcopy(plan),
                "conversation_id": conversation_id,
            }
        )
        return TASK_ID

    def update_task_fn(task_id, status, result=None):
        updated_tasks.append(
            {
                "task_id": task_id,
                "status": status,
                "result": deepcopy(result),
            }
        )

    def save_message_fn(
        task_id,
        role,
        content,
        conversation_id=None,
    ):
        saved_messages.append(
            {
                "task_id": task_id,
                "role": role,
                "content": content,
                "conversation_id": conversation_id,
            }
        )

    def supersede_fn(conversation_id, new_task_id):
        superseded_tasks.append(
            {
                "conversation_id": conversation_id,
                "task_id": new_task_id,
            }
        )

    return {
        "create_task_fn": create_task_fn,
        "update_task_fn": update_task_fn,
        "save_message_fn": save_message_fn,
        "supersede_fn": supersede_fn,
        "created_tasks": created_tasks,
        "updated_tasks": updated_tasks,
        "saved_messages": saved_messages,
        "superseded_tasks": superseded_tasks,
    }


@pytest.fixture
def workflow_callbacks():
    return make_task_callbacks()


@pytest.mark.asyncio
async def test_catalog_suggestions_selects_products_with_issues(
    monkeypatch,
    workflow_callbacks,
):
    """Only products with reported readiness issues are selected."""

    callbacks = workflow_callbacks

    audit_fn = AsyncMock(
        return_value=make_audit_report()
    )

    suggestion_fn = AsyncMock(
        side_effect=lambda product_id: make_suggestion_report(
            product_id
        )
    )

    monkeypatch.setattr(
        catalog_suggestions,
        "summarize_catalog_results",
        lambda rows: {
            "total_products": len(rows),
        },
    )

    result = await catalog_suggestions.answer_catalog_suggestions(
        message="Show products that need improvement",
        conversation_id=CONVERSATION_ID,
        requested_limit=5,
        audit_catalog_fn=audit_fn,
        get_suggestions_fn=suggestion_fn,
        **{
            key: callbacks[key]
            for key in (
                "create_task_fn",
                "update_task_fn",
                "save_message_fn",
                "supersede_fn",
            )
        },
    )

    assert result["status"] == "completed"

    assert result["result"]["selected_count"] == 3

    selected_ids = [
        item["product_id"]
        for item in result["result"]["selected_products"]
    ]

    assert selected_ids == [
        "gid://shopify/Product/101",
        "gid://shopify/Product/103",
        "gid://shopify/Product/102",
    ]

    assert "gid://shopify/Product/104" not in selected_ids

    audit_fn.assert_awaited_once()
    assert suggestion_fn.await_count == 3


@pytest.mark.asyncio
async def test_catalog_suggestions_respects_requested_limit(
    monkeypatch,
    workflow_callbacks,
):
    """The workflow must not select more products than requested."""

    callbacks = workflow_callbacks

    audit_fn = AsyncMock(
        return_value=make_audit_report()
    )

    suggestion_fn = AsyncMock(
        side_effect=lambda product_id: make_suggestion_report(
            product_id
        )
    )

    monkeypatch.setattr(
        catalog_suggestions,
        "summarize_catalog_results",
        lambda rows: {
            "total_products": len(rows),
        },
    )

    result = await catalog_suggestions.answer_catalog_suggestions(
        message="Show the top two products needing attention",
        conversation_id=CONVERSATION_ID,
        requested_limit=2,
        audit_catalog_fn=audit_fn,
        get_suggestions_fn=suggestion_fn,
        **{
            key: callbacks[key]
            for key in (
                "create_task_fn",
                "update_task_fn",
                "save_message_fn",
                "supersede_fn",
            )
        },
    )

    assert result["status"] == "completed"

    assert result["result"]["requested_limit"] == 2
    assert result["result"]["selected_count"] == 2

    assert len(result["result"]["selected_products"]) == 2
    assert len(result["result"]["product_suggestions"]) == 2

    assert suggestion_fn.await_count == 2


@pytest.mark.asyncio
async def test_catalog_suggestions_are_read_only(
    monkeypatch,
    workflow_callbacks,
):
    """Suggestion generation must not perform Shopify mutations."""

    callbacks = workflow_callbacks

    audit_fn = AsyncMock(
        return_value=make_audit_report()
    )

    suggestion_fn = AsyncMock(
        side_effect=lambda product_id: make_suggestion_report(
            product_id
        )
    )

    monkeypatch.setattr(
        catalog_suggestions,
        "summarize_catalog_results",
        lambda rows: {
            "total_products": len(rows),
        },
    )

    result = await catalog_suggestions.answer_catalog_suggestions(
        message="Suggest improvements for my catalog",
        conversation_id=CONVERSATION_ID,
        requested_limit=3,
        audit_catalog_fn=audit_fn,
        get_suggestions_fn=suggestion_fn,
        **{
            key: callbacks[key]
            for key in (
                "create_task_fn",
                "update_task_fn",
                "save_message_fn",
                "supersede_fn",
            )
        },
    )

    assert result["result"]["shopify_updated"] is False
    assert result["result"]["approval_required"] is False

    assert result["status"] == "completed"

    # This workflow only calls the injected audit and suggestion
    # functions. It has no Shopify mutation function.
    assert suggestion_fn.await_count == 3


@pytest.mark.asyncio
async def test_catalog_suggestions_handles_individual_suggestion_failure(
    monkeypatch,
    workflow_callbacks,
):
    """One product suggestion failure must not stop other products."""

    callbacks = workflow_callbacks

    audit_fn = AsyncMock(
        return_value=make_audit_report()
    )

    async def suggestion_fn(product_id):
        if product_id.endswith("/103"):
            raise RuntimeError("Simulated suggestion failure")

        return make_suggestion_report(product_id)

    suggestion_mock = AsyncMock(
        side_effect=suggestion_fn
    )

    monkeypatch.setattr(
        catalog_suggestions,
        "summarize_catalog_results",
        lambda rows: {
            "total_products": len(rows),
        },
    )

    result = await catalog_suggestions.answer_catalog_suggestions(
        message="Suggest improvements",
        conversation_id=CONVERSATION_ID,
        requested_limit=3,
        audit_catalog_fn=audit_fn,
        get_suggestions_fn=suggestion_mock,
        **{
            key: callbacks[key]
            for key in (
                "create_task_fn",
                "update_task_fn",
                "save_message_fn",
                "supersede_fn",
            )
        },
    )

    assert result["status"] == "completed_with_warnings"

    assert len(result["result"]["product_suggestions"]) == 2
    assert len(result["result"]["failures"]) == 1

    failure = result["result"]["failures"][0]

    assert failure["product_id"] == (
        "gid://shopify/Product/103"
    )
    assert "RuntimeError" in failure["message"]

    assert result["result"]["shopify_updated"] is False


@pytest.mark.asyncio
async def test_catalog_suggestions_handles_audit_failure(
    monkeypatch,
    workflow_callbacks,
):
    """An audit failure must stop suggestion generation safely."""

    callbacks = workflow_callbacks

    audit_fn = AsyncMock(
        side_effect=RuntimeError("Shopify audit unavailable")
    )

    suggestion_fn = AsyncMock()

    result = await catalog_suggestions.answer_catalog_suggestions(
        message="Find products needing attention",
        conversation_id=CONVERSATION_ID,
        requested_limit=5,
        audit_catalog_fn=audit_fn,
        get_suggestions_fn=suggestion_fn,
        **{
            key: callbacks[key]
            for key in (
                "create_task_fn",
                "update_task_fn",
                "save_message_fn",
                "supersede_fn",
            )
        },
    )

    assert result["status"] == "failed"

    assert result["result"]["shopify_updated"] is False

    assert "Shopify audit unavailable" in (
        result["result"]["error"]
    )

    suggestion_fn.assert_not_awaited()

    assert callbacks["updated_tasks"][-1]["status"] == "failed"


@pytest.mark.asyncio
async def test_catalog_suggestions_handles_invalid_audit_rows(
    monkeypatch,
    workflow_callbacks,
):
    """Malformed product rows must not become selected products."""

    callbacks = workflow_callbacks

    audit_fn = AsyncMock(
        return_value={
            "results": [
                None,
                "invalid row",
                {
                    "title": "Product without ID",
                    "issue_count": 4,
                    "issues": ["Missing description"],
                },
                {
                    "product_id": "gid://shopify/Product/105",
                    "title": "Valid Product",
                    "issue_count": 1,
                    "issues": ["Missing tags"],
                },
            ]
        }
    )

    suggestion_fn = AsyncMock(
        return_value=make_suggestion_report(
            "gid://shopify/Product/105"
        )
    )

    monkeypatch.setattr(
        catalog_suggestions,
        "summarize_catalog_results",
        lambda rows: {
            "total_products": len(rows),
        },
    )

    result = await catalog_suggestions.answer_catalog_suggestions(
        message="Show products with issues",
        conversation_id=CONVERSATION_ID,
        requested_limit=5,
        audit_catalog_fn=audit_fn,
        get_suggestions_fn=suggestion_fn,
        **{
            key: callbacks[key]
            for key in (
                "create_task_fn",
                "update_task_fn",
                "save_message_fn",
                "supersede_fn",
            )
        },
    )

    assert result["status"] == "completed"

    selected = result["result"]["selected_products"]

    assert len(selected) == 1

    assert selected[0]["product_id"] == (
        "gid://shopify/Product/105"
    )

    assert suggestion_fn.await_count == 1


@pytest.mark.asyncio
async def test_no_issues_returns_empty_suggestions(
    monkeypatch,
    workflow_callbacks,
):
    """A clean catalog should return a clear no-issues response."""

    callbacks = workflow_callbacks

    audit_fn = AsyncMock(
        return_value={
            "results": [
                {
                    "product_id": "gid://shopify/Product/201",
                    "title": "Ready Product",
                    "issue_count": 0,
                    "issues": [],
                    "is_ready": True,
                }
            ]
        }
    )

    suggestion_fn = AsyncMock()

    monkeypatch.setattr(
        catalog_suggestions,
        "summarize_catalog_results",
        lambda rows: {
            "total_products": len(rows),
        },
    )

    result = await catalog_suggestions.answer_catalog_suggestions(
        message="Show products with issues",
        conversation_id=CONVERSATION_ID,
        requested_limit=5,
        audit_catalog_fn=audit_fn,
        get_suggestions_fn=suggestion_fn,
        **{
            key: callbacks[key]
            for key in (
                "create_task_fn",
                "update_task_fn",
                "save_message_fn",
                "supersede_fn",
            )
        },
    )

    assert result["status"] == "completed"

    assert result["result"]["selected_count"] == 0
    assert result["result"]["product_suggestions"] == []

    assert "no products with reported readiness issues" in (
        result["result"]["message"]
    )

    suggestion_fn.assert_not_awaited()


@pytest.mark.asyncio
async def test_selected_products_workflow_requires_research_permission(
    workflow_callbacks,
):
    """Selected products must be presented for permission before research."""

    callbacks = workflow_callbacks

    candidates = [
        {
            "product_id": "gid://shopify/Product/101",
            "product_title": "Hanging Pot",
            "issue_count": 3,
        },
        {
            "product_id": "gid://shopify/Product/103",
            "product_title": "Silver Pots",
            "issue_count": 2,
        },
    ]

    source_task = {
        "_id": SOURCE_TASK_ID,
    }

    supersede_mock = Mock(
        side_effect=callbacks["supersede_fn"]
    )

    result = await (
        catalog_suggestions.start_selected_products_proposal_workflow(
            message="Research these selected products",
            conversation_id=CONVERSATION_ID,
            source_task=source_task,
            candidates=candidates,
            create_task_fn=callbacks["create_task_fn"],
            update_task_fn=callbacks["update_task_fn"],
            save_message_fn=callbacks["save_message_fn"],
            supersede_fn=supersede_mock,
        )
    )

    assert result["status"] == "awaiting_research_permission"

    assert result["plan"]["task_type"] == "improve_catalog"

    assert result["plan"]["requires_research"] is True
    assert result["plan"]["requires_merchant_approval"] is True

    assert result["plan"]["selected_product_ids"] == [
        "gid://shopify/Product/101",
        "gid://shopify/Product/103",
    ]

    assert result["result"]["approval_required"] is True
    assert result["result"]["research_started"] is False
    assert result["result"]["shopify_updated"] is False

    assert result["result"]["description_candidates"] == candidates

    assert result["result"]["selected_from_task_id"] == (
        SOURCE_TASK_ID
    )

    assert "May I research these products" in (
        result["result"]["message"]
    )

    supersede_mock.assert_called_once_with(
        CONVERSATION_ID,
        TASK_ID,
    )

    assert callbacks["updated_tasks"][-1]["status"] == (
        "awaiting_research_permission"
    )


@pytest.mark.asyncio
async def test_selected_products_workflow_preserves_exact_selection(
    workflow_callbacks,
):
    """The follow-up task must preserve the original product selection."""

    callbacks = workflow_callbacks

    candidates = [
        {
            "product_id": "gid://shopify/Product/301",
            "product_title": "Hibiscus Plant",
            "issue_count": 2,
        },
    ]

    result = await (
        catalog_suggestions.start_selected_products_proposal_workflow(
            message="Prepare suggestions for this product",
            conversation_id=CONVERSATION_ID,
            source_task={"_id": SOURCE_TASK_ID},
            candidates=candidates,
            create_task_fn=callbacks["create_task_fn"],
            update_task_fn=callbacks["update_task_fn"],
            save_message_fn=callbacks["save_message_fn"],
            supersede_fn=callbacks["supersede_fn"],
        )
    )

    assert result["plan"]["selected_product_ids"] == [
        "gid://shopify/Product/301"
    ]

    assert result["plan"]["product_limit"] == 1

    assert result["result"]["requested_limit"] == 1

    assert result["result"]["description_candidates"] == candidates

    assert result["result"]["research_started"] is False
    assert result["result"]["shopify_updated"] is False

    assert callbacks["created_tasks"][0]["plan"] == (
        result["plan"]
    )
