"""Tests for generated-image upload status, permissions, safety guards, and product prompt grounding."""

import base64
import os
os.environ.setdefault("MONGODB_URI", "mongodb://127.0.0.1:27017/test_db")

from types import SimpleNamespace
from bson import ObjectId
from fastapi import HTTPException
import httpx
import pytest

from app.api.v1 import agent_chat_routes
from app.cloudflare_image_generation.image_generator import build_product_image_prompt
from app.db import mongodb as mongodb_mod
from app.integrations.auth import require_permission
from app.services.image_generation import shopify_upload as su_mod
from app.agent.workflows import merchant_request as mr_mod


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
    def __init__(self, initial_docs=None):
        self.docs = list(initial_docs or [])

    def create_index(self, *args, **kwargs):
        return "fake_index"

    def insert_one(self, doc):
        d = dict(doc)
        if "_id" not in d:
            d["_id"] = ObjectId()
        self.docs.append(d)
        return SimpleNamespace(inserted_id=d["_id"])

    def update_one(self, query, update):
        matched = 0
        for d in self.docs:
            if all(d.get(k) == v for k, v in query.items()):
                if "$set" in update:
                    d.update(update["$set"])
                for field in update.get("$unset", {}):
                    d.pop(field, None)
                matched += 1
        return SimpleNamespace(matched_count=matched)

    def find(self, query):
        return [d for d in self.docs if all(d.get(k) == v for k, v in query.items())]

    def find_one(self, query, sort=None):
        matches = [d for d in self.docs if all(d.get(k) == v for k, v in query.items())]
        if not matches:
            return None
        if sort:
            key, direction = sort[0]
            matches.sort(key=lambda x: x.get(key) or "", reverse=(direction < 0))
        return matches[0]


class _FakeStagedUploadService:
    async def stage_image_bytes(self, **kwargs):
        return {
            "resourceUrl": "https://shopify-staged.example.com/uploads/img.png",
            "parameters": [{"name": "key", "value": "tmp/img.png"}],
        }


class _FakeShopifyClient:
    def __init__(self, *, mode="ok"):
        self.mode = mode
        self.calls = []
        self.media_ids = ["gid://shopify/MediaImage/888000"]

    async def create_product_media(self, product_id, media_input, *, return_response=False):
        self.calls.append(("create_product_media", product_id, media_input))
        if self.mode == "timeout":
            raise httpx.ReadTimeout("Shopify request timed out")
        if self.mode == "graphql_errors":
            return {
                "media": [],
                "user_errors": [],
                "graphql_errors": [{"message": "Internal Shopify GraphQL error"}],
            }
        return {
            "media": [
                {
                    "id": "gid://shopify/MediaImage/888001",
                    "alt": media_input.get("altText", ""),
                    "status": "UPLOADED",
                }
            ],
            "user_errors": [],
            "graphql_errors": [],
        }

    async def reorder_product_media(self, product_id, media_id):
        self.calls.append(("reorder_product_media", product_id, media_id))

        if media_id in self.media_ids:
            self.media_ids.remove(media_id)

        self.media_ids.insert(0, media_id)

        return {
            "product_id": product_id,
            "media_id": media_id,
            "verified_first": self.media_ids[0] == media_id,
        }

    async def delete_product_media(self, product_id, media_id):
        self.calls.append(("delete_product_media", product_id, media_id))
        if media_id in self.media_ids:
            self.media_ids.remove(media_id)
        return {"deletedMediaIds": [media_id], "mediaUserErrors": []}


IMAGE_ID = "507f1f77bcf86cd799439011"
SHOP = "ayusplash.myshopify.com"


def _make_context(client=None):
    return SimpleNamespace(
        application_id="app_1",
        shop_domain=SHOP,
        shopify_client=client or _FakeShopifyClient(),
    )


