"""Regression tests for Undo visibility/persistence (audit_history only) and image main-image verification."""

import os
os.environ.setdefault("MONGODB_URI", "mongodb://127.0.0.1:27017/test_db")

import asyncio
from types import SimpleNamespace
from bson import ObjectId
from fastapi import HTTPException
import pytest

from app.agent.proposals import verifier as verifier_mod
from app.api.v1 import agent_chat_routes
from app.repositories import undo_snapshots as undo_repo
from app.repositories import workflow_state as ws_mod
from app.services.image_generation import shopify_upload as su_mod


class _FakeCol:
    def __init__(self):
        self.docs = []

    def create_index(self, *args, **kwargs):
        return "fake_idx"

    def insert_one(self, doc):
        d = dict(doc)
        if "_id" not in d:
            d["_id"] = ObjectId()
        self.docs.append(d)
        return SimpleNamespace(inserted_id=d["_id"])

    def _match(self, doc, query):
        for k, v in query.items():
            if isinstance(v, dict):
                if "$in" in v and doc.get(k) not in v["$in"]:
                    return False
                if "$ne" in v and doc.get(k) == v["$ne"]:
                    return False
            elif doc.get(k) != v:
                return False
        return True

    def find_one(self, query, sort=None):
        matches = [d for d in self.docs if self._match(d, query)]
        if not matches:
            return None
        if sort:
            key, direction = sort[0]
            matches.sort(key=lambda x: str(x.get(key) or ""), reverse=(direction < 0))
        return matches[0]

    def find(self, query, projection=None):
        matches = [d for d in self.docs if self._match(d, query)]

        class _Cursor(list):
            def sort(self, *args, **kwargs):
                return self

            def skip(self, n):
                return _Cursor(self[n:])

            def limit(self, n):
                return _Cursor(self[:n])

        return _Cursor(matches)

    def update_one(self, query, update):
        matched = 0
        for d in self.docs:
            if self._match(d, query):
                if "$set" in update:
                    d.update(update["$set"])
                for f in update.get("$unset", {}):
                    d.pop(f, None)
                matched += 1
                break
        return SimpleNamespace(matched_count=matched, modified_count=matched)


def test_verifier_creates_undo_snapshot_in_audit_history_and_attaches_id(monkeypatch):
    proposals = _FakeCol()
    audits = _FakeCol()

    pid = ObjectId()
    proposals.docs.append({
        "_id": pid,
        "store": "ayusplash.myshopify.com",
        "application_id": "app_productrank_frontend",
        "product_id": "gid://shopify/Product/15403682431211",
        "product_title": "Mango Fruit Juice",
        "approval_status": "verification_required",
        "lifecycle_status": "verification_required",
        "current_values": {
            "descriptionHtml": "<p>Old description</p>",
            "seo_title": "Old SEO Title",
            "seo_description": "Old Meta Desc",
            "tags": ["mango", "juice"],
        },
        "proposed_updates": {
            "descriptionHtml": "<p>New description</p>",
            "seo": {"title": "New SEO Title", "description": "New Meta Desc"},
            "tags": ["mango", "juice", "tropical"],
        },
    })

    class _FakeShopify:
        def normalize_product_id(self, val):
            return str(val)

        async def get_product_by_id(self, product_id):
            return {
                "id": "gid://shopify/Product/15403682431211",
                "title": "Mango Fruit Juice",
                "handle": "mango-fruit-juice",
                "descriptionHtml": "<p>New description</p>",
                "seo": {"title": "New SEO Title", "description": "New Meta Desc"},
                "tags": ["mango", "juice", "tropical"],
            }

    monkeypatch.setattr(undo_repo, "undo_snapshot_collection", audits)
    monkeypatch.setattr(verifier_mod, "invalidate_audit_cache_for_product", lambda *a, **k: None)

    res = asyncio.run(
        verifier_mod.verify_proposal_update(
            str(pid),
            shopify_client=_FakeShopify(),
            proposal_collection=proposals,
            settings=SimpleNamespace(SHOPIFY_STORE_DOMAIN="ayusplash.myshopify.com"),
            application_id="app_productrank_frontend",
            shop_domain="ayusplash.myshopify.com",
        )
    )

    assert res["verified"] is True
    assert res["undo_snapshot_id"]
    assert res["restoration_status"] == "available_to_undo"
    assert len(audits.docs) == 1
    assert audits.docs[0]["record_type"] == "product_undo"
    assert audits.docs[0]["original_values"] == {
        "descriptionHtml": "<p>Old description</p>",
        "seo_title": "Old SEO Title",
        "seo_description": "Old Meta Desc",
        "tags": ["mango", "juice"],
    }
    assert proposals.docs[0]["undo_snapshot_id"] == res["undo_snapshot_id"]


