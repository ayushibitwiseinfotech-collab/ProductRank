
from copy import deepcopy
from unittest.mock import AsyncMock, Mock

import pytest
from bson import ObjectId

from app.agent import service


class FakeProposalCollection:
    """Small in-memory MongoDB replacement for isolated tests."""

    def __init__(self, proposal):
        self.proposal = deepcopy(proposal)

    def find_one(self, query):
        if not self.proposal:
            return None

        for key, value in query.items():
            if self.proposal.get(key) != value:
                return None

        return deepcopy(self.proposal)

    def update_one(self, query, update):
        if not self.proposal:
            return Mock(modified_count=0)

        for key, value in query.items():
            if self.proposal.get(key) != value:
                return Mock(modified_count=0)

        before = deepcopy(self.proposal)

        for key, value in update.get("$set", {}).items():
            self.proposal[key] = value

        for key in update.get("$unset", {}):
            self.proposal.pop(key, None)

        changed = before != self.proposal

        return Mock(
            modified_count=1 if changed else 0
        )


STORE = "ayusplash.myshopify.com"

PRODUCT_ID = (
    "gid://shopify/Product/15394536095849"
)

PROPOSAL_ID = str(ObjectId())


def make_product():
    """Return a fake Shopify product."""

    return {
        "id": PRODUCT_ID,
        "title": "Patio Pink Rose Plant",
        "descriptionHtml": "<p>Original description</p>",
        "productType": "Plant",
        "tags": ["Rose"],
        "seo": {
            "title": "Original SEO title",
            "description": "Original SEO description",
        },
        "variants": [
            {
                "id": "gid://shopify/ProductVariant/111",
                "sku": "ROSE-001",
                "price": "10.00",
                "barcode": "123456789",
                "inventoryQuantity": 5,
            }
        ],
    }


def make_proposal():
    """Return a fake pending product proposal."""

    return {
        "_id": ObjectId(PROPOSAL_ID),
        "store": STORE,
        "product_id": PRODUCT_ID,
        "approval_status": "pending",
        "current_values": {
            "descriptionHtml": "<p>Original description</p>",
        },
        "proposed_updates": {
            "descriptionHtml": (
                "<p>Improved rose plant description</p>"
            ),
        },
    }


@pytest.fixture
def setup_workflow(monkeypatch):
    """Prepare isolated proposal and Shopify mocks."""

    proposal = make_proposal()
    collection = FakeProposalCollection(proposal)

    shopify = Mock()
    shopify.shop_domain = STORE

    # Keep the product ID unchanged in these tests.
    shopify.normalize_product_id = Mock(
        side_effect=lambda product_id: product_id
    )

    # Mock Shopify product retrieval.
    shopify.get_product_by_id = AsyncMock()

    # Mock Shopify product mutation.
    shopify.update_product_fields = AsyncMock(
        return_value={
            "product": make_product(),
            "response": {},
            "user_errors": [],
            "graphql_errors": [],
        }
    )

    # Replace the production proposal collection.
    monkeypatch.setattr(
        service,
        "proposal_collection",
        collection,
    )

    # Replace the production Shopify client.
    monkeypatch.setattr(
        service,
        "shopify_client",
        shopify,
    )
    # Isolate executor scope validation from the real MongoDB.
    monkeypatch.setattr(
        "app.agent.proposals.executor.get_shopify_connection",
        lambda application_id, shop_domain: (
            {"scopes": ["write_products"]}
            if shop_domain == STORE
            else None
        ),
    )

    # Prevent the post-update catalog refresh from accessing
    # a real Shopify catalog during these isolated tests.
    monkeypatch.setattr(
        service,
        "run_product_audit",
        AsyncMock(
            return_value={
                "status": "completed",
            }
        ),
    )

    return collection, shopify


@pytest.mark.asyncio
async def test_approved_update_is_verified(setup_workflow):
    """An approved update must be confirmed by Shopify read-back."""

    collection, shopify = setup_workflow

    original_product = make_product()

    updated_product = make_product()
    updated_product["descriptionHtml"] = (
        "<p>Improved rose plant description</p>"
    )

    shopify.get_product_by_id.side_effect = [
        original_product,
        updated_product,
    ]

    result = await service.approve_description_proposal(
        PROPOSAL_ID
    )

    assert result["approval_status"] == "approved"
    assert result["verified"] is True

    shopify.update_product_fields.assert_awaited_once_with(
        product_id=PRODUCT_ID,
        updates={
            "descriptionHtml": (
                "<p>Improved rose plant description</p>"
            )
        },
        return_response=True,
    )

    assert shopify.get_product_by_id.await_count == 2

    assert (
        collection.proposal["approval_status"]
        == "approved"
    )

    assert (
        collection.proposal["verification_result"]
        == "matched"
    )


@pytest.mark.asyncio
async def test_only_proposed_fields_are_sent_to_shopify(
    setup_workflow,
):
    """Only fields included in the proposal may be updated."""

    _, shopify = setup_workflow

    original_product = make_product()

    updated_product = make_product()
    updated_product["descriptionHtml"] = (
        "<p>Improved rose plant description</p>"
    )

    shopify.get_product_by_id.side_effect = [
        original_product,
        updated_product,
    ]

    await service.approve_description_proposal(
        PROPOSAL_ID
    )

    sent_updates = (
        shopify.update_product_fields
        .await_args.kwargs["updates"]
    )

    assert set(sent_updates.keys()) == {
        "descriptionHtml"
    }

    # Protected fields must never be included.
    assert "price" not in sent_updates
    assert "sku" not in sent_updates
    assert "barcode" not in sent_updates
    assert "inventory" not in sent_updates
    assert "variants" not in sent_updates


