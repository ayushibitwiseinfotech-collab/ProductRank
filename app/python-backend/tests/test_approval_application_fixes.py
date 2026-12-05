"""
Comprehensive tests for Shopify Proposal Approval & Application Fixes.

Covers the 12 requirements:
1. Approve SEO proposal
2. Approve description proposal
3. Approve tags proposal
4. Approve all-issues proposal
5. Approve a proposal without task_id when safely resolvable
6. Approve the second or later proposal in a task
7. Reject proposal without Shopify mutation
8. Wrong store or product rejection
9. Duplicate approval prevention (idempotency)
10. Shopify mutation failure
11. Shopify read-back verification failure
12. Successful approval response
"""

from copy import deepcopy
from unittest.mock import AsyncMock, Mock
import pytest
from bson import ObjectId

from app.agent import service
from app.agent.confirmation import confirm_merchant_task


STORE = "ayusplash.myshopify.com"
OTHER_STORE = "other-merchant-store.myshopify.com"
APP_ID = "app_fe133542b00d41e29b5eec11f64e75db"
PRODUCT_ID = "gid://shopify/Product/15392971030633"


@pytest.fixture(autouse=True)
def mock_active_shopify_connection(monkeypatch):
    """Provide granted scopes without requiring a live MongoDB connection."""
    monkeypatch.setattr(
        "app.agent.proposals.executor.get_shopify_connection",
        lambda application_id, shop_domain: {
            "application_id": application_id,
            "shop_domain": shop_domain,
            "scopes": ["write_products", "write_files"],
        },
    )



class MockProposalCollection:
    """In-memory collection for proposals supporting find_one and update_one."""

    def __init__(self, proposals=None):
        self.proposals = {}
        if proposals:
            for p in proposals:
                self.proposals[str(p["_id"])] = deepcopy(p)

    def find_one(self, query):
        for p in self.proposals.values():
            match = True
            for k, v in query.items():
                if k == "_id" and isinstance(v, ObjectId):
                    if str(p.get("_id")) != str(v):
                        match = False
                        break
                elif k == "$or" and isinstance(v, list):
                    or_matched = False
                    for cond in v:
                        cond_matched = True
                        for ck, cv in cond.items():
                            if p.get(ck) != cv:
                                cond_matched = False
                                break
                        if cond_matched:
                            or_matched = True
                            break
                    if not or_matched:
                        match = False
                        break
                elif p.get(k) != v:
                    match = False
                    break
            if match:
                return deepcopy(p)
        return None

    def update_one(self, query, update):
        target = None
        for pid, p in self.proposals.items():
            match = True
            for k, v in query.items():
                if k == "_id" and isinstance(v, ObjectId):
                    if str(p.get("_id")) != str(v):
                        match = False
                        break
                elif p.get(k) != v:
                    match = False
                    break
            if match:
                target = p
                break

        if not target:
            return Mock(modified_count=0)

        for k, v in update.get("$set", {}).items():
            target[k] = v
        for k in update.get("$unset", {}):
            target.pop(k, None)

        return Mock(modified_count=1)


def make_product_data(
    title="Jade Plant - Small",
    description="<p>Original Jade Plant description</p>",
    tags=None,
    seo=None,
):
    return {
        "id": PRODUCT_ID,
        "title": title,
        "descriptionHtml": description,
        "productType": "Succulent",
        "tags": tags or ["Indoor", "Succulent"],
        "seo": seo or {
            "title": "Jade Plant - Small | GreenRoot Nursery",
            "description": "Original SEO description for Jade Plant.",
        },
        "variants": [
            {
                "id": "gid://shopify/ProductVariant/1111",
                "sku": "JADE-SM-001",
                "price": "14.99",
                "barcode": "987654321",
                "inventoryQuantity": 25,
            }
        ],
    }