def _setup_upload(monkeypatch, initial_docs=None, staged_cls=_FakeStagedUploadService):
    fake_audit = _FakeAuditCollection(initial_docs)
    gridfs_tuple = (
        b"\x89PNG\r\n\x1a\nmock-png-bytes",
        "image/png",
        {
            "application_id": "app_1",
            "shop_domain": SHOP,
            "content_type": "image/png",
            "product_id": "gid://shopify/Product/101",
            "product_title": "Fresh Strawberry Juice",
        },
    )
    monkeypatch.setattr(su_mod, "_INDEX_READY", True)
    monkeypatch.setattr(su_mod, "audit_history_collection", fake_audit)
    monkeypatch.setattr(mongodb_mod, "audit_history_collection", fake_audit)
    monkeypatch.setattr(su_mod, "read_generated_image_bytes", lambda _id: gridfs_tuple)
    monkeypatch.setattr(su_mod, "ShopifyStagedUploadService", staged_cls)
    return fake_audit


# 1. none upload eligibility
def test_status_none_is_upload_eligible(monkeypatch):
    _setup_upload(monkeypatch, initial_docs=[])
    res = run_coroutine(
        agent_chat_routes.get_generated_image_upload_status_route(
            IMAGE_ID, context=_make_context()
        )
    )
    assert res["status"] == "none"
    assert res["can_upload"] is True
    assert res["undo_available"] is False


# 2. released upload eligibility
def test_status_released_eligible_only_without_media_or_resource(monkeypatch):
    safe_released = {
        "_id": ObjectId(),
        "event_type": su_mod.AUDIT_EVENT_UPLOAD,
        "generated_image_id": IMAGE_ID,
        "application_id": "app_1",
        "shop_domain": SHOP,
        "status": "released",
        "shopify_media_id": None,
        "resource_url": None,
    }
    _setup_upload(monkeypatch, initial_docs=[safe_released])
    res = run_coroutine(
        agent_chat_routes.get_generated_image_upload_status_route(
            IMAGE_ID, context=_make_context()
        )
    )
    assert res["status"] == "released"
    assert res["can_upload"] is True

    # If a resource_url or media_id exists, released must NOT allow upload
    unsafe_released = {**safe_released, "resource_url": "https://staged.example.com/x.png"}
    _setup_upload(monkeypatch, initial_docs=[unsafe_released])
    res_unsafe = run_coroutine(
        agent_chat_routes.get_generated_image_upload_status_route(
            IMAGE_ID, context=_make_context()
        )
    )
    assert res_unsafe["status"] == "released"
    assert res_unsafe["can_upload"] is False


# 3. pending upload protection
def test_pending_blocks_status_and_retry(monkeypatch):
    pending_doc = {
        "_id": ObjectId(),
        "event_type": su_mod.AUDIT_EVENT_UPLOAD,
        "generated_image_id": IMAGE_ID,
        "application_id": "app_1",
        "shop_domain": SHOP,
        "status": "pending",
    }
    _setup_upload(monkeypatch, initial_docs=[pending_doc])
    status_res = run_coroutine(
        agent_chat_routes.get_generated_image_upload_status_route(
            IMAGE_ID, context=_make_context()
        )
    )
    assert status_res["status"] == "pending"
    assert status_res["can_upload"] is False

    with pytest.raises(ValueError, match="status: pending"):
        run_coroutine(
            su_mod.upload_generated_image_to_shopify(
                image_id=IMAGE_ID,
                product_id="gid://shopify/Product/101",
                shopify_client=_FakeShopifyClient(),
                application_id="app_1",
                shop_domain=SHOP,
            )
        )


# 4. manual_review upload protection
def test_manual_review_blocks_status_and_retry(monkeypatch):
    mr_doc = {
        "_id": ObjectId(),
        "event_type": su_mod.AUDIT_EVENT_UPLOAD,
        "generated_image_id": IMAGE_ID,
        "application_id": "app_1",
        "shop_domain": SHOP,
        "status": "manual_review",
    }
    _setup_upload(monkeypatch, initial_docs=[mr_doc])
    status_res = run_coroutine(
        agent_chat_routes.get_generated_image_upload_status_route(
            IMAGE_ID, context=_make_context()
        )
    )
    assert status_res["status"] == "manual_review"
    assert status_res["can_upload"] is False
    assert status_res["featured_image_verified"] is False

    with pytest.raises(ValueError, match="status: manual_review"):
        run_coroutine(
            su_mod.upload_generated_image_to_shopify(
                image_id=IMAGE_ID,
                product_id="gid://shopify/Product/101",
                shopify_client=_FakeShopifyClient(),
                application_id="app_1",
                shop_domain=SHOP,
            )
        )


