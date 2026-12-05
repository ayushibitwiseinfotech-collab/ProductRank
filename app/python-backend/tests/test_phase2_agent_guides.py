"""
Focused test suite for Phase 2: Shopify Agent Guidance Modules.

Validates:
1. Description evaluator (missing, weak, good, unverified) and factual generation.
2. SEO evaluator and generator (separate seo.title and seo.description; no descriptionHtml mixing).
3. Title evaluator and suggester (target: title; no forced changes to good titles).
4. Image evaluator and recommender (photography recommendations; no synthetic generation or mutation).
5. Central GuidanceDispatcher routing and multi-domain evaluation.
"""

import pytest
from unittest.mock import AsyncMock

from app.agent_guides.dispatcher import GuidanceDispatcher, get_guidance_dispatcher
from app.agent_guides.description.evaluator import DescriptionEvaluator
from app.agent_guides.description.generator import DescriptionGenerator
from app.agent_guides.image.evaluator import ImageEvaluator
from app.agent_guides.image.recommender import ImageRecommender
from app.agent_guides.rules import FieldQualityStatus
from app.agent_guides.seo.evaluator import SeoEvaluator
from app.agent_guides.seo.generator import SeoGenerator
from app.agent_guides.title.evaluator import TitleEvaluator
from app.agent_guides.title.suggester import TitleSuggester


# ---------------------------------------------------------------------------
# 1. Description Evaluation & Generation
# ---------------------------------------------------------------------------

def test_description_evaluator_all_quality_statuses():
    """Verify description classifications: missing, weak, good, unverified."""
    # 1. Missing
    eval_missing = DescriptionEvaluator.evaluate({"descriptionHtml": ""})
    assert eval_missing["status"] == FieldQualityStatus.MISSING.value
    assert eval_missing["needs_improvement"] is True

    # 2. Weak (<35 words, single line)
    eval_weak = DescriptionEvaluator.evaluate({
        "descriptionHtml": "<p>Add a small Areca Palm to your indoor space.</p>"
    })
    assert eval_weak["status"] == FieldQualityStatus.WEAK.value
    assert eval_weak["needs_improvement"] is True
    assert any("brief" in issue.lower() or "single" in issue.lower() for issue in eval_weak["issues"])

    # 3. Good (>=35 words, structured sentences)
    good_text = (
        "<p>The Areca Palm is a graceful indoor plant featuring delicate, arching fronds "
        "that bring a vibrant tropical feel to any room or workspace. Known for its air-purifying "
        "qualities, this low-maintenance palm thrives in bright indirect sunlight with regular moderate watering. "
        "An ideal addition for plant enthusiasts seeking enduring greenery.</p>"
    )
    eval_good = DescriptionEvaluator.evaluate({"descriptionHtml": good_text})
    assert eval_good["status"] == FieldQualityStatus.GOOD.value
    assert eval_good["needs_improvement"] is False
    assert len(eval_good["strengths"]) > 0

    # 4. Unverified (evidence conflicts)
    eval_unverified = DescriptionEvaluator.evaluate(
        {"descriptionHtml": good_text},
        evidence={"conflicts": ["Product claims outdoor hardiness, but verified as strictly indoor"]}
    )
    assert eval_unverified["status"] == FieldQualityStatus.UNVERIFIED.value
    assert eval_unverified["needs_improvement"] is True


@pytest.mark.asyncio
async def test_description_generator_skips_already_good_description():
    """Verify that products with good descriptions are not force-changed."""
    good_text = (
        "<p>The Areca Palm is a graceful indoor plant featuring delicate, arching fronds "
        "that bring a vibrant tropical feel to any room or workspace. Known for its air-purifying "
        "qualities, this low-maintenance palm thrives in bright indirect sunlight with regular moderate watering. "
        "An ideal addition for plant enthusiasts seeking enduring greenery.</p>"
    )
    product = {
        "id": "p1",
        "title": "Areca Palm - Small",
        "descriptionHtml": good_text,
    }

    res = await DescriptionGenerator.generate_proposal(product)
    assert res["is_updated"] is False
    assert res["proposed_value"] is None
    assert "already comprehensive" in res["reason"]


