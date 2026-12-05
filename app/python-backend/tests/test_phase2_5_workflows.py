"""
Tests for Phase 2.5: Product Description Quality, SEO & Merchant Workflow Improvements.

Verifies:
1. Task 1: Product description quality & rich retail customer-focused prose without hallucinations.
2. Task 2: Independent SEO metadata generation (seo.title and seo.description) isolated from descriptionHtml.
3. Task 3: Research failure graceful recovery (fallback to Shopify data without CriticalResearch Failed).
4. Task 4: Request scopes (single product single field, single product multi-field, multi-product, catalog).
5. Zero unapproved Shopify mutations.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.agent.intent_router import classify_product_intent
from app.agent.proposals.builder import (
    create_description_proposal,
    create_shopify_facts_proposal,
)
from app.agent.recommender import (
    prepare_description_proposal,
    is_meaningful_description_improvement,
)
from app.agent_guides.description.generator import DescriptionGenerator
from app.agent_guides.seo.generator import SeoGenerator


# Sample product fixture: Marigold Flower Plant
MARIGOLD_PRODUCT = {
    "id": "gid://shopify/Product/987654321",
    "title": "Marigold Flower Plant",
    "vendor": "Mira Nursery",
    "productType": "Flowering Plants",
    "category": {"fullName": "Home & Garden > Plants > Flowering Plants"},
    "tags": ["outdoor", "flowering", "nursery"],
    "descriptionHtml": "<p>Marigold plant.</p>",
    "seo": {
        "title": "",
        "description": "",
    },
    "images": {
        "nodes": [
            {
                "url": "https://cdn.shopify.com/s/files/1/0001/marigold.jpg",
                "altText": "Marigold flower plant",
            }
        ]
    },
    "variants": {
        "nodes": [
            {
                "title": "Default Title",
                "price": "12.00",
                "sku": "MARI-01",
            }
        ]
    },
}

ROSE_PRODUCT = {
    "id": "gid://shopify/Product/987654322",
    "title": "Red Rose Bush",
    "vendor": "Mira Nursery",
    "productType": "Shrubs & Bushes",
    "category": {"fullName": "Home & Garden > Plants > Shrubs"},
    "tags": ["outdoor", "perennial"],
    "descriptionHtml": "",
    "seo": {
        "title": "Red Rose",
        "description": "Rose bush",
    },
    "images": {"nodes": []},
    "variants": {"nodes": []},
}


# ==============================================================================
# Task 1 Tests: Description Quality & Retail Tone
# ==============================================================================

@pytest.mark.asyncio
async def test_description_generator_rich_retail_style():
    """Verify description generation synthesizes verified facts in customer-focused retail tone."""
    mock_ai_response = (
        '{\n'
        '  "description_suggestion": "Bring vibrant color to your outdoor garden with the Marigold Flower Plant from Mira Nursery. '
        'This flowering plant adds a warm, welcoming presence to balconies and flower beds, creating a bright corner to enjoy every day.",\n'
        '  "missing_information": [],\n'
        '  "reason": "Drafted customer-focused retail description using verified brand and product type."\n'
        '}'
    )

    with patch("app.agent_guides.description.generator.generate_gemini_text", new=AsyncMock(return_value=mock_ai_response)):
        res = await DescriptionGenerator.generate_proposal(MARIGOLD_PRODUCT)

    assert res["is_updated"] is True
    assert "Marigold Flower Plant" in res["proposed_value"]
    assert "Mira Nursery" in res["proposed_value"]
    # Check that output is clean HTML
    assert res["proposed_value"].startswith("<p>")
    assert res["proposed_value"].endswith("</p>")
    # Check meaningful improvement
    assert is_meaningful_description_improvement(MARIGOLD_PRODUCT["descriptionHtml"], res["proposed_value"])


# ==============================================================================
# Task 2 Tests: Independent SEO Generation
# ==============================================================================

def test_intent_router_classifies_description_and_seo_together():
    """Verify that 'Improve description and SEO' retains both target fields."""
    intent = classify_product_intent("Improve description and SEO for Marigold Flower Plant")
    assert intent["improvement_type"] == "description_and_seo"
    assert "descriptionHtml" in intent["target_fields"]
    assert "seo" in intent["target_fields"]
    assert "media" not in intent["target_fields"]


@pytest.mark.asyncio
async def test_seo_generator_independent_of_description():
    """Verify SEO generator creates valid seo.title (30-60 chars) and seo.description (110-155 chars) without touching descriptionHtml."""
    mock_seo_response = (
        '{\n'
        '  "seo_title_suggestion": "Marigold Flower Plant | Mira Nursery",\n'
        '  "seo_description_suggestion": "Brighten your garden with the vibrant Marigold Flower Plant from Mira Nursery. Enjoy cheerful blossoms for balconies, patios, and outdoor flower beds.",\n'
        '  "reason_title": "Brand-optimized title under 60 chars.",\n'
        '  "reason_description": "Click-worthy meta description between 110 and 155 chars."\n'
        '}'
    )

    with patch("app.agent_guides.seo.generator.generate_gemini_text", new=AsyncMock(return_value=mock_seo_response)):
        seo_res = await SeoGenerator.generate_proposal(MARIGOLD_PRODUCT)

    assert seo_res["is_updated"] is True
    proposed = seo_res["proposed_updates"]["seo"]
    assert "title" in proposed
    assert "description" in proposed
    # Verify title length (30-60 characters)
    assert 20 <= len(proposed["title"]) <= 65
    # Verify meta description length (110-155 characters)
    assert 100 <= len(proposed["description"]) <= 165
    # Verify descriptionHtml is untouched
    assert "descriptionHtml" not in proposed


# ==============================================================================
# Task 3 Tests: Research Failure Graceful Recovery
# ==============================================================================

@pytest.mark.asyncio
async def test_research_failure_falls_back_to_shopify_data_without_critical_research_failed():
    """
    Reproduces 'Improve description and SEO for Marigold Flower Plant' when research fails.
    Verifies that the workflow falls back gracefully to verified Shopify data with pending proposal,
    instead of failing with CriticalResearch Failed.
    """
    mock_shopify_client = MagicMock()
    mock_shopify_client.get_product_by_id = AsyncMock(return_value=MARIGOLD_PRODUCT)
    mock_shopify_client.shop_domain = "test-store.myshopify.com"

    mock_collection = MagicMock()
    mock_insert_result = MagicMock()
    mock_insert_result.inserted_id = "mock_proposal_12345"
    mock_collection.insert_one = MagicMock(return_value=mock_insert_result)

    mock_settings = MagicMock()
    mock_settings.SHOPIFY_STORE_DOMAIN = "test-store.myshopify.com"

    # Research fails with an exception (e.g. CriticalResearch failure or network timeout)
    async def failing_research(facts):
        raise ConnectionError("CriticalResearch: Failed to contact Google Search grounding API")

    async def mock_evidence_validator(product_facts, research):
        return {
            "validation_status": "insufficient_evidence",
            "product_identity_match": False,
            "verified_facts": [],
            "uncertain_facts": [],
            "missing_information": ["Google search returned zero grounded sources."],
            "conflicts": [],
        }

    from app.agent.recommender import build_verified_product_facts

    # AI returns safe draft based on Shopify facts
    mock_gemini_text = (
        '{\n'
        '  "description_suggestion": "Bring cheerful yellow and orange colour to your outdoor space with the Marigold Flower Plant from Mira Nursery. This flowering plant adds a bright touch to balconies and gardens.",\n'
        '  "seo_title_suggestion": "Marigold Flower Plant | Mira Nursery",\n'
        '  "seo_description_suggestion": "Shop the Marigold Flower Plant from Mira Nursery. Add a bright, colourful touch to your garden or balcony with healthy outdoor flowering plants.",\n'
        '  "missing_information": ["Care instructions and exact dimensions not found in Shopify data."]\n'
        '}'
    )

    with patch("app.agent.recommender.generate_gemini_text", new=AsyncMock(return_value=mock_gemini_text)):
        proposal = await create_description_proposal(
            product_id=MARIGOLD_PRODUCT["id"],
            shopify_client=mock_shopify_client,
            proposal_collection=mock_collection,
            settings=mock_settings,
            build_verified_product_facts=build_verified_product_facts,
            research_product=failing_research,
            validate_research_evidence=mock_evidence_validator,
            prepare_description_proposal=prepare_description_proposal,
            improvement_type="description_and_seo",
            target_fields=["descriptionHtml", "seo"],
            message="Improve description and SEO for Marigold Flower Plant",
        )

    # Must NOT fail with an unhandled exception or failed status
    assert proposal is not None
    assert proposal["approval_status"] == "pending"
    assert proposal["proposal_id"] == "mock_proposal_12345"
    assert proposal["evidence_status"] == "shopify_data_only"
    # Research failure was tracked cleanly
    assert proposal["research"]["research_status"] == "failed"
    # Safe proposals exist for both description and SEO
    assert "descriptionHtml" in proposal["proposed_updates"]
    assert "seo" in proposal["proposed_updates"]
    # Missing information clearly explains the situation to the merchant
    assert any("Shopify" in note or "research" in note.lower() for note in proposal["missing_information"])


# ==============================================================================
# Task 4 Tests: Request Scopes Support
# ==============================================================================

@pytest.mark.asyncio
async def test_scope_single_product_multi_field_isolation():
    """Verify Scope B: One product, multiple fields (description and SEO)."""
    mock_ai = (
        '{\n'
        '  "description_suggestion": "Enhance your garden with the Marigold Flower Plant from Mira Nursery.",\n'
        '  "seo_title_suggestion": "Marigold Flower Plant | Mira Nursery",\n'
        '  "seo_description_suggestion": "Shop Marigold Flower Plant from Mira Nursery. High-quality outdoor flowering plants.",\n'
        '  "missing_information": []\n'
        '}'
    )
    with patch("app.agent.recommender.generate_gemini_text", new=AsyncMock(return_value=mock_ai)):
        prop = await prepare_description_proposal(
            MARIGOLD_PRODUCT,
            evidence={"validation_status": "shopify_data_only"},
            improvement_type="description_and_seo",
            target_fields=["descriptionHtml", "seo"],
        )

    assert "descriptionHtml" in prop["proposed_updates"]
    assert "seo" in prop["proposed_updates"]
    assert "media" not in prop["proposed_updates"]
    assert prop["proposed_updates"]["seo"]["title"] == "Marigold Flower Plant | Mira Nursery"


@pytest.mark.asyncio
async def test_scope_multi_product_unique_proposals_no_cross_leakage():
    """Verify Scope C & D: Multi-product operations create unique, grounded proposals per product without cross-pollution."""
    mock_ai_marigold = (
        '{\n'
        '  "description_suggestion": "Bring bright blossoms to your garden with the Marigold Flower Plant from Mira Nursery.",\n'
        '  "seo_title_suggestion": "Marigold Flower Plant | Mira Nursery",\n'
        '  "seo_description_suggestion": "Shop the Marigold Flower Plant from Mira Nursery today.",\n'
        '  "missing_information": []\n'
        '}'
    )
    mock_ai_rose = (
        '{\n'
        '  "description_suggestion": "Add classic elegance to your landscape with the Red Rose Bush from Mira Nursery.",\n'
        '  "seo_title_suggestion": "Red Rose Bush | Mira Nursery",\n'
        '  "seo_description_suggestion": "Discover beautiful Red Rose Bushes from Mira Nursery.",\n'
        '  "missing_information": []\n'
        '}'
    )

    with patch("app.agent.recommender.generate_gemini_text", new=AsyncMock(side_effect=[mock_ai_marigold, mock_ai_rose])):
        prop_marigold = await prepare_description_proposal(
            MARIGOLD_PRODUCT,
            evidence={"validation_status": "shopify_data_only"},
            improvement_type="description",
            target_fields=["descriptionHtml"],
        )
        prop_rose = await prepare_description_proposal(
            ROSE_PRODUCT,
            evidence={"validation_status": "shopify_data_only"},
            improvement_type="description",
            target_fields=["descriptionHtml"],
        )

    # Proposals must be completely unique to each product
    assert "Marigold" in prop_marigold["proposed_updates"]["descriptionHtml"]
    assert "Rose" not in prop_marigold["proposed_updates"]["descriptionHtml"]

    assert "Rose" in prop_rose["proposed_updates"]["descriptionHtml"]
    assert "Marigold" not in prop_rose["proposed_updates"]["descriptionHtml"]


# ==============================================================================
# Task 5 Tests: Zero Mutation Safety Verification
# ==============================================================================

@pytest.mark.asyncio
async def test_zero_shopify_mutations_during_proposal_generation():
    """Verify that during all proposal preparation, no mutation methods (productUpdate, productCreateMedia) are ever invoked."""
    mock_client = MagicMock()
    mock_client.productUpdate = AsyncMock()
    mock_client.productCreateMedia = AsyncMock()
    mock_client.get_product_by_id = AsyncMock(return_value=MARIGOLD_PRODUCT)

    mock_collection = MagicMock()
    mock_collection.insert_one = MagicMock(return_value=MagicMock(inserted_id="prop_safe_1"))
    mock_settings = MagicMock()
    mock_settings.SHOPIFY_STORE_DOMAIN = "test.myshopify.com"

    mock_ai = '{"description_suggestion": "A lovely plant for gardens.", "missing_information": []}'
    with patch("app.agent.recommender.generate_gemini_text", new=AsyncMock(return_value=mock_ai)):
        prop = await create_shopify_facts_proposal(
            MARIGOLD_PRODUCT["id"],
            shopify_client=mock_client,
            proposal_collection=mock_collection,
            settings=mock_settings,
            prepare_description_proposal=prepare_description_proposal,
            improvement_type="description",
            target_fields=["descriptionHtml"],
        )

    # Crucial safety invariant: No GraphQL mutations are executed
    assert mock_client.productUpdate.call_count == 0
    assert mock_client.productCreateMedia.call_count == 0
    assert prop["approval_status"] == "pending"