# 5. applied Undo eligibility
def test_applied_status_undo_eligibility(monkeypatch):
    applied_doc = {
        "_id": ObjectId(),
        "event_type": su_mod.AUDIT_EVENT_UPLOAD,
        "generated_image_id": IMAGE_ID,
        "application_id": "app_1",
        "shop_domain": SHOP,
        "status": "applied",
        "undo_available": True,
        "shopify_product_id": "gid://shopify/Product/101",
        "shopify_media_id": "gid://shopify/MediaImage/888001",
        "featured_image_verified": True,
    }
    _setup_upload(monkeypatch, initial_docs=[applied_doc])
    status_res = run_coroutine(
        agent_chat_routes.get_generated_image_upload_status_route(
            IMAGE_ID, context=_make_context()
        )
    )
    assert status_res["status"] == "applied"
    assert status_res["can_upload"] is False
    assert status_res["undo_available"] is True
    assert status_res["featured_image_verified"] is True
    assert status_res["review_reason"] is None
    assert status_res["media_id"] == "gid://shopify/MediaImage/888001"


# 6. Missing images:write permission
def test_missing_images_write_permission_rejected():
    app_without_perm = {"application_id": "app_1", "permissions": ["catalog:read", "tasks:read"]}
    with pytest.raises(HTTPException) as exc_info:
        require_permission(app_without_perm, "images:write")
    assert exc_info.value.status_code == 403


# 7. Missing approval
def test_upload_route_rejects_missing_approval():
    with pytest.raises(HTTPException) as exc_info:
        run_coroutine(
            agent_chat_routes.upload_generated_image_to_shopify_route(
                IMAGE_ID,
                {"product_id": "gid://shopify/Product/101", "approved": False},
                context=_make_context(),
            )
        )
    assert exc_info.value.status_code == 400
    assert "approval" in exc_info.value.detail.lower()


# 8. Product ownership mismatch
def test_upload_rejects_product_ownership_mismatch(monkeypatch):
    _setup_upload(monkeypatch, initial_docs=[])
    with pytest.raises(ValueError, match="does not match"):
        run_coroutine(
            su_mod.upload_generated_image_to_shopify(
                image_id=IMAGE_ID,
                product_id="gid://shopify/Product/999999",
                shopify_client=_FakeShopifyClient(),
                application_id="app_1",
                shop_domain=SHOP,
            )
        )


# 9. Shopify upload timeout -> manual_review, never retried
def test_shopify_upload_timeout_marks_manual_review(monkeypatch):
    fake_audit = _setup_upload(monkeypatch, initial_docs=[])
    client = _FakeShopifyClient(mode="timeout")

    with pytest.raises(su_mod.GeneratedImageShopifyUploadError, match="manual review"):
        run_coroutine(
            su_mod.upload_generated_image_to_shopify(
                image_id=IMAGE_ID,
                product_id="gid://shopify/Product/101",
                shopify_client=client,
                application_id="app_1",
                shop_domain=SHOP,
            )
        )

    assert len(fake_audit.docs) == 1
    assert fake_audit.docs[0]["status"] == "manual_review"
    assert fake_audit.docs[0]["undo_available"] is False


# 10. Shopify GraphQL errors -> manual_review
def test_shopify_graphql_errors_marks_manual_review(monkeypatch):
    fake_audit = _setup_upload(monkeypatch, initial_docs=[])
    client = _FakeShopifyClient(mode="graphql_errors")

    with pytest.raises(su_mod.GeneratedImageShopifyUploadError, match="GraphQL errors"):
        run_coroutine(
            su_mod.upload_generated_image_to_shopify(
                image_id=IMAGE_ID,
                product_id="gid://shopify/Product/101",
                shopify_client=client,
                application_id="app_1",
                shop_domain=SHOP,
            )
        )

    assert fake_audit.docs[0]["status"] == "manual_review"
    assert fake_audit.docs[0]["undo_available"] is False


