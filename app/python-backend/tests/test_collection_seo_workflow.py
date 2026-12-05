"""Mocked tests for Collection SEO optimization, Before & After persistence, verification, and Undo."""

import os
os.environ.setdefault("MONGODB_URI", "mongodb://127.0.0.1:27017/test_db")

from types import SimpleNamespace
from bson import ObjectId
from fastapi import HTTPException
import pytest

from app.api.v1 import agent_chat_routes
from app.services import collection_seo_service as cs_mod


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

    def update_one(self, query, update):
        matched = 0
        for d in self.docs:
            ok = True
            for k, v in query.items():
                if isinstance(v, dict) and "$ne" in v:
                    if d.get(k) == v["$ne"]:
                        ok = False
                        break
                elif isinstance(v, dict) and "$in" in v:
                    if d.get(k) not in v["$in"]:
                        ok = False
                        break
                elif d.get(k) != v:
                    ok = False
                    break
            if ok:
                if "$set" in update:
                    d.update(update["$set"])
                matched += 1
        return SimpleNamespace(matched_count=matched)

    def find_one(self, query):
        for d in self.docs:
            if all(d.get(k) == v for k, v in query.items()):
                return d
        return None

    def find(self, query=None, projection=None):
        query = query or {}
        matched = [dict(d) for d in self.docs if all(d.get(k) == v for k, v in query.items())]
        if projection:
            include_keys = {k for k, v in projection.items() if k != "_id" and v}
            exclude_keys = {k for k, v in projection.items() if not v}
            projected = []
            for d in matched:
                if include_keys:
                    item = {k: d[k] for k in include_keys if k in d}
                    if "_id" in d and "_id" not in exclude_keys:
                        item["_id"] = d["_id"]
                else:
                    item = {k: v for k, v in d.items() if k not in exclude_keys}
                projected.append(item)
            matched = projected

        class _Cursor:
            def __init__(self, items):
                self._items = items

            def sort(self, field, direction=-1):
                self._items.sort(key=lambda x: x.get(field) or "", reverse=(direction < 0))
                return self

            def limit(self, n):
                self._items = self._items[:n]
                return self

            def max_time_ms(self, ms):
                return self

            def __iter__(self):
                return iter(self._items)

        return _Cursor(matched)


class _FakeCollectionShopifyClient:
    def __init__(self, *, mode="ok", products_count=0):
        self.mode = mode
        self.calls = []
        self.collection_state = {
            "id": "gid://shopify/Collection/555",
            "title": "Coconut Water & Hydration Drinks",
            "handle": "coconut-water-hydration",
            "description": "Refreshing natural hydration.",
            "descriptionHtml": "<p>Refreshing natural hydration.</p>",
            "updatedAt": "2026-12-02T05:00:00Z",
            "productsCount": {"count": products_count},
            "image": {"url": "https://cdn.example.com/col.jpg", "altText": "Coconut Water"},
            "seo": {"title": "", "description": ""},
            "ruleSet": None,
        }

    async def get_collection_by_id(self, collection_id):
        self.calls.append(("get_collection_by_id", collection_id))
        return dict(self.collection_state)

    async def update_collection_fields(self, collection_id, updates, *, return_response=False):
        self.calls.append(("update_collection_fields", collection_id, updates))
        if self.mode == "user_error":
            return {
                "collection": None,
                "user_errors": [{"field": ["seo"], "message": "SEO title too long"}],
                "graphql_errors": [],
            }
        if self.mode == "mismatch":
            return {
                "collection": dict(self.collection_state),
                "user_errors": [],
                "graphql_errors": [],
            }

        if "title" in updates:
            self.collection_state["title"] = updates["title"]
        if "descriptionHtml" in updates:
            self.collection_state["descriptionHtml"] = updates["descriptionHtml"]
            self.collection_state["description"] = updates["descriptionHtml"]
        if "handle" in updates:
            self.collection_state["handle"] = updates["handle"]
        if "seo" in updates:
            self.collection_state["seo"] = {
                "title": updates["seo"].get("title", self.collection_state["seo"]["title"]),
                "description": updates["seo"].get("description", self.collection_state["seo"]["description"]),
            }
        return {
            "collection": dict(self.collection_state),
            "user_errors": [],
            "graphql_errors": [],
        }


SHOP = "ayusplash.myshopify.com"


def test_collection_seo_status_calculation():
    assert cs_mod.compute_collection_seo_status("Title", "Desc") == "Optimized"
    assert cs_mod.compute_collection_seo_status("Title", "   ") == "Needs attention"
    assert cs_mod.compute_collection_seo_status("", "Desc") == "Needs attention"
    assert cs_mod.compute_collection_seo_status("", "") == "Missing SEO"


