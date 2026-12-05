from __future__ import annotations

import asyncio

from app.agent.auditor import audit_product, audit_products
from app.agent.intent_router import classify_message, classify_product_intent
from app.agent.proposals import builder, executor, verifier
from app.agent.workflows import proposal_approval
from app.repositories.undo_snapshots import (
    _extract_field_map,
    _to_shopify_updates,
    _values_equal,
)
from app.shopify.mutations import update_product_variant_quality


def _product(variants=None):
    return {
        "id": "gid://shopify/Product/1001",
        "title": "Monster Energy Green 473ml",
        "handle": "monster-energy-green-473ml",
        "vendor": "Monster",
        "productType": "Energy Drink",
        "status": "ACTIVE",
        "descriptionHtml": "",
        "tags": [],
        "seo": {"title": "", "description": ""},
        "featuredImage": {"url": "https://cdn.shopify.com/green.jpg", "altText": ""},
        "images": {"nodes": [{
            "id": "gid://shopify/MediaImage/201",
            "url": "https://cdn.shopify.com/green.jpg",
            "altText": "",
        }]},
        "media": {"nodes": [{
            "id": "gid://shopify/MediaImage/201",
            "alt": "",
            "status": "READY",
            "image": {
                "url": "https://cdn.shopify.com/green.jpg",
                "altText": "",
            },
        }]},
        "variants": {"nodes": variants or [{
            "id": "gid://shopify/ProductVariant/301",
            "title": "Default Title",
            "sku": "",
            "barcode": "",
            "selectedOptions": [],
            "inventoryItem": {
                "requiresShipping": True,
                "measurement": {"weight": None},
            },
        }]},
        "priceRangeV2": {
            "minVariantPrice": {"amount": "1.00", "currencyCode": "USD"},
            "maxVariantPrice": {"amount": "1.00", "currencyCode": "USD"},
        },
    }


def test_auditor_detects_missing_alt_sku_and_invalid_weight():
    result = audit_product(_product())
    statuses = {field["field"]: field for field in result["fields"]}

    assert statuses["images"]["value"]["missing_alt_text"] == 1
    assert statuses["sku"]["status"] == "issue"
    assert statuses["weight"]["status"] == "issue"


def test_quality_intent_routes_alt_sku_and_weight_without_image_replacement():
    intent = classify_product_intent(
        "Fix missing image alt text, SKU, and weight for Monster Energy Green 473ml."
    )
    assert intent["improvement_type"] == "product_quality"
    assert set(intent["target_fields"]) == {"image_alt_text", "sku", "weight"}
    assert classify_message("Update the SKU for this product.") != "unsupported_mutation"


def test_auditor_marks_storewide_duplicate_skus_for_each_product():
    products = [
        _product([{
            "id": "gid://shopify/ProductVariant/301",
            "title": "Default Title",
            "sku": "DUP-1",
            "inventoryItem": {"measurement": {"weight": {"value": 20, "unit": "GRAMS"}}},
        }]),
        {
            **_product(),
            "id": "gid://shopify/Product/1002",
            "variants": {"nodes": [{
                "id": "gid://shopify/ProductVariant/302",
                "title": "Default Title",
                "sku": "dup-1",
                "inventoryItem": {"measurement": {"weight": {"value": 20, "unit": "GRAMS"}}},
            }]},
        },
    ]

    local_scores = [audit_product(product)["readiness_score"] for product in products]
    results = audit_products(products)["results"]
    assert all(
        next(field for field in result["fields"] if field["field"] == "sku")["status"]
        == "issue"
        for result in results
    )
    assert all(
        result["readiness_score"] < local_score
        for result, local_score in zip(results, local_scores)
    )


def test_missing_weight_remains_visible_beside_independent_quality_changes():
    product = _product()
    proposal = {
        "improvement_type": "product_quality",
        "target_fields": ["image_alt_text", "sku", "weight"],
        "proposed_updates": {
            "image_alt_text": [{
                "media_id": "gid://shopify/MediaImage/201",
                "before_alt": "",
                "after_alt": "Monster Energy Green 473ml",
            }],
            "sku": [{
                "variant_id": "gid://shopify/ProductVariant/301",
                "before_sku": "",
                "after_sku": "MONSTER-GREEN",
            }],
        },
        "missing_information": [
            "Provide the actual measured variant weight and unit (g, kg, oz, or lb)."
        ],
        "field_reasons": {
            "weight": "Awaiting the actual measured weight; no estimate was used.",
        },
    }

    sections = builder.build_proposal_field_assessments(product, None, proposal)
    weight_section = next(section for section in sections if section["key"] == "weight")
    assert weight_section["field_status"] == "requires_additional_information"
    assert "actual measured weight" in weight_section["reason"]