# 11. Confirmed upload and exact-media Undo
def test_confirmed_upload_and_exact_media_undo(monkeypatch):
    fake_audit = _setup_upload(monkeypatch, initial_docs=[])
    client = _FakeShopifyClient(mode="ok")

    upload_res = run_coroutine(
        su_mod.upload_generated_image_to_shopify(
            image_id=IMAGE_ID,
            product_id="gid://shopify/Product/101",
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            alt_text="Fresh Strawberry Juice",
        )
    )
    assert upload_res["status"] == "applied"
    assert upload_res["media_id"] == "gid://shopify/MediaImage/888001"
    assert client.media_ids[0] == "gid://shopify/MediaImage/888001"
    assert "gid://shopify/MediaImage/888000" in client.media_ids
    assert any(call[0] == "reorder_product_media" for call in client.calls)

    undo_res = run_coroutine(
        su_mod.undo_shopify_image_upload(
            audit_id=upload_res["audit_id"],
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
        )
    )
    assert undo_res["status"] == "undone"
    assert undo_res["media_id"] == "gid://shopify/MediaImage/888001"
    delete_calls = [c for c in client.calls if c[0] == "delete_product_media"]
    assert delete_calls == [
        ("delete_product_media", "gid://shopify/Product/101", "gid://shopify/MediaImage/888001")
    ]


# 12. Product-specific image-generation prompt
def test_build_product_image_prompt_grounds_selected_product():
    product = {
        "id": "gid://shopify/Product/101",
        "title": "Fresh Strawberry Juice",
        "productType": "Beverage",
        "vendor": "AyuSplash",
        "tags": ["organic", "cold-pressed", "strawberry"],
        "descriptionHtml": "<p>Chilled glass bottle of fresh pressed strawberry juice.</p>",
    }
    prompt = build_product_image_prompt(
        "Generate a product image with a unique background",
        product,
    )
    assert "Fresh Strawberry Juice" in prompt
    assert "Beverage" in prompt
    assert "AyuSplash" in prompt
    assert "Generate a product image with a unique background" in prompt
    assert "never substitute unrelated objects" in prompt


def test_merchant_request_passes_product_grounded_prompt(monkeypatch):
    captured_prompts = []
    stored_calls = []

    class _FakeProductShopifyClient:
        async def get_product_by_id(self, product_id):
            return {
                "id": "gid://shopify/Product/101",
                "title": "Fresh Strawberry Juice",
                "productType": "Beverage",
                "vendor": "AyuSplash",
                "tags": ["strawberry", "juice"],
                "descriptionHtml": "<p>Fresh pressed strawberry juice.</p>",
            }

    async def fake_generate_image_free(prompt):
        captured_prompts.append(prompt)
        return base64.b64encode(b"\x89PNG\r\n\x1a\nmock-png-bytes").decode("ascii")

    from app.services import generated_image_storage as storage_mod

    def fake_store_generated_image(*args, **kwargs):
        stored_calls.append(kwargs)
        return IMAGE_ID

    monkeypatch.setattr(mr_mod, "generate_image_free", fake_generate_image_free)
    monkeypatch.setattr(storage_mod, "store_generated_image", fake_store_generated_image)

    noop = lambda *a, **kw: None
    result = run_coroutine(
        mr_mod.run_merchant_request(
            message="Generate a product image with a unique background",
            conversation_id="conv_1",
            scope="selected_products",
            product_ids=["gid://shopify/Product/101"],
            target_fields=["media"],
            shopify_client=_FakeProductShopifyClient(),
            application_id="app_1",
            shop_domain=SHOP,
            validate_conversation_fn=noop,
            classify_message_fn=lambda _m: "general",
            save_message_fn=noop,
            create_conversation_fn=lambda: "conv_1",
            extract_product_limit_fn=lambda _m: None,
            answer_catalog_suggestions_fn=noop,
            is_selected_products_proposal_request_fn=lambda _m: False,
            get_latest_task_fn=noop,
            get_conversation_tasks_fn=lambda *a, **kw: [],
            get_proposal_status_fn=noop,
            get_proposal_details_fn=noop,
            selected_candidates_from_suggestion_task_fn=noop,
            start_selected_products_proposal_workflow_fn=noop,
            get_active_task_fn=noop,
            task_result_fn=noop,
            handle_active_task_fn=noop,
            get_conversation_messages_fn=lambda *a, **kw: [],
            understand_merchant_request_fn=noop,
            normalize_message_fn=lambda m: m,
            create_task_fn=noop,
            supersede_stale_research_task_fn=noop,
            update_task_fn=noop,
            audit_catalog_tool_fn=noop,
            prioritize_description_products_fn=noop,
            inspect_product_tool_fn=noop,
            get_suggestions_tool_fn=noop,
            search_products_by_name_fn=noop,
            transition_task_fn=noop,
            create_shopify_facts_proposal_fn=noop,
        )
    )

    assert result["status"] == "completed"
    assert len(captured_prompts) == 1
    assert "Fresh Strawberry Juice" in captured_prompts[0]
    assert "Generate a product image with a unique background" in captured_prompts[0]
    assert result["result"]["image"]["product_title"] == "Fresh Strawberry Juice"
    assert result["result"]["image"]["prompt"] == "Generate a product image with a unique background"
    assert stored_calls[0]["product_title"] == "Fresh Strawberry Juice"
    assert "Fresh Strawberry Juice" in stored_calls[0]["generation_prompt"]


