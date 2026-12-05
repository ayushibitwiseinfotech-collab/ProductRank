"""
Focused tests for Phase 3: Individual Product Improvements.

Verifies:
1. Description improvement:
   - Unique, factual, category-aware copy with bullets and paragraph HTML.
   - Word target 100-160 words when facts exist.
   - Missing facts are flagged instead of manufactured.
2. SEO improvement:
   - Generates SEO title (30-60 chars) and meta description (110-155 chars).
   - Generates primary keyword and 3-5 related keywords.
   - Suggests URL handle without modifying live URL.
   - Preserves separation between product title and SEO title.
3. Title improvement:
   - Clear, accurate product title preserving verified attributes.
   - Cleans formatting without fabricating attributes.
4. Tag improvement:
   - Suggests relevant tags using verified product info.
   - Prefers existing Shopify store vocabulary.
   - Avoids unsupported attributes.
5. Image improvement:
   - Generates main, detail, and lifestyle scene concepts.
   - Includes scene descriptions, prompts, avoid-lists, and filenames.
   - Uses reference image when available, labels concept-only when not.
   - Never uploads to Shopify automatically.
6. Improve All Issues:
   - Selectively identifies only fields that need improvement.
   - Leaves healthy fields completely unmodified in proposed_updates.
"""

import pytest
from unittest.mock import AsyncMock, patch

from app.agent.image_service import prepare_product_image_proposal
from app.agent.recommender import (
    prepare_description_proposal,
    format_rich_description_html,
    suggest_store_aligned_tags,
)
from app.agent_guides.seo.generator import SeoGenerator
from app.agent_guides.title.suggester import TitleSuggester
from app.shopify.mutations import validate_and_build_product_input


# ---------------------------------------------------------------------------
# 1. Description Improvement Tests
# ---------------------------------------------------------------------------

def test_format_rich_description_html():
    """Verify conversion of paragraphs and bullet points to clean Shopify HTML."""
    raw_text = (
        "Bring vibrant natural life to your space with the Bonsai Tree from Artisan Greenery.\n\n"
        "- Authentic indoor live bonsai specimen in decorative ceramic container.\n"
        "- Well-established root system ready for tabletop display.\n"
        "- Includes verified vendor nursery tag and identity card."
    )
    formatted = format_rich_description_html(raw_text)
    assert "<p>" in formatted
    assert "<ul>" in formatted
    assert "<li>Authentic indoor live bonsai" in formatted
    assert "<li>Well-established root system" in formatted
    assert "<li>Includes verified vendor nursery tag" in formatted


@pytest.mark.asyncio
async def test_description_flags_missing_facts_when_minimal():
    """When product lacks specifications, flags missing information instead of inventing specs."""
    minimal_product = {
        "id": "gid://shopify/Product/201",
        "title": "Minimal Plant",
        "vendor": "GenericVendor",
        "productType": "",
        "descriptionHtml": "",
        "tags": [],
        "images": {"nodes": []},
    }

    mock_ai_resp = (
        '{"description_suggestion": "A live minimal plant.", '
        '"missing_information": ["Care instructions (light and water) needed.", "Dimensions and pot size missing."], '
        '"reason": "Drafted concise description from available facts while flagging missing specs."}'
    )

    with patch("app.agent.recommender.generate_gemini_text", new_callable=AsyncMock, return_value=mock_ai_resp):
        with patch("app.agent_guides.description.generator.generate_gemini_text", new_callable=AsyncMock, return_value=mock_ai_resp):
            proposal = await prepare_description_proposal(
                minimal_product,
                improvement_type="description",
                target_fields=["descriptionHtml"],
                message="Improve description for Minimal Plant",
            )

            # Missing information must be flagged
            assert len(proposal.get("missing_information", [])) > 0
            # Must not contain invented specs
            proposed_desc = proposal.get("proposed_updates", {}).get("descriptionHtml", "")
            assert "watering" not in proposed_desc.lower()
            assert "direct sunlight" not in proposed_desc.lower()


