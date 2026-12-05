"""Regression tests for Image Alt Text proposal generation, matching, approval, and verification."""

import os
os.environ.setdefault("MONGODB_URI", "mongodb://127.0.0.1:27017/test_db")

from types import SimpleNamespace
from bson import ObjectId
import pytest

from app.agent.intent_router import classify_product_intent
from app.agent.proposals import builder as builder_mod
from app.agent.proposals import executor as executor_mod
from app.agent.proposals import verifier as verifier_mod
from app.agent.recommender import prepare_description_proposal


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


@pytest.fixture(autouse=True)
def _patch_executor_async_helpers(monkeypatch):
    async def _fake_run_blocking(
        name,
        fn,
        *args,
        pool="bg",
        proposal_id=None,
        operation_id=None,
        timeout=25.0,
        **kwargs,
    ):
        return fn(*args, **kwargs)

    async def _fake_wait_for(coro, timeout=None):
        return await coro

    monkeypatch.setattr(executor_mod, "run_blocking", _fake_run_blocking)
    monkeypatch.setattr(executor_mod.asyncio, "wait_for", _fake_wait_for)
    monkeypatch.setattr(
        executor_mod,
        "invalidate_audit_cache_for_product",
        lambda *args, **kwargs: None,
    )
    import app.repositories.undo_snapshots as undo_snapshots_mod

    monkeypatch.setattr(
        undo_snapshots_mod,
        "create_undo_snapshot",
        lambda *args, **kwargs: {"snapshot_id": "snap_test_1"},
    )


class _InMemoryProposalCollection:
    def __init__(self):
        self.docs = []

    def insert_one(self, doc):
        d = dict(doc)
        if "_id" not in d:
            d["_id"] = ObjectId()
        self.docs.append(d)
        return SimpleNamespace(inserted_id=d["_id"])

    def find_one(self, query, *args, **kwargs):
        for d in self.docs:
            if all(d.get(k) == v for k, v in query.items()):
                return d
        return None

    def find(self, query=None):
        query = query or {}
        return [d for d in self.docs if all(d.get(k) == v for k, v in query.items())]

    def update_one(self, query, update):
        matched = 0
        for d in self.docs:
            if all(d.get(k) == v for k, v in query.items()):
                if "$set" in update:
                    d.update(update["$set"])
                matched += 1
        return SimpleNamespace(matched_count=matched, modified_count=matched)


class _FakeShopifyClient:
    def __init__(self, products_by_id):
        self.products_by_id = products_by_id
        self.shop_domain = "ayusplash.myshopify.com"
        self.mutations = []

    def normalize_product_id(self, product_id):
        raw = str(product_id).strip()
        return raw if raw.startswith("gid://") else f"gid://shopify/Product/{raw}"

    async def get_product_by_id(self, product_id):
        gid = self.normalize_product_id(product_id)
        if gid not in self.products_by_id:
            raise ValueError(f"Product not found: {gid}")
        return self.products_by_id[gid]

    async def update_product_fields(self, product_id, updates, *, return_response=False):
        self.mutations.append(("update_product_fields", product_id, updates))
        raise AssertionError("update_product_fields should not be called for image_alt_text-only updates")

    async def update_product_media_alt(self, product_id, media_updates, *, return_response=False):
        self.mutations.append(("update_product_media_alt", product_id, media_updates))
        gid = self.normalize_product_id(product_id)
        prod = self.products_by_id[gid]
        by_id = {m["media_id"]: m["after_alt"] for m in media_updates}
        for node in (prod.get("media") or {}).get("nodes", []):
            if node["id"] in by_id:
                node["alt"] = by_id[node["id"]]
                if "image" in node:
                    node["image"]["altText"] = by_id[node["id"]]
        return {"response": {"data": {}}, "media": prod["media"]["nodes"], "user_errors": [], "graphql_errors": []}


def test_add_alt_text_routes_to_image_alt_text_not_prompt_only_image():
    intent = classify_product_intent("add alt text for this product Fresh Strawberry Juice.")
    assert intent["improvement_type"] == "image_alt_text"
    assert intent["target_fields"] == ["image_alt_text"]
    assert intent["action_type"] == "improve"
    assert intent["is_image_request"] is False