# 13. Shopify staged upload HTTP 204 handling
def test_staged_upload_accepts_http_204(monkeypatch):
    from app.services.image_generation import staged_uploads as staged_mod

    class _FakeShopifyTargetClient:
        async def graphql(self, mutation, variables):
            return {
                "data": {
                    "stagedUploadsCreate": {
                        "stagedTargets": [
                            {
                                "url": "https://storage.googleapis.com/shopify-staged/upload",
                                "resourceUrl": "https://storage.googleapis.com/shopify-staged/img.png",
                                "parameters": [{"name": "key", "value": "tmp/img.png"}],
                            }
                        ],
                        "userErrors": [],
                    }
                }
            }

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, *args, **kwargs):
            return SimpleNamespace(status_code=204)

    monkeypatch.setattr(staged_mod.httpx, "AsyncClient", _FakeAsyncClient)

    service = staged_mod.ShopifyStagedUploadService()
    res = run_coroutine(
        service.stage_image_bytes(
            shopify_client=_FakeShopifyTargetClient(),
            image_bytes=b"\x89PNG\r\n\x1a\nmock-png-bytes",
            filename="generated-test.png",
            mime_type="image/png",
        )
    )
    assert res["resourceUrl"] == "https://storage.googleapis.com/shopify-staged/img.png"
    assert res["mime_type"] == "image/png"


# 14. AI usage endpoint authorized & unauthorized permission tests
def test_ai_usage_requires_tasks_read_and_allows_authorized(monkeypatch):
    from app.api.v1 import routes as agent_routes
    from app.services import ai_usage_service

    monkeypatch.setattr(
        ai_usage_service,
        "get_ai_usage_summary",
        lambda application_id, shop_domain=None: {
            "application_id": application_id,
            "shop_domain": shop_domain,
            "total_tokens": 120,
        },
    )

    res = run_coroutine(agent_routes.get_ai_usage_endpoint(context=_make_context()))
    assert res["application_id"] == "app_1"
    assert res["shop_domain"] == SHOP
    assert res["total_tokens"] == 120

    # Verify dependency uses tasks:read (not unregistered settings:read)
    dep = agent_routes.get_ai_usage_endpoint.__defaults__[0].dependency
    assert dep is not None
    app_without_tasks_read = {"application_id": "app_1", "permissions": ["catalog:read"]}
    with pytest.raises(HTTPException) as exc_info:
        require_permission(app_without_tasks_read, "tasks:read")
    assert exc_info.value.status_code == 403

    app_with_tasks_read = {"application_id": "app_1", "permissions": ["tasks:read"]}
    require_permission(app_with_tasks_read, "tasks:read")


# 15. Read-only app proxy health check endpoint
def test_agent_health_endpoint_returns_ok(monkeypatch):
    from app.api.v1 import routes as agent_routes

    monkeypatch.setattr(agent_routes, "check_mongodb", lambda: True)
    res = run_coroutine(agent_routes.agent_health())
    assert res["status"] == "running"
    assert res["mongodb_connected"] is True