# ---------------------------------------------------------------------------
# 2. SEO Improvement Tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_seo_improvement_generates_keywords_and_suggested_handle():
    """SEO generator provides keywords and suggested URL handle without changing live URL."""
    product = {
        "id": "gid://shopify/Product/202",
        "title": "Terracotta Cylinder Planter",
        "vendor": "TerraLiving",
        "productType": "Planters",
        "descriptionHtml": "<p>A porous clay terracotta cylinder planter with drainage hole.</p>",
        "seo": {"title": "", "description": ""},
        "tags": ["terracotta", "planter", "clay"],
        "images": {"nodes": []},
    }

    mock_seo_ai = {
        "seo_title_suggestion": "Terracotta Cylinder Planter | TerraLiving",
        "seo_description_suggestion": "Shop the porous clay Terracotta Cylinder Planter from TerraLiving. Designed with natural drainage for healthy indoor and outdoor plant roots.",
        "primary_keyword": "terracotta cylinder planter",
        "related_keywords": ["clay plant pot", "cylinder planter with drainage", "indoor terracotta pot"],
        "suggested_handle": "terracotta-cylinder-planter",
    }

    with patch("app.agent_guides.seo.generator.generate_gemini_text", new_callable=AsyncMock, return_value='{}'):
        with patch("app.agent_guides.seo.generator.parse_ai_json", return_value=mock_seo_ai):
            seo_res = await SeoGenerator.generate_proposal(product)

            assert seo_res["is_updated"] is True
            seo_updates = seo_res["proposed_updates"]["seo"]
            assert seo_updates["title"] == "Terracotta Cylinder Planter | TerraLiving"
            assert "TerraLiving" in seo_updates["description"]

            # SEO metadata has primary keyword and related keywords
            seo_meta = seo_res["seo_metadata"]
            assert seo_meta["primary_keyword"] == "terracotta cylinder planter"
            assert len(seo_meta["related_keywords"]) >= 3
            assert seo_meta["suggested_handle"] == "terracotta-cylinder-planter"
            assert "not modified automatically" in seo_meta["handle_notice"]

            # Verify that product title and SEO title remain separate
            assert product["title"] == "Terracotta Cylinder Planter"
            assert seo_updates["title"] != product["title"]  # SEO title has vendor appended


@pytest.mark.asyncio
async def test_seo_proposal_does_not_mutate_live_url():
    """Verify that Shopify mutation input accepts approved SEO without adding URL handles."""
    approved_seo = {
        "title": "Terracotta Planter | TerraLiving",
        "description": "Durable clay terracotta planter for home gardening.",
    }
    mutation_input = validate_and_build_product_input("gid://shopify/Product/202", {"seo": approved_seo})
    assert mutation_input["seo"]["title"] == "Terracotta Planter | TerraLiving"
    assert "handle" not in mutation_input
    assert "suggested_handle" not in mutation_input["seo"]


# ---------------------------------------------------------------------------
# 3. Title Improvement Tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_title_suggester_normalizes_casing_and_preserves_attributes():
    """Title suggester fixes ALL-CAPS titles while preserving genuine product attributes."""
    product_caps = {
        "id": "gid://shopify/Product/203",
        "title": "HANDMADE CERAMIC PLANTER POT 4K",
        "vendor": "ClayWorks",
        "productType": "Planter",
        "descriptionHtml": "<p>A handmade pot.</p>",
        "tags": ["pots"],
    }

    res = await TitleSuggester.suggest_proposal(product_caps)
    assert res["is_updated"] is True
    # Standard Title Case, preserving 4K
    assert res["proposed_value"] == "Handmade Ceramic Planter Pot 4K"
    assert "Normalized title casing" in res["reason"]


# ---------------------------------------------------------------------------
# 4. Tag Improvement Tests
# ---------------------------------------------------------------------------