def test_weight_input_requires_positive_measured_mass_and_preserves_decimal():
    assert builder.parse_merchant_weight("Weight is 0.125 kg") == {
        "value": "0.125",
        "unit": "KILOGRAMS",
        "display": "0.125 kg",
    }
    assert builder.parse_merchant_weight("0 g")["error"]
    assert builder.parse_merchant_weight("-2 oz")["error"]
    assert builder.parse_merchant_weight("473 ml")["error"]
    assert builder.parse_merchant_weight("473 ml")["error"] != "473 g"
    assert builder.parse_merchant_weight("473") is None
    assert builder.parse_merchant_weight("Monster Green weighs 24.5 g")["value"] == "24.5"


def test_sku_candidate_rechecks_collisions_and_keeps_original_until_approval():
    product = _product()
    collision = {"id": "gid://shopify/ProductVariant/999"}
    calls = []

    class FakeShopify:
        async def get_variant_sku_samples(self):
            return ["ABC-1", "DEF-2", "GHI-3"]

        async def find_variants_by_sku(self, sku):
            calls.append(sku)
            return [
                collision
            ] if sku == "MONSTER-ENERGY-GREEN-473ML-ENERGY-DRINK" else []

    updates, reason = asyncio.run(builder._build_sku_updates(product, FakeShopify()))
    assert updates[0]["before_sku"] == ""
    assert updates[0]["after_sku"] == "MONSTER-ENERGY-GREEN-473ML-ENERGY-DRINK-2"
    assert reason.startswith("Suggestion; follows the store's observed")
    assert calls.count("MONSTER-ENERGY-GREEN-473ML-ENERGY-DRINK") >= 1
    assert product["variants"]["nodes"][0]["sku"] == ""


def test_existing_duplicate_sku_is_only_proposed_for_replacement():
    product = _product()
    product["variants"]["nodes"][0]["sku"] = "DUPLICATE"

    class FakeShopify:
        async def get_variant_sku_samples(self):
            return []

        async def find_variants_by_sku(self, sku):
            if sku == "DUPLICATE":
                return [{"id": "gid://shopify/ProductVariant/999"}]
            return []

    updates, reason = asyncio.run(builder._build_sku_updates(product, FakeShopify()))
    assert updates[0]["before_sku"] == "DUPLICATE"
    assert updates[0]["after_sku"] != "DUPLICATE"
    assert reason.startswith("Suggestion only")
    assert product["variants"]["nodes"][0]["sku"] == "DUPLICATE"


def test_alt_text_readback_uses_the_proposed_media_id():
    updates = {
        "image_alt_text": [{
            "media_id": "gid://shopify/MediaImage/201",
            "image_url": "https://cdn.shopify.com/green.jpg",
            "before_alt": "",
            "after_alt": "Monster Energy Green 473ml (Monster, Energy Drink)",
        }]
    }
    product = _product()
    product["media"]["nodes"][0]["alt"] = updates["image_alt_text"][0]["after_alt"]
    assert verifier._compare_approved_fields(product, updates)["image_alt_text"]["status"] == "successful"

    product["media"]["nodes"][0]["id"] = "gid://shopify/MediaImage/202"
    assert verifier._compare_approved_fields(product, updates)["image_alt_text"]["status"] == "failed"


def test_variant_sku_and_weight_mutation_targets_only_the_requested_variant():
    calls = []

    async def fake_graphql(query, variables, include_response=False):
        calls.append((query, variables))
        return {
            "data": {
                "productVariantsBulkUpdate": {
                    "productVariants": [{
                        "id": "gid://shopify/ProductVariant/301",
                        "sku": "MONSTER-GREEN",
                        "inventoryItem": {
                            "measurement": {
                                "weight": {"value": 473.5, "unit": "GRAMS"}
                            }
                        },
                    }],
                    "userErrors": [],
                }
            },
            "errors": [],
        }

    result = asyncio.run(update_product_variant_quality(
        fake_graphql,
        None,
        "gid://shopify/Product/1001",
        [{
            "variant_id": "gid://shopify/ProductVariant/301",
            "after_sku": "MONSTER-GREEN",
            "after_weight": {"value": "473.5", "unit": "GRAMS"},
        }],
        return_response=True,
    ))

    variants_input = calls[0][1]["variants"]
    assert variants_input == [{
        "id": "gid://shopify/ProductVariant/301",
        "inventoryItem": {
            "sku": "MONSTER-GREEN",
            "measurement": {
                "weight": {"value": 473.5, "unit": "GRAMS"}
            },
        },
    }]
    assert not result["user_errors"]
    assert "productVariantsBulkUpdate" in calls[0][0]


