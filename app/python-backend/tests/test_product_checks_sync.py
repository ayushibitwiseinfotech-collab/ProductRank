"""
Regression tests for Product Checks synchronization after live Shopify verification
(Orange Fizz Soda scenario).
"""

import pytest

from app.agent.auditor import audit_product
from app.agent.confirmation import (
    _build_verified_product_readiness,
    _sync_audit_rows,
    sync_conversation_audit_messages,
)


def _orange_fizz_before():
    return {
        "id": "gid://shopify/Product/777001",
        "title": "Orange Fizz Soda",
        "handle": "orange-fizz-soda",
        "status": "ACTIVE",
        "descriptionHtml": "",
        "seo": {"title": "", "description": ""},
        "tags": ["soda", "orange", "beverage"],
        "productType": "Soda",
        "images": {"nodes": [{"url": "https://cdn.example.com/orange-fizz.jpg", "altText": "Orange Fizz Soda"}]},
        "variants": {"nodes": [{"price": "2.99", "inventoryQuantity": 50, "availableForSale": True}]},
    }


def _orange_fizz_after(*, good_desc=True, good_seo_title=True, good_seo_desc=True):
    desc = (
        "<p>Refresh your day with Orange Fizz Soda, a crisp sparkling beverage crafted for citrus lovers. "
        "Enjoy bright orange flavor served chilled at home, at work, or during social gatherings with friends and family. "
        "Carefully bottled for convenient everyday enjoyment, this refreshing soda pairs well with meals, snacks, and warm afternoons.</p>"
        if good_desc
        else "<p>Short soda.</p>"
    )
    return {
        "id": "gid://shopify/Product/777001",
        "title": "Orange Fizz Soda",
        "handle": "orange-fizz-soda",
        "status": "ACTIVE",
        "descriptionHtml": desc,
        "seo": {
            "title": "Orange Fizz Soda | Sparkling Citrus Beverage" if good_seo_title else "",
            "description": (
                "Shop Orange Fizz Soda, a refreshing sparkling orange beverage available now for fast online delivery."
                if good_seo_desc
                else ""
            ),
        },
        "tags": ["soda", "orange", "beverage"],
        "productType": "Soda",
        "images": {"nodes": [{"url": "https://cdn.example.com/orange-fizz.jpg", "altText": "Orange Fizz Soda"}]},
        "variants": {"nodes": [{"price": "2.99", "inventoryQuantity": 50, "availableForSale": True}]},
    }


def _field_status(audit_row: dict, field_name: str) -> str | None:
    for f in audit_row.get("fields") or []:
        if f.get("field") == field_name:
            return f.get("status")
    return None


@pytest.mark.asyncio
async def test_orange_fizz_verified_update_recalculates_product_checks_and_score():
    before_audit = audit_product(_orange_fizz_before())
    assert _field_status(before_audit, "description") == "issue"
    assert before_audit["seo_title_status"] == "issue"
    assert before_audit["seo_description_status"] == "issue"

    after_product = _orange_fizz_after()
    after_audit = audit_product(after_product)

    approval_result = {
        "approval_status": "approved",
        "verified": True,
        "product_id": "777001",
        "readiness_refresh": {
            "status": "completed",
            "report": {"results": [after_audit]},
        },
    }

    updated = await _build_verified_product_readiness(approval_result, "777001")
    assert updated is not None
    assert _field_status(updated, "description") == "ok"
    assert updated["seo_title_status"] == "ok"
    assert updated["seo_description_status"] == "ok"
    assert updated["readiness_score"] > before_audit["readiness_score"]

    # Cached audit_results are replaced with refreshed evaluation
    synced = _sync_audit_rows([before_audit], updated)
    assert _field_status(synced[0], "description") == "ok"
    assert synced[0]["seo_title_status"] == "ok"
    assert synced[0]["seo_description_status"] == "ok"


@pytest.mark.asyncio
async def test_poor_field_retains_warning_even_after_verified_update():
    after_product = _orange_fizz_after(good_desc=False, good_seo_title=True, good_seo_desc=False)
    approval_result = {
        "approval_status": "approved",
        "verified": True,
        "product_id": "777001",
        "verified_product": after_product,
    }

    updated = await _build_verified_product_readiness(approval_result, "777001")
    assert updated is not None
    assert _field_status(updated, "description") == "issue"
    assert updated["seo_title_status"] == "ok"
    assert updated["seo_description_status"] == "issue"