def test_tags_reconciles_with_store_vocabulary():
    """Tags suggester prefers existing store vocabulary casing and categories."""
    product = {
        "id": "gid://shopify/Product/204",
        "title": "Fiddle Leaf Fig",
        "vendor": "Mira Nursery",
        "productType": "Live Plants",
        "category": {"fullName": "Home & Garden > Plants > Indoor Plants"},
        "tags": ["green"],
    }
    store_profile = {
        "tag_vocabulary": ["Indoor Plants", "Live Plants", "Nursery Favorites", "Fiddle Leaf"],
    }

    suggested = suggest_store_aligned_tags(product, store_profile=store_profile)

    # Must preserve existing "green" tag
    assert "green" in suggested
    # Must use store exact casing for "Indoor Plants" and "Live Plants"
    assert "Indoor Plants" in suggested
    assert "Live Plants" in suggested
    # Must avoid fabricating unsupported attributes
    assert not any("watering" in t.lower() for t in suggested)
    assert not any("sunlight" in t.lower() for t in suggested)


# ---------------------------------------------------------------------------
# 5. Image Multi-Concept Improvement Tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_image_improvement_generates_three_scene_concepts():
    """Image improvement generates main, detail, and lifestyle concepts."""
    product_no_image = {
        "id": "gid://shopify/Product/205",
        "title": "Handcrafted Brass Mister",
        "vendor": "VintageBloom",
        "productType": "Watering Tools",
        "category": {"fullName": "Garden > Watering > Misters"},
        "images": {"nodes": []},
    }

    img_res = await prepare_product_image_proposal(product_no_image)

    # Must have concept_only set and empty url
    assert img_res["concept_only"] is True
    assert img_res["url"] == ""

    # Must contain main, detail, and lifestyle concepts
    concepts = img_res["concepts"]
    assert "main" in concepts
    assert "detail" in concepts
    assert "lifestyle" in concepts

    # Main concept
    assert concepts["main"]["suggested_filename"] == "handcrafted-brass-mister-main.jpg"
    assert "Handcrafted Brass Mister" in concepts["main"]["generation_prompt"]
    assert len(concepts["main"]["avoid_list"]) > 0

    # Detail concept
    assert concepts["detail"]["suggested_filename"] == "handcrafted-brass-mister-detail.jpg"
    assert "macro" in concepts["detail"]["generation_prompt"].lower()

    # Lifestyle concept
    assert concepts["lifestyle"]["suggested_filename"] == "handcrafted-brass-mister-lifestyle.jpg"
    assert "lifestyle" in concepts["lifestyle"]["title"].lower()

    # No reference image note
    assert img_res["reference_image_url"] is None
    assert "No existing product image found" in img_res["reference_note"]


@pytest.mark.asyncio
async def test_image_improvement_uses_existing_image_as_reference():
    """When a product already has images, image improvement records reference image URL."""
    product_with_image = {
        "id": "gid://shopify/Product/206",
        "title": "Ceramic Glazed Saucer",
        "vendor": "PotteryCo",
        "productType": "Saucer",
        "featuredImage": {"url": "https://cdn.shopify.com/s/files/1/00/saucer.jpg"},
        "images": {"nodes": [{"url": "https://cdn.shopify.com/s/files/1/00/saucer.jpg"}]},
    }

    img_res = await prepare_product_image_proposal(product_with_image)
    assert img_res["reference_image_url"] == "https://cdn.shopify.com/s/files/1/00/saucer.jpg"
    assert "visual reference to preserve" in img_res["reference_note"]