# -----------------------------------------------------------------------------
# 1. Approve SEO Proposal
# -----------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_approve_seo_proposal(monkeypatch):
    proposal_id = str(ObjectId())
    original_product = make_product_data()
    updated_product = deepcopy(original_product)
    updated_product["seo"] = {
        "title": "Jade Plant - Small | Premium Succulent",
        "description": "Thriving, low-maintenance Jade Plant in nursery pot.",
    }

    proposal = {
        "_id": ObjectId(proposal_id),
        "store": STORE,
        "application_id": APP_ID,
        "product_id": PRODUCT_ID,
        "product_title": "Jade Plant - Small",
        "approval_status": "pending",
        "current_values": {
            "seo": original_product["seo"],
        },
        "proposed_updates": {
            "seo": updated_product["seo"],
        },
    }

    collection = MockProposalCollection([proposal])
    shopify = Mock()
    shopify.normalize_product_id = Mock(side_effect=lambda x: x)
    shopify.get_product_by_id = AsyncMock(side_effect=[original_product, updated_product])
    shopify.update_product_fields = AsyncMock(
        return_value={"product": updated_product, "user_errors": [], "graphql_errors": []}
    )

    monkeypatch.setattr(service, "proposal_collection", collection)
    monkeypatch.setattr(service, "shopify_client", shopify)
    monkeypatch.setattr(service, "run_product_audit", AsyncMock(return_value={"status": "completed"}))

    result = await service.approve_description_proposal(proposal_id)

    assert result["approval_status"] == "approved"
    assert result["verified"] is True
    # Verify mutation sent ONLY seo
    shopify.update_product_fields.assert_awaited_once_with(
        product_id=PRODUCT_ID,
        updates={"seo": updated_product["seo"]},
        return_response=True,
    )
    # Check that price/inventory are NOT touched
    called_updates = shopify.update_product_fields.await_args.kwargs["updates"]
    assert "price" not in called_updates
    assert "variants" not in called_updates
    assert "inventoryQuantity" not in called_updates


# -----------------------------------------------------------------------------
# 2. Approve Description Proposal
# -----------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_approve_description_proposal(monkeypatch):
    proposal_id = str(ObjectId())
    original_product = make_product_data()
    updated_product = deepcopy(original_product)
    updated_product["descriptionHtml"] = "<p>Enhanced Jade Plant description with care tips.</p>"

    proposal = {
        "_id": ObjectId(proposal_id),
        "store": STORE,
        "application_id": APP_ID,
        "product_id": PRODUCT_ID,
        "approval_status": "pending",
        "current_values": {
            "descriptionHtml": original_product["descriptionHtml"],
        },
        "proposed_updates": {
            "descriptionHtml": updated_product["descriptionHtml"],
        },
    }

    collection = MockProposalCollection([proposal])
    shopify = Mock()
    shopify.normalize_product_id = Mock(side_effect=lambda x: x)
    shopify.get_product_by_id = AsyncMock(side_effect=[original_product, updated_product])
    shopify.update_product_fields = AsyncMock(
        return_value={"product": updated_product, "user_errors": [], "graphql_errors": []}
    )

    monkeypatch.setattr(service, "proposal_collection", collection)
    monkeypatch.setattr(service, "shopify_client", shopify)
    monkeypatch.setattr(service, "run_product_audit", AsyncMock(return_value={"status": "completed"}))

    result = await service.approve_description_proposal(proposal_id)

    assert result["approval_status"] == "approved"
    assert result["verified"] is True
    shopify.update_product_fields.assert_awaited_once_with(
        product_id=PRODUCT_ID,
        updates={"descriptionHtml": updated_product["descriptionHtml"]},
        return_response=True,
    )


