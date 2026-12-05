from unittest.mock import patch
import pytest
from unittest.mock import AsyncMock, MagicMock

from app.agent.proposals.builder import create_shopify_facts_proposal


def make_product():
    return {
        "id": "gid://shopify/Product/12345",
        "title": "Sparkling Lime Cooler",
        "descriptionHtml": "<p>Existing description</p>",
        "productType": "Beverage",
        "tags": ["beverage", "lime"],
        "vendor": "AyuSplash",
        "seo": {
            "title": "Sparkling Lime Cooler",
            "description": "A refreshing lime drink.",
        },
        "featuredImage": {},
        "images": {"nodes": []},
        "variants": {"nodes": []},
        "totalInventory": 10,
    }


def make_tags_proposal(product):
    return {
        "product_id": product["id"],
        "product_title": product["title"],
        "improvement_type": "tags",
        "target_fields": ["tags"],
        "approval_status": "pending",
        "lifecycle_status": "pending",
        "current_values": {"tags": ["beverage", "lime"]},
        "proposed_updates": {
            "tags": ["beverage", "lime", "sparkling lime"]
        },
        "field_reasons": {"tags": "Relevant product tags."},
        "missing_information": [],
        "explanations": ["Tags-only proposal."],
    }


@pytest.mark.asyncio
async def test_pending_description_proposal_is_not_reused_for_tags_request():
    product = make_product()

    existing_description_proposal = {
        "_id": "old-description-proposal",
        "product_id": product["id"],
        "store": "ayusplash.myshopify.com",
        "improvement_type": "description",
        "approval_status": "pending",
        "target_fields": ["descriptionHtml"],
        "proposed_updates": {
            "descriptionHtml": "<p>Old description proposal</p>"
        },
    }

    collection = MagicMock()
    collection.find_one.return_value = existing_description_proposal
    collection.insert_one.return_value = MagicMock(
        inserted_id="new-tags-proposal"
    )

    async def fake_prepare(prod, **kwargs):
        return make_tags_proposal(prod)

    result = await create_shopify_facts_proposal(
        product["id"],
        shopify_client=AsyncMock(),
        proposal_collection=collection,
        settings=MagicMock(SHOPIFY_STORE_DOMAIN="ayusplash.myshopify.com"),
        prepare_description_proposal=fake_prepare,
        product_data=product,
        task_id="tags-task-001",
        improvement_type="tags",
        target_fields=["tags"],
        message="Improve tags for Sparkling Lime Cooler",
    )

    assert collection.insert_one.call_count == 1
    assert collection.update_one.call_count == 0
    assert result["proposal_id"] == "new-tags-proposal"
    assert result["target_fields"] == ["tags"]
    assert list(result["proposed_updates"]) == ["tags"]


@pytest.mark.asyncio
async def test_matching_pending_tags_proposal_can_be_reused():
    product = make_product()
    tags_proposal = make_tags_proposal(product)

    existing_tags_proposal = {
        "_id": "existing-tags-proposal",
        "product_id": product["id"],
        "store": "ayusplash.myshopify.com",
        "improvement_type": "tags",
        "approval_status": "pending",
        "target_fields": ["tags"],
        "proposed_updates": tags_proposal["proposed_updates"],
    }

    collection = MagicMock()
    collection.find_one.return_value = existing_tags_proposal

    async def fake_prepare(prod, **kwargs):
        return tags_proposal

    result = await create_shopify_facts_proposal(
        product["id"],
        shopify_client=AsyncMock(),
        proposal_collection=collection,
        settings=MagicMock(SHOPIFY_STORE_DOMAIN="ayusplash.myshopify.com"),
        prepare_description_proposal=fake_prepare,
        product_data=product,
        task_id="tags-task-002",
        improvement_type="tags",
        target_fields=["tags"],
        message="Improve tags for Sparkling Lime Cooler",
    )

    assert collection.insert_one.call_count == 0
    assert collection.update_one.call_count == 1
    assert result["proposal_id"] == "existing-tags-proposal"
    assert result["target_fields"] == ["tags"]
    assert list(result["proposed_updates"]) == ["tags"]