def test_variant_readback_verifies_sku_and_weight_on_the_intended_variant():
    product = _product()
    variant = product["variants"]["nodes"][0]
    variant["sku"] = "MONSTER-GREEN"
    variant["inventoryItem"]["measurement"]["weight"] = {
        "value": 473.5,
        "unit": "GRAMS",
    }
    updates = {
        "sku": [{"variant_id": variant["id"], "after_sku": "MONSTER-GREEN"}],
        "weight": [{
            "variant_id": variant["id"],
            "after_weight": {"value": "473.50", "unit": "GRAMS"},
        }],
    }
    comparisons = verifier._compare_approved_fields(product, updates)
    assert comparisons["sku"]["status"] == "successful"
    assert comparisons["weight"]["status"] == "successful"

    updates["weight"][0]["variant_id"] = "gid://shopify/ProductVariant/999"
    assert verifier._compare_approved_fields(product, updates)["weight"]["status"] == "failed"


def test_undo_restores_original_sku_and_missing_weight():
    product = _product()
    product["variants"]["nodes"][0]["sku"] = "MERCHANT-GREEN"
    product["variants"]["nodes"][0]["inventoryItem"]["measurement"]["weight"] = {
        "value": 473.5,
        "unit": "GRAMS",
    }
    original = _extract_field_map(product, ["sku", "weight"])
    original["sku"][0]["sku"] = ""
    original["weight"][0]["weight"] = None

    restoration = _to_shopify_updates(["sku", "weight"], original)
    assert restoration["sku"][0]["after_sku"] == ""
    assert restoration["weight"][0]["after_weight"] is None
    assert restoration["weight"][0]["allow_invalid_weight_restore"] is True
    restoration["sku"][0]["before_sku"] = "MERCHANT-GREEN"
    restoration["weight"][0]["before_weight"] = {
        "value": 473.5,
        "unit": "GRAMS",
    }
    assert executor._variant_quality_stale_fields(product, restoration) == []
    product["variants"]["nodes"][0]["sku"] = "EXTERNAL-CHANGE"
    assert executor._variant_quality_stale_fields(product, restoration) == ["sku"]
    assert _values_equal("weight", original["weight"], [{
        "variant_id": "gid://shopify/ProductVariant/301",
        "weight": None,
    }])


def test_measured_weight_followup_merges_without_approving(monkeypatch):
    proposal = {
        "proposal_id": "pending-1",
        "product_id": "gid://shopify/Product/1001",
        "improvement_type": "product_quality",
        "approval_status": "pending",
        "target_fields": ["image_alt_text", "sku"],
        "proposed_updates": {
            "image_alt_text": [{"media_id": "gid://shopify/MediaImage/201"}],
            "sku": [{"variant_id": "gid://shopify/ProductVariant/301"}],
        },
        "missing_information": [
            "Provide the actual measured variant weight and unit (g, kg, oz, or lb)."
        ],
    }
    task_result = {"proposals": [proposal]}
    transitions = []
    saved = []

    async def fake_create_proposal(product_id, **kwargs):
        assert product_id == proposal["product_id"]
        assert kwargs["target_fields"] == ["weight"]
        assert kwargs["message"] == "Weight is 0.4735 kg"
        return {
            **proposal,
            "proposed_updates": {
                **proposal["proposed_updates"],
                "weight": [{
                    "variant_id": "gid://shopify/ProductVariant/301",
                    "after_weight": {"value": "0.4735", "unit": "KILOGRAMS"},
                }],
            },
            "missing_information": [],
        }

    monkeypatch.setattr(
        "app.agent.service.create_shopify_facts_proposal_for_task",
        fake_create_proposal,
    )

    result = asyncio.run(proposal_approval.handle_pending_proposal(
        "Weight is 0.4735 kg",
        "conversation-1",
        {"_id": "task-1", "status": "awaiting_proposal_approval", "result": task_result},
        approve_fn=None,
        reject_fn=None,
        verify_fn=None,
        transition_fn=lambda **kwargs: transitions.append(kwargs) or True,
        get_task_fn=None,
        save_response_fn=lambda *args: saved.append(args) or {"status": args[3]},
        task_result_fn=lambda task: task["result"],
        is_approve_fn=lambda _: False,
        is_reject_fn=lambda _: False,
        update_decision_fn=None,
        application_id="app-1",
        shop_domain="test.myshopify.com",
        shopify_client=object(),
    ))

    merged = transitions[0]["result"]["proposals"][0]
    assert "weight" in merged["proposed_updates"]
    assert merged["proposed_updates"]["image_alt_text"]
    assert merged["proposed_updates"]["sku"]
    assert transitions[0]["new_status"] == "awaiting_proposal_approval"
    assert "No Shopify changes have been made" in saved[0][2]
    assert result["status"] == "awaiting_proposal_approval"