def test_image_alt_text_proposal_multiple_images_no_mutations_and_approval_verify(monkeypatch):
    prod_gid = "gid://shopify/Product/101"
    no_img_gid = "gid://shopify/Product/102"
    good_alt_gid = "gid://shopify/Product/103"

    products = {
        prod_gid: {
            "id": prod_gid,
            "title": "Fresh Strawberry Juice",
            "productType": "Beverage",
            "vendor": "AyuSplash",
            "descriptionHtml": "<p>Cold-pressed strawberry juice.</p>",
            "tags": ["juice", "strawberry"],
            "seo": {"title": "Fresh Strawberry Juice", "description": "Cold-pressed strawberry juice."},
            "featuredImage": {"url": "https://cdn.example.com/1.jpg", "altText": ""},
            "images": {
                "nodes": [
                    {"id": "gid://shopify/ProductImage/1", "url": "https://cdn.example.com/1.jpg", "altText": ""},
                    {"id": "gid://shopify/ProductImage/2", "url": "https://cdn.example.com/2.jpg", "altText": ""},
                ]
            },
            "media": {
                "nodes": [
                    {"id": "gid://shopify/MediaImage/11", "status": "READY", "alt": "", "image": {"url": "https://cdn.example.com/1.jpg", "altText": ""}},
                    {"id": "gid://shopify/MediaImage/12", "status": "READY", "alt": "", "image": {"url": "https://cdn.example.com/2.jpg", "altText": ""}},
                ]
            },
        },
        no_img_gid: {
            "id": no_img_gid,
            "title": "Empty Image Product",
            "productType": "Beverage",
            "vendor": "AyuSplash",
            "descriptionHtml": "<p>Desc</p>",
            "tags": [],
            "seo": {"title": "", "description": ""},
            "featuredImage": None,
            "images": {"nodes": []},
            "media": {"nodes": []},
        },
        good_alt_gid: {
            "id": good_alt_gid,
            "title": "Mango Nectar",
            "productType": "Beverage",
            "vendor": "AyuSplash",
            "descriptionHtml": "<p>Desc</p>",
            "tags": [],
            "seo": {"title": "", "description": ""},
            "featuredImage": {"url": "https://cdn.example.com/3.jpg", "altText": "Chilled bottle of Mango Nectar"},
            "images": {"nodes": [{"id": "gid://shopify/ProductImage/3", "url": "https://cdn.example.com/3.jpg", "altText": "Chilled bottle of Mango Nectar"}]},
            "media": {"nodes": [{"id": "gid://shopify/MediaImage/13", "status": "READY", "alt": "Chilled bottle of Mango Nectar", "image": {"url": "https://cdn.example.com/3.jpg", "altText": "Chilled bottle of Mango Nectar"}}]},
        },
    }

    client = _FakeShopifyClient(products)
    fake_proposals = _InMemoryProposalCollection()

    # 1. Generate pending proposal for product with 2 images missing alt text
    proposal = run_coroutine(
        builder_mod.create_shopify_facts_proposal(
            prod_gid,
            shopify_client=client,
            proposal_collection=fake_proposals,
            settings=SimpleNamespace(SHOPIFY_STORE_DOMAIN="ayusplash.myshopify.com"),
            prepare_description_proposal=prepare_description_proposal,
            task_id="task_alt_1",
            application_id="app_1",
            shop_domain="ayusplash.myshopify.com",
            improvement_type="image_alt_text",
            target_fields=["image_alt_text"],
            message="add alt text for this product Fresh Strawberry Juice.",
        )
    )

    assert proposal["approval_status"] == "pending"
    assert proposal["product_id"] == prod_gid
    alt_items = proposal["proposed_updates"]["image_alt_text"]
    assert len(alt_items) == 2
    assert alt_items[0]["media_id"] == "gid://shopify/MediaImage/11"
    assert alt_items[1]["media_id"] == "gid://shopify/MediaImage/12"
    assert alt_items[0]["before_alt"] == ""
    assert alt_items[0]["after_alt"] != alt_items[1]["after_alt"]  # No duplicate alt text across images
    assert "Fresh Strawberry Juice" in alt_items[0]["after_alt"]
    assert client.mutations == []  # Preview MUST NOT mutate Shopify

    # 2. Product with no images is skipped cleanly (needs_information, not pending)
    no_img_res = run_coroutine(
        builder_mod.create_shopify_facts_proposal(
            no_img_gid,
            shopify_client=client,
            proposal_collection=fake_proposals,
            settings=SimpleNamespace(SHOPIFY_STORE_DOMAIN="ayusplash.myshopify.com"),
            prepare_description_proposal=prepare_description_proposal,
            application_id="app_1",
            shop_domain="ayusplash.myshopify.com",
            improvement_type="image_alt_text",
            target_fields=["image_alt_text"],
        )
    )
    assert no_img_res["approval_status"] == "needs_information"
    assert "no eligible shopify images" in no_img_res["missing_information"][0].lower()

    # 3. Product with existing suitable alt text is skipped cleanly
    good_alt_res = run_coroutine(
        builder_mod.create_shopify_facts_proposal(
            good_alt_gid,
            shopify_client=client,
            proposal_collection=fake_proposals,
            settings=SimpleNamespace(SHOPIFY_STORE_DOMAIN="ayusplash.myshopify.com"),
            prepare_description_proposal=prepare_description_proposal,
            application_id="app_1",
            shop_domain="ayusplash.myshopify.com",
            improvement_type="image_alt_text",
            target_fields=["image_alt_text"],
        )
    )
    assert good_alt_res["approval_status"] == "needs_information"
    assert "already have suitable" in good_alt_res["missing_information"][0].lower()

    # 4. Field assessment marks image_alt_text as editable
    assessments = builder_mod.build_proposal_field_assessments(
        products[prod_gid], None, proposal
    )
    alt_section = next(s for s in assessments if s["key"] == "image_alt_text")
    assert alt_section["is_editable"] is True
    assert alt_section["field_status"] == "needs_improvement"
    assert "Fresh Strawberry Juice" in alt_section["after"]

    # 5. Rejection never mutates Shopify
    res_rej = executor_mod.reject_description_proposal(
        proposal["proposal_id"],
        proposal_collection=fake_proposals,
        settings=SimpleNamespace(SHOPIFY_STORE_DOMAIN="ayusplash.myshopify.com"),
        shop_domain="ayusplash.myshopify.com",
        application_id="app_1",
    )
    assert res_rej["approval_status"] == "rejected"
    assert client.mutations == []

    # 6. Create fresh pending proposal and approve -> executes update_product_media_alt and verifies via read-back
    monkeypatch.setattr(
        executor_mod,
        "get_shopify_connection",
        lambda application_id, shop_domain: {"scopes": ["write_products", "write_files"]},
    )
    proposal2 = run_coroutine(
        builder_mod.create_shopify_facts_proposal(
            prod_gid,
            shopify_client=client,
            proposal_collection=fake_proposals,
            settings=SimpleNamespace(SHOPIFY_STORE_DOMAIN="ayusplash.myshopify.com"),
            prepare_description_proposal=prepare_description_proposal,
            application_id="app_1",
            shop_domain="ayusplash.myshopify.com",
            improvement_type="image_alt_text",
            target_fields=["image_alt_text"],
        )
    )
    approved_res = run_coroutine(
        executor_mod.approve_description_proposal(
            proposal2["proposal_id"],
            shopify_client=client,
            proposal_collection=fake_proposals,
            settings=SimpleNamespace(SHOPIFY_STORE_DOMAIN="ayusplash.myshopify.com"),
            shop_domain="ayusplash.myshopify.com",
            application_id="app_1",
        )
    )
    assert approved_res["verified"] is True
    assert approved_res["field_results"]["image_alt_text"]["status"] == "successful"
    assert len(client.mutations) == 1
    assert client.mutations[0][0] == "update_product_media_alt"