@pytest.mark.asyncio
async def test_proposal_from_another_application_is_not_reused():
    product = make_product()
    existing = {
        "_id": "other-app-proposal",
        "application_id": "another_application",
        "product_id": product["id"],
        "store": "ayusplash.myshopify.com",
        "improvement_type": "tags",
        "approval_status": "pending",
        "proposed_updates": {
            "tags": ["old", "tags"]
        },
    }

    collection = MagicMock()

    def find_for_application(query):
        if query.get("application_id") == "app_productrank_frontend":
            return None
        return existing

    collection.find_one.side_effect = find_for_application
    collection.insert_one.return_value = MagicMock(
        inserted_id="new-app-proposal"
    )

    async def fake_prepare(prod, **kwargs):
        return make_tags_proposal(prod)

    result = await create_shopify_facts_proposal(
        product["id"],
        shopify_client=AsyncMock(),
        proposal_collection=collection,
        settings=MagicMock(SHOPIFY_STORE_DOMAIN="ayusplash.myshopify.com"),
        prepare_description_proposal=fake_prepare,
        product_data=product,
        application_id="app_productrank_frontend",
        shop_domain="ayusplash.myshopify.com",
        improvement_type="tags",
        target_fields=["tags"],
    )

    assert collection.find_one.call_args[0][0]["application_id"] == "app_productrank_frontend"
    assert collection.insert_one.call_count == 1
    assert result["proposal_id"] == "new-app-proposal"


@pytest.mark.asyncio
async def test_stale_proposal_is_not_reactivated():
    product = make_product()

    stale_proposal = {
        "_id": "stale-tags-proposal",
        "application_id": "app_productrank_frontend",
        "product_id": product["id"],
        "store": "ayusplash.myshopify.com",
        "improvement_type": "tags",
        "approval_status": "stale",
        "proposed_updates": make_tags_proposal(product)["proposed_updates"],
    }

    collection = MagicMock()

    def find_only_pending(query):
        status = query.get("approval_status")
        if status == "pending":
            return None
        if isinstance(status, dict) and "stale" in status.get("$in", []):
            return stale_proposal
        return None

    collection.find_one.side_effect = find_only_pending
    collection.insert_one.return_value = MagicMock(
        inserted_id="fresh-tags-proposal"
    )

    async def fake_prepare(prod, **kwargs):
        return make_tags_proposal(prod)

    result = await create_shopify_facts_proposal(
        product["id"],
        shopify_client=AsyncMock(),
        proposal_collection=collection,
        settings=MagicMock(SHOPIFY_STORE_DOMAIN="ayusplash.myshopify.com"),
        prepare_description_proposal=fake_prepare,
        product_data=product,
        application_id="app_productrank_frontend",
        shop_domain="ayusplash.myshopify.com",
        improvement_type="tags",
        target_fields=["tags"],
    )

    assert collection.insert_one.call_count == 1
    assert result["proposal_id"] == "fresh-tags-proposal"
    assert collection.update_one.call_count == 0


@pytest.mark.asyncio
async def test_reused_pending_proposal_refreshes_comparison_data():
    product = make_product()
    fresh_proposal = make_tags_proposal(product)

    fresh_before_after = {
        "tags": {
            "before": ["beverage", "lime"],
            "after": ["beverage", "lime", "sparkling lime"],
        }
    }

    fresh_proposal["before_and_after"] = fresh_before_after

    existing = {
        "_id": "existing-tags-proposal",
        "application_id": "app_productrank_frontend",
        "product_id": product["id"],
        "store": "ayusplash.myshopify.com",
        "improvement_type": "tags",
        "approval_status": "pending",
        "proposed_updates": fresh_proposal["proposed_updates"],
        "before_and_after": {"tags": {"before": ["outdated"], "after": ["outdated"]}},
    }

    collection = MagicMock()
    collection.find_one.return_value = existing

    async def fake_prepare(prod, **kwargs):
        return fresh_proposal

    await create_shopify_facts_proposal(
        product["id"],
        shopify_client=AsyncMock(),
        proposal_collection=collection,
        settings=MagicMock(SHOPIFY_STORE_DOMAIN="ayusplash.myshopify.com"),
        prepare_description_proposal=fake_prepare,
        product_data=product,
        application_id="app_productrank_frontend",
        shop_domain="ayusplash.myshopify.com",
        improvement_type="tags",
        target_fields=["tags"],
    )

    saved_fields = collection.update_one.call_args[0][1]["$set"]

    assert saved_fields["before_and_after"] == fresh_before_after
    assert saved_fields["proposed_updates"] == fresh_proposal["proposed_updates"]