@pytest.mark.asyncio
async def test_stale_proposal_does_not_update_shopify(
    setup_workflow,
):
    """A proposal must not overwrite newer merchant changes."""

    collection, shopify = setup_workflow

    changed_product = make_product()

    changed_product["descriptionHtml"] = (
        "<p>Merchant changed this description</p>"
    )

    shopify.get_product_by_id.return_value = changed_product

    with pytest.raises(
        ValueError,
        match="changed after proposal",
    ):
        await service.approve_description_proposal(
            PROPOSAL_ID
        )

    assert (
        collection.proposal["approval_status"]
        == "stale"
    )

    shopify.update_product_fields.assert_not_awaited()


@pytest.mark.asyncio
async def test_missing_proposal_does_not_update_shopify(
    setup_workflow,
):
    """A missing proposal must not trigger Shopify operations."""

    collection, shopify = setup_workflow

    collection.proposal = None

    with pytest.raises(
        ValueError,
        match="Proposal not found",
    ):
        await service.approve_description_proposal(
            PROPOSAL_ID
        )

    shopify.update_product_fields.assert_not_awaited()
    shopify.get_product_by_id.assert_not_awaited()


@pytest.mark.asyncio
async def test_already_processed_proposal_cannot_be_approved(
    setup_workflow,
):
    """A rejected proposal cannot be approved later."""

    collection, shopify = setup_workflow

    collection.proposal["approval_status"] = "rejected"

    with pytest.raises(
        ValueError,
        match="cannot be approved",
    ):
        await service.approve_description_proposal(
            PROPOSAL_ID
        )

    shopify.update_product_fields.assert_not_awaited()


@pytest.mark.asyncio
async def test_mutation_failure_is_not_automatically_retried(
    setup_workflow,
):
    """
    A Shopify mutation failure must not be retried automatically.

    The implementation performs a read-only verification attempt
    to determine whether Shopify applied the update.
    """

    collection, shopify = setup_workflow

    shopify.get_product_by_id.return_value = make_product()

    shopify.update_product_fields.side_effect = TimeoutError(
        "Simulated Shopify timeout"
    )

    result = await service.approve_description_proposal(
        PROPOSAL_ID
    )

    assert result["approval_status"] == "verification_failed"
    assert result["verified"] is False

    assert (
        result["mutation_error"]
        == "Simulated Shopify timeout"
    )

    assert (
        collection.proposal["approval_status"]
        == "verification_failed"
    )

    # The mutation must only be attempted once.
    shopify.update_product_fields.assert_awaited_once()

    # One initial product read + one reconciliation read.
    assert shopify.get_product_by_id.await_count == 2


@pytest.mark.asyncio
async def test_readback_mismatch_fails_verification(
    setup_workflow,
):
    """A mismatch in Shopify read-back must not be reported as success."""

    collection, shopify = setup_workflow

    original_product = make_product()

    mismatched_product = make_product()

    mismatched_product["descriptionHtml"] = (
        "<p>Unexpected Shopify description</p>"
    )

    shopify.get_product_by_id.side_effect = [
        original_product,
        mismatched_product,
    ]

    result = await service.approve_description_proposal(
        PROPOSAL_ID
    )

    assert result["approval_status"] == "verification_failed"
    assert result["verified"] is False

    assert (
        collection.proposal["approval_status"]
        == "verification_failed"
    )

    assert collection.proposal["verification_error"]

    assert result["detail"]

    shopify.update_product_fields.assert_awaited_once()

    assert shopify.get_product_by_id.await_count == 2


@pytest.mark.asyncio
async def test_manual_verification_is_read_only(
    setup_workflow,
):
    """
    Manual verification should check Shopify without
    performing another product mutation.
    """

    collection, shopify = setup_workflow

    collection.proposal["approval_status"] = (
        "verification_required"
    )

    collection.proposal["lifecycle_status"] = (
        "verification_required"
    )

    expected_product = make_product()

    expected_product["descriptionHtml"] = (
        "<p>Improved rose plant description</p>"
    )

    shopify.get_product_by_id.return_value = expected_product

    result = await service.verify_proposal_update(
        PROPOSAL_ID
    )

    assert result["approval_status"] == "approved"
    assert result["verified"] is True

    shopify.get_product_by_id.assert_awaited_once_with(
        PRODUCT_ID
    )

    shopify.update_product_fields.assert_not_awaited()

    assert (
        collection.proposal["verification_result"]
        == "matched"
    )


@pytest.mark.asyncio
async def test_manual_verification_mismatch_does_not_retry(
    setup_workflow,
):
    """
    If manual verification finds a mismatch, it must report
    failure without repeating the Shopify mutation.
    """

    collection, shopify = setup_workflow

    collection.proposal["approval_status"] = (
        "verification_required"
    )

    collection.proposal["lifecycle_status"] = (
        "verification_required"
    )

    mismatched_product = make_product()

    shopify.get_product_by_id.return_value = mismatched_product

    result = await service.verify_proposal_update(
        PROPOSAL_ID
    )

    assert result["approval_status"] == "verification_failed"
    assert result["verified"] is False

    shopify.update_product_fields.assert_not_awaited()

    shopify.get_product_by_id.assert_awaited_once_with(
        PRODUCT_ID
    )

    assert (
        collection.proposal["approval_status"]
        == "verification_failed"
    )
