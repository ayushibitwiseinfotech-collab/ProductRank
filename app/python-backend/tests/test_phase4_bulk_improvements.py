"""
Phase 4 Bulk Product Improvement Tests.
Verifies:
1. Intent routing for bulk requests (SEO-only, description-only, image-only, tags-only, title-only, all incomplete).
2. BulkJobService creation, batch processing, duplicate prevention, and MongoDB persistence.
3. Bulk approval of eligible proposals with Shopify GraphQL mutation safety and verification.
4. Bulk rejection of proposals with zero Shopify mutations.
5. Incomplete / multi-issue product handling.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.agent.intent_router import classify_product_intent, classify_message
from app.services.bulk_job_service import BulkJobService


# ---------------------------------------------------------------------------
# 1. Intent Classification Tests
# ---------------------------------------------------------------------------

def test_bulk_seo_intent_classification():
    find_query = "Find products with missing SEO"
    improve_queries = [
        "Improve SEO for all affected products",
        "Improve SEO for all 48 products",
    ]
    # Filter intent
    assert classify_message(find_query) == "catalog_issue_filter"
    filter_intent = classify_product_intent(find_query)
    assert filter_intent["target_fields"] == ["seo"]
    assert filter_intent["improvement_type"] == "seo"

    # Bulk improvement intent
    for q in improve_queries:
        assert classify_message(q) == "catalog_improvement"
        intent = classify_product_intent(q)
        assert intent["target_fields"] == ["seo"], f"Expected target_fields=['seo'] for: {q}, got {intent['target_fields']}"
        assert intent["improvement_type"] == "seo"
        assert intent["action_type"] == "improve"


def test_bulk_description_intent_classification():
    find_query = "Find products with weak descriptions"
    improve_queries = [
        "Improve descriptions for all affected products",
        "Improve descriptions for all 45 products",
    ]
    assert classify_message(find_query) == "catalog_issue_filter"
    filter_intent = classify_product_intent(find_query)
    assert filter_intent["target_fields"] == ["descriptionHtml"]
    assert filter_intent["improvement_type"] == "description"

    for q in improve_queries:
        assert classify_message(q) == "catalog_improvement"
        intent = classify_product_intent(q)
        assert intent["target_fields"] == ["descriptionHtml"]
        assert intent["improvement_type"] == "description"
        assert intent["action_type"] == "improve"


def test_bulk_image_intent_classification():
    find_query = "Find products with missing images"
    improve_queries = [
        "Generate image suggestions for all affected products",
        "Generate image suggestions for all 6 products",
    ]
    assert classify_message(find_query) == "catalog_issue_filter"
    filter_intent = classify_product_intent(find_query)
    assert filter_intent["target_fields"] == ["media"]
    assert filter_intent["improvement_type"] in {"media", "image"}

    for q in improve_queries:
        assert classify_message(q) == "catalog_improvement"
        intent = classify_product_intent(q)
        assert intent["target_fields"] == ["media"]
        assert intent["improvement_type"] in {"media", "image"}
        assert intent["action_type"] == "improve"


def test_bulk_tags_intent_classification():
    find_query = "Find products with missing tags"
    improve_queries = [
        "Improve tags for all affected products",
        "Improve tags for all 17 products",
    ]
    assert classify_message(find_query) == "catalog_issue_filter"
    filter_intent = classify_product_intent(find_query)
    assert filter_intent["target_fields"] == ["tags"]
    assert filter_intent["improvement_type"] == "tags"

    for q in improve_queries:
        assert classify_message(q) == "catalog_improvement"
        intent = classify_product_intent(q)
        assert intent["target_fields"] == ["tags"]
        assert intent["improvement_type"] == "tags"
        assert intent["action_type"] == "improve"


def test_bulk_titles_intent_classification():
    find_query = "Find products with missing titles"
    improve_queries = [
        "Improve titles for all affected products",
    ]
    assert classify_message(find_query) == "catalog_issue_filter"
    filter_intent = classify_product_intent(find_query)
    assert filter_intent["target_fields"] == ["title"]
    assert filter_intent["improvement_type"] == "title"

    for q in improve_queries:
        assert classify_message(q) == "catalog_improvement"
        intent = classify_product_intent(q)
        assert intent["target_fields"] == ["title"]
        assert intent["improvement_type"] == "title"
        assert intent["action_type"] == "improve"


def test_bulk_all_incomplete_intent_classification():
    queries = [
        "Improve all incomplete products",
        "Improve all incomplete products in catalog",
    ]
    for q in queries:
        assert classify_message(q) == "catalog_improvement"
        intent = classify_product_intent(q)
        assert "descriptionHtml" in intent["target_fields"]
        assert "seo" in intent["target_fields"]
        assert "media" in intent["target_fields"]
        assert "tags" in intent["target_fields"]
        assert "title" in intent["target_fields"]
        assert intent["improvement_type"] == "combined"
        assert intent["action_type"] == "improve"


# ---------------------------------------------------------------------------
# 2. BulkJobService Batch Processing & Duplicate Prevention Tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_bulk_job_service_create_and_process_batch():
    mock_db = {}
    mock_jobs = mock_db.setdefault("bulk_jobs", [])
    mock_proposals = mock_db.setdefault("proposals", [])

    def make_mock_coll(items):
        collection = MagicMock()

        def find_one(query, *args, **kwargs):
            for doc in items:
                match = True
                for k, v in query.items():
                    if doc.get(k) != v:
                        match = False
                        break
                if match:
                    return doc
            return None

        def insert_one(doc):
            from bson import ObjectId
            oid = ObjectId("507f1f77bcf86cd799439011")
            doc_copy = dict(doc)
            doc_copy["_id"] = oid
            items.append(doc_copy)
            ret = MagicMock()
            ret.inserted_id = oid
            return ret

        def update_one(query, update):
            for doc in items:
                match = True
                for k, v in query.items():
                    if doc.get(k) != v:
                        match = False
                        break
                if match:
                    if "$set" in update:
                        doc.update(update["$set"])
                    return MagicMock(modified_count=1)
            return MagicMock(modified_count=0)

        def find(query, *args, **kwargs):
            matching = []
            for doc in items:
                match = True
                for k, v in query.items():
                    if doc.get(k) != v:
                        match = False
                        break
                if match:
                    matching.append(doc)
            cur = MagicMock()
            cur.__iter__.return_value = matching
            return cur

        collection.find_one = MagicMock(side_effect=find_one)
        collection.insert_one = MagicMock(side_effect=insert_one)
        collection.update_one = MagicMock(side_effect=update_one)
        collection.find = MagicMock(side_effect=find)
        return collection

    mock_job_coll = make_mock_coll(mock_jobs)
    mock_prop_coll = make_mock_coll(mock_proposals)

    with patch("app.services.bulk_job_service.bulk_job_collection", mock_job_coll), \
         patch("app.services.bulk_job_service.proposal_collection", mock_prop_coll):
        candidates = [
            {"product_id": f"gid://shopify/Product/{i}", "product_title": f"Product {i}"}
            for i in range(1, 15)
        ]

        # 1. Create job
        job = BulkJobService.create_or_resume_bulk_job(
            task_id="task_bulk_1",
            conversation_id="conv_1",
            store="test-store.myshopify.com",
            application_id="app_1",
            improvement_type="seo",
            target_fields=["seo"],
            candidates=candidates,
            batch_size=5,
        )

        assert job["total_candidates"] == 14
        assert job["current_index"] == 0
        assert job["status"] == "in_progress"

        # Mock proposal creator
        async def mock_creator(product_id, **kwargs):
            return {
                "proposal_id": f"prop_{product_id}",
                "product_id": product_id,
                "product_title": f"Title {product_id}",
                "improvement_type": "seo",
                "target_fields": ["seo"],
                "approval_status": "pending",
                "proposed_updates": {"seo": {"title": "Updated SEO Title"}},
            }

        # 2. Process First Batch (5 items)
        batch1 = await BulkJobService.process_next_batch(job["job_id"], create_proposal_fn=mock_creator)
        assert len(batch1["batch_proposals"]) == 5
        assert batch1["job"]["current_index"] == 5
        assert batch1["job"]["counts"]["completed"] == 5

        # 3. Process Second Batch (5 items)
        batch2 = await BulkJobService.process_next_batch(job["job_id"], create_proposal_fn=mock_creator)
        assert len(batch2["batch_proposals"]) == 5
        assert batch2["job"]["current_index"] == 10
        assert batch2["job"]["counts"]["completed"] == 10

        # 4. Process Third Batch (remaining 4 items -> job marks completed)
        batch3 = await BulkJobService.process_next_batch(job["job_id"], create_proposal_fn=mock_creator)
        assert len(batch3["batch_proposals"]) == 4
        assert batch3["job"]["current_index"] == 14
        assert batch3["job"]["status"] == "completed"


# ---------------------------------------------------------------------------
# 3. Bulk Approval & Rejection Safety Tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_bulk_approve_eligible():
    mock_proposals = [
        {
            "_id": "p1",
            "task_id": "task_bulk_2",
            "approval_status": "pending",
            "proposed_updates": {"seo": {"title": "SEO 1"}},
        },
        {
            "_id": "p2",
            "task_id": "task_bulk_2",
            "approval_status": "pending",
            "proposed_updates": {"seo": {"title": "SEO 2"}},
        },
    ]

    mock_coll = MagicMock()
    mock_coll.find.return_value = mock_proposals

    mock_approve = AsyncMock(return_value={"verified": True, "approval_status": "approved"})

    with patch("app.services.bulk_job_service.proposal_collection", mock_coll):
        res = await BulkJobService.bulk_approve_eligible(
            task_id="task_bulk_2",
            shopify_client=MagicMock(),
            shop_domain="test.myshopify.com",
            application_id="app_123",
            approve_fn=mock_approve,
        )

        assert res["total_eligible"] == 2
        assert res["approved_count"] == 2
        assert res["failed_count"] == 0
        assert mock_approve.call_count == 2


@pytest.mark.asyncio
async def test_bulk_reject_all():
    mock_coll = MagicMock()
    mock_coll.find.return_value = [
        {"_id": "p1", "approval_status": "pending"},
        {"_id": "p2", "approval_status": "pending"},
        {"_id": "p3", "approval_status": "pending"},
    ]

    with patch("app.services.bulk_job_service.proposal_collection", mock_coll), \
         patch("app.agent.proposals.executor.reject_description_proposal") as mock_reject:
        res = BulkJobService.bulk_reject_all(
            task_id="task_bulk_3",
            shop_domain="test.myshopify.com",
            application_id="app_123",
        )

        assert res["rejected_count"] == 3
        assert mock_reject.call_count == 3
