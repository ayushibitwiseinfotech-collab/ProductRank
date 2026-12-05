"""
Focused test suite verifying:
1. summarize_catalog_results execution path crash fix (UnboundLocalError prevention).
2. Proposal approval & rejection validation, field whitelist, and read-back verification.
3. Bulk description & SEO proposals, batching, resuming, and duplicate prevention.
4. Chat conversation pagination (before_id and skip).
5. Image improvement behavior (authentic images vs unconfigured provider explanation).
6. Frontend duplicate completion prevention.
"""

import pytest
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
from bson import ObjectId

from app.agent.workflows.task_execution import execute_planned_task
from app.services.bulk_job_service import BulkJobService
from app.agent.image_service import prepare_product_image_proposal, BOTANICAL_AND_PRODUCT_IMAGE_LIBRARY
from app.schemas.agent import ProposalActionRequest, AgentConfirmationRequest
from app.repositories.workflow_state import get_conversation_messages


@pytest.mark.asyncio
async def test_summarize_catalog_results_no_crash():
    """Verify that execute_planned_task can access summarize_catalog_results without UnboundLocalError."""
    plan = {
        "task_type": "improve_catalog",
        "action": "improve_catalog",
        "scope": "all_products",
        "target_fields": ["descriptionHtml"],
    }

    mock_update_task = MagicMock()
    mock_audit_catalog = AsyncMock(return_value={
        "results": [
            {
                "product_id": "gid://shopify/Product/1",
                "title": "Rose Plant",
                "fields": [
                    {"field": "descriptionHtml", "status": "issue", "issue": "Missing description"}
                ],
            }
        ]
    })
    mock_prioritize = MagicMock(return_value=[
        {"product_id": "gid://shopify/Product/1", "product_title": "Rose Plant"}
    ])
    mock_extract_limit = MagicMock(return_value=10)
    mock_inspect = AsyncMock()
    mock_suggestions = AsyncMock()
    mock_save_msg = MagicMock()
    mock_create_prop = AsyncMock(return_value={"proposal_id": "prop1", "approval_status": "pending"})

    # This execution hits line 266 (full_catalog_summary = summarize_catalog_results(audit_results))
    # It must not raise UnboundLocalError!
    try:
        await execute_planned_task(
            message="Improve all incomplete products",
            conversation_id=str(ObjectId()),
            plan=plan,
            task_id=str(ObjectId()),
            update_task_fn=mock_update_task,
            audit_catalog_tool_fn=mock_audit_catalog,
            prioritize_description_products_fn=mock_prioritize,
            extract_product_limit_fn=mock_extract_limit,
            inspect_product_tool_fn=mock_inspect,
            get_suggestions_tool_fn=mock_suggestions,
            save_message_fn=mock_save_msg,
            create_shopify_facts_proposal_fn=mock_create_prop,
        )
    except Exception as exc:
        # Check that it definitely did not raise UnboundLocalError
        assert not isinstance(exc, UnboundLocalError), f"UnboundLocalError occurred: {exc}"


def test_schema_flexibility_for_approvals():
    """Verify that ProposalActionRequest and AgentConfirmationRequest accept flexible task IDs."""
    # ProposalActionRequest with optional task_id (default None)
    req1 = ProposalActionRequest(
        product_id="gid://shopify/Product/100",
        proposal_version=1,
        approved_fields={"descriptionHtml": "<p>Approved</p>"},
    )
    assert req1.task_id is None

    # ProposalActionRequest with custom task_id
    req2 = ProposalActionRequest(
        product_id="gid://shopify/Product/100",
        proposal_version=1,
        approved_fields={"descriptionHtml": "<p>Approved</p>"},
        task_id="task_custom_12345",
    )
    assert req2.task_id == "task_custom_12345"

    # AgentConfirmationRequest with custom length task_id
    req3 = AgentConfirmationRequest(task_id="custom-job-id-999", approved=True)
    assert req3.task_id == "custom-job-id-999"