class _FakeMixedShopifyClient(_FakeShopifyClient):
    async def update_product_fields(self, product_id, updates, *, return_response=False):
        self.mutations.append(("update_product_fields", product_id, updates))
        return {"product": self.products_by_id[self.normalize_product_id(product_id)], "response": {"data": {}}, "user_errors": [], "graphql_errors": []}

    async def update_product_variant_quality(self, product_id, variant_updates, *, return_response=False):
        self.mutations.append(("update_product_variant_quality", product_id, variant_updates))
        return {"response": {"data": {}}, "user_errors": [], "graphql_errors": []}


def _make_pending_proposal(
    fake_proposals: _InMemoryProposalCollection,
    *,
    product_id: str,
    proposed_updates: dict,
    required_scopes: list[str] | None = None,
) -> str:
    doc = {
        "application_id": "app_1",
        "store": "ayusplash.myshopify.com",
        "product_id": product_id,
        "approval_status": "pending",
        "lifecycle_status": "pending",
        "proposal_version": 1,
        "proposed_updates": proposed_updates,
    }
    if required_scopes is not None:
        doc["required_scopes"] = required_scopes
    inserted = fake_proposals.insert_one(doc)
    return str(inserted.inserted_id)


def test_approve_alt_text_missing_write_files_rejected_before_claim(monkeypatch):
    prod_gid = "gid://shopify/Product/201"
    products = {
        prod_gid: {
            "id": prod_gid,
            "title": "Strawberry Juice",
            "media": {"nodes": [{"id": "gid://shopify/MediaImage/21", "status": "READY", "alt": "", "image": {"url": "https://cdn.example.com/1.jpg", "altText": ""}}]},
        }
    }
    client = _FakeShopifyClient(products)
    fake_proposals = _InMemoryProposalCollection()
    proposal_id = _make_pending_proposal(
        fake_proposals,
        product_id=prod_gid,
        proposed_updates={
            "image_alt_text": [
                {"media_id": "gid://shopify/MediaImage/21", "before_alt": "", "after_alt": "Fresh Strawberry Juice bottle"}
            ]
        },
        required_scopes=["write_products", "write_files"],
    )

    monkeypatch.setattr(
        executor_mod,
        "get_shopify_connection",
        lambda application_id, shop_domain: {"scopes": ["write_products", "write_metaobjects"]},
    )

    with pytest.raises(ValueError, match="write_files"):
        run_coroutine(
            executor_mod.approve_description_proposal(
                proposal_id,
                shopify_client=client,
                proposal_collection=fake_proposals,
                settings=SimpleNamespace(SHOPIFY_STORE_DOMAIN="ayusplash.myshopify.com"),
                shop_domain="ayusplash.myshopify.com",
                application_id="app_1",
            )
        )

    saved = fake_proposals.docs[0]
    assert saved["approval_status"] == "pending"
    assert saved["lifecycle_status"] == "pending"
    assert client.mutations == []