# -----------------------------------------------------------------------------
# 3. Approve Tags Proposal
# -----------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_approve_tags_proposal(monkeypatch):
    proposal_id = str(ObjectId())
    original_product = make_product_data()
    updated_product = deepcopy(original_product)
    updated_product["tags"] = ["Indoor", "Succulent", "Air Purifying", "Easy Care"]

    proposal = {
        "_id": ObjectId(proposal_id),
        "store": STORE,
        "application_id": APP_ID,
        "product_id": PRODUCT_ID,
        "approval_status": "pending",
        "current_values": {
            "tags": original_product["tags"],
        },
        "proposed_updates": {
            "tags": updated_product["tags"],
        },
    }

    collection = MockProposalCollection([proposal])
    shopify = Mock()
    shopify.normalize_product_id = Mock(side_effect=lambda x: x)
    shopify.get_product_by_id = AsyncMock(side_effect=[original_product, updated_product])
    shopify.update_product_fields = AsyncMock(
        return_value={"product": updated_product, "user_errors": [], "graphql_errors": []}
    )

    monkeypatch.setattr(service, "proposal_collection", collection)
    monkeypatch.setattr(service, "shopify_client", shopify)
    monkeypatch.setattr(service, "run_product_audit", AsyncMock(return_value={"status": "completed"}))

    result = await service.approve_description_proposal(proposal_id)

    assert result["approval_status"] == "approved"
    assert result["verified"] is True
    shopify.update_product_fields.assert_awaited_once_with(
        product_id=PRODUCT_ID,
        updates={"tags": updated_product["tags"]},
        return_response=True,
    )


# -----------------------------------------------------------------------------
# 4. Approve All-Issues Proposal
# -----------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_approve_all_issues_proposal(monkeypatch):
    proposal_id = str(ObjectId())
    original_product = make_product_data()
    updated_product = deepcopy(original_product)
    updated_product["descriptionHtml"] = "<p>Complete care guide for Jade Plant.</p>"
    updated_product["tags"] = ["Indoor", "Succulent", "Beginner Friendly"]
    updated_product["seo"] = {
        "title": "Jade Plant - Complete Care | GreenRoot",
        "description": "Buy healthy Jade Plant with expert care tips.",
    }

    proposal = {
        "_id": ObjectId(proposal_id),
        "store": STORE,
        "application_id": APP_ID,
        "product_id": PRODUCT_ID,
        "approval_status": "pending",
        "current_values": {
            "descriptionHtml": original_product["descriptionHtml"],
            "tags": original_product["tags"],
            "seo": original_product["seo"],
        },
        "proposed_updates": {
            "descriptionHtml": updated_product["descriptionHtml"],
            "tags": updated_product["tags"],
            "seo": updated_product["seo"],
        },
    }

    collection = MockProposalCollection([proposal])
    shopify = Mock()
    shopify.normalize_product_id = Mock(side_effect=lambda x: x)
    shopify.get_product_by_id = AsyncMock(side_effect=[original_product, updated_product])
    shopify.update_product_fields = AsyncMock(
        return_value={"product": updated_product, "user_errors": [], "graphql_errors": []}
    )

    monkeypatch.setattr(service, "proposal_collection", collection)
    monkeypatch.setattr(service, "shopify_client", shopify)
    monkeypatch.setattr(service, "run_product_audit", AsyncMock(return_value={"status": "completed"}))

    result = await service.approve_description_proposal(proposal_id)

    assert result["approval_status"] == "approved"
    assert result["verified"] is True
    updates_sent = shopify.update_product_fields.await_args.kwargs["updates"]
    assert "descriptionHtml" in updates_sent
    assert "tags" in updates_sent
    assert "seo" in updates_sent
    assert "price" not in updates_sent
    assert "sku" not in updates_sent
    assert "inventoryQuantity" not in updates_sent


# -----------------------------------------------------------------------------
# 5. Approve Proposal Without task_id When Safely Resolvable
# -----------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_approve_proposal_without_task_id(monkeypatch):
    proposal_id = str(ObjectId())
    prop_doc = {
        "_id": ObjectId(proposal_id),
        "store": STORE,
        "application_id": APP_ID,
        "product_id": PRODUCT_ID,
        "product_title": "Jade Plant - Small",
        "approval_status": "pending",
        "conversation_id": "conv-direct-123",
        "current_values": {"tags": ["Indoor"]},
        "proposed_updates": {"tags": ["Indoor", "Succulent"]},
    }

    prop_coll = MockProposalCollection([prop_doc])
    task_coll = MockProposalCollection([])

    fake_db = {"description_proposals": prop_coll, "agent_tasks": task_coll}
    monkeypatch.setattr("app.db.mongodb.database", fake_db)
    monkeypatch.setattr("app.agent.confirmation.get_task", Mock(return_value=None))

    mock_approve = AsyncMock(
        return_value={
            "approval_status": "approved",
            "verified": True,
            "product_title": "Jade Plant - Small",
            "message": "Verified on live Shopify.",
        }
    )
    fake_shopify = Mock()
    monkeypatch.setattr("app.agent.confirmation.approve_description_proposal", mock_approve)

    # Call with task_id=None or empty
    result = await confirm_merchant_task(
        task_id=None,
        approved=True,
        application_id=APP_ID,
        shop_domain=STORE,
        shopify_client=fake_shopify,
        proposal_id=proposal_id,
    )

    assert result["status"] == "completed"
    assert result["result"]["shopify_updated"] is True
    assert result["result"]["proposal_id"] == proposal_id
    mock_approve.assert_awaited_once_with(
        proposal_id,
        shopify_client=fake_shopify,
        shop_domain=STORE,
        application_id=APP_ID,
    )