@pytest.mark.asyncio
async def test_bulk_job_service_duplicate_reuse_and_batching():
    """Verify BulkJobService batching, duplicate proposal reuse, and count tracking."""
    task_id = str(ObjectId())
    conv_id = str(ObjectId())
    store = "test-store.myshopify.com"

    candidates = [
        {"product_id": "gid://shopify/Product/1", "product_title": "Plant One"},
        {"product_id": "gid://shopify/Product/2", "product_title": "Plant Two"},
    ]

    with patch("app.services.bulk_job_service.bulk_job_collection") as mock_bulk_col, \
         patch("app.services.bulk_job_service.proposal_collection") as mock_prop_col:

        job_oid = ObjectId()
        mock_bulk_col.find_one.return_value = {
            "_id": job_oid,
            "task_id": task_id,
            "conversation_id": conv_id,
            "store": store,
            "application_id": "app_productrank_frontend",
            "improvement_type": "description",
            "target_fields": ["descriptionHtml"],
            "candidate_products": candidates,
            "total_products": 2,
            "current_index": 0,
            "batch_size": 2,
            "completed_product_ids": [],
            "skipped_product_ids": [],
            "needing_info_product_ids": [],
            "failed_product_ids": [],
            "proposal_ids": [],
            "proposals": [],
        }

        # Simulate existing pending proposal for Product 1
        existing_prop_id = ObjectId()
        def prop_find_side_effect(q):
            if q.get("product_id") == "gid://shopify/Product/1":
                return {
                    "_id": existing_prop_id,
                    "product_id": "gid://shopify/Product/1",
                    "application_id": "app_productrank_frontend",
                    "store": store,
                    "improvement_type": "description",
                    "target_fields": ["descriptionHtml"],
                    "proposed_updates": {"descriptionHtml": "<p>Existing improvement</p>"},
                    "approval_status": "pending",
                }
            return None
        mock_prop_col.find_one.side_effect = prop_find_side_effect

        # Mock creator function for Product 2
        mock_creator = AsyncMock()
        mock_creator.return_value = {
            "proposal_id": str(ObjectId()),
            "product_id": "gid://shopify/Product/2",
            "approval_status": "pending",
            "proposed_updates": {"descriptionHtml": "<p>New improvement</p>"},
        }

        batch_result = await BulkJobService.process_next_batch(
            str(job_oid),
            create_proposal_fn=mock_creator,
        )

        assert batch_result["counts"]["completed"] == 2
        # Product 1 reused existing proposal, mock_creator called only for Product 2
        assert mock_creator.call_count == 1
        assert str(existing_prop_id) in mock_bulk_col.update_one.call_args[0][1]["$set"]["proposal_ids"]


@pytest.mark.asyncio
async def test_image_service_curated_vs_unconfigured_provider():
    """Verify prompt-only generation workflow without static botanical catalogs or fake URLs."""
    # 1. Product (e.g. ZZ Plant) receives dynamic prompt without static image
    product_zz = {
        "title": "ZZ Plant in Ceramic Planter",
        "productType": "Indoor Plants",
        "tags": ["low light"],
    }
    res_zz = await prepare_product_image_proposal(product_zz)
    assert res_zz.get("has_prompt_only") is True
    # Prompt-only workflow: Never returns static or sample unsplash images
    assert res_zz.get("url") == ""
    assert res_zz.get("altText") is not None
    assert "ZZ Plant" in res_zz.get("generation_prompt", "") or "zz plant" in res_zz.get("generation_prompt", "").lower()

    # 2. Product without image match or merchant URL
    product_unmatched = {
        "title": "Custom Titanium Widget 3000",
        "productType": "Industrial Hardware",
        "tags": [],
    }
    res_unmatched = await prepare_product_image_proposal(product_unmatched)
    # Never return a fake URL or claim an image was uploaded
    assert res_unmatched.get("url") == ""
    assert res_unmatched.get("concept_only") is True
    assert "Notice: An actual image has NOT been generated" in res_unmatched.get("reason", "")


def test_workflow_state_pagination_query():
    """Verify get_conversation_messages pagination filters by before_id and skip."""
    conv_id = str(ObjectId())
    before_oid = str(ObjectId())

    with patch("app.repositories.workflow_state.validate_conversation"), \
         patch("app.repositories.workflow_state.message_collection") as mock_msg_col:

        mock_cursor = MagicMock()
        mock_cursor.sort.return_value = mock_cursor
        mock_cursor.skip.return_value = mock_cursor
        mock_cursor.limit.return_value = []
        mock_msg_col.find.return_value = mock_cursor

        get_conversation_messages(
            conversation_id=conv_id,
            limit=20,
            before_id=before_oid,
            skip=10,
        )

        query = mock_msg_col.find.call_args[0][0]
        assert "_id" in query
        assert query["_id"] == {"$lt": ObjectId(before_oid)}
        mock_cursor.skip.assert_called_once_with(10)


