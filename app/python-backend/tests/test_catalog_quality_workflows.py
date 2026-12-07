"""Targeted tests for Phases 2, 3, and 4: Store-Wide SKU, Weight, and Variant Management."""

import os
from types import SimpleNamespace

os.environ.setdefault("MONGODB_URI", "mongodb://127.0.0.1:27017/test_db")

from bson import ObjectId
from fastapi import HTTPException
import pytest

from app.api.v1 import agent_chat_routes
from app.services import catalog_quality_service as cq_mod


def run_coroutine(coro):
    """Drive a coroutine to completion without socket-bound event loops."""
    result = None
    while True:
        try:
            sub = coro.send(result)
            if hasattr(sub, "send"):
                result = run_coroutine(sub)
            else:
                result = sub
        except StopIteration as exc:
            return exc.value


class _FakeAuditCollection:
    def __init__(self):
        self.docs = []

    def insert_one(self, doc):
        d = dict(doc)
        if "_id" not in d:
            d["_id"] = ObjectId()
        self.docs.append(d)
        return SimpleNamespace(inserted_id=d["_id"])

    def find_one(self, query):
        for d in self.docs:
            if all(d.get(k) == v for k, v in query.items()):
                return dict(d)
        return None

    def find(self, query=None, projection=None):
        query = query or {}
        matched = []
        for d in self.docs:
            ok = True
            for k, v in query.items():
                if isinstance(v, dict) and "$in" in v:
                    if d.get(k) not in v["$in"]:
                        ok = False
                        break
                elif d.get(k) != v:
                    ok = False
                    break
            if ok:
                matched.append(dict(d))
        if projection:
            exclude = {k for k, v in projection.items() if not v}
            matched = [{k: v for k, v in d.items() if k not in exclude} for d in matched]

        class _Cursor:
            def __init__(self, items):
                self._items = items

            def sort(self, field, direction=-1):
                self._items.sort(key=lambda x: x.get(field) or "", reverse=(direction < 0))
                return self

            def limit(self, n):
                self._items = self._items[:n]
                return self

            def __iter__(self):
                return iter(self._items)

        return _Cursor(matched)

    def update_one(self, query, update):
        for d in self.docs:
            if all(d.get(k) == v for k, v in query.items()):
                if "$set" in update:
                    d.update(update["$set"])
                return SimpleNamespace(matched_count=1, modified_count=1)
        return SimpleNamespace(matched_count=0, modified_count=0)


class _FakeQualityShopifyClient:
    def __init__(self, *, fail_product_id: str | None = None, mismatch_weight: bool = False):
        self.fail_product_id = fail_product_id
        self.mismatch_weight = mismatch_weight
        self.mutations = []
        self.products = {
            "gid://shopify/Product/101": {
                "id": "gid://shopify/Product/101",
                "title": "Coconut Water 500ml",
                "handle": "coconut-water",
                "descriptionHtml": "<p>Available in 500ml and 1L sizes.</p>",
                "tags": ["500ml", "beverage"],
                "options": [
                    {"name": "Size", "values": ["500ml", "1L"]},
                    {"name": "Flavor", "values": ["Natural", "Lime"]},
                ],
                "variants": {
                    "nodes": [
                        {
                            "id": "gid://shopify/ProductVariant/1001",
                            "title": "500ml / Natural",
                            "sku": "",  # missing SKU
                            "selectedOptions": [
                                {"name": "Size", "value": "500ml"},
                                {"name": "Flavor", "value": "Natural"},
                            ],
                            "inventoryItem": {"measurement": {"weight": None}},  # missing weight
                        },
                        {
                            "id": "gid://shopify/ProductVariant/1002",
                            "title": "1L / Natural",
                            "sku": "CW-DUP",
                            "selectedOptions": [
                                {"name": "Size", "value": "1L"},
                                {"name": "Flavor", "value": "Natural"},
                            ],
                            "inventoryItem": {"measurement": {"weight": {"value": 0, "unit": "GRAMS"}}},  # zero weight
                        },
                    ]
                },
            },
            "gid://shopify/Product/102": {
                "id": "gid://shopify/Product/102",
                "title": "Mango Nectar",
                "handle": "mango-nectar",
                "descriptionHtml": "<p>Chilled mango nectar.</p>",
                "tags": [],
                "options": [{"name": "Title", "values": ["Default Title"]}],
                "variants": {
                    "nodes": [
                        {
                            "id": "gid://shopify/ProductVariant/2001",
                            "title": "Default Title",
                            "sku": "CW-DUP",  # duplicate SKU
                            "selectedOptions": [{"name": "Title", "value": "Default Title"}],
                            "inventoryItem": {"measurement": {"weight": {"value": -5, "unit": "GRAMS"}}},  # negative
                        },
                        {
                            "id": "gid://shopify/ProductVariant/2002",
                            "title": "Pack",
                            "sku": "BAD SKU!",  # invalid SKU
                            "selectedOptions": [],
                            "inventoryItem": {"measurement": {"weight": {"value": "abc", "unit": "GRAMS"}}},  # invalid
                        },
                    ]
                },
            },
        }

    async def get_all_products(self):
        return [dict(p) for p in self.products.values()]

    async def get_product_by_id(self, product_id):
        return dict(self.products[product_id])

    async def find_variants_by_sku(self, sku: str):
        matches = []
        for p in self.products.values():
            for v in p["variants"]["nodes"]:
                if str(v.get("sku") or "").strip().lower() == str(sku or "").strip().lower():
                    matches.append({"id": v["id"], "sku": v["sku"]})
        return matches

    async def update_product_variant_quality(self, product_id, variant_updates, *, return_response=False):
        self.mutations.append(("update_product_variant_quality", product_id, variant_updates))
        if self.fail_product_id and product_id == self.fail_product_id:
            return {"variants": [], "user_errors": [{"message": "Simulated Shopify error"}], "graphql_errors": []}
        nodes = self.products[product_id]["variants"]["nodes"]
        by_id = {v["id"]: v for v in nodes}
        for upd in variant_updates:
            v = by_id[upd["variant_id"]]
            if "after_sku" in upd:
                v["sku"] = upd["after_sku"]
            if "after_weight" in upd and not self.mismatch_weight:
                v["inventoryItem"]["measurement"]["weight"] = dict(upd["after_weight"])
        return {"variants": nodes, "user_errors": [], "graphql_errors": []}

    async def create_product_variants(self, product_id, variants_spec, *, return_response=False):
        self.mutations.append(("create_product_variants", product_id, variants_spec))
        nodes = self.products[product_id]["variants"]["nodes"]
        created = []
        for idx, spec in enumerate(variants_spec):
            new_v = {
                "id": f"gid://shopify/ProductVariant/900{idx}",
                "title": " / ".join(o["name"] for o in spec["optionValues"]),
                "sku": spec["sku"],
                "price": spec["price"],
                "barcode": spec["barcode"],
                "selectedOptions": [{"name": o["optionName"], "value": o["name"]} for o in spec["optionValues"]],
                "inventoryItem": {"measurement": {"weight": dict(spec["weight"])}},
            }
            nodes.append(new_v)
            created.append(new_v)
        return {"variants": created, "user_errors": [], "graphql_errors": []}


SHOP = "ayusplash.myshopify.com"