# -----------------------------------------------------------------------------
# 6. Approve Second or Later Proposal in a Task
# -----------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_approve_second_or_later_proposal_in_task(monkeypatch):
    prop_1_id = str(ObjectId())
    prop_2_id = str(ObjectId())
    task_id = str(ObjectId())

    # Task was previously completed after approving prop 1
    completed_task = {
        "_id": task_id,
        "conversation_id": "conv-multi-001",
        "store": STORE,
        "status": "completed",
        "plan": {"task_type": "improve_catalog"},
        "result": {
            "proposals": [
                {"proposal_id": prop_1_id, "status": "approved"},
                {"proposal_id": prop_2_id, "status": "pending"},
            ],
            "proposal_ids": [prop_1_id, prop_2_id],
        },
    }

    prop_2_doc = {
        "_id": ObjectId(prop_2_id),
        "task_id": task_id,
        "store": STORE,
        "application_id": APP_ID,
        "product_id": PRODUCT_ID,
        "product_title": "Red Rose Plant",
        "approval_status": "pending",
        "current_values": {"tags": ["Rose"]},
        "proposed_updates": {"tags": ["Rose", "Flowering Plant"]},
    }

    prop_coll = MockProposalCollection([prop_2_doc])
    task_coll = MockProposalCollection([completed_task])
    fake_db = {"description_proposals": prop_coll, "agent_tasks": task_coll}
    monkeypatch.setattr("app.db.mongodb.database", fake_db)
    monkeypatch.setattr("app.agent.confirmation.get_task", Mock(return_value=completed_task))

    mock_approve = AsyncMock(
        return_value={
            "approval_status": "approved",
            "verified": True,
            "product_title": "Red Rose Plant",
            "message": "Verified on live Shopify.",
        }
    )
    monkeypatch.setattr("app.agent.confirmation.approve_description_proposal", mock_approve)
    monkeypatch.setattr("app.repositories.workflow_state.update_task", Mock(return_value=completed_task))
    monkeypatch.setattr("app.agent.confirmation.transition_task", Mock(return_value=completed_task))

    # Approve prop_2 explicitly using proposal_id
    result = await confirm_merchant_task(
        task_id=task_id,
        approved=True,
        application_id=APP_ID,
        shop_domain=STORE,
        proposal_id=prop_2_id,
    )

    assert result["status"] == "completed"
    assert result["result"]["shopify_updated"] is True
    assert result["result"]["proposal_id"] == prop_2_id


