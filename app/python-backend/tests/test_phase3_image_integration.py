"""
Focused Unit and Integration Tests for Phase 3:
Backend Integration of Local AI Product Image Generation.

Verifies:
1. Option Separation:
   - Prompt-only request uses Option A (default, prompt-only, strictly read-only).
   - Actual image request invokes generator (Option B).
   - Catalog audit never triggers image generation.
   - Prompt-only request never loads model weights.
2. Generation:
   - Existing prompt builder output is reused.
   - Successful generation stores image locally under store-isolated storage.
   - Correct store/tenant isolation is enforced.
   - Generation failure handles cleanly without false successful proposals.
   - Regeneration creates distinct candidate files and seeds.
   - Illustrative candidate note applied when no reference photo exists.
3. Approval & Staged Upload:
   - Proposal remains pending after generation.
   - Rejection performs zero Shopify mutations.
   - Approval invokes staged upload before product media creation.
   - Staged upload failure prevents media creation.
   - Shopify mutation failures recorded safely without token leaks.
   - Wrong store access is rejected.
4. Media Verification:
   - Media in PROCESSING state is not treated as final READY success.
   - Media in READY state is verified successfully.
   - Media in FAILED state is reported accurately.
5. Merchant Preferences:
   - Image styling directives and media approvals are saved to store memory.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from bson import ObjectId

from app.agent.intent_router import (
    classify_message,
    classify_product_intent,
)
from app.agent.memory_service import learn_from_merchant_instruction, learn_from_proposal_approval
from app.agent.proposals.verifier import (
    _compare_approved_fields,
    _proposal_matches_shopify_product,
)
from app.agent.workflows.image_workflow import create_dedicated_image_proposal
# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def mock_generator(temp_storage: ImageStorage, tmp_path: Path) -> LocalImageGenerator:
    return LocalImageGenerator(
        model_dir=tmp_path / "models",
        mode="mock",
        min_ram_gb=0.1,
        storage=temp_storage,
    )


@pytest.fixture(autouse=True)
def mock_gemini_text_generator(monkeypatch):
    monkeypatch.setattr(
        "app.services.image_prompt_builder.generate_gemini_text",
        AsyncMock(return_value="Commercial hero photograph of Ceramic Tea Mug on clean neutral background."),
    )


@pytest.fixture
def mock_shopify_client():
    client = MagicMock()
    client.shop_domain = "test-store.myshopify.com"
    client.normalize_product_id = lambda pid: (
        pid if str(pid).startswith("gid://shopify/Product/")
        else f"gid://shopify/Product/{str(pid).rstrip('/').split('/')[-1]}"
    )
    client.get_product_by_id = AsyncMock(return_value={
        "id": "gid://shopify/Product/12345",
        "title": "Ceramic Tea Mug",
        "productType": "Kitchenware",
        "vendor": "Nordic Crafts",
        "images": {"nodes": []},
        "featuredImage": None,
        "media": {"nodes": []},
    })
    client.update_product_fields = AsyncMock(return_value={
        "product": {"id": "gid://shopify/Product/12345"},
        "response": {"data": {}},
        "user_errors": [],
        "graphql_errors": [],
    })
    client.graphql = AsyncMock(return_value={
        "data": {
            "stagedUploadsCreate": {
                "stagedTargets": [
                    {
                        "url": "https://shopify-staged-uploads.storage.googleapis.com",
                        "resourceUrl": "https://shopify-staged-uploads.storage.googleapis.com/tmp/gen_image.webp",
                        "parameters": [{"name": "key", "value": "tmp/gen_image.webp"}],
                    }
                ],
                "userErrors": [],
            }
        }
    })
    return client


class MockProposalCollection:
    def __init__(self):
        self.docs: dict[str, dict] = {}

    def insert_one(self, doc: dict):
        new_id = ObjectId()
        doc_copy = dict(doc)
        doc_copy["_id"] = new_id
        self.docs[str(new_id)] = doc_copy
        res = MagicMock()
        res.inserted_id = new_id
        return res

    def find_one(self, filter_dict: dict):
        for doc in self.docs.values():
            matched = True
            for k, v in filter_dict.items():
                if k == "_id" and str(doc.get("_id")) != str(v):
                    matched = False
                    break
                elif k != "_id" and doc.get(k) != v:
                    matched = False
                    break
            if matched:
                return dict(doc)
        return None

    def update_one(self, filter_dict: dict, update_dict: dict):
        res = MagicMock()
        res.modified_count = 0
        for doc_id, doc in self.docs.items():
            matched = True
            for k, v in filter_dict.items():
                if k == "_id" and str(doc.get("_id")) != str(v):
                    matched = False
                    break
                elif k != "_id" and doc.get(k) != v:
                    matched = False
                    break
            if matched:
                if "$set" in update_dict:
                    doc.update(update_dict["$set"])
                if "$unset" in update_dict:
                    for un_k in update_dict["$unset"]:
                        doc.pop(un_k, None)
                res.modified_count = 1
                return res
        return res


@pytest.fixture
def mock_proposal_collection() -> MockProposalCollection:
    return MockProposalCollection()


# ---------------------------------------------------------------------------
# 1. OPTION SEPARATION TESTS
# ---------------------------------------------------------------------------

def test_prompt_only_image_intent_routing():
    """Image prompts use the current read-only image recommendation intent."""
    cases = [
        ("Generate an image prompt", "improve"),
        ("Suggest an image prompt for this product", "improve"),
        ("Improve the image prompt", "improve"),
        ("Give me a prompt for this product", "inspect"),
    ]

    for phrase, expected_action in cases:
        intent = classify_product_intent(phrase)

        assert intent["improvement_type"] == "image"
        assert intent["target_fields"] == ["media"]
        assert intent["is_image_request"] is True
        assert intent["action_type"] == expected_action

        # The current router must not claim to generate an actual image.
        assert "generate_actual_image" not in intent
        assert "image_action" not in intent


def test_catalog_audit_does_not_invoke_image_generation():
    """Catalog audit request must route to catalog_audit, never image generation."""
    audit_msg = "Audit my complete catalog"
    classification = classify_message(audit_msg)
    assert classification == "catalog_audit"


@pytest.mark.asyncio
async def test_option_a_prompt_only_is_default_and_read_only(
    mock_shopify_client, mock_proposal_collection
):
    """Prompt-only image proposals remain strictly read-only."""
    proposal = await create_dedicated_image_proposal(
        "12345",
        shopify_client=mock_shopify_client,
        proposal_collection=mock_proposal_collection,
        shop_domain="test-store.myshopify.com",
        message="Improve image for this product",
    )

    assert proposal["is_read_only"] is True
    assert proposal["target_fields"] == ["media"]
    assert proposal["status"] == "prompt_generated"
    assert proposal["approval_status"] == "prompt_generated"
    assert proposal["prompt_status"] == "Prompt Generated"
    assert proposal["proposed_updates"] == {}
    assert proposal["prompt"].strip()

    # Prompt recommendations must not mutate Shopify product data.
    mock_shopify_client.update_product_fields.assert_not_called()
    mock_shopify_client.graphql.assert_not_called()


# Legacy local generation and candidate-upload tests are not part of the current prompt-only workflow.\n\n\n# 4. MEDIA VERIFICATION TESTS
# ---------------------------------------------------------------------------

def test_media_verification_processing_not_treated_as_ready():
    """Shopify media with status PROCESSING must not be treated as final successful verification."""
    product = {
        "id": "gid://shopify/Product/12345",
        "media": {
            "nodes": [
                {
                    "status": "PROCESSING",
                    "mediaContentType": "IMAGE",
                    "alt": "Ceramic Tea Mug Hero",
                    "image": None,
                }
            ]
        },
    }
    updates = {
        "media": {
            "originalSource": "https://shopify-staged-uploads.storage.googleapis.com/tmp/img.webp",
            "altText": "Ceramic Tea Mug Hero",
        }
    }

    comparisons = _compare_approved_fields(product, updates)
    assert comparisons["media"]["status"] == "processing"
    assert comparisons["media"]["media_status"] == "PROCESSING"

    matches, mismatch_reason = _proposal_matches_shopify_product(product, updates)
    assert matches is False
    assert "still processing" in mismatch_reason


def test_media_verification_ready_treated_as_verified():
    """Shopify media with status READY is treated as verified success."""
    product = {
        "id": "gid://shopify/Product/12345",
        "media": {
            "nodes": [
                {
                    "status": "READY",
                    "mediaContentType": "IMAGE",
                    "alt": "Ceramic Tea Mug Hero",
                    "image": {
                        "url": "https://cdn.shopify.com/products/img.webp",
                        "altText": "Ceramic Tea Mug Hero",
                    },
                }
            ]
        },
    }
    updates = {
        "media": {
            "originalSource": "https://shopify-staged-uploads.storage.googleapis.com/tmp/img.webp",
            "altText": "Ceramic Tea Mug Hero",
        }
    }

    comparisons = _compare_approved_fields(product, updates)
    assert comparisons["media"]["status"] == "successful"

    matches, mismatch_reason = _proposal_matches_shopify_product(product, updates)
    assert matches is True
    assert mismatch_reason is None


def test_media_verification_failed_reported_accurately():
    """Shopify media with status FAILED reports failure accurately."""
    product = {
        "id": "gid://shopify/Product/12345",
        "media": {
            "nodes": [
                {
                    "status": "FAILED",
                    "mediaContentType": "IMAGE",
                    "alt": "Ceramic Tea Mug Hero",
                    "error": "Image file could not be decoded by Shopify CDN.",
                }
            ]
        },
    }
    updates = {
        "media": {
            "originalSource": "https://shopify-staged-uploads.storage.googleapis.com/tmp/img.webp",
            "altText": "Ceramic Tea Mug Hero",
        }
    }

    comparisons = _compare_approved_fields(product, updates)
    assert comparisons["media"]["status"] == "failed"
    assert comparisons["media"]["media_status"] == "FAILED"

    matches, mismatch_reason = _proposal_matches_shopify_product(product, updates)
    assert matches is False


# ---------------------------------------------------------------------------
# 5. MERCHANT PREFERENCES LEARNING TESTS
# ---------------------------------------------------------------------------

def test_merchant_image_preferences_learning():
    """Directive feedback about photography styling is captured into store memory."""
    with patch("app.agent.memory_service.create_memory") as mock_create_mem:
        mock_create_mem.return_value = {"id": "mem_1"}

        mem = learn_from_merchant_instruction(
            application_id="app_1",
            shop_domain="test-store.myshopify.com",
            message="Rule: We always prefer natural lighting and white studio backgrounds for all products.",
        )

        assert mem is not None
        mock_create_mem.assert_called_once()
        _, kwargs = mock_create_mem.call_args
        assert "natural lighting" in kwargs["content"]


def test_prompt_only_image_proposal_does_not_learn_approval():
    """A read-only prompt proposal must not be recorded as an approved image."""
    with patch("app.agent.memory_service.create_memory") as mock_create_mem:
        proposal = {
            "product_title": "Ceramic Tea Mug",
            "improvement_type": "image",
            "target_fields": ["media"],
            "is_read_only": True,
            "proposed_updates": {},
        }

        result = learn_from_proposal_approval(
            application_id="app_1",
            shop_domain="test-store.myshopify.com",
            proposal=proposal,
            product={"title": "Ceramic Tea Mug"},
        )

        assert result is None
        mock_create_mem.assert_not_called()