def test_sku_scan_collision_partial_failure_and_readback():
    fake_col = _FakeAuditCollection()
    client = _FakeQualityShopifyClient(fail_product_id="gid://shopify/Product/102")

    job = run_coroutine(
        cq_mod.scan_store_skus(
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert job["counts"]["missing"] == 1
    assert job["counts"]["duplicate"] == 1
    assert job["counts"]["invalid"] == 1
    assert len(job["items"]) == 3
    suggested_skus = [it["after_sku"] for it in job["items"]]
    assert len(set(suggested_skus)) == 3  # All generated SKUs are globally unique

    # Approval required
    with pytest.raises(ValueError, match="approval"):
        run_coroutine(
            cq_mod.apply_sku_proposals(
                job_id=job["job_id"],
                approved=False,
                apply_all=True,
                shopify_client=client,
                application_id="app_1",
                shop_domain=SHOP,
                audit_col=fake_col,
            )
        )

    # Collision with existing SKU must be blocked before mutation
    first_item = job["items"][0]
    collision_res = run_coroutine(
        cq_mod.apply_sku_proposals(
            job_id=job["job_id"],
            approved=True,
            approved_items=[{"variant_id": first_item["variant_id"], "after_sku": "CW-DUP"}],
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert collision_res["verified_count"] == 0
    assert collision_res["failed_count"] == 1
    assert "collision" in collision_res["job"]["items"][0]["error"].lower()

    # Reset item 0 to valid unique SKU and apply_all: Product 101 succeeds, Product 102 fails (partial success)
    fake_col.docs[0]["items"][0]["approval_status"] = "pending"
    fake_col.docs[0]["items"][0]["verification_status"] = "pending"
    fake_col.docs[0]["items"][0]["after_sku"] = "CW-101-01"
    partial = run_coroutine(
        cq_mod.apply_sku_proposals(
            job_id=job["job_id"],
            approved=True,
            apply_all=True,
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert partial["status"] == "partially_completed"
    assert partial["verified_count"] == 1
    assert partial["failed_count"] == 2

    # Duplicate explicit submission on already-verified variant must be rejected
    with pytest.raises(ValueError, match="already been approved and verified"):
        run_coroutine(
            cq_mod.apply_sku_proposals(
                job_id=job["job_id"],
                approved=True,
                approved_items=[{"variant_id": first_item["variant_id"], "after_sku": "CW-101-99"}],
                shopify_client=client,
                application_id="app_1",
                shop_domain=SHOP,
                audit_col=fake_col,
            )
        )


def test_weight_scan_never_invents_validates_merchant_input_and_verifies():
    fake_col = _FakeAuditCollection()
    client = _FakeQualityShopifyClient()

    job = run_coroutine(
        cq_mod.scan_store_weights(
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert job["counts"]["missing"] == 1
    assert job["counts"]["zero"] == 1
    assert job["counts"]["negative"] == 1
    assert job["counts"]["invalid"] == 1
    assert all(it["after_weight"] is None for it in job["items"])  # Never invented!

    with pytest.raises(ValueError, match="greater than zero"):
        cq_mod.submit_weight_proposals(
            job_id=job["job_id"],
            weight_entries=[{"variant_id": "gid://shopify/ProductVariant/1001", "value": 0, "unit": "GRAMS"}],
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )

    prop_res = cq_mod.submit_weight_proposals(
        job_id=job["job_id"],
        weight_entries=[
            {"variant_id": "gid://shopify/ProductVariant/1001", "value": 525, "unit": "GRAMS"},
        ],
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )
    assert prop_res["proposed_count"] == 1

    with pytest.raises(ValueError, match="approval"):
        run_coroutine(
            cq_mod.apply_weight_proposals(
                job_id=job["job_id"],
                approved=False,
                shopify_client=client,
                application_id="app_1",
                shop_domain=SHOP,
                audit_col=fake_col,
            )
        )

    applied = run_coroutine(
        cq_mod.apply_weight_proposals(
            job_id=job["job_id"],
            approved=True,
            approved_variant_ids=["gid://shopify/ProductVariant/1001"],
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert applied["verified_count"] == 1
    assert applied["status"] == "completed"


def test_variant_opportunities_duplicate_prevention_confirmation_and_readback():
    fake_col = _FakeAuditCollection()
    client = _FakeQualityShopifyClient()

    job = run_coroutine(
        cq_mod.scan_variant_opportunities(
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert job["counts"]["opportunities"] >= 1
    assert job["recommendation_status"] == "awaiting_approval"
    assert job["shopify_status"] is None
    assert client.mutations == []  # Scan must never mutate Shopify
    item_101 = next(it for it in job["items"] if it["product_id"] == "gid://shopify/Product/101")
    assert len(item_101["recommended_variants"]) == 2  # 500ml/Lime and 1L/Lime
    assert item_101["recommended_variants"][0]["reason"]
    assert item_101["recommended_variants"][0]["evidence"]
    assert item_101["recommended_variants"][0]["confidence"] == "high"
    assert item_101["recommended_variants"][0]["recommendation_status"] == "awaiting_approval"
    assert item_101["recommended_variants"][0]["shopify_status"] is None

    # Duplicate combination must be rejected
    with pytest.raises(ValueError, match="Duplicate variant combination"):
        cq_mod.prepare_variant_proposal(
            job_id=job["job_id"],
            product_id="gid://shopify/Product/101",
            variants_spec=[
                {
                    "optionValues": [{"optionName": "Size", "name": "500ml"}, {"optionName": "Flavor", "name": "Natural"}],
                    "price": "4.99",
                    "sku": "CW-500-NAT",
                    "barcode": "123456",
                    "weight": {"value": 520, "unit": "GRAMS"},
                    "inventory_quantity": 10,
                }
            ],
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )

    # Missing price/weight/barcode/inventory must be rejected (never invented)
    with pytest.raises(ValueError, match="price"):
        cq_mod.prepare_variant_proposal(
            job_id=job["job_id"],
            product_id="gid://shopify/Product/101",
            variants_spec=[
                {
                    "optionValues": [{"optionName": "Size", "name": "500ml"}, {"optionName": "Flavor", "name": "Lime"}],
                    "sku": "CW-500-LIME",
                    "barcode": "123456",
                    "weight": {"value": 520, "unit": "GRAMS"},
                    "inventory_quantity": 10,
                }
            ],
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )

    cq_mod.prepare_variant_proposal(
        job_id=job["job_id"],
        product_id="gid://shopify/Product/101",
        variants_spec=[
            {
                "optionValues": [{"optionName": "Size", "name": "500ml"}, {"optionName": "Flavor", "name": "Lime"}],
                "price": "4.99",
                "sku": "CW-500-LIME",
                "barcode": "1234567890",
                "weight": {"value": 520, "unit": "GRAMS"},
                "inventory_quantity": 15,
            }
        ],
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )

    # Cross-store isolation
    with pytest.raises(ValueError, match="not found"):
        run_coroutine(
            cq_mod.apply_variant_proposal(
                job_id=job["job_id"],
                product_id="gid://shopify/Product/101",
                approved=True,
                shopify_client=client,
                application_id="app_1",
                shop_domain="other-store.myshopify.com",
                audit_col=fake_col,
            )
        )

    applied = run_coroutine(
        cq_mod.apply_variant_proposal(
            job_id=job["job_id"],
            product_id="gid://shopify/Product/101",
            approved=True,
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert applied["verified"] is True
    assert applied["status"] == "completed"


def test_quality_routes_delegate_cleanly(monkeypatch):
    fake_col = _FakeAuditCollection()
    client = _FakeQualityShopifyClient()
    monkeypatch.setattr(cq_mod, "audit_history_collection", fake_col)

    async def _fake_run_blocking(name, fn, *args, pool="bg", proposal_id=None, operation_id=None, timeout=25.0, **kwargs):
        return fn(*args, **kwargs)

    monkeypatch.setattr(agent_chat_routes, "run_blocking", _fake_run_blocking)
    ctx = SimpleNamespace(application_id="app_1", shop_domain=SHOP, shopify_client=client)

    sku_scan = run_coroutine(agent_chat_routes.scan_store_skus_route(context=ctx))
    assert sku_scan["success"] is True

    w_scan = run_coroutine(agent_chat_routes.scan_store_weights_route(context=ctx))
    assert w_scan["success"] is True

    v_scan = run_coroutine(agent_chat_routes.scan_variant_opportunities_route(context=ctx))
    assert v_scan["success"] is True

    jobs_res = run_coroutine(agent_chat_routes.list_quality_jobs_route(job_type=None, limit=20, context=ctx))
    assert jobs_res["count"] == 3


def test_sku_scan_includes_product_beyond_50_with_empty_sku_and_inventory_50():
    fake_col = _FakeAuditCollection()

    # Simulate real ShopifyClient interface: scan_all_products() returns >50 products,
    # while get_products() is bounded to the first 50.
    all_products = [
        {
            "id": f"gid://shopify/Product/{500 + i}",
            "title": f"Existing Product {i}",
            "handle": f"existing-product-{i}",
            "variants": {
                "nodes": [
                    {
                        "id": f"gid://shopify/ProductVariant/{5000 + i}",
                        "title": "Default Title",
                        "sku": f"EX-{i:03d}",
                        "inventoryQuantity": 10,
                    }
                ]
            },
        }
        for i in range(54)
    ]
    all_products.append({
        "id": "gid://shopify/Product/9999",
        "title": "Rich Kesar Badam Milk Bottle 250ml",
        "handle": "rich-kesar-badam-milk-bottle-250ml",
        "variants": {
            "nodes": [
                {
                    "id": "gid://shopify/ProductVariant/99991",
                    "title": "Default Title",
                    "sku": None,
                    "barcode": "",
                    "inventoryQuantity": 50,
                }
            ]
        },
    })

    class _PagedShopifyClient:
        def __init__(self):
            self.mutations = []

        async def get_products(self, limit=50):
            return all_products[:limit]

        async def scan_all_products(self):
            return {"products": all_products, "scan_complete": True}

    client = _PagedShopifyClient()
    job = run_coroutine(
        cq_mod.scan_store_skus(
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert job["counts"]["total_variants"] == 55
    assert job["counts"]["missing"] == 1
    assert len(job["items"]) == 1
    item = job["items"][0]
    assert item["product_title"] == "Rich Kesar Badam Milk Bottle 250ml"
    assert item["product_id"] == "gid://shopify/Product/9999"
    assert item["variant_id"] == "gid://shopify/ProductVariant/99991"
    assert item["before_sku"] == ""
    assert item["inventory_quantity"] == 50
    assert item["issue_type"] == "missing"
    assert item["approval_status"] == "pending"
    assert item["after_sku"]
    assert client.mutations == []  # Scan must never mutate Shopify without approval


def test_variant_ai_recommendations_edit_reject_persistence_and_verification_pending(monkeypatch):
    fake_col = _FakeAuditCollection()

    class _VariantScenarioShopifyClient:
        def __init__(self):
            self.mutations = []
            self.omit_after_readback = False
            self.products = {
                "gid://shopify/Product/701": {
                    "id": "gid://shopify/Product/701",
                    "title": "Herbal Infusion Bottle",
                    "descriptionHtml": "<p>Available in 250ml and 500ml bottles.</p>",
                    "productType": "Beverage",
                    "tags": ["drink"],
                    "options": [{"name": "Title", "values": ["Default Title"]}],
                    "variants": {
                        "nodes": [
                            {
                                "id": "gid://shopify/ProductVariant/7011",
                                "title": "Default Title",
                                "sku": "HERB-250",
                                "price": "5.00",
                                "selectedOptions": [{"name": "Title", "value": "Default Title"}],
                            }
                        ]
                    },
                },
                "gid://shopify/Product/702": {
                    "id": "gid://shopify/Product/702",
                    "title": "Handcrafted Wooden Spoon",
                    "descriptionHtml": "<p>Solid neem wood kitchen spoon.</p>",
                    "productType": "Kitchenware",
                    "tags": ["kitchen"],
                    "options": [{"name": "Title", "values": ["Default Title"]}],
                    "variants": {
                        "nodes": [
                            {
                                "id": "gid://shopify/ProductVariant/7021",
                                "title": "Default Title",
                                "sku": "SPOON-1",
                                "price": "3.00",
                                "selectedOptions": [{"name": "Title", "value": "Default Title"}],
                            }
                        ]
                    },
                },
            }

        async def scan_all_products(self):
            return {"products": list(self.products.values()), "scan_complete": True}

        async def get_product_by_id(self, product_id):
            return dict(self.products[product_id])

        async def find_variants_by_sku(self, sku: str):
            matches = []
            for p in self.products.values():
                for v in p["variants"]["nodes"]:
                    if str(v.get("sku") or "").strip().lower() == str(sku or "").strip().lower():
                        matches.append({"id": v["id"], "sku": v["sku"]})
            return matches

        async def create_product_variants(self, product_id, variants_spec, *, return_response=False):
            self.mutations.append((product_id, variants_spec))
            if not self.omit_after_readback:
                nodes = self.products[product_id]["variants"]["nodes"]
                for idx, spec in enumerate(variants_spec):
                    nodes.append({
                        "id": f"gid://shopify/ProductVariant/800{idx}",
                        "title": " / ".join(o["name"] for o in spec["optionValues"]),
                        "sku": spec["sku"],
                        "price": spec["price"],
                        "selectedOptions": [{"name": o["optionName"], "value": o["name"]} for o in spec["optionValues"]],
                    })
            return {"variants": [], "user_errors": [], "graphql_errors": []}

    client = _VariantScenarioShopifyClient()
    job = run_coroutine(
        cq_mod.scan_variant_opportunities(
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    # 702 has no multi-variant evidence, so both products are returned,
    # with only 701 eligible and 702 marked no_additional_opportunities
    assert len(job["items"]) == 2
    assert job["counts"]["products_scanned"] == 2
    assert job["counts"]["opportunities"] == 1
    assert job["counts"]["products_no_additional_opportunities"] == 1
    item_701 = next(it for it in job["items"] if it["product_id"] == "gid://shopify/Product/701")
    item_702 = next(it for it in job["items"] if it["product_id"] == "gid://shopify/Product/702")
    assert item_702["recommended_variants"] == []
    assert item_702["eligibility_status"] == "no_additional_opportunities"
    assert item_702["eligibility_reason"]
    assert item_701["product_id"] == "gid://shopify/Product/701"
    recs = item_701["recommended_variants"]
    assert len(recs) >= 2
    rec_edit_id = recs[0]["recommendation_id"]
    rec_reject_id = recs[1]["recommendation_id"]

    # Edit recommendation optionValues before approval
    edited = cq_mod.decide_variant_recommendations(
        job_id=job["job_id"],
        action="edit",
        recommendation_ids=[rec_edit_id],
        product_id="gid://shopify/Product/701",
        edited_option_values=[{"optionName": "Size", "name": "350ml"}],
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )
    edited_rec = next(r for r in edited["job"]["items"][0]["recommended_variants"] if r["recommendation_id"] == rec_edit_id)
    assert edited_rec["optionValues"] == [{"optionName": "Size", "name": "350ml"}]

    # Reject second recommendation -> persisted in audit_history
    cq_mod.decide_variant_recommendations(
        job_id=job["job_id"],
        action="reject",
        recommendation_ids=[rec_reject_id],
        product_id="gid://shopify/Product/701",
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )
    # Rescan without product change: rejected combo must not be re-presented
    rescan = run_coroutine(
        cq_mod.scan_variant_opportunities(
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    rescan_combos = {r["combo_key"] for r in rescan["items"][0]["recommended_variants"]}
    rejected_combo = recs[1]["combo_key"]
    assert rejected_combo not in rescan_combos

    # Approve via route helper, save commercial info, and test verification_pending when read-back misses it
    monkeypatch.setattr(cq_mod, "audit_history_collection", fake_col)

    async def _fake_run_blocking(name, fn, *args, pool="bg", proposal_id=None, operation_id=None, timeout=25.0, **kwargs):
        return fn(*args, **kwargs)

    monkeypatch.setattr(agent_chat_routes, "run_blocking", _fake_run_blocking)
    ctx = SimpleNamespace(application_id="app_1", shop_domain=SHOP, shopify_client=client)
    dec_route = run_coroutine(
        agent_chat_routes.decide_variant_recommendations_route(
            job_id=job["job_id"],
            payload={"action": "approve", "recommendation_ids": [rec_edit_id], "product_id": "gid://shopify/Product/701"},
            context=ctx,
        )
    )
    assert dec_route["success"] is True

    cq_mod.prepare_variant_proposal(
        job_id=job["job_id"],
        product_id="gid://shopify/Product/701",
        variants_spec=[
            {
                "recommendation_id": rec_edit_id,
                "optionValues": [{"optionName": "Size", "name": "350ml"}],
                "price": "6.50",
                "sku": "HERB-350",
                "barcode": "8901234567",
                "weight": {"value": 380, "unit": "GRAMS"},
                "inventory_quantity": 25,
            }
        ],
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )

    client.omit_after_readback = True
    pending_res = run_coroutine(
        cq_mod.apply_variant_proposal(
            job_id=job["job_id"],
            product_id="gid://shopify/Product/701",
            approved=True,
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert pending_res["status"] == "verification_pending"
    assert pending_res["item"]["shopify_status"] == "verification_pending"
    assert len(client.mutations) == 1

    # Re-calling apply on verification_pending must not repeat the Shopify mutation
    run_coroutine(
        cq_mod.apply_variant_proposal(
            job_id=job["job_id"],
            product_id="gid://shopify/Product/701",
            approved=True,
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert len(client.mutations) == 1


def test_sku_verified_readback_updates_counters_and_retry_never_repeats_mutation(monkeypatch):
    fake_col = _FakeAuditCollection()

    class _ReadbackSkewShopifyClient:
        def __init__(self):
            self.mutations = []
            self.readback_mismatch = False
            self.products = {
                "gid://shopify/Product/801": {
                    "id": "gid://shopify/Product/801",
                    "title": "Badam Milk 250ml",
                    "variants": {
                        "nodes": [
                            {"id": "gid://shopify/ProductVariant/8011", "title": "250ml", "sku": "", "inventoryQuantity": 50},
                            {"id": "gid://shopify/ProductVariant/8012", "title": "500ml", "sku": None, "inventoryQuantity": 20},
                        ]
                    },
                }
            }

        async def scan_all_products(self):
            return {"products": list(self.products.values()), "scan_complete": True}

        async def get_product_by_id(self, product_id):
            return dict(self.products[product_id])

        async def find_variants_by_sku(self, sku: str):
            return []

        async def update_product_variant_quality(self, product_id, variant_updates, *, return_response=False):
            self.mutations.append((product_id, variant_updates))
            if not self.readback_mismatch:
                by_id = {v["id"]: v for v in self.products[product_id]["variants"]["nodes"]}
                for upd in variant_updates:
                    by_id[upd["variant_id"]]["sku"] = upd["after_sku"]
            return {"variants": [], "user_errors": [], "graphql_errors": []}

    client = _ReadbackSkewShopifyClient()
    job = run_coroutine(
        cq_mod.scan_store_skus(
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert job["counts"]["total_variants"] == 2
    assert job["counts"]["missing"] == 2
    assert job["counts"]["verified"] == 0

    # Approve and verify first missing SKU -> Missing decreases 2 -> 1, Verified increases 0 -> 1
    first = job["items"][0]
    res1 = run_coroutine(
        cq_mod.apply_sku_proposals(
            job_id=job["job_id"],
            approved=True,
            approved_items=[{"variant_id": first["variant_id"], "after_sku": first["after_sku"]}],
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert res1["verified_count"] == 1
    assert res1["job"]["counts"]["total_variants"] == 2
    assert res1["job"]["counts"]["missing"] == 1
    assert res1["job"]["counts"]["verified"] == 1
    assert res1["job"]["items"][0]["before_sku"] == first["after_sku"]
    assert res1["job"]["items"][0]["verification_status"] == "verified"

    # Simulate read-back failure on second missing SKU -> remains verification_pending, Missing stays 1
    second = job["items"][1]
    client.readback_mismatch = True
    res2 = run_coroutine(
        cq_mod.apply_sku_proposals(
            job_id=job["job_id"],
            approved=True,
            approved_items=[{"variant_id": second["variant_id"], "after_sku": second["after_sku"]}],
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert res2["verification_pending_count"] == 1
    assert res2["job"]["counts"]["missing"] == 1
    assert res2["job"]["counts"]["verified"] == 1
    assert res2["job"]["items"][1]["verification_status"] == "verification_pending"
    assert len(client.mutations) == 2

    # Now Shopify reflects the updated SKU; retry read-back via route WITHOUT repeating mutation
    client.products["gid://shopify/Product/801"]["variants"]["nodes"][1]["sku"] = second["after_sku"]
    monkeypatch.setattr(cq_mod, "audit_history_collection", fake_col)
    ctx = SimpleNamespace(application_id="app_1", shop_domain=SHOP, shopify_client=client)
    retry_res = run_coroutine(
        agent_chat_routes.verify_sku_readback_route(
            job_id=job["job_id"],
            payload={"variant_ids": [second["variant_id"]]},
            context=ctx,
        )
    )
    assert retry_res["success"] is True
    assert retry_res["status"] == "completed"
    assert retry_res["verified_count"] == 2
    assert retry_res["job"]["counts"]["missing"] == 0
    assert retry_res["job"]["counts"]["verified"] == 2
    assert retry_res["job"]["counts"]["verification_pending"] == 0
    assert len(client.mutations) == 2  # Verification retry NEVER repeated the Shopify mutation


def test_variant_pagination_accuracy_nutrition_exclusion_and_auto_create(monkeypatch):
    from app.shopify import catalog_scanner

    # 1. Verify PRODUCT_FIELDS requests options and scan_all_products follows product & variant pagination
    assert "options {" in catalog_scanner.PRODUCT_FIELDS

    page_calls = {"products": 0, "variants": 0}
    extra_products_p1 = [
        {
            "id": f"gid://shopify/Product/{900 + i}",
            "title": f"Juice Bottle {i}",
            "options": [
                {"name": "Size", "values": ["250ml", "500ml"]},
                {"name": "Flavor", "values": ["Mango", "Lime"]},
            ],
            "variants": {
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": [
                    {
                        "id": f"gid://shopify/ProductVariant/{9000 + i}",
                        "title": "250ml / Mango",
                        "sku": f"JB-{i}-250M",
                        "price": "4.50",
                        "selectedOptions": [
                            {"name": "Size", "value": "250ml"},
                            {"name": "Flavor", "value": "Mango"},
                        ],
                    }
                ],
            },
        }
        for i in range(3)
    ]
    # Product 903 has >50 variants across 2 variant pages AND 330ml title + 25g protein description (must not invent package sizes)
    p2_products = [
        {
            "id": "gid://shopify/Product/903",
            "title": "Protein Shake 330ml",
            "descriptionHtml": "<p>Delivers 25g protein per serving and 2g sugar.</p>",
            "options": [{"name": "Title", "values": ["Default Title"]}],
            "variants": {
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": [
                    {
                        "id": "gid://shopify/ProductVariant/9031",
                        "title": "Default Title",
                        "sku": "PRO-330",
                        "price": "3.99",
                        "selectedOptions": [{"name": "Title", "value": "Default Title"}],
                    }
                ],
            },
        },
        {
            "id": "gid://shopify/Product/904",
            "title": "Almond Drink",
            "options": [
                {"name": "Size", "values": ["250ml", "500ml"]},
                {"name": "Flavor", "values": ["Original", "Chocolate"]},
            ],
            "variants": {
                "pageInfo": {"hasNextPage": True, "endCursor": "v_cur_1"},
                "nodes": [
                    {
                        "id": f"gid://shopify/ProductVariant/904{k}",
                        "title": "250ml / Original",
                        "sku": f"ALM-{k}",
                        "price": "5.00",
                        "selectedOptions": [
                            {"name": "Size", "value": "250ml"},
                            {"name": "Flavor", "value": "Original"},
                        ],
                    }
                    for k in range(50)
                ],
            },
        },
    ]

    async def _fake_graphql(query, variables=None):
        if "GetProductCount" in query:
            return {"productsCount": {"count": 5, "precision": "EXACT"}}
        if "ScanAllProducts" in query:
            page_calls["products"] += 1
            after = (variables or {}).get("after")
            if after is None:
                return {
                    "products": {
                        "pageInfo": {"hasNextPage": True, "endCursor": "p_cur_1"},
                        "nodes": extra_products_p1,
                    }
                }
            return {
                "products": {
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                    "nodes": p2_products,
                }
            }
        if "ProductVariantsPage" in query:
            page_calls["variants"] += 1
            return {
                "product": {
                    "variants": {
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                        "nodes": [
                            {
                                "id": "gid://shopify/ProductVariant/90499",
                                "title": "500ml / Original",
                                "sku": "ALM-500-ORIG",
                                "price": "7.00",
                                "selectedOptions": [
                                    {"name": "Size", "value": "500ml"},
                                    {"name": "Flavor", "value": "Original"},
                                ],
                            }
                        ],
                    }
                }
            }
        return {}

    scan_out = run_coroutine(catalog_scanner.scan_all_products(_fake_graphql, SHOP))
    assert page_calls["products"] == 2
    assert page_calls["variants"] == 1
    assert len(scan_out["products"]) == 5
    prod_904 = next(p for p in scan_out["products"] if p["id"] == "gid://shopify/Product/904")
    assert len(prod_904["variants"]["nodes"]) == 51  # All paginated variants loaded

    # 2. Scan variant opportunities across all 5 products:
    #    Products 900, 901, 902, 904 are eligible (4 > 2, no 2-product limit!),
    #    Product 903 (330ml + 25g protein) must NOT generate false package-size variants.
    fake_col = _FakeAuditCollection()

    class _MockShopifyClient:
        def __init__(self):
            self.mutations = []
            self.by_id = {p["id"]: p for p in scan_out["products"]}

        async def scan_all_products(self):
            return scan_out

        async def get_product_by_id(self, product_id):
            return dict(self.by_id[product_id])

        async def find_variants_by_sku(self, sku):
            return []

        async def create_product_variants(self, product_id, variants_spec, *, return_response=False):
            self.mutations.append((product_id, variants_spec))
            if product_id == "gid://shopify/Product/901":
                return {"variants": [], "user_errors": [{"message": "Simulated partial failure"}], "graphql_errors": []}
            nodes = self.by_id[product_id]["variants"]["nodes"]
            for idx, spec in enumerate(variants_spec):
                nodes.append({
                    "id": f"gid://shopify/ProductVariant/999{idx}",
                    "title": " / ".join(o["name"] for o in spec["optionValues"]),
                    "sku": spec["sku"],
                    "price": spec["price"],
                    "selectedOptions": [{"name": o["optionName"], "value": o["name"]} for o in spec["optionValues"]],
                })
            return {"variants": [], "user_errors": [], "graphql_errors": []}

    client = _MockShopifyClient()
    job = run_coroutine(
        cq_mod.scan_variant_opportunities(
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert client.mutations == []  # No Shopify mutations during scan
    eligible_ids = {it["product_id"] for it in job["items"] if it["eligible_for_recommendations"]}
    assert len(job["items"]) == 5
    assert job["counts"]["products_scanned"] == 5
    assert job["counts"]["products_no_additional_opportunities"] == 1
    assert eligible_ids == {
        "gid://shopify/Product/900",
        "gid://shopify/Product/901",
        "gid://shopify/Product/902",
        "gid://shopify/Product/904",
    }
    assert "gid://shopify/Product/903" not in eligible_ids

    # 3. Auto-create workflow for Product 900:
    #    Approve first recommendation, auto-prepare SKU (and consistent price), confirm missing barcode/weight/inventory, then apply
    item_900 = next(it for it in job["items"] if it["product_id"] == "gid://shopify/Product/900")
    rec_900 = item_900["recommended_variants"][0]
    cq_mod.decide_variant_recommendations(
        job_id=job["job_id"],
        action="approve",
        recommendation_ids=[rec_900["recommendation_id"]],
        product_id="gid://shopify/Product/900",
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )
    auto_draft = run_coroutine(
        cq_mod.auto_prepare_variant_proposal(
            job_id=job["job_id"],
            product_id="gid://shopify/Product/900",
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    draft0 = auto_draft["draft_variants"][0]
    assert draft0["sku"]  # Collision-checked SKU generated
    assert draft0["price"] == "4.50"  # Consistent existing price prefilled
    assert set(draft0["missing_required_fields"]) == {"barcode", "weight", "inventory_quantity"}

    cq_mod.prepare_variant_proposal(
        job_id=job["job_id"],
        product_id="gid://shopify/Product/900",
        variants_spec=[
            {
                "recommendation_id": rec_900["recommendation_id"],
                "optionValues": draft0["optionValues"],
                "price": draft0["price"],
                "sku": draft0["sku"],
                "barcode": "8901112223",
                "weight": {"value": 250, "unit": "GRAMS"},
                "inventory_quantity": 30,
            }
        ],
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )

    # Also prepare Product 901 to test bulk partial failure (900 succeeds, 901 fails)
    item_901 = next(it for it in job["items"] if it["product_id"] == "gid://shopify/Product/901")
    rec_901 = item_901["recommended_variants"][0]
    cq_mod.decide_variant_recommendations(
        job_id=job["job_id"],
        action="approve",
        recommendation_ids=[rec_901["recommendation_id"]],
        product_id="gid://shopify/Product/901",
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )
    cq_mod.prepare_variant_proposal(
        job_id=job["job_id"],
        product_id="gid://shopify/Product/901",
        variants_spec=[
            {
                "recommendation_id": rec_901["recommendation_id"],
                "optionValues": rec_901["optionValues"],
                "price": "4.50",
                "sku": "JB-901-NEW",
                "barcode": "8901112224",
                "weight": {"value": 250, "unit": "GRAMS"},
                "inventory_quantity": 10,
            }
        ],
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )

    bulk_res = run_coroutine(
        cq_mod.apply_variant_proposal(
            job_id=job["job_id"],
            approved_product_ids=["gid://shopify/Product/900", "gid://shopify/Product/901"],
            approved=True,
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert bulk_res["status"] == "partial_success"
    assert bulk_res["verified_count"] == 1
    assert bulk_res["failed_count"] == 1
    assert any(d.get("record_type") == "variant_creation_audit" for d in fake_col.docs)


def test_sku_and_weight_all_variants_zero_weights_refresh_and_error_handling():
    fake_col = _FakeAuditCollection()

    products_87 = [
        {
            "id": f"gid://shopify/Product/{1000 + i}",
            "title": f"Catalog Item {i}",
            "variants": {
                "nodes": [
                    {
                        "id": f"gid://shopify/ProductVariant/{2000 + i}",
                        "title": "Default Title",
                        "sku": f"CAT-{i:03d}",
                        "barcode": f"890{i:04d}",
                        "inventoryQuantity": 25,
                        "inventoryItem": {
                            "measurement": {
                                "weight": {"value": 0 if i < 66 else 250, "unit": "GRAMS"}
                            }
                        },
                    }
                ]
            },
        }
        for i in range(87)
    ]

    class _LiveRefreshClient:
        def __init__(self):
            self.products = list(products_87)
            self.should_fail = False

        async def scan_all_products(self):
            if self.should_fail:
                raise RuntimeError("Shopify API error")
            return {"products": list(self.products), "scan_complete": True}

    client = _LiveRefreshClient()

    # 1. All 87 variants returned in SKU scan even when 0 SKU issues exist
    sku_job = run_coroutine(
        cq_mod.scan_store_skus(
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert sku_job["counts"]["total_variants"] == 87
    assert sku_job["counts"]["verified"] == 0
    assert len(sku_job["items"]) == 0
    assert len(sku_job["all_variants"]) == 87
    assert sku_job["all_variants"][0]["verification_status"] == "valid_unmodified"
    assert sku_job["all_variants"][0]["barcode"] == "8900000"
    assert sku_job["all_variants"][0]["inventory_quantity"] == 25
    assert sku_job["scanned_at"]

    # 2. Live refresh picks up newly added missing SKU
    client.products[0]["variants"]["nodes"][0]["sku"] = ""
    refreshed_sku = run_coroutine(
        cq_mod.scan_store_skus(
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert refreshed_sku["counts"]["missing"] == 1
    assert len(refreshed_sku["all_variants"]) == 87

    # 3. Weight scan distinguishes 66 zero-weight variants from 0 missing weights
    weight_job = run_coroutine(
        cq_mod.scan_store_weights(
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert weight_job["counts"]["total_variants"] == 87
    assert weight_job["counts"]["zero"] == 66
    assert weight_job["counts"]["missing"] == 0
    assert len(weight_job["items"]) == 66
    assert len(weight_job["all_variants"]) == 87
    assert weight_job["items"][0]["inventory_quantity"] == 25
    assert weight_job["scanned_at"]

    # 4. Failed Shopify response raises error instead of returning false success
    client.should_fail = True
    with pytest.raises(RuntimeError, match="Shopify API error"):
        run_coroutine(
            cq_mod.scan_store_skus(
                shopify_client=client,
                application_id="app_1",
                shop_domain=SHOP,
                audit_col=fake_col,
            )
        )


def test_sku_product_grouping_counts_invalid_reason_verified_persistence_and_reject(monkeypatch):
    fake_col = _FakeAuditCollection()

    # 87 unique products, where Product 0 has 3 variants (total_variants = 89)
    products = []
    for i in range(87):
        if i == 0:
            variants = [
                {"id": "gid://shopify/ProductVariant/30001", "title": "100g", "sku": "", "inventoryQuantity": 10},
                {"id": "gid://shopify/ProductVariant/30002", "title": "250g", "sku": "PROD-0-250", "inventoryQuantity": 20},
                {"id": "gid://shopify/ProductVariant/30003", "title": "500g", "sku": "BAD SKU!", "inventoryQuantity": 5},
            ]
        elif i in (1, 2):
            variants = [
                {"id": f"gid://shopify/ProductVariant/{30010 + i}", "title": "Default Title", "sku": "SHARED-DUP", "inventoryQuantity": 8},
            ]
        else:
            variants = [
                {"id": f"gid://shopify/ProductVariant/{30010 + i}", "title": "Default Title", "sku": f"VALID-{i:03d}", "inventoryQuantity": 12},
            ]
        products.append({
            "id": f"gid://shopify/Product/{3000 + i}",
            "title": f"Store Product {i}",
            "variants": {"nodes": variants},
        })

    class _GroupedShopifyClient:
        def __init__(self):
            self.by_id = {p["id"]: p for p in products}
            self.mutations = []

        async def scan_all_products(self):
            return {"products": products, "scan_complete": True}

        async def get_product_by_id(self, product_id):
            return dict(self.by_id[product_id])

        async def find_variants_by_sku(self, sku):
            return []

        async def update_product_variant_quality(self, product_id, variant_updates, *, return_response=False):
            self.mutations.append((product_id, variant_updates))
            by_v = {v["id"]: v for v in self.by_id[product_id]["variants"]["nodes"]}
            for u in variant_updates:
                by_v[u["variant_id"]]["sku"] = u["after_sku"]
            return {"variants": [], "user_errors": [], "graphql_errors": []}

    client = _GroupedShopifyClient()
    job = run_coroutine(
        cq_mod.scan_store_skus(
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert job["counts"]["total_products"] == 87
    assert job["counts"]["total_variants"] == 89
    assert len(job["product_groups"]) == 87
    assert job["product_groups"][0]["variant_count"] == 3
    assert job["counts"]["products_with_missing"] == 1
    assert job["counts"]["products_with_invalid"] == 1
    assert job["counts"]["products_with_duplicate"] == 2
    assert job["counts"]["products_with_valid"] == 84
    assert job["counts"]["verified"] == 0

    invalid_item = next(it for it in job["items"] if it["issue_type"] == "invalid")
    assert invalid_item["invalid_reason"]

    # Approve & verify missing variant on Product 0 -> persists audit + verified_at & reloads via get_quality_job_route
    missing_item = next(it for it in job["items"] if it["issue_type"] == "missing")
    applied = run_coroutine(
        cq_mod.apply_sku_proposals(
            job_id=job["job_id"],
            approved=True,
            approved_items=[{"variant_id": missing_item["variant_id"], "after_sku": missing_item["after_sku"]}],
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert applied["verified_count"] == 1
    assert any(d.get("record_type") == "sku_verification_audit" for d in fake_col.docs)

    monkeypatch.setattr(cq_mod, "audit_history_collection", fake_col)

    async def _fake_run_blocking(name, fn, *args, pool="bg", proposal_id=None, operation_id=None, timeout=25.0, **kwargs):
        return fn(*args, **kwargs)

    monkeypatch.setattr(agent_chat_routes, "run_blocking", _fake_run_blocking)
    ctx = SimpleNamespace(application_id="app_1", shop_domain=SHOP, shopify_client=client)

    reloaded = run_coroutine(agent_chat_routes.get_quality_job_route(job_id=job["job_id"], job_type="sku", context=ctx))
    assert reloaded["job"]["counts"]["verified"] == 1
    verified_entry = next(v for v in reloaded["job"]["all_variants"] if v["variant_id"] == missing_item["variant_id"])
    assert verified_entry["verified_at"]
    assert verified_entry["original_before_sku"] == ""

    # Reject invalid item without mutating Shopify
    rej_res = run_coroutine(
        agent_chat_routes.reject_sku_proposals_route(
            job_id=job["job_id"],
            payload={"variant_ids": [invalid_item["variant_id"]]},
            context=ctx,
        )
    )
    assert rej_res["rejected_count"] == 1
    assert len(client.mutations) == 1


def test_weight_product_summary_87_65_1_21_without_double_counting():
    fake_col = _FakeAuditCollection()

    # 87 unique products:
    # - 66 products initially have zero weight (Product 0 has 2 zero-weight variants -> must still count as 1 product)
    # - 21 products have valid positive weights (250 GRAMS)
    products = []
    for i in range(87):
        if i == 0:
            variants = [
                {"id": "gid://shopify/ProductVariant/40001", "title": "250ml", "sku": "Z-0A", "inventoryQuantity": 10, "inventoryItem": {"measurement": {"weight": {"value": 0, "unit": "GRAMS"}}}},
                {"id": "gid://shopify/ProductVariant/40002", "title": "500ml", "sku": "Z-0B", "inventoryQuantity": 5, "inventoryItem": {"measurement": {"weight": {"value": 0, "unit": "GRAMS"}}}},
            ]
        elif i < 66:
            variants = [
                {"id": f"gid://shopify/ProductVariant/{40010 + i}", "title": "Default Title", "sku": f"Z-{i}", "inventoryQuantity": 10, "inventoryItem": {"measurement": {"weight": {"value": 0, "unit": "GRAMS"}}}},
            ]
        else:
            variants = [
                {"id": f"gid://shopify/ProductVariant/{40010 + i}", "title": "Default Title", "sku": f"V-{i}", "inventoryQuantity": 10, "inventoryItem": {"measurement": {"weight": {"value": 250, "unit": "GRAMS"}}}},
            ]
        products.append({
            "id": f"gid://shopify/Product/{4000 + i}",
            "title": f"Classic Drink {i}",
            "variants": {"nodes": variants},
        })

    class _WeightSummaryShopifyClient:
        def __init__(self):
            self.by_id = {p["id"]: p for p in products}

        async def scan_all_products(self):
            return {"products": products, "scan_complete": True}

        async def get_product_by_id(self, product_id):
            return dict(self.by_id[product_id])

        async def update_product_variant_quality(self, product_id, variant_updates, *, return_response=False):
            by_v = {v["id"]: v for v in self.by_id[product_id]["variants"]["nodes"]}
            for u in variant_updates:
                by_v[u["variant_id"]]["inventoryItem"]["measurement"]["weight"] = dict(u["after_weight"])
            return {"variants": [], "user_errors": [], "graphql_errors": []}

    client = _WeightSummaryShopifyClient()
    w_job = run_coroutine(
        cq_mod.scan_store_weights(
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert w_job["counts"]["total_products"] == 87
    assert w_job["counts"]["total_variants"] == 88
    assert w_job["counts"]["products_zero_weight"] == 66
    assert w_job["counts"]["products_valid"] == 21

    # Propose and verify 1 single-variant zero-weight product (Product 1) -> 87 total, 65 zero-weight, 1 verified, 21 remaining!
    vid_1 = "gid://shopify/ProductVariant/40011"
    cq_mod.submit_weight_proposals(
        job_id=w_job["job_id"],
        weight_entries=[{"variant_id": vid_1, "value": 350, "unit": "GRAMS"}],
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )
    applied = run_coroutine(
        cq_mod.apply_weight_proposals(
            job_id=w_job["job_id"],
            approved=True,
            approved_variant_ids=[vid_1],
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    c = applied["job"]["counts"]
    assert c["total_products"] == 87
    assert c["products_zero_weight"] == 65
    assert c["products_verified"] == 1
    assert c["products_remaining"] == 21
    assert c["products_zero_weight"] + c["products_verified"] + c["products_remaining"] == 87


def test_variant_scan_returns_all_90_products_and_separates_no_opportunity_products():
    fake_col = _FakeAuditCollection()

    products_90 = []
    for i in range(90):
        if i == 0:
            products_90.append({
                "id": "gid://shopify/Product/5000",
                "title": "Burton Custom Freestyle 151",
                "productType": "Snowboard",
                "options": [
                    {"name": "Color", "values": ["Blue", "Black"]},
                    {"name": "Size", "values": ["155", "159"]},
                ],
                "variants": {
                    "nodes": [
                        {
                            "id": "gid://shopify/ProductVariant/50001",
                            "title": "Blue / 155",
                            "sku": "BURT-01",
                            "price": "0.00",
                            "inventoryQuantity": 5,
                            "selectedOptions": [{"name": "Color", "value": "Blue"}, {"name": "Size", "value": "155"}],
                        },
                        {
                            "id": "gid://shopify/ProductVariant/50002",
                            "title": "Black / 159",
                            "sku": "BURT-02",
                            "price": "0.00",
                            "inventoryQuantity": 3,
                            "selectedOptions": [{"name": "Color", "value": "Black"}, {"name": "Size", "value": "159"}],
                        },
                    ]
                },
            })
        else:
            products_90.append({
                "id": f"gid://shopify/Product/{5000 + i}",
                "title": f"Single Product {i}",
                "productType": "Beverage",
                "descriptionHtml": "<p>Pure single-pack organic beverage.</p>",
                "options": [{"name": "Title", "values": ["Default Title"]}],
                "variants": {
                    "nodes": [
                        {
                            "id": f"gid://shopify/ProductVariant/{50000 + i}",
                            "title": "Default Title",
                            "sku": f"SP-{i:03d}",
                            "price": "4.99",
                            "inventoryQuantity": 10,
                            "selectedOptions": [{"name": "Title", "value": "Default Title"}],
                        }
                    ]
                },
            })

    class _NinetyProductsClient:
        async def scan_all_products(self):
            return {"products": products_90, "scan_complete": True}

    job = run_coroutine(
        cq_mod.scan_variant_opportunities(
            shopify_client=_NinetyProductsClient(),
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert len(job["items"]) == 90
    assert job["counts"]["products_scanned"] == 90
    assert job["counts"]["single_variant_products"] == 89
    assert job["counts"]["eligible_products"] == 1
    assert job["counts"]["products_no_additional_opportunities"] == 89
    assert job["counts"]["recommendations"] == 2


def test_variant_default_title_detection_eligibility_stale_orphan_and_manual_auto_generate():
    fake_col = _FakeAuditCollection()

    class _DefaultAndMultiClient:
        def __init__(self):
            self.products = {
                "gid://shopify/Product/201": {
                    "id": "gid://shopify/Product/201",
                    "title": "Classic Coca Cola Soda",
                    "handle": "classic-coca-cola-soda",
                    "productType": "Beverage",
                    "descriptionHtml": "<p>Classic refreshing cola soda beverage.</p>",
                    "options": [{"name": "Title", "values": ["Default Title"]}],
                    "variants": {
                        "nodes": [
                            {
                                "id": "gid://shopify/ProductVariant/2011",
                                "title": "Default Title",
                                "sku": "AYU-SODA-001",
                                "price": "3.49",
                                "inventoryQuantity": 526,
                                "weight": 0.7275,
                                "weightUnit": "POUNDS",
                                "selectedOptions": [{"name": "Title", "value": "Default Title"}],
                            }
                        ]
                    },
                },
                "gid://shopify/Product/202": {
                    "id": "gid://shopify/Product/202",
                    "title": "Burton Custom Freestyle 151",
                    "handle": "burton-custom-freestyle-151",
                    "productType": "Snowboard",
                    "descriptionHtml": "<p>All-mountain snowboard in multiple colors and sizes.</p>",
                    "options": [
                        {"name": "Color", "values": ["Blue", "Black"]},
                        {"name": "Size", "values": ["155", "159"]},
                    ],
                    "variants": {
                        "nodes": [
                            {
                                "id": "gid://shopify/ProductVariant/2021",
                                "title": "Blue / 155",
                                "sku": "BURT-01",
                                "price": "499.00",
                                "selectedOptions": [{"name": "Color", "value": "Blue"}, {"name": "Size", "value": "155"}],
                            },
                            {
                                "id": "gid://shopify/ProductVariant/2022",
                                "title": "Black / 159",
                                "sku": "BURT-02",
                                "price": "499.00",
                                "selectedOptions": [{"name": "Color", "value": "Black"}, {"name": "Size", "value": "159"}],
                            },
                        ]
                    },
                },
                "gid://shopify/Product/203": {
                    "id": "gid://shopify/Product/203",
                    "title": "Mystery Item",
                    "handle": "mystery-item",
                    "productType": "Misc",
                    "descriptionHtml": "",
                    "options": [{"name": "Title", "values": ["Default Title"]}],
                    "variants": {
                        "nodes": [
                            {
                                "id": "gid://shopify/ProductVariant/2031",
                                "title": "Default Title",
                                "sku": "MYS-01",
                                "price": "5.00",
                                "selectedOptions": [{"name": "Title", "value": "Default Title"}],
                            }
                        ]
                    },
                },
            }

        async def scan_all_products(self):
            return {"products": list(self.products.values()), "scan_complete": True}

        async def get_product_by_id(self, product_id):
            return dict(self.products[product_id])

    client = _DefaultAndMultiClient()
    job = run_coroutine(
        cq_mod.scan_variant_opportunities(
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    items_by_id = {it["product_id"]: it for it in job["items"]}

    # 1, 2, 3: Default Title detection preserves internal data without marking eligible or recommending Default Title
    coke = items_by_id["gid://shopify/Product/201"]
    assert coke["is_default_only"] is True
    assert coke["has_meaningful_variants"] is False
    assert coke["existing_variant_count"] == 1
    assert coke["existing_variants"][0]["sku"] == "AYU-SODA-001"
    assert coke["existing_variants"][0]["price"] == "3.49"
    assert coke["existing_variants"][0]["inventory_quantity"] == 526
    assert coke["recommended_variants"] == []
    assert coke["eligibility_status"] == "no_additional_opportunities"

    # 4, 5, 6: Genuine multi-option product gets 2 mapped recommendations tied to scan_session_id
    burton = items_by_id["gid://shopify/Product/202"]
    assert burton["is_default_only"] is False
    assert burton["eligibility_status"] == "eligible"
    assert len(burton["recommended_variants"]) == 2
    for rec in burton["recommended_variants"]:
        assert rec["product_id"] == "gid://shopify/Product/202"
        assert rec["scan_session_id"] == job["scan_session_id"]
        assert rec["application_id"] == "app_1"
        assert rec["shop_domain"] == SHOP

    # 11: Insufficient description product marked needs_review
    mystery = items_by_id["gid://shopify/Product/203"]
    assert mystery["eligibility_status"] == "needs_review"
    assert job["counts"]["needs_review"] == 1
    assert job["counts"]["recommendations"] == 2
    assert job["counts"]["eligible_products"] == 1

    # 7 & 9: Stale/orphaned recommendations & duplicate product rows are stripped by _recompute_variant_job_state
    dup_items = list(job["items"]) + [dict(coke)]
    dup_items[0]["recommended_variants"] = [
        {"recommendation_id": "stale_1", "product_id": "gid://shopify/Product/999", "scan_session_id": "old_scan"},
        {"recommendation_id": "stale_2", "product_id": "gid://shopify/Product/201", "scan_session_id": "old_scan"},
    ]
    recomputed_counts, _, _ = cq_mod._recompute_variant_job_state(
        dup_items,
        scan_session_id=job["scan_session_id"],
    )
    assert len(dup_items) == 3  # Deduplicated
    assert recomputed_counts["recommendations"] == 2  # Stale/orphaned excluded
    assert dup_items[0]["recommended_variants"] == []

    # 8: Application and shop isolation
    with pytest.raises(ValueError, match="not found"):
        cq_mod.add_manual_variant_proposal(
            job_id=job["job_id"],
            product_id="gid://shopify/Product/201",
            option_values=[{"optionName": "Size", "name": "500ml"}],
            application_id="other_app",
            shop_domain=SHOP,
            audit_col=fake_col,
        )

    # Manual variant add + duplicate check + unapproved remove + auto-generate (no invented commercial data)
    added = cq_mod.add_manual_variant_proposal(
        job_id=job["job_id"],
        product_id="gid://shopify/Product/201",
        option_values=[{"optionName": "Size", "name": "500ml"}],
        commercial_fields={"price": "4.49"},
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )
    rec_id = added["recommendation"]["recommendation_id"]
    assert added["job"]["counts"]["recommendations"] == 3

    with pytest.raises(ValueError, match="already in proposed variants"):
        cq_mod.add_manual_variant_proposal(
            job_id=job["job_id"],
            product_id="gid://shopify/Product/201",
            option_values=[{"optionName": "Size", "name": "500ml"}],
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )

    removed = cq_mod.remove_variant_proposal(
        job_id=job["job_id"],
        product_id="gid://shopify/Product/201",
        recommendation_id=rec_id,
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )
    assert removed["job"]["counts"]["recommendations"] == 2

    auto_gen = run_coroutine(
        cq_mod.auto_generate_variant_suggestions_for_product(
            job_id=job["job_id"],
            product_id="gid://shopify/Product/201",
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert auto_gen["added_count"] == 0  # Classic Coca Cola Soda has no evidence of other sizes/flavors