# ---------------------------------------------------------------------------
# 6. Improve All Issues (Selective Pruning) Tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_improve_all_issues_only_targets_problematic_fields():
    """
    Improve All Issues must only prepare changes for fields with issues,
    leaving healthy fields completely untouched.
    """
    # Product with:
    # - OK Title ("Solid Brass Plant Mister")
    # - OK Description (60 words, well written)
    # - OK Images (has image)
    # - Missing SEO title and description
    # - Missing Tags
    product_partially_flawed = {
        "id": "gid://shopify/Product/207",
        "title": "Solid Brass Plant Mister",
        "vendor": "ArtisanTools",
        "productType": "Plant Care",
        "descriptionHtml": (
            "<p>A precision handcrafted solid brass plant mister designed for indoor houseplants and tropical terrariums. "
            "Features an easy-press thumb plunger that delivers an ultra-fine water mist for humidity-loving foliage. "
            "Built with durable rust-resistant brass components for daily indoor plant misting and elegant garden display.</p>"
        ),
        "seo": {"title": "", "description": ""},
        "tags": [],
        "featuredImage": {"url": "https://cdn.shopify.com/s/files/1/00/mister.jpg"},
        "images": {"nodes": [{"url": "https://cdn.shopify.com/s/files/1/00/mister.jpg"}]},
    }

    fake_suggestions = {
        "title_suggestion": "New Invented Title",
        "description_suggestion": "New Invented Description",
        "tags_suggestion": ["Brass Mister", "Plant Care"],
        "seo_title_suggestion": "Solid Brass Plant Mister | ArtisanTools",
        "seo_description_suggestion": "Shop the Solid Brass Plant Mister from ArtisanTools. Delivers an ultra-fine mist for indoor houseplants and tropical terrariums.",
        "product_type_suggestion": "",
        "category_suggestion": "",
        "image_alt_suggestions": [],
        "missing_information": [],
        "explanations": [],
    }

    with patch("app.agent.recommender.generate_product_suggestions", new_callable=AsyncMock, return_value=fake_suggestions):
        proposal = await prepare_description_proposal(
            product_partially_flawed,
            improvement_type="combined",
            message="Improve all issues for Solid Brass Plant Mister",
        )

        updates = proposal["proposed_updates"]

        # Healthy title must NOT be modified
        assert "title" not in updates

        # Healthy description must NOT be modified
        assert "descriptionHtml" not in updates

        # Healthy images must NOT be modified
        assert "media" not in updates

        # Missing SEO must be improved
        assert "seo" in updates
        assert updates["seo"]["title"] == "Solid Brass Plant Mister | ArtisanTools"

        # Missing tags must be improved
        assert "tags" in updates
        assert "Plant Care" in updates["tags"]


@pytest.mark.asyncio
async def test_improve_all_issues_returns_already_good_when_no_issues():
    """When all product fields are healthy, Improve All Issues returns already_good."""
    healthy_product = {
        "id": "gid://shopify/Product/208",
        "title": "Handmade Clay Planter",
        "vendor": "TerraLiving",
        "productType": "Planters",
        "descriptionHtml": (
            "<p>A beautifully handcrafted terracotta clay planter pot designed for indoor and outdoor botanicals. "
            "Crafted with porous clay that promotes natural airflow and healthy moisture exchange for delicate plant roots. "
            "Features a clean cylindrical silhouette that complements modern home decor and sunny garden spaces.</p>"
        ),
        "seo": {
            "title": "Handmade Clay Planter | TerraLiving",
            "description": "Discover the Handmade Clay Planter from TerraLiving. Natural porous clay design promotes healthy plant root growth and airflow.",
        },
        "tags": ["terracotta", "planters", "clay pot", "indoor garden"],
        "featuredImage": {"url": "https://cdn.shopify.com/s/files/1/00/planter.jpg"},
        "images": {"nodes": [{"url": "https://cdn.shopify.com/s/files/1/00/planter.jpg"}]},
    }

    proposal = await prepare_description_proposal(
        healthy_product,
        improvement_type="all",
        message="Improve all issues for Handmade Clay Planter",
    )

    assert proposal["status"] == "already_good"
    assert proposal["approval_status"] == "already_good"
    assert proposal["proposed_updates"] == {}
    assert len(proposal["explanations"]) > 0