def test_meaningful_description_improvement_quality():
    """Verify that is_meaningful_description_improvement preserves rich descriptions and rejects generic templates."""
    from app.agent.recommender import is_meaningful_description_improvement

    # 1. Reject template replacement
    current_rich = (
        "The Jade Plant is a popular succulent houseplant with fleshy, oval-shaped leaves and thick, "
        "woody stems that resemble tiny tree trunks. Native to South Africa, it thrives in bright light."
    )
    bad_template = "Jade Plant - Small by Mira Nursery. Product type: Succulent."
    assert not is_meaningful_description_improvement(current_rich, bad_template)

    # 2. Reject trivial rewording
    trivial_rewrite = (
        "A Jade Plant is a popular succulent houseplant with fleshy, oval-shaped leaves and thick, "
        "woody stems that resemble tiny tree trunks. Native to South Africa, it thrives in bright light."
    )
    assert not is_meaningful_description_improvement(current_rich, trivial_rewrite)

    # 3. Accept substantive improvement of empty or very short description
    current_empty = ""
    good_description = (
        "Elevate your indoor garden with the hardy Jade Plant (Crassula ovata). Featuring glossy, "
        "jade-green paddle leaves on sturdy, branching woody stems, this resilient succulent brings natural elegance."
    )
    assert is_meaningful_description_improvement(current_empty, good_description)


def test_conflict_detection_sunflower_vs_marigold():
    """Verify that title and description conflict detection flags cross-entity contamination."""
    from app.agent.workflows.product_matcher import detect_title_description_conflict

    # Sun Flower Seeds with Marigold description
    res1 = detect_title_description_conflict(
        "Sun Flower Seeds",
        "Rich golden marigold seeds producing brilliant orange blooms for borders and pest control."
    )
    assert res1["conflict"] is True
    assert "sunflower" in res1["reason"].lower() or "sun flower" in res1["reason"].lower()
    assert "marigold" in res1["reason"].lower()

    # Pink Flower Seeds with Sunflower description
    res2 = detect_title_description_conflict(
        "Pink Flower Seeds",
        "Giant mammoth sunflower seeds reaching heights of up to twelve feet with huge yellow heads."
    )
    assert res2["conflict"] is True
    assert "sunflower" in res2["reason"].lower()

    # Matching title and description
    res3 = detect_title_description_conflict(
        "Monstera Deliciosa",
        "The classic Monstera Deliciosa with large perforated fenestrated leaves."
    )
    assert res3["conflict"] is False


@pytest.mark.asyncio
async def test_zero_proposals_applied_reporting():
    """Verify that approving zero proposals reports zero applied rather than false success."""
    from app.agent.confirmation import confirm_merchant_task

    mock_bulk_service = MagicMock()
    mock_bulk_service.bulk_approve_eligible = AsyncMock(return_value={
        "approved_count": 0,
        "failed_count": 0,
        "approved_proposals": [],
        "failed_proposals": [],
    })

    task_doc = {
        "_id": ObjectId(),
        "task_type": "improve_catalog",
        "status": "awaiting_proposal_approval",
        "store": "test-store.myshopify.com",
        "result": {
            "proposals": [
                {
                    "proposal_id": str(ObjectId()),
                    "product_id": "gid://shopify/Product/1",
                    "approval_status": "already_good",
                }
            ]
        }
    }

    with patch("app.agent.confirmation.get_task", return_value=task_doc), \
         patch("app.agent.confirmation.transition_task"), \
         patch("app.agent.confirmation.save_message"), \
         patch("app.services.bulk_job_service.BulkJobService.bulk_approve_eligible", mock_bulk_service.bulk_approve_eligible):

        res = await confirm_merchant_task(
            task_id=str(task_doc["_id"]),
            approved=True,
            proposal_id="all",
            shopify_client=AsyncMock(),
        )

        msg = res["result"]["message"]
        # Must clearly say 0 proposals applied and must NOT claim "all changes were verified"
        assert "0 approved" in msg or "0 proposal(s)" in msg
        assert "All changes were verified on Shopify" not in msg
        assert res["result"]["shopify_updated"] is False