def test_approve_alt_text_with_write_files_succeeds(monkeypatch):
    prod_gid = "gid://shopify/Product/202"
    products = {
        prod_gid: {
            "id": prod_gid,
            "title": "Strawberry Juice",
            "media": {"nodes": [{"id": "gid://shopify/MediaImage/22", "status": "READY", "alt": "", "image": {"url": "https://cdn.example.com/1.jpg", "altText": ""}}]},
        }
    }
    client = _FakeShopifyClient(products)
    fake_proposals = _InMemoryProposalCollection()
    proposal_id = _make_pending_proposal(
        fake_proposals,
        product_id=prod_gid,
        proposed_updates={
            "image_alt_text": [
                {"media_id": "gid://shopify/MediaImage/22", "before_alt": "", "after_alt": "Fresh Strawberry Juice bottle"}
            ]
        },
    )

    monkeypatch.setattr(
        executor_mod,
        "get_shopify_connection",
        lambda application_id, shop_domain: {"scopes": "read_products,write_products,write_files"},
    )

    res = run_coroutine(
        executor_mod.approve_description_proposal(
            proposal_id,
            shopify_client=client,
            proposal_collection=fake_proposals,
            settings=SimpleNamespace(SHOPIFY_STORE_DOMAIN="ayusplash.myshopify.com"),
            shop_domain="ayusplash.myshopify.com",
            application_id="app_1",
        )
    )

    assert res["verified"] is True
    assert res["field_results"]["image_alt_text"]["status"] == "successful"
    assert len(client.mutations) == 1
    assert client.mutations[0][0] == "update_product_media_alt"


