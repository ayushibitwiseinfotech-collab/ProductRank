"""Tests for Product Price and Product Image Alt Text proposals, approval, verification, and Undo."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.agent.proposals import builder, executor, verifier
from app.agent.recommender import prepare_description_proposal
from app.repositories.undo_snapshots import _extract_field_map, _to_shopify_updates
from app.shopify.mutations import update_product_variant_prices


def _sample_product(*, multi_variant=False, empty_alt=True):
    variants = (
        [
            {"id": "gid://shopify/ProductVariant/101", "title": "500ml", "price": "250.00"},
            {"id": "gid://shopify/ProductVariant/102", "title": "1L", "price": "450.00"},
        ]
        if multi_variant
        else [{"id": "gid://shopify/ProductVariant/101", "title": "Default Title", "price": "250.00"}]
    )
    media_nodes = [
        {
            "id": "gid://shopify/MediaImage/201",
            "status": "READY",
            "image": {
                "url": "https://cdn.shopify.com/img1.jpg",
                "altText": "" if empty_alt else "Tropical fruit juice bottle",
            },
        },
        {
            "id": "gid://shopify/MediaImage/202",
            "status": "READY",
            "image": {
                "url": "https://cdn.shopify.com/img2.jpg",
                "altText": "" if empty_alt else "Back nutrition label",
            },
        },
    ]
    return {
        "id": "gid://shopify/Product/1001",
        "title": "Tropical Fruit Juice",
        "handle": "tropical-fruit-juice",
        "descriptionHtml": "<p>Refreshing tropical juice.</p>",
        "productType": "Beverages",
        "tags": ["juice", "tropical"],
        "seo": {"title": "Tropical Fruit Juice", "description": "Buy tropical fruit juice online."},
        "featuredImage": media_nodes[0]["image"],
        "images": {"nodes": [m["image"] for m in media_nodes]},
        "media": {"nodes": media_nodes},
        "variants": {"nodes": variants},
        "priceRangeV2": {
            "minVariantPrice": {"amount": "250.00", "currencyCode": "INR"},
            "maxVariantPrice": {"amount": "450.00" if multi_variant else "250.00", "currencyCode": "INR"},
        },
    }


def test_single_and_multi_variant_price_assessment_and_unchanged_indicator():
    single_prod = _sample_product(multi_variant=False)
    sections_single = builder.build_proposal_field_assessments(single_prod, None, {"proposed_updates": {}})
    price_sec = next(s for s in sections_single if s["key"] == "price")
    assert price_sec["before"] == "250.00 INR"
    assert price_sec["after"] == "250.00 INR"
    assert "No changes recommended" in price_sec["reason"]

    multi_prod = _sample_product(multi_variant=True)
    sections_multi = builder.build_proposal_field_assessments(multi_prod, None, {"proposed_updates": {}})
    price_multi = next(s for s in sections_multi if s["key"] == "price")
    assert "500ml: 250.00 INR" in price_multi["before"]
    assert "1L: 450.00 INR" in price_multi["before"]
    assert price_multi["after"] == price_multi["before"]


def test_image_alt_text_proposal_handles_empty_and_multiple_images_without_mutating_shopify():
    product = _sample_product(multi_variant=False, empty_alt=True)
    proposal = asyncio.run(
        prepare_description_proposal(
            product,
            improvement_type="image_alt_text",
            target_fields=["image_alt_text"],
            message="Improve image alt text",
        )
    )
    alt_updates = proposal["proposed_updates"]["image_alt_text"]
    assert len(alt_updates) == 2
    assert alt_updates[0]["media_id"] == "gid://shopify/MediaImage/201"
    assert alt_updates[0]["before_alt"] == ""
    assert "Tropical Fruit Juice" in alt_updates[0]["after_alt"]
    assert alt_updates[1]["media_id"] == "gid://shopify/MediaImage/202"
    assert alt_updates[1]["image_url"] == "https://cdn.shopify.com/img2.jpg"

    sections = builder.build_proposal_field_assessments(product, None, proposal)
    alt_sec = next(s for s in sections if s["key"] == "image_alt_text")
    assert alt_sec["is_editable"] is True
    assert len(alt_sec["image_items"]) == 2
    assert "No existing value in Shopify" in alt_sec["before"]


def test_variant_price_mutation_and_readback_verification():
    calls = []

    async def fake_graphql(query, variables, include_response=False):
        calls.append((query, variables))
        return {
            "data": {
                "productVariantsBulkUpdate": {
                    "product": {"id": "gid://shopify/Product/1001"},
                    "productVariants": [{"id": "gid://shopify/ProductVariant/101", "title": "Default Title", "price": "299.00"}],
                    "userErrors": [],
                }
            },
            "errors": [],
        }

    res = asyncio.run(
        update_product_variant_prices(
            fake_graphql,
            None,
            "gid://shopify/Product/1001",
            [{"variant_id": "gid://shopify/ProductVariant/101", "after_price": "299.00"}],
            return_response=True,
        )
    )
    assert len(calls) == 1
    assert "productVariantsBulkUpdate" in calls[0][0]
    assert res["variants"][0]["price"] == "299.00"

    # Read-back verification passes when Shopify returns 299.00 and fails on mismatch
    saved_ok = _sample_product(multi_variant=False)
    saved_ok["variants"]["nodes"][0]["price"] = "299.00"
    comp_ok = verifier._compare_approved_fields(
        saved_ok,
        {"price": [{"variant_id": "gid://shopify/ProductVariant/101", "after_price": "299.00"}]},
    )
    assert comp_ok["price"]["status"] == "successful"

    saved_bad = _sample_product(multi_variant=False)
    comp_bad = verifier._compare_approved_fields(
        saved_bad,
        {"price": [{"variant_id": "gid://shopify/ProductVariant/101", "after_price": "299.00"}]},
    )
    assert comp_bad["price"]["status"] == "failed"


def test_undo_extraction_and_restoration_for_price_and_image_alt_text():
    live = _sample_product(multi_variant=False, empty_alt=False)
    extracted = _extract_field_map(live, ["price", "image_alt_text"])
    assert extracted["price"][0]["price"] == "250.00"
    assert extracted["image_alt_text"][0]["before_alt"] == "Tropical fruit juice bottle"

    restoration = _to_shopify_updates(
        ["price", "image_alt_text"],
        {
            "price": [{"variant_id": "gid://shopify/ProductVariant/101", "before_price": "250.00"}],
            "image_alt_text": [{"media_id": "gid://shopify/MediaImage/201", "image_url": "https://cdn.shopify.com/img1.jpg", "before_alt": ""}],
        },
    )
    assert restoration["price"][0]["after_price"] == "250.00"
    assert restoration["image_alt_text"][0]["after_alt"] == ""