def test_zero_product_collection_propose_apply_verify_and_undo():
    fake_audit = _FakeAuditCollection()
    client = _FakeCollectionShopifyClient(mode="ok", products_count=0)

    # 1. Propose (captures original Before values; works with 0 products)
    proposals = run_coroutine(
        cs_mod.propose_collection_seo(
            collection_ids=["gid://shopify/Collection/555"],
            target_fields=["seo_title", "seo_description"],
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            instructions="Natural electrolytes",
            audit_col=fake_audit,
        )
    )
    assert len(proposals) == 1
    rec = proposals[0]
    assert rec["approval_status"] == "pending"
    assert rec["original_values"]["seo_title"] == ""
    assert rec["original_values"]["seo_description"] == ""
    assert "Coconut Water" in rec["proposed_values"]["seo_title"]
    assert "title" not in rec["proposed_values"]  # Unselected fields untouched

    # 2. Approval required
    with pytest.raises(ValueError, match="approval"):
        run_coroutine(
            cs_mod.apply_collection_seo(
                audit_id=rec["audit_id"],
                approved=False,
                approved_fields=rec["proposed_values"],
                shopify_client=client,
                application_id="app_1",
                shop_domain=SHOP,
                audit_col=fake_audit,
            )
        )

    # 3. Apply & live Shopify read-back verification
    applied = run_coroutine(
        cs_mod.apply_collection_seo(
            audit_id=rec["audit_id"],
            approved=True,
            approved_fields={"seo_title": rec["proposed_values"]["seo_title"]},
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_audit,
        )
    )
    assert applied["shopify_mutation_status"] == "applied"
    assert applied["verification_status"] == "verified"
    assert applied["restoration_status"] == "available_to_undo"
    assert applied["original_values"]["seo_title"] == ""  # Before value preserved!
    assert applied["verified_values"]["seo_title"] == rec["proposed_values"]["seo_title"]
    assert applied["verified_values"]["title"] == "Coconut Water & Hydration Drinks"

    # 4. Selective-field Undo restores only changed field (seo_title -> "")
    undone = run_coroutine(
        cs_mod.undo_collection_seo(
            audit_id=rec["audit_id"],
            approved=True,
            force_override=False,
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_audit,
        )
    )
    assert undone["restoration_status"] == "restored_and_verified"
    assert client.collection_state["seo"]["title"] == ""
    assert client.collection_state["title"] == "Coconut Water & Hydration Drinks"

    # 5. History preserves full Before & After comparison
    history = cs_mod.list_collection_optimizations(
        shop_domain=SHOP,
        application_id="app_1",
        audit_col=fake_audit,
    )
    assert len(history) == 1
    assert history[0]["operation_id"] == rec["operation_id"]


def test_collection_seo_failure_retains_original_and_blocks_verified():
    fake_audit = _FakeAuditCollection()
    client = _FakeCollectionShopifyClient(mode="user_error")

    proposals = run_coroutine(
        cs_mod.propose_collection_seo(
            collection_ids=["gid://shopify/Collection/555"],
            target_fields=["seo_title"],
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_audit,
        )
    )
    rec = proposals[0]

    with pytest.raises(ValueError, match="SEO title too long"):
        run_coroutine(
            cs_mod.apply_collection_seo(
                audit_id=rec["audit_id"],
                approved=True,
                approved_fields=rec["proposed_values"],
                shopify_client=client,
                application_id="app_1",
                shop_domain=SHOP,
                audit_col=fake_audit,
            )
        )

    stored = fake_audit.docs[0]
    assert stored["shopify_mutation_status"] == "failed"
    assert stored["verification_status"] == "failed"
    assert stored["original_values"]["seo_title"] == ""
    assert stored["verified_values"] == {}


def test_collection_seo_verification_mismatch_marks_verification_required():
    fake_audit = _FakeAuditCollection()
    client = _FakeCollectionShopifyClient(mode="mismatch")

    proposals = run_coroutine(
        cs_mod.propose_collection_seo(
            collection_ids=["gid://shopify/Collection/555"],
            target_fields=["seo_title"],
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_audit,
        )
    )
    rec = proposals[0]
    applied = run_coroutine(
        cs_mod.apply_collection_seo(
            audit_id=rec["audit_id"],
            approved=True,
            approved_fields=rec["proposed_values"],
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_audit,
        )
    )
    assert applied["verification_status"] == "verification_required"
    assert "seo_title" in applied["failed_fields"]
    assert applied["restoration_status"] == "not_applicable"