# ---------------------------------------------------------------------------
# 2. SEO Evaluation & Generator Separation
# ---------------------------------------------------------------------------

def test_seo_evaluator_evaluates_title_and_description_independently():
    """Verify SEO title and description are classified and evaluated separately."""
    # Both missing
    eval_missing = SeoEvaluator.evaluate({"seo": {"title": "", "description": ""}})
    assert eval_missing["title_evaluation"]["status"] == FieldQualityStatus.MISSING.value
    assert eval_missing["description_evaluation"]["status"] == FieldQualityStatus.MISSING.value
    assert eval_missing["needs_improvement"] is True

    # Good title, weak description (too short)
    eval_partial = SeoEvaluator.evaluate({
        "seo": {
            "title": "Small Areca Palm Indoor Plant | Mira Nursery",  # 46 chars -> good
            "description": "Buy a plant.",  # 12 chars -> weak (<70)
        }
    })
    assert eval_partial["title_evaluation"]["status"] == FieldQualityStatus.GOOD.value
    assert eval_partial["description_evaluation"]["status"] == FieldQualityStatus.WEAK.value
    assert eval_partial["needs_improvement"] is True


@pytest.mark.asyncio
async def test_seo_generator_never_touches_description_html(monkeypatch):
    """Verify SEO generator only updates seo fields, strictly avoiding descriptionHtml."""
    product = {
        "id": "p-seo",
        "title": "Areca Palm - Small",
        "vendor": "Mira Nursery",
        "productType": "Indoor Plants",
        "descriptionHtml": "<p>Existing description text.</p>",
        "seo": {"title": "", "description": ""},
    }

    async def fake_ai(prompt):
        return '{"seo_title_suggestion": "Areca Palm - Small | Mira Nursery", "seo_description_suggestion": "Buy the Small Areca Palm from Mira Nursery. An elegant, air-purifying indoor plant that flourishes in bright indirect light."}'

    monkeypatch.setattr("app.agent_guides.seo.generator.generate_gemini_text", fake_ai)

    res = await SeoGenerator.generate_proposal(product)
    assert res["is_updated"] is True
    assert "seo" in res["proposed_updates"]
    assert "title" in res["proposed_updates"]["seo"]
    assert "description" in res["proposed_updates"]["seo"]
    # Critical: descriptionHtml MUST NOT be present in proposed updates
    assert "descriptionHtml" not in res["proposed_updates"]


# ---------------------------------------------------------------------------
# 3. Product Title Evaluation & Suggester
# ---------------------------------------------------------------------------

def test_title_evaluator_detects_casing_and_length_issues():
    """Verify title evaluator flags all-caps, short titles, and preserves clean titles."""
    # 1. Missing
    assert TitleEvaluator.evaluate({"title": ""})["status"] == FieldQualityStatus.MISSING.value

    # 2. ALL CAPS -> WEAK
    caps_res = TitleEvaluator.evaluate({"title": "ARECA PALM SMALL INDOOR PLANT"})
    assert caps_res["status"] == FieldQualityStatus.WEAK.value
    assert any("all caps" in i.lower() for i in caps_res["issues"])

    # 3. Too short -> WEAK
    short_res = TitleEvaluator.evaluate({"title": "Pot"})
    assert short_res["status"] == FieldQualityStatus.WEAK.value

    # 4. Good title
    good_res = TitleEvaluator.evaluate({"title": "Areca Palm - Small Indoor Plant"})
    assert good_res["status"] == FieldQualityStatus.GOOD.value
    assert good_res["needs_improvement"] is False


@pytest.mark.asyncio
async def test_title_suggester_normalizes_casing_without_unnecessary_ai():
    """Verify title suggester fixes all-caps deterministically to Title Case."""
    product = {"title": "ARECA PALM - SMALL"}
    res = await TitleSuggester.suggest_proposal(product)
    assert res["is_updated"] is True
    assert res["proposed_value"] == "Areca Palm - Small"
    assert "casing" in res["reason"].lower()


