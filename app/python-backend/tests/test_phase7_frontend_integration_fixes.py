"""
Focused tests for Phase 7 Frontend Integration Fixes:
1. Identifying prompt-only requests correctly.
2. Identifying actual image-generation requests correctly.
3. Extracting only product name or ID from complex messages.
4. Removing instruction words from product search queries.
5. Catalog lookup with suggestions on partial token overlap.
6. Clarification response when exact product is not found, never starting image generation.
7. Missing-reference fallback image quality, illustrative labeling, and approval preservation.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock

from app.agent.intent_router import classify_product_intent
from app.agent.workflows.product_matcher import extract_explicit_product_names, _product_search_text
from app.agent.catalog_service import (
    _product_title_query_from_message,
    match_products_by_name,
    search_products_by_name,
)


PROMPT_ONLY_MSG = (
    "Generate an image prompt for Black Rose Succulent. Do not generate an actual image."
)
ACTUAL_IMAGE_MSG = (
    "Generate an actual product photograph for Black Rose Succulent using its existing Shopify "
    "product image as the reference. Show me the generated image for review. Do not upload it to Shopify."
)


# ---------------------------------------------------------------------------
# Problem 1: Intent Routing & Product Extraction
# ---------------------------------------------------------------------------

def test_1_prompt_only_request_uses_read_only_image_workflow():
    """Prompt-only image requests are classified without enabling image generation."""
    intent = classify_product_intent(PROMPT_ONLY_MSG)

    assert intent["improvement_type"] == "image"
    assert intent["target_fields"] == ["media"]
    assert intent["is_image_request"] is True
    assert intent["action_type"] == "improve"
    assert "generate_actual_image" not in intent


def test_2_actual_image_wording_does_not_enable_image_generation():
    """Even explicit image-generation wording stays within the prompt-only workflow."""
    intent = classify_product_intent(ACTUAL_IMAGE_MSG)

    assert intent["improvement_type"] == "image"
    assert intent["target_fields"] == ["media"]
    assert intent["is_image_request"] is True
    assert "generate_actual_image" not in intent


def test_3_extracts_product_name_cleanly_from_prompt_only_message():
    """Extracts only the product name, ignoring subsequent sentences and instructions."""
    extracted = extract_explicit_product_names(PROMPT_ONLY_MSG)
    assert extracted == ["Black Rose Succulent"]


def test_4_extracts_product_name_cleanly_from_actual_image_message():
    """Extracts only the product name, stopping before 'using its existing Shopify product image...'"""
    extracted = extract_explicit_product_names(ACTUAL_IMAGE_MSG)
    assert extracted == ["Black Rose Succulent"]


def test_5_removes_instruction_words_from_search_query():
    """Strips 'generate', 'prompt', 'photograph', 'reference', 'review', 'not', 'upload'."""
    q1 = _product_title_query_from_message(PROMPT_ONLY_MSG)
    assert q1 == "black rose succulent"
    assert "prompt" not in q1
    assert "not" not in q1
    assert "generate" not in q1

    q2 = _product_title_query_from_message(ACTUAL_IMAGE_MSG)
    assert q2 == "black rose succulent"
    assert "photograph" not in q2
    assert "reference" not in q2
    assert "review" not in q2
    assert "upload" not in q2


def test_6_product_search_text_strips_instruction_clauses():
    """Verify _product_search_text removes instruction boilerplate cleanly."""
    cleaned = _product_search_text(ACTUAL_IMAGE_MSG)
    assert "photograph" not in cleaned
    assert "reference" not in cleaned
    assert "upload" not in cleaned
    assert "black rose succulent" in cleaned


# ---------------------------------------------------------------------------
# Problem 1: Catalog Matching & Suggestions
# ---------------------------------------------------------------------------

def test_7_catalog_lookup_exact_product_matches():
    """Exact catalog title matches cleanly."""
    catalog = [
        {"id": "gid://shopify/Product/15488486178921", "title": "Black Rose plant"},
        {"id": "gid://shopify/Product/100002", "title": "Hibiscus Plant"},
    ]
    matches = match_products_by_name(catalog, ["Black Rose plant"])
    assert len(matches) == 1
    assert matches[0]["product_id"] == "gid://shopify/Product/15488486178921"
    assert matches[0]["product_title"] == "Black Rose plant"


def test_8_catalog_lookup_suggests_matching_products_on_partial_token_overlap():
    """When exact title is not found (e.g. 'Black Rose Succulent' vs 'Black Rose plant'), provides suggestions."""
    catalog = [
        {"id": "gid://shopify/Product/15488486178921", "title": "Black Rose plant"},
        {"id": "gid://shopify/Product/100002", "title": "Hibiscus Plant"},
    ]
    matches = match_products_by_name(catalog, ["Black Rose Succulent"])
    assert len(matches) == 1
    assert matches[0].get("not_found") is True
    assert matches[0].get("lookup_status") == "zero_matches"
    suggestions = matches[0].get("suggestions", [])
    assert len(suggestions) >= 1
    assert suggestions[0]["product_title"] == "Black Rose plant"
    assert suggestions[0]["numeric_product_id"] == "15488486178921"


@pytest.mark.asyncio
async def test_9_search_products_by_name_uses_fallback_relaxed_search():
    """When full multi-token search returns 0 products, relaxed query retrieves candidate suggestions."""
    mock_client = MagicMock()
    mock_client.shop_domain = "test-store.myshopify.com"

    async def mock_search(title_query):
        # Full query 'black rose succulent' has 0 matches
        if "succulent" in title_query.lower():
            return []
        # Relaxed query 'black rose' returns 'Black Rose plant'
        if "black rose" in title_query.lower() or "black" in title_query.lower():
            return [{"id": "gid://shopify/Product/15488486178921", "title": "Black Rose plant"}]
        return []

    mock_client.search_products_by_title = AsyncMock(side_effect=mock_search)

    results = await search_products_by_name(
        ["Black Rose Succulent"],
        shopify_client=mock_client,
        settings=None,
    )
    assert len(results) == 1
    assert results[0].get("not_found") is True
    suggestions = results[0].get("suggestions", [])
    assert len(suggestions) >= 1
    assert suggestions[0]["product_title"] == "Black Rose plant"


# ---------------------------------------------------------------------------
# Problem 2: Generated Image Quality & Missing-Reference Fallback
# ---------------------------------------------------------------------------

@pytest.mark.skip(reason="Legacy local image generation is not part of the current prompt-only workflow.")
def test_10_mock_image_generator_renders_realistic_studio_shot_without_blue_box():
    """Verify mock generator produces a realistic studio product render without crude blue boxes or watermarks."""
    gen = LocalImageGenerator(mode="mock")
    img = gen.generate_mock_image(
        prompt="Commercial studio photograph of Black Rose plant on neutral pedestal",
        width=512,
        height=512,
        seed=42,
    )
    assert isinstance(img, Image.Image)
    assert img.size == (512, 512)

    # Verify center product is NOT a flat blue box (R:30-80, G:80-140, B:140-200)
    # The botanical rosette has deep burgundy / plum tones (R > B or natural foliage)
    center_pixel = img.getpixel((256, 256))
    # It must not be bright blue where B significantly exceeds R by > 60
    r, g, b = center_pixel[:3]
    assert not (b > 130 and r < 90), f"Center pixel {center_pixel} appears to be crude blue box"


@pytest.mark.skip(reason="Legacy generated-image proposal behavior is no longer supported.")
@pytest.mark.asyncio
async def test_11_missing_reference_proposal_workflow_labels_illustrative_candidate():
    """
    When product has 0 images in Shopify catalog:
    - Does NOT claim product preservation
    - Does NOT claim reference image was used
    - Labels result as illustrative candidate
    - Keeps pending approval status (0 Shopify mutations)
    """
    from app.agent.workflows.image_workflow import create_dedicated_image_proposal

    mock_client = MagicMock()
    mock_client.shop_domain = "test-store.myshopify.com"
    # Product with 0 images
    product_data = {
        "id": "gid://shopify/Product/15488486178921",
        "title": "Black Rose plant",
        "descriptionHtml": "<p>Rare Aeonium succulent</p>",
        "images": {"nodes": []},
        "featuredImage": None,
    }
    mock_client.get_product_by_id = AsyncMock(return_value=product_data)

    mock_collection = MagicMock()
    mock_collection.insert_one = MagicMock()

    proposal = await create_dedicated_image_proposal(
        "15488486178921",
        shopify_client=mock_client,
        proposal_collection=mock_collection,
        task_id="task_test_001",
        conversation_id="conv_test_001",
        message="Generate an actual product photograph for Black Rose plant",
        product_data=product_data,
        generate_actual_image=True,
    )

    assert proposal["approval_status"] == "pending"
    assert proposal["is_read_only"] is False

    gen_img = proposal.get("generated_image", {})
    assert gen_img.get("is_product_preserved") is False
    assert gen_img.get("reference_image_url") is None
    assert gen_img.get("fidelity_score") is None
    assert "Illustrative candidate" in gen_img.get("illustrative_note", "")

    # Proposed media
    proposed_media = proposal["proposed_updates"]["media"]
    assert proposed_media.get("is_preserved") is False
    assert proposed_media.get("fidelity_score") is None
    assert proposed_media.get("url", "").startswith("/static/generated_images/")