def test_collection_routes_delegate_cleanly(monkeypatch):
    fake_audit = _FakeAuditCollection()
    client = _FakeCollectionShopifyClient(mode="ok")
    monkeypatch.setattr(cs_mod, "audit_history_collection", fake_audit)
    ctx = SimpleNamespace(application_id="app_1", shop_domain=SHOP, shopify_client=client)

    propose_res = run_coroutine(
        agent_chat_routes.propose_collection_seo_route(
            {"collection_ids": ["gid://shopify/Collection/555"], "target_fields": ["seo_title"]},
            context=ctx,
        )
    )
    assert propose_res["count"] == 1
    audit_id = propose_res["proposals"][0]["audit_id"]

    with pytest.raises(HTTPException) as exc_400:
        run_coroutine(
            agent_chat_routes.apply_collection_seo_route(
                {"audit_id": audit_id, "approved": False, "approved_fields": {"seo_title": "X"}},
                context=ctx,
            )
        )
    assert exc_400.value.status_code == 400

    apply_res = run_coroutine(
        agent_chat_routes.apply_collection_seo_route(
            {
                "audit_id": audit_id,
                "approved": True,
                "approved_fields": propose_res["proposals"][0]["proposed_values"],
            },
            context=ctx,
        )
    )
    assert apply_res["success"] is True
    assert apply_res["record"]["verification_status"] == "verified"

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

    monkeypatch.setattr(agent_chat_routes, "run_blocking", _fake_run_blocking)
    hist_res = run_coroutine(
        agent_chat_routes.list_collection_seo_history_route(limit=20, context=ctx)
    )
    assert hist_res["count"] == 1


def test_collection_cross_store_isolation_duplicate_apply_and_undo_conflict():
    fake_audit = _FakeAuditCollection()
    client = _FakeCollectionShopifyClient(mode="ok")

    proposals = run_coroutine(
        cs_mod.propose_collection_seo(
            collection_ids=["gid://shopify/Collection/555"],
            target_fields=["seo_title", "handle"],
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_audit,
        )
    )
    rec = proposals[0]

    # Cross-store apply must be rejected
    with pytest.raises(ValueError, match="not found"):
        run_coroutine(
            cs_mod.apply_collection_seo(
                audit_id=rec["audit_id"],
                approved=True,
                approved_fields={"seo_title": rec["proposed_values"]["seo_title"]},
                shopify_client=client,
                application_id="app_1",
                shop_domain="other-store.myshopify.com",
                audit_col=fake_audit,
            )
        )

    # Apply only seo_title (partial update, handle unchanged)
    applied = run_coroutine(
        cs_mod.apply_collection_seo(
            audit_id=rec["audit_id"],
            approved=True,
            approved_fields={"seo_title": rec["proposed_values"]["seo_title"]},
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_audit,
        )
    )
    assert applied["verification_status"] == "verified"
    assert client.collection_state["handle"] == "coconut-water-hydration"

    # Duplicate apply must be blocked
    with pytest.raises(ValueError, match="already been applied"):
        run_coroutine(
            cs_mod.apply_collection_seo(
                audit_id=rec["audit_id"],
                approved=True,
                approved_fields={"seo_title": "Duplicate"},
                shopify_client=client,
                application_id="app_1",
                shop_domain=SHOP,
                audit_col=fake_audit,
            )
        )

    # Cross-store undo must be rejected
    with pytest.raises(ValueError, match="not found"):
        run_coroutine(
            cs_mod.undo_collection_seo(
                audit_id=rec["audit_id"],
                approved=True,
                force_override=False,
                shopify_client=client,
                application_id="app_1",
                shop_domain="other-store.myshopify.com",
                audit_col=fake_audit,
            )
        )

    # Simulate newer merchant edit on Shopify -> Undo conflict detected
    client.collection_state["seo"]["title"] = "Merchant Custom SEO Title"
    with pytest.raises(ValueError, match="changed externally"):
        run_coroutine(
            cs_mod.undo_collection_seo(
                audit_id=rec["audit_id"],
                approved=True,
                force_override=False,
                shopify_client=client,
                application_id="app_1",
                shop_domain=SHOP,
                audit_col=fake_audit,
            )
        )

    # With force_override=True, Undo restores only the changed field (seo_title -> "")
    undone = run_coroutine(
        cs_mod.undo_collection_seo(
            audit_id=rec["audit_id"],
            approved=True,
            force_override=True,
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_audit,
        )
    )
    assert undone["restoration_status"] == "restored_and_verified"
    assert client.collection_state["seo"]["title"] == ""
    assert client.collection_state["handle"] == "coconut-water-hydration"