def test_conversation_messages_enriches_undo_metadata_and_prevents_duplicate_undo(monkeypatch):
    proposals = _FakeCol()
    audits = _FakeCol()
    messages = _FakeCol()

    pid = ObjectId()
    snap_id = ObjectId()
    audits.docs.append({
        "_id": snap_id,
        "record_type": "product_undo",
        "store": "ayusplash.myshopify.com",
        "application_id": "app_productrank_frontend",
        "proposal_id": str(pid),
        "product_id": "gid://shopify/Product/15403682431211",
        "numeric_product_id": "15403682431211",
        "product_title": "Mango Fruit Juice",
        "original_values": {"descriptionHtml": "<p>Old</p>", "tags": ["mango"]},
        "applied_values": {"descriptionHtml": "<p>New</p>", "tags": ["mango", "fresh"]},
        "changed_fields": ["descriptionHtml", "tags"],
        "restoration_status": "available_to_undo",
        "restorations": [],
    })
    proposals.docs.append({
        "_id": pid,
        "store": "ayusplash.myshopify.com",
        "application_id": "app_productrank_frontend",
        "product_id": "gid://shopify/Product/15403682431211",
        "product_title": "Mango Fruit Juice",
        "approval_status": "approved",
        "lifecycle_status": "verified",
        "verified": True,
        "undo_snapshot_id": str(snap_id),
        "restoration_status": "available_to_undo",
    })
    messages.docs.append({
        "_id": ObjectId(),
        "conversation_id": "conv_1",
        "store": "ayusplash.myshopify.com",
        "application_id": "app_productrank_frontend",
        "role": "agent",
        "content": "Proposal created",
        "data": {
            "proposals": [{
                "proposal_id": str(pid),
                "approval_status": "pending",
                "lifecycle_status": "pending",
            }]
        },
    })

    monkeypatch.setattr(ws_mod, "validate_conversation", lambda *a, **k: None)
    monkeypatch.setattr(ws_mod, "message_collection", messages)
    monkeypatch.setattr(ws_mod, "proposal_collection", proposals)

    loaded = ws_mod.get_conversation_messages(
        "conv_1",
        application_id="app_productrank_frontend",
        shop_domain="ayusplash.myshopify.com",
    )
    enriched_prop = loaded[0]["result"]["proposals"][0]
    assert enriched_prop["lifecycle_status"] == "verified"
    assert enriched_prop["undo_snapshot_id"] == str(snap_id)
    assert enriched_prop["restoration_status"] == "available_to_undo"

    # Mark restored and verify duplicate undo restoration is rejected
    undo_repo.mark_undo_restoration_result(
        str(snap_id),
        restoration_proposal_id="rest_1",
        status="restored_and_verified",
        shop_domain="ayusplash.myshopify.com",
        application_id="app_productrank_frontend",
        snapshot_col=audits,
    )
    class _FakeReadClient:
        async def get_product_by_id(self, pid):
            return {
                "id": pid,
                "title": "Mango Fruit Juice",
                "descriptionHtml": "<p>New</p>",
                "tags": ["mango", "fresh"],
            }

    with pytest.raises(ValueError, match="already been restored"):
        asyncio.run(
            undo_repo.prepare_undo_restoration_proposal(
                str(snap_id),
                shopify_client=_FakeReadClient(),
                shop_domain="ayusplash.myshopify.com",
                application_id="app_productrank_frontend",
                snapshot_col=audits,
            )
        )