@pytest.mark.asyncio
async def test_bulk_job_does_not_reuse_proposal_from_another_application():
    """Verify BulkJobService filters duplicate lookups by application_id."""
    from bson import ObjectId
    from app.services.bulk_job_service import BulkJobService

    task_id = str(ObjectId())
    conv_id = str(ObjectId())
    store = "https://myshopify.com"
    pid = "gid://shopify/Product/101"

    other_app_proposal = {
        "_id": ObjectId(),
        "application_id": "another_application",
        "product_id": pid,
        "store": store,
        "improvement_type": "tags",
        "approval_status": "pending",
        "proposed_updates": {"tags": ["other-app-tag"]},
    }

    with patch("app.services.bulk_job_service.bulk_job_collection") as mock_bulk_col, \
         patch("app.services.bulk_job_service.proposal_collection") as mock_prop_col:

        job_oid = ObjectId()
        mock_bulk_col.find_one.return_value = {
            "_id": job_oid,
            "task_id": task_id,
            "conversation_id": conv_id,
            "application_id": "app_productrank_frontend",
            "store": store,
            "improvement_type": "tags",
            "target_fields": ["tags"],
            "candidate_products": [{"product_id": pid, "product_title": "Lime Soda"}],
            "total_products": 1,
            "current_index": 0,
            "batch_size": 1,
            "completed_product_ids": [],
            "skipped_product_ids": [],
            "needing_info_product_ids": [],
            "failed_product_ids": [],
            "proposal_ids": [],
            "proposals": [],
        }

        def find_for_app(query):
            if query.get("application_id") == "app_productrank_frontend":
                return None
            return other_app_proposal

        mock_prop_col.find_one.side_effect = find_for_app

        new_prop_id = str(ObjectId())
        mock_creator = AsyncMock(return_value={
            "proposal_id": new_prop_id,
            "product_id": pid,
            "improvement_type": "tags",
            "approval_status": "pending",
            "proposed_updates": {"tags": ["sparkling lime"]},
        })

        batch_result = await BulkJobService.process_next_batch(
            str(job_oid),
            create_proposal_fn=mock_creator,
        )

        assert mock_prop_col.find_one.call_args[0][0]["application_id"] == "app_productrank_frontend"
        assert mock_creator.call_count == 1
        assert batch_result["counts"]["completed"] == 1
        assert new_prop_id in mock_bulk_col.update_one.call_args[0][1]["$set"]["proposal_ids"]


@pytest.mark.asyncio
async def test_bulk_job_does_not_reuse_pending_proposal_with_different_field_scope():
    """Verify a tags-only bulk job does not adopt an existing description-only pending proposal."""
    from bson import ObjectId
    from app.services.bulk_job_service import BulkJobService

    task_id = str(ObjectId())
    conv_id = str(ObjectId())
    store = "https://myshopify.com"
    pid = "gid://shopify/Product/202"

    mismatched_scope_proposal = {
        "_id": ObjectId(),
        "application_id": "app_productrank_frontend",
        "product_id": pid,
        "store": store,
        "improvement_type": "tags",
        "approval_status": "pending",
        "proposed_updates": {"descriptionHtml": "<p>Unrelated description update</p>"},
    }

    with patch("app.services.bulk_job_service.bulk_job_collection") as mock_bulk_col, \
         patch("app.services.bulk_job_service.proposal_collection") as mock_prop_col:

        job_oid = ObjectId()
        mock_bulk_col.find_one.return_value = {
            "_id": job_oid,
            "task_id": task_id,
            "conversation_id": conv_id,
            "application_id": "app_productrank_frontend",
            "store": store,
            "improvement_type": "tags",
            "target_fields": ["tags"],
            "candidate_products": [{"product_id": pid, "product_title": "Sparkling Lime"}],
            "total_products": 1,
            "current_index": 0,
            "batch_size": 1,
            "completed_product_ids": [],
            "skipped_product_ids": [],
            "needing_info_product_ids": [],
            "failed_product_ids": [],
            "proposal_ids": [],
            "proposals": [],
        }

        mock_prop_col.find_one.return_value = mismatched_scope_proposal

        fresh_tags_id = str(ObjectId())
        mock_creator = AsyncMock(return_value={
            "proposal_id": fresh_tags_id,
            "product_id": pid,
            "improvement_type": "tags",
            "approval_status": "pending",
            "proposed_updates": {"tags": ["citrus", "sparkling"]},
        })

        batch_result = await BulkJobService.process_next_batch(
            str(job_oid),
            create_proposal_fn=mock_creator,
        )

        assert mock_creator.call_count == 1
        assert batch_result["counts"]["completed"] == 1
        saved_ids = mock_bulk_col.update_one.call_args[0][1]["$set"]["proposal_ids"]
        assert fresh_tags_id in saved_ids
        assert str(mismatched_scope_proposal["_id"]) not in saved_ids