# -----------------------------------------------------------------------------
# 7. Reject Proposal Without Shopify Mutation
# -----------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_reject_proposal_without_shopify_mutation(monkeypatch):
    proposal_id = str(ObjectId())
    prop_doc = {
        "_id": ObjectId(proposal_id),
        "store": STORE,
        "application_id": APP_ID,
        "product_id": PRODUCT_ID,
        "product_title": "Jade Plant - Small",
        "approval_status": "pending",
        "current_values": {"tags": ["Indoor"]},
        "proposed_updates": {"tags": ["Indoor", "Succulent"]},
    }

    prop_coll = MockProposalCollection([prop_doc])
    fake_db = {"description_proposals": prop_coll, "agent_tasks": MockProposalCollection([])}
    monkeypatch.setattr("app.db.mongodb.database", fake_db)
    monkeypatch.setattr("app.agent.confirmation.get_task", Mock(return_value=None))

    mock_reject = Mock(return_value={"approval_status": "rejected"})
    mock_shopify_mutation = AsyncMock()

    monkeypatch.setattr("app.agent.confirmation.reject_description_proposal_bound", mock_reject)
    monkeypatch.setattr(service, "shopify_client", Mock(update_product_fields=mock_shopify_mutation))

    result = await confirm_merchant_task(
        task_id=None,
        approved=False,
        application_id=APP_ID,
        shop_domain=STORE,
        proposal_id=proposal_id,
    )

    assert result["status"] == "declined"
    assert result["result"]["shopify_updated"] is False
    assert result["result"]["proposal_status"] == "declined"
    mock_reject.assert_called_once_with(
        proposal_id,
        shop_domain=STORE,
        application_id=APP_ID,
    )
    mock_shopify_mutation.assert_not_called()


# -----------------------------------------------------------------------------
# 8. Wrong Store or Product Rejection
# -----------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_wrong_store_or_product_rejection(monkeypatch):
    proposal_id = str(ObjectId())
    prop_doc = {
        "_id": ObjectId(proposal_id),
        "store": STORE,
        "application_id": APP_ID,
        "product_id": PRODUCT_ID,
        "approval_status": "pending",
        "current_values": {"tags": ["Indoor"]},
        "proposed_updates": {"tags": ["Indoor", "Succulent"]},
    }

    prop_coll = MockProposalCollection([prop_doc])
    fake_db = {"description_proposals": prop_coll, "agent_tasks": MockProposalCollection([])}
    monkeypatch.setattr("app.db.mongodb.database", fake_db)

    # Attempt to approve proposal with OTHER_STORE
    with pytest.raises(ValueError, match="Proposal does not belong to the active store."):
        await confirm_merchant_task(
            task_id=None,
            approved=True,
            application_id=APP_ID,
            shop_domain=OTHER_STORE,
            proposal_id=proposal_id,
        )


# -----------------------------------------------------------------------------
# 9. Duplicate Approval Prevention (Idempotency)
# -----------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_duplicate_approval_prevention_idempotency(monkeypatch):
    proposal_id = str(ObjectId())
    original_product = make_product_data()
    updated_product = deepcopy(original_product)
    updated_product["tags"] = ["Indoor", "Succulent"]

    proposal = {
        "_id": ObjectId(proposal_id),
        "store": STORE,
        "application_id": APP_ID,
        "product_id": PRODUCT_ID,
        "approval_status": "approved",
        "lifecycle_status": "verified",
        "verified_at": "2026-11-24T12:00:00Z",
        "approved_fields": ["tags"],
        "approved_product_id": PRODUCT_ID,
        "current_values": {"tags": ["Indoor"]},
        "proposed_updates": {"tags": ["Indoor", "Succulent"]},
    }

    collection = MockProposalCollection([proposal])
    shopify = Mock()
    shopify.normalize_product_id = Mock(side_effect=lambda x: x)
    shopify.get_product_by_id = AsyncMock(return_value=updated_product)
    shopify.update_product_fields = AsyncMock()

    monkeypatch.setattr(service, "proposal_collection", collection)
    monkeypatch.setattr(service, "shopify_client", shopify)

    result = await service.approve_description_proposal(proposal_id)

    assert result["approval_status"] == "approved"
    assert result["verified"] is True
    # Shopify mutation must NOT be called again
    shopify.update_product_fields.assert_not_called()