def test_image_reorder_timeout_reconciled_by_readback_and_manual_verify(monkeypatch):
    audits = _FakeCol()
    image_id = "6b0fe8942da0a6c9a80cc362"
    product_id = "gid://shopify/Product/15403682431211"
    media_id = "gid://shopify/MediaImage/47920488284395"

    monkeypatch.setattr(su_mod, "audit_history_collection", audits)
    monkeypatch.setattr(su_mod, "_INDEX_READY", True)
    monkeypatch.setattr(
        su_mod,
        "read_generated_image_bytes",
        lambda _id: (
            b"fake-jpg-bytes",
            "image/jpeg",
            {
                "application_id": "app_1",
                "shop_domain": "ayusplash.myshopify.com",
                "shopify_product_gid": product_id,
                "product_title": "Mango Fruit Juice",
            },
        ),
    )

    class _FakeStaged:
        async def stage_image_bytes(self, **kwargs):
            return {"resourceUrl": "https://staged.example.com/img.jpg", "parameters": []}

    monkeypatch.setattr(su_mod, "ShopifyStagedUploadService", lambda: _FakeStaged())

    class _ShopifyClient:
        def __init__(self, *, first_on_readback: bool):
            self.create_calls = 0
            self.first_on_readback = first_on_readback

        async def create_product_media(self, pid, media_input, return_response=True):
            self.create_calls += 1
            return {"media": [{"id": media_id}], "user_errors": [], "graphql_errors": []}

        async def reorder_product_media(self, pid, mid):
            raise TimeoutError("Shopify reorder Job did not finish before the timeout.")

        async def get_product_by_id(self, pid):
            edges = (
                [{"node": {"id": media_id}}, {"node": {"id": "gid://shopify/MediaImage/1"}}]
                if self.first_on_readback
                else [{"node": {"id": "gid://shopify/MediaImage/1"}}, {"node": {"id": media_id}}]
            )
            return {"id": product_id, "media": {"edges": edges}}

    # Case 1: Reorder timed out, but read-back confirms image is NOT yet first -> verification_pending, NO duplicate upload
    client_not_first = _ShopifyClient(first_on_readback=False)
    with pytest.raises(su_mod.GeneratedImageShopifyUploadError, match="Retry verification"):
        asyncio.run(
            su_mod.upload_generated_image_to_shopify(
                image_id=image_id,
                product_id=product_id,
                shopify_client=client_not_first,
                application_id="app_1",
                shop_domain="ayusplash.myshopify.com",
            )
        )
    assert client_not_first.create_calls == 1
    assert audits.docs[0]["status"] == "manual_review"
    assert audits.docs[0]["verification_state"] == "verification_pending"
    assert audits.docs[0]["shopify_media_id"] == media_id

    # Now Shopify finishes reordering; Retry verification confirms position 0 without re-uploading!
    client_not_first.first_on_readback = True
    verified = asyncio.run(
        su_mod.verify_generated_image_upload(
            image_id=image_id,
            shopify_client=client_not_first,
            application_id="app_1",
            shop_domain="ayusplash.myshopify.com",
        )
    )
    assert client_not_first.create_calls == 1
    assert verified["status"] == "applied"
    assert verified["featured_image_verified"] is True
    assert verified["undo_available"] is True
    assert audits.docs[0]["status"] == "applied"


def test_upload_route_maps_could_not_confirm_to_504_not_502(monkeypatch):
    from app.services.image_generation import shopify_upload as su_mod

    async def fake_upload(**kwargs):
        raise su_mod.GeneratedImageShopifyUploadError(
            "The image was uploaded, but Shopify could not confirm it as the main image. Retry verification instead of uploading it again."
        )

    monkeypatch.setattr(su_mod, "upload_generated_image_to_shopify", fake_upload)
    ctx = SimpleNamespace(
        shopify_client=SimpleNamespace(),
        application_id="app_1",
        shop_domain="ayusplash.myshopify.com",
    )
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(
            agent_chat_routes.upload_generated_image_to_shopify_route(
                "6b0fe8942da0a6c9a80cc362",
                {"product_id": "gid://shopify/Product/15403682431211", "approved": True},
                context=ctx,
            )
        )
    assert exc_info.value.status_code == 504