# 16. Route status codes for missing image (404), unbound product (400), cross-store (403), userErrors (422), timeout (504)
def test_upload_route_maps_error_status_codes(monkeypatch):
    # 404: Missing GridFS image
    monkeypatch.setattr(
        su_mod,
        "read_generated_image_bytes",
        lambda _id: (_ for _ in ()).throw(ValueError("Generated image was not found.")),
    )
    with pytest.raises(HTTPException) as exc_404:
        run_coroutine(
            agent_chat_routes.upload_generated_image_to_shopify_route(
                IMAGE_ID,
                {"product_id": "gid://shopify/Product/101", "approved": True},
                context=_make_context(),
            )
        )
    assert exc_404.value.status_code == 404

    # 403: Cross-store image
    monkeypatch.setattr(
        su_mod,
        "read_generated_image_bytes",
        lambda _id: (
            b"\x89PNG\r\n\x1a\nmock-png-bytes",
            "image/png",
            {
                "application_id": "app_1",
                "shop_domain": "other-store.myshopify.com",
                "product_id": "gid://shopify/Product/101",
            },
        ),
    )
    with pytest.raises(HTTPException) as exc_403:
        run_coroutine(
            agent_chat_routes.upload_generated_image_to_shopify_route(
                IMAGE_ID,
                {"product_id": "gid://shopify/Product/101", "approved": True},
                context=_make_context(),
            )
        )
    assert exc_403.value.status_code == 403

    # 400: Generated image without product association
    monkeypatch.setattr(
        su_mod,
        "read_generated_image_bytes",
        lambda _id: (
            b"\x89PNG\r\n\x1a\nmock-png-bytes",
            "image/png",
            {
                "application_id": "app_1",
                "shop_domain": SHOP,
                "product_id": None,
            },
        ),
    )
    with pytest.raises(HTTPException) as exc_400:
        run_coroutine(
            agent_chat_routes.upload_generated_image_to_shopify_route(
                IMAGE_ID,
                {"product_id": "gid://shopify/Product/101", "approved": True},
                context=_make_context(),
            )
        )
    assert exc_400.value.status_code == 400
    assert "not bound to a shopify product" in exc_400.value.detail.lower()

    # 504: Timeout during Shopify mutation
    _setup_upload(monkeypatch, initial_docs=[])
    with pytest.raises(HTTPException) as exc_504:
        run_coroutine(
            agent_chat_routes.upload_generated_image_to_shopify_route(
                IMAGE_ID,
                {"product_id": "gid://shopify/Product/101", "approved": True},
                context=_make_context(client=_FakeShopifyClient(mode="timeout")),
            )
        )
    assert exc_504.value.status_code == 504


# 17. undo_snapshots migration into audit_history & drop verification
def test_migrate_undo_snapshots_to_audit_history(tmp_path):
    from scripts.migrate_undo_snapshots_to_audit_history import migrate_undo_snapshots

    legacy_id = ObjectId()
    dup_id = ObjectId()
    undo_col = _FakeAuditCollection([
        {"_id": legacy_id, "proposal_id": "prop_1", "product_id": "101", "store": SHOP},
        {"_id": dup_id, "proposal_id": "prop_2", "product_id": "102", "store": SHOP},
    ])
    audit_col = _FakeAuditCollection([
        {"_id": dup_id, "record_type": "product_undo", "proposal_id": "prop_2", "product_id": "102", "store": SHOP},
    ])

    class _FakeDB:
        name = "test_db"

        def __init__(self):
            self.cols = {"undo_snapshots": undo_col, "audit_history": audit_col}

        def list_collection_names(self):
            return list(self.cols.keys())

        def __getitem__(self, item):
            return self.cols[item]

        def drop_collection(self, item):
            self.cols.pop(item, None)

    fake_db = _FakeDB()
    summary = migrate_undo_snapshots(db=fake_db, backup_dir=tmp_path)
    assert summary["undo_snapshots_existed"] is True
    assert summary["migrated"] == 1
    assert summary["skipped_duplicates"] == 1
    assert summary["dropped"] is True
    assert "undo_snapshots" not in fake_db.list_collection_names()
    assert len(audit_col.docs) == 2

    # Second run when undo_snapshots is absent must not create it
    summary2 = migrate_undo_snapshots(db=fake_db, backup_dir=tmp_path)
    assert summary2["undo_snapshots_existed"] is False
    assert "undo_snapshots" not in fake_db.list_collection_names()