def test_approve_product_update_missing_write_products_rejected_before_claim(monkeypatch):
    prod_gid = "gid://shopify/Product/203"
    products = {
        prod_gid: {
            "id": prod_gid,
            "title": "Old Title",
            "descriptionHtml": "<p>Old</p>",
        }
    }
    client = _FakeMixedShopifyClient(products)
    fake_proposals = _InMemoryProposalCollection()
    proposal_id = _make_pending_proposal(
        fake_proposals,
        product_id=prod_gid,
        proposed_updates={"title": "New Title"},
    )

    monkeypatch.setattr(
        executor_mod,
        "get_shopify_connection",
        lambda application_id, shop_domain: {"scopes": ["write_files"]},
    )

    with pytest.raises(ValueError, match="write_products"):
        run_coroutine(
            executor_mod.approve_description_proposal(
                proposal_id,
                shopify_client=client,
                proposal_collection=fake_proposals,
                settings=SimpleNamespace(SHOPIFY_STORE_DOMAIN="ayusplash.myshopify.com"),
                shop_domain="ayusplash.myshopify.com",
                application_id="app_1",
            )
        )

    saved = fake_proposals.docs[0]
    assert saved["approval_status"] == "pending"
    assert saved["lifecycle_status"] == "pending"
    assert client.mutations == []


def test_approve_mixed_proposal_missing_one_scope_prevents_partial_mutations(monkeypatch):
    prod_gid = "gid://shopify/Product/204"
    products = {
        prod_gid: {
            "id": prod_gid,
            "title": "Strawberry Juice",
            "variants": {"nodes": [{"id": "gid://shopify/ProductVariant/304", "sku": "OLD-SKU"}]},
            "media": {"nodes": [{"id": "gid://shopify/MediaImage/24", "status": "READY", "alt": "", "image": {"url": "https://cdn.example.com/1.jpg", "altText": ""}}]},
        }
    }
    client = _FakeMixedShopifyClient(products)
    fake_proposals = _InMemoryProposalCollection()
    proposal_id = _make_pending_proposal(
        fake_proposals,
        product_id=prod_gid,
        proposed_updates={
            "sku": [{"variant_id": "gid://shopify/ProductVariant/304", "after_sku": "NEW-SKU"}],
            "image_alt_text": [
                {"media_id": "gid://shopify/MediaImage/24", "before_alt": "", "after_alt": "Fresh Strawberry Juice bottle"}
            ],
        },
    )

    monkeypatch.setattr(
        executor_mod,
        "get_shopify_connection",
        lambda application_id, shop_domain: {"scopes": ["write_products"]},
    )

    with pytest.raises(ValueError, match="write_files"):
        run_coroutine(
            executor_mod.approve_description_proposal(
                proposal_id,
                shopify_client=client,
                proposal_collection=fake_proposals,
                settings=SimpleNamespace(SHOPIFY_STORE_DOMAIN="ayusplash.myshopify.com"),
                shop_domain="ayusplash.myshopify.com",
                application_id="app_1",
            )
        )

    saved = fake_proposals.docs[0]
    assert saved["approval_status"] == "pending"
    assert saved["lifecycle_status"] == "pending"
    assert client.mutations == []


def test_approve_missing_shopify_connection_rejected_before_claim(monkeypatch):
    prod_gid = "gid://shopify/Product/205"
    products = {prod_gid: {"id": prod_gid, "title": "Strawberry Juice"}}
    client = _FakeMixedShopifyClient(products)
    fake_proposals = _InMemoryProposalCollection()
    proposal_id = _make_pending_proposal(
        fake_proposals,
        product_id=prod_gid,
        proposed_updates={"title": "New Title"},
    )

    monkeypatch.setattr(
        executor_mod,
        "get_shopify_connection",
        lambda application_id, shop_domain: None,
    )

    with pytest.raises(ValueError, match="no active Shopify connection"):
        run_coroutine(
            executor_mod.approve_description_proposal(
                proposal_id,
                shopify_client=client,
                proposal_collection=fake_proposals,
                settings=SimpleNamespace(SHOPIFY_STORE_DOMAIN="ayusplash.myshopify.com"),
                shop_domain="ayusplash.myshopify.com",
                application_id="app_1",
            )
        )

    saved = fake_proposals.docs[0]
    assert saved["approval_status"] == "pending"
    assert saved["lifecycle_status"] == "pending"
    assert client.mutations == []