def test_concurrent_approve_blocks_duplicate_mutation_and_already_verified_is_idempotent(monkeypatch):
    from app.agent.proposals import executor as exec_mod

    proposals = _FakeCol()
    audits = _FakeCol()
    pid = ObjectId()
    proposals.docs.append({
        "_id": pid,
        "store": "ayusplash.myshopify.com",
        "application_id": "app_productrank_frontend",
        "product_id": "gid://shopify/Product/15403682431211",
        "product_title": "Mango Fruit Juice",
        "approval_status": "pending",
        "lifecycle_status": "pending",
        "proposal_version": 1,
        "current_values": {"seo_title": "Old Title"},
        "proposed_updates": {"seo": {"title": "New Title"}},
    })

    class _FakeShopify:
        def __init__(self):
            self.mutation_calls = 0

        def normalize_product_id(self, val):
            return str(val)

        async def get_product_by_id(self, product_id):
            return {
                "id": product_id,
                "title": "Mango Fruit Juice",
                "handle": "mango-fruit-juice",
                "seo": {
                    "title": "New Title" if self.mutation_calls > 0 else "Old Title",
                    "description": "",
                },
            }

        async def update_product_fields(self, *, product_id, updates, return_response=True):
            self.mutation_calls += 1
            await asyncio.sleep(0.02)
            return {"product": {"id": product_id}, "response": {}, "user_errors": [], "graphql_errors": []}

    client = _FakeShopify()
    monkeypatch.setattr(undo_repo, "undo_snapshot_collection", audits)
    monkeypatch.setattr(exec_mod, "invalidate_audit_cache_for_product", lambda *a, **k: None)

    async def run_two_workers():
        return await asyncio.gather(
            exec_mod.approve_description_proposal(
                str(pid),
                shopify_client=client,
                proposal_collection=proposals,
                settings=SimpleNamespace(SHOPIFY_STORE_DOMAIN="ayusplash.myshopify.com"),
                application_id="app_productrank_frontend",
                shop_domain="ayusplash.myshopify.com",
            ),
            exec_mod.approve_description_proposal(
                str(pid),
                shopify_client=client,
                proposal_collection=proposals,
                settings=SimpleNamespace(SHOPIFY_STORE_DOMAIN="ayusplash.myshopify.com"),
                application_id="app_productrank_frontend",
                shop_domain="ayusplash.myshopify.com",
            ),
            return_exceptions=True,
        )

    r1, r2 = asyncio.run(run_two_workers())
    # Exactly one worker executed the mutation; the other was blocked or returned idempotently without mutating.
    assert client.mutation_calls == 1
    assert any(isinstance(r, dict) and r.get("verified") is True for r in (r1, r2))
    assert any(isinstance(r, ValueError) for r in (r1, r2))
    assert len(audits.docs) == 1
    assert audits.docs[0]["record_type"] == "product_undo"

    # Calling approve again on an already-verified proposal returns idempotently and never mutates Shopify
    calls_before = client.mutation_calls
    idempotent_res = asyncio.run(
        exec_mod.approve_description_proposal(
            str(pid),
            shopify_client=client,
            proposal_collection=proposals,
            settings=SimpleNamespace(SHOPIFY_STORE_DOMAIN="ayusplash.myshopify.com"),
            application_id="app_productrank_frontend",
            shop_domain="ayusplash.myshopify.com",
        )
    )
    assert idempotent_res["idempotent"] is True
    assert idempotent_res["verified"] is True
    assert client.mutation_calls == calls_before


def test_failed_verification_creates_zero_undo_records(monkeypatch):
    proposals = _FakeCol()
    audits = _FakeCol()
    pid = ObjectId()
    proposals.docs.append({
        "_id": pid,
        "store": "ayusplash.myshopify.com",
        "application_id": "app_productrank_frontend",
        "product_id": "gid://shopify/Product/15403682431211",
        "product_title": "Mango Fruit Juice",
        "approval_status": "verification_required",
        "lifecycle_status": "verification_required",
        "current_values": {"seo_title": "Old Title"},
        "proposed_updates": {"seo": {"title": "Expected Title"}},
    })

    class _MismatchShopify:
        def normalize_product_id(self, val):
            return str(val)

        async def get_product_by_id(self, product_id):
            return {
                "id": product_id,
                "title": "Mango Fruit Juice",
                "seo": {"title": "Different Title", "description": ""},
            }

    monkeypatch.setattr(undo_repo, "undo_snapshot_collection", audits)
    res = asyncio.run(
        verifier_mod.verify_proposal_update(
            str(pid),
            shopify_client=_MismatchShopify(),
            proposal_collection=proposals,
            settings=SimpleNamespace(SHOPIFY_STORE_DOMAIN="ayusplash.myshopify.com"),
            application_id="app_productrank_frontend",
            shop_domain="ayusplash.myshopify.com",
        )
    )
    assert res["verified"] is False
    assert res["lifecycle_status"] == "verification_failed"
    assert len(audits.docs) == 0