@pytest.mark.asyncio
async def test_failed_verification_does_not_update_product_checks():
    approval_result = {
        "approval_status": "verification_failed",
        "verified": False,
        "product_id": "777001",
    }
    updated = await _build_verified_product_readiness(approval_result, "777001")
    assert updated is None


@pytest.mark.asyncio
async def test_premium_citrus_soda_glass_bottle_full_sync_and_page_refresh():
    gid = "gid://shopify/Product/15403642847467"
    before_prod = {
        "id": gid,
        "title": "Premium Citrus Soda Glass Bottle",
        "handle": "premium-citrus-soda-glass-bottle",
        "status": "ACTIVE",
        "descriptionHtml": "",
        "seo": {"title": "", "description": ""},
        "tags": ["soda", "citrus"],
        "productType": "Soft Drink",
        "images": {"nodes": [{"url": "https://cdn.example.com/citrus.jpg", "altText": ""}]},
        "variants": {"nodes": [{"price": "7.50", "inventoryQuantity": 50, "availableForSale": True}]},
    }
    after_prod = {
        **before_prod,
        "descriptionHtml": (
            "<p>Quench your thirst with our Premium Citrus Soda Glass Bottle by AyuSplash. "
            "This refreshing soft drink is bottled in a convenient 300 ml glass container, "
            "making it ideal for serving chilled at meals, parties, or everyday gatherings.</p>"
            "<ul><li>Refreshing citrus flavor profile</li>"
            "<li>Packaged in a premium 300 ml glass bottle</li>"
            "<li>Perfect for chilling and serving on any occasion</li></ul>"
        ),
        "seo": {
            "title": "Premium Citrus Soda Glass Bottle | AyuSplash",
            "description": "Shop AyuSplash premium citrus soda in a 300 ml glass bottle. Ideal for serving chilled at meals or gatherings. Order your refreshing soft drink today.",
        },
    }

    before_audit = audit_product(before_prod)
    assert _field_status(before_audit, "description") == "issue"
    assert before_audit["seo_title_status"] == "issue"
    assert before_audit["seo_description_status"] == "issue"

    # 1. Missing readiness_refresh falls back to verified_product
    approval_result = {
        "approval_status": "approved",
        "verified": True,
        "product_id": "15403642847467",
        "verified_product": after_prod,
    }
    updated = await _build_verified_product_readiness(approval_result, "15403642847467")
    assert updated is not None
    assert _field_status(updated, "description") == "ok"
    assert updated["seo_title_status"] == "ok"
    assert updated["seo_description_status"] == "ok"
    assert updated["readiness_score"] > before_audit["readiness_score"]

    # 2. Product ID mismatch does not overwrite unrelated products
    unrelated = {"product_id": "gid://shopify/Product/999999", "title": "Unrelated", "readiness_score": 40}
    synced = _sync_audit_rows([unrelated, before_audit], updated)
    assert synced[0]["readiness_score"] == 40
    assert synced[1]["readiness_score"] == updated["readiness_score"]

    # 3. Persisted conversation audit messages are updated in MongoDB so page refresh retains latest checks
    class FakeMsgCol:
        def __init__(self, docs):
            self.docs = docs

        def find(self, query):
            return [d for d in self.docs if d.get("conversation_id") == query.get("conversation_id")]

        def update_one(self, flt, upd):
            for d in self.docs:
                if d.get("_id") == flt.get("_id"):
                    d.update(upd.get("$set", {}))

    saved_docs = [
        {
            "_id": "m1",
            "conversation_id": "conv-citrus",
            "result": {
                "audit_results": [before_audit],
                "candidates": [{**before_audit, "product_id": "15403642847467"}],
            },
        }
    ]
    count = sync_conversation_audit_messages("conv-citrus", updated, msg_collection=FakeMsgCol(saved_docs))
    assert count == 1
    refreshed_row = saved_docs[0]["result"]["audit_results"][0]
    refreshed_cand = saved_docs[0]["result"]["candidates"][0]
    assert _field_status(refreshed_row, "description") == "ok"
    assert refreshed_row["seo_title_status"] == "ok"
    assert refreshed_cand["seo_description_status"] == "ok"
    assert refreshed_cand["readiness_score"] == updated["readiness_score"]