def test_weight_only_information_request_creates_pending_proposal_after_measurement(monkeypatch):
    proposal = {
        "proposal_id": None,
        "product_id": "gid://shopify/Product/1001",
        "improvement_type": "product_quality",
        "approval_status": "needs_information",
        "target_fields": ["weight"],
        "proposed_updates": {},
        "missing_information": [
            "Provide the actual measured variant weight and unit (g, kg, oz, or lb)."
        ],
    }
    task_result = {"proposals": [proposal]}
    transitions = []

    async def fake_create_proposal(product_id, **kwargs):
        assert kwargs["message"] == "Weight is 24 g"
        return {
            **proposal,
            "proposal_id": "pending-weight-1",
            "approval_status": "pending",
            "proposed_updates": {
                "weight": [{
                    "variant_id": "gid://shopify/ProductVariant/301",
                    "after_weight": {"value": "24", "unit": "GRAMS"},
                }],
            },
            "missing_information": [],
        }

    monkeypatch.setattr(
        "app.agent.service.create_shopify_facts_proposal_for_task",
        fake_create_proposal,
    )
    asyncio.run(proposal_approval.handle_pending_proposal(
        "24 g",
        "conversation-1",
        {"_id": "task-2", "status": "awaiting_information", "result": task_result},
        approve_fn=None,
        reject_fn=None,
        verify_fn=None,
        transition_fn=lambda **kwargs: transitions.append(kwargs) or True,
        get_task_fn=None,
        save_response_fn=lambda *args: {"status": args[3], "result": args[4]},
        task_result_fn=lambda task: task["result"],
        is_approve_fn=lambda _: False,
        is_reject_fn=lambda _: False,
        update_decision_fn=None,
        application_id="app-1",
        shop_domain="test.myshopify.com",
        shopify_client=object(),
    ))

    assert transitions[0]["new_status"] == "awaiting_proposal_approval"
    assert transitions[0]["result"]["proposals"][0]["approval_status"] == "pending"
    assert transitions[0]["result"]["proposals"][0]["proposed_updates"]["weight"]


def test_invalid_weight_followup_never_creates_proposal(monkeypatch):
    called = []
    proposal = {
        "product_id": "gid://shopify/Product/1001",
        "improvement_type": "product_quality",
        "approval_status": "needs_information",
        "target_fields": ["weight"],
        "proposed_updates": {},
        "missing_information": [
            "Provide the actual measured variant weight and unit (g, kg, oz, or lb)."
        ],
    }

    async def forbidden_create_proposal(*args, **kwargs):
        called.append(True)
        raise AssertionError("Invalid weight must not create a proposal.")

    monkeypatch.setattr(
        "app.agent.service.create_shopify_facts_proposal_for_task",
        forbidden_create_proposal,
    )
    response = asyncio.run(proposal_approval.handle_pending_proposal(
        "0 g",
        "conversation-1",
        {
            "_id": "task-3",
            "status": "awaiting_information",
            "result": {"proposals": [proposal]},
        },
        approve_fn=None,
        reject_fn=None,
        verify_fn=None,
        transition_fn=lambda **kwargs: True,
        get_task_fn=None,
        save_response_fn=lambda *args: {"message": args[2], "status": args[3]},
        task_result_fn=lambda task: task["result"],
        is_approve_fn=lambda _: False,
        is_reject_fn=lambda _: False,
        update_decision_fn=None,
        application_id="app-1",
        shop_domain="test.myshopify.com",
        shopify_client=object(),
    ))

    assert not called
    assert response["status"] == "awaiting_information"
    assert "greater than zero" in response["message"]