# -----------------------------------------------------------------------------
# 10. Shopify Mutation Failure Handling
# -----------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_shopify_mutation_failure(monkeypatch):
    proposal_id = str(ObjectId())
    original_product = make_product_data(tags=["Indoor"])

    proposal = {
        "_id": ObjectId(proposal_id),
        "store": STORE,
        "application_id": APP_ID,
        "product_id": PRODUCT_ID,
        "approval_status": "pending",
        "current_values": {"tags": ["Indoor"]},
        "proposed_updates": {"tags": ["Indoor", "Succulent"]},
    }

    collection = MockProposalCollection([proposal])
    shopify = Mock()
    shopify.normalize_product_id = Mock(side_effect=lambda x: x)
    shopify.get_product_by_id = AsyncMock(return_value=original_product)
    # Simulate Shopify mutation network or API exception
    shopify.update_product_fields = AsyncMock(side_effect=RuntimeError("Shopify mutation failed"))

    monkeypatch.setattr(service, "proposal_collection", collection)
    monkeypatch.setattr(service, "shopify_client", shopify)

    result = await service.approve_description_proposal(proposal_id)

    # When mutation fails, proposal must NOT be approved/verified
    assert result.get("verified") is not True
    assert result.get("approval_status") != "approved"


# -----------------------------------------------------------------------------
# 11. Shopify Read-Back Verification Failure
# -----------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_shopify_readback_verification_failure(monkeypatch):
    proposal_id = str(ObjectId())
    original_product = make_product_data(tags=["Indoor"])
    # Read-back returns product with original tags instead of proposed tags
    readback_product = deepcopy(original_product)

    proposal = {
        "_id": ObjectId(proposal_id),
        "store": STORE,
        "application_id": APP_ID,
        "product_id": PRODUCT_ID,
        "approval_status": "pending",
        "current_values": {"tags": ["Indoor"]},
        "proposed_updates": {"tags": ["Indoor", "Succulent", "Hardy"]},
    }

    collection = MockProposalCollection([proposal])
    shopify = Mock()
    shopify.normalize_product_id = Mock(side_effect=lambda x: x)
    shopify.get_product_by_id = AsyncMock(side_effect=[original_product, readback_product])
    shopify.update_product_fields = AsyncMock(
        return_value={"product": readback_product, "user_errors": [], "graphql_errors": []}
    )

    monkeypatch.setattr(service, "proposal_collection", collection)
    monkeypatch.setattr(service, "shopify_client", shopify)

    result = await service.approve_description_proposal(proposal_id)

    assert result["verified"] is False
    assert result["approval_status"] == "verification_failed"
    assert "verification failed" in result["message"].lower()

    saved = collection.proposals[proposal_id]
    assert saved.get("verification_result") == "mismatch"
    assert saved.get("approval_status") == "verification_failed"


# -----------------------------------------------------------------------------
# 12. Successful Approval Response Structure
# -----------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_successful_approval_response_structure(monkeypatch):
    proposal_id = str(ObjectId())
    prop_doc = {
        "_id": ObjectId(proposal_id),
        "store": STORE,
        "application_id": APP_ID,
        "product_id": PRODUCT_ID,
        "product_title": "Jade Plant - Small",
        "approval_status": "pending",
        "conversation_id": "conv-test-999",
        "current_values": {"seo": {"title": "Old SEO"}},
        "proposed_updates": {"seo": {"title": "New SEO"}},
    }

    prop_coll = MockProposalCollection([prop_doc])
    fake_db = {"description_proposals": prop_coll, "agent_tasks": MockProposalCollection([])}
    monkeypatch.setattr("app.db.mongodb.database", fake_db)
    monkeypatch.setattr("app.agent.confirmation.get_task", Mock(return_value=None))

    mock_approve = AsyncMock(
        return_value={
            "approval_status": "approved",
            "verified": True,
            "product_title": "Jade Plant - Small",
            "message": "Proposal successfully applied and verified on live Shopify.",
            "field_results": [{"field": "seo", "verified": True}],
        }
    )
    monkeypatch.setattr("app.agent.confirmation.approve_description_proposal", mock_approve)

    response = await confirm_merchant_task(
        task_id=None,
        approved=True,
        application_id=APP_ID,
        shop_domain=STORE,
        proposal_id=proposal_id,
    )

    assert response["status"] == "completed"
    assert response["conversation_id"] == "conv-test-999"
    result = response["result"]
    assert result["shopify_updated"] is True
    assert result["proposal_status"] == "approved"
    assert result["proposal_id"] == proposal_id
    assert "verified" in result["message"].lower()
    assert result["approval_result"]["verified"] is True