@pytest.mark.asyncio
async def test_title_suggester_preserves_good_title():
    """Verify title suggester does not alter a title that is already good."""
    product = {"title": "Ceramic Glazed Plant Pot - Olive Green"}
    res = await TitleSuggester.suggest_proposal(product)
    assert res["is_updated"] is False
    assert res["proposed_value"] is None


# ---------------------------------------------------------------------------
# 4. Product Image Evaluator & Recommender
# ---------------------------------------------------------------------------

def test_image_evaluator_coverage_and_alt_text():
    """Verify image evaluation: missing (0), weak (1-2 or missing alt), good (3+ with alt)."""
    # 0 images -> MISSING
    assert ImageEvaluator.evaluate({"images": {"nodes": []}})["status"] == FieldQualityStatus.MISSING.value

    # 1 image without alt text -> WEAK
    weak_res = ImageEvaluator.evaluate({
        "images": {"nodes": [{"url": "https://example.com/1.jpg", "altText": ""}]}
    })
    assert weak_res["status"] == FieldQualityStatus.WEAK.value
    assert weak_res["missing_alt_count"] == 1

    # 3 images with alt text -> GOOD
    good_res = ImageEvaluator.evaluate({
        "images": {
            "nodes": [
                {"url": "https://example.com/1.jpg", "altText": "Front view"},
                {"url": "https://example.com/2.jpg", "altText": "Lifestyle angle"},
                {"url": "https://example.com/3.jpg", "altText": "Detail texture"},
            ]
        }
    })
    assert good_res["status"] == FieldQualityStatus.GOOD.value
    assert good_res["needs_improvement"] is False


def test_image_recommender_produces_actionable_photography_guidance():
    """Verify image recommender produces merchant photography guidance and NO synthetic uploads."""
    product = {
        "title": "Handcrafted Leather Tote",
        "productType": "Bags",
        "images": {"nodes": [{"url": "https://example.com/bag.jpg", "altText": ""}]},
    }

    res = ImageRecommender.recommend(product)
    assert res["needs_improvement"] is True
    assert len(res["recommendations"]) >= 2
    # Check that recommendations advise specific photographic angles & alt text
    rec_texts = [r["recommendation"].lower() for r in res["recommendations"]]
    assert any("lifestyle" in t or "detail" in t for t in rec_texts)
    assert any("alt text" in t for t in rec_texts)


# ---------------------------------------------------------------------------
# 5. Central GuidanceDispatcher
# ---------------------------------------------------------------------------

def test_dispatcher_evaluates_entire_product_readiness():
    """Verify dispatcher runs comprehensive assessment across description, seo, title, and images."""
    dispatcher = get_guidance_dispatcher()
    product = {
        "id": "p-101",
        "title": "ARECA PALM",  # weak casing
        "descriptionHtml": "<p>Add a palm.</p>",  # weak description
        "seo": {"title": "", "description": ""},  # missing seo
        "images": {"nodes": []},  # missing images
    }

    report = dispatcher.evaluate_product(product)
    assert report["overall_status"] == "needs_attention"
    assert "descriptionHtml" in report["fields_needing_improvement"]
    assert "seo" in report["fields_needing_improvement"]
    assert "title" in report["fields_needing_improvement"]
    assert "media" in report["fields_needing_improvement"]

    # All 4 domain evaluations are present
    assert "description" in report["evaluations"]
    assert "seo" in report["evaluations"]
    assert "title" in report["evaluations"]
    assert "image" in report["evaluations"]


@pytest.mark.asyncio
async def test_dispatcher_targets_specific_field_without_cross_contamination(monkeypatch):
    """Verify dispatcher targeted to title only does NOT produce SEO or description changes."""
    dispatcher = GuidanceDispatcher()
    product = {
        "id": "p-102",
        "title": "MINIMALIST CERAMIC VASE",
        "descriptionHtml": "<p>Short.</p>",
        "seo": {"title": "", "description": ""},
        "images": {"nodes": []},
    }

    # Dispatch for title only
    res = await dispatcher.generate_proposals(
        product,
        target_fields=["title"],
        improvement_type="title",
    )

    assert "title" in res["proposed_updates"]
    # Critical: neither description nor SEO should be generated
    assert "descriptionHtml" not in res["proposed_updates"]
    assert "seo" not in res["proposed_updates"]
