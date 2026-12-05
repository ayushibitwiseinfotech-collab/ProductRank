import asyncio
from types import SimpleNamespace
from bson import ObjectId
import pytest
from pymongo.errors import DuplicateKeyError

from app.services.image_generation import shopify_upload as su_mod
from app.services.image_generation.staged_uploads import StagedUploadError


class _FakeCollection:
    def __init__(self):
        self.docs = []

    def create_index(self, *args, **kwargs):
        return "fake_index"

    def insert_one(self, doc):
        d = dict(doc)
        if "_id" not in d:
            d["_id"] = ObjectId()
        key = d.get("active_key")
        if key is not None and any(x.get("active_key") == key for x in self.docs):
            raise DuplicateKeyError("duplicate active_key")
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
        return [
            d for d in self.docs
            if all(d.get(k) == v for k, v in query.items())
        ]

    def find_one(self, query, sort=None):
        matches = [
            d for d in self.docs if all(d.get(k) == v for k, v in query.items())
        ]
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
    def __init__(self):
        self.calls = []
        self.media_ids_on_product = ["gid://shopify/MediaImage/999000"]
        self.reorder_error = None
        self.reorder_verified = True

    async def create_product_media(
        self, product_id, media_input, *, return_response=False
    ):
        self.calls.append(("create_product_media", product_id, media_input))
        new_media_id = "gid://shopify/MediaImage/999001"
        if new_media_id not in self.media_ids_on_product:
            self.media_ids_on_product.append(new_media_id)

        media = [
            {
                "id": "gid://shopify/MediaImage/999001",
                "alt": media_input.get("altText", ""),
                "status": "UPLOADED",
            }
        ]

        if return_response:
            return {
                "media": media,
                "user_errors": [],
                "graphql_errors": [],
            }

        return {
            "media": media,
            "mediaUserErrors": [],
        }

    async def delete_product_media(self, product_id, media_id):
        self.calls.append(("delete_product_media", product_id, media_id))

        if media_id in self.media_ids_on_product:
            self.media_ids_on_product.remove(media_id)

        return {
            "deletedMediaIds": [media_id],
            "mediaUserErrors": [],
        }

    async def reorder_product_media(self, product_id, media_id):
        self.calls.append(("reorder_product_media", product_id, media_id))

        if self.reorder_error is not None:
            raise self.reorder_error

        if self.reorder_verified is not True:
            return {
                "product_id": product_id,
                "media_id": media_id,
                "verified_first": False,
            }

        if media_id in self.media_ids_on_product:
            self.media_ids_on_product.remove(media_id)

        self.media_ids_on_product.insert(0, media_id)

        return {
            "product_id": product_id,
            "media_id": media_id,
            "verified_first": self.media_ids_on_product[0] == media_id,
        }

    async def execute_graphql(self, query, variables=None):
        self.calls.append(("execute_graphql", query, variables))
        return {
            "product": {
                "id": variables.get("id") if variables else None,
                "media": {
                    "nodes": [{"id": mid} for mid in self.media_ids_on_product]
                },
            }
        }


@pytest.mark.asyncio
async def test_upload_to_gallery_and_undo_preserves_gridfs(monkeypatch):
    fake_audit = _FakeCollection()
    gridfs_tuple = (
        b"\x89PNG\r\n\x1a\nmock-png-bytes",
        "image/png",
        {
            "application_id": "app_1",
            "shop_domain": "example.myshopify.com",
            "content_type": "image/png",
            "product_id": "123456",
            "product_title": "Test product",
        },
    )

    monkeypatch.setattr(su_mod, "audit_history_collection", fake_audit)
    monkeypatch.setattr(su_mod, "read_generated_image_bytes", lambda image_id: gridfs_tuple)
    monkeypatch.setattr(su_mod, "ShopifyStagedUploadService", _FakeStagedUploadService)

    client = _FakeShopifyClient()

    upload_res = await su_mod.upload_generated_image_to_shopify(
        image_id="507f1f77bcf86cd799439011",
        product_id="123456",
        shopify_client=client,
        application_id="app_1",
        shop_domain="https://example.myshopify.com",
        alt_text="Studio shot",
    )

    assert upload_res["media_id"] == "gid://shopify/MediaImage/999001"
    assert upload_res["product_id"] == "123456"
    assert upload_res["resource_url"] == "https://shopify-staged.example.com/uploads/img.png"
    assert len(fake_audit.docs) == 1
    assert fake_audit.docs[0]["status"] == "applied"
    assert fake_audit.docs[0]["undo_available"] is True
    assert client.calls[0][0] == "create_product_media"
    assert client.media_ids_on_product[0] == "gid://shopify/MediaImage/999001"
    assert "gid://shopify/MediaImage/999000" in client.media_ids_on_product
    assert any(c[0] == "reorder_product_media" for c in client.calls)
    assert fake_audit.docs[0]["featured_image_verified"] is True

    audit_id = upload_res["audit_id"]
    undo_res = await su_mod.undo_shopify_image_upload(
        audit_id=audit_id,
        shopify_client=client,
        application_id="app_1",
        shop_domain="example.myshopify.com",
    )

    assert undo_res["status"] == "undone"
    assert fake_audit.docs[0]["status"] == "undone"
    assert fake_audit.docs[0]["undo_available"] is False
    assert "active_key" not in fake_audit.docs[0]
    assert any(c[0] == "delete_product_media" for c in client.calls)
    assert su_mod.read_generated_image_bytes("507f1f77bcf86cd799439011")[0] == b"\x89PNG\r\n\x1a\nmock-png-bytes"


class _SlowStagedUploadService(_FakeStagedUploadService):
    async def stage_image_bytes(self, **kwargs):
        await asyncio.sleep(0.05)
        return await super().stage_image_bytes(**kwargs)


class _FailingStagedUploadService:
    async def stage_image_bytes(self, **kwargs):
        raise StagedUploadError("boom")


IMAGE_ID = "507f1f77bcf86cd799439011"


def _setup(monkeypatch, staged_cls):
    fake_audit = _FakeCollection()
    gridfs_tuple = (
        b"\x89PNG\r\n\x1a\nmock-png-bytes",
        "image/png",
        {
            "application_id": "app_1",
            "shop_domain": "example.myshopify.com",
            "content_type": "image/png",
            "product_id": "123456",
            "product_title": "Test product",
        },
    )
    monkeypatch.setattr(su_mod, "_INDEX_READY", False)
    monkeypatch.setattr(su_mod, "audit_history_collection", fake_audit)
    monkeypatch.setattr(su_mod, "read_generated_image_bytes", lambda image_id: gridfs_tuple)
    monkeypatch.setattr(su_mod, "ShopifyStagedUploadService", staged_cls)
    return fake_audit


def _upload(client):
    return su_mod.upload_generated_image_to_shopify(
        image_id=IMAGE_ID,
        product_id="123456",
        shopify_client=client,
        application_id="app_1",
        shop_domain="example.myshopify.com",
    )


def _create_calls(client):
    return [c for c in client.calls if c[0] == "create_product_media"]


@pytest.mark.asyncio
async def test_concurrent_uploads_only_upload_once(monkeypatch):
    fake_audit = _setup(monkeypatch, _SlowStagedUploadService)
    client = _FakeShopifyClient()

    results = await asyncio.gather(
        _upload(client), _upload(client), return_exceptions=True
    )

    assert sum(isinstance(r, dict) for r in results) == 1
    assert sum(isinstance(r, ValueError) for r in results) == 1
    assert len(_create_calls(client)) == 1
    assert len(fake_audit.docs) == 1
    assert fake_audit.docs[0]["status"] == "applied"


@pytest.mark.asyncio
async def test_unique_index_blocks_duplicate_even_if_precheck_misses(monkeypatch):
    """Simulates two workers that both passed the pre-check."""
    fake_audit = _setup(monkeypatch, _SlowStagedUploadService)
    monkeypatch.setattr(su_mod, "_find_existing_upload", lambda **kw: None)
    client = _FakeShopifyClient()

    results = await asyncio.gather(
        _upload(client), _upload(client), return_exceptions=True
    )

    assert sum(isinstance(r, dict) for r in results) == 1
    assert sum(isinstance(r, ValueError) for r in results) == 1
    assert len(_create_calls(client)) == 1
    assert len(fake_audit.docs) == 1


@pytest.mark.asyncio
async def test_staging_failure_releases_reservation_and_allows_retry(monkeypatch):
    fake_audit = _setup(monkeypatch, _FailingStagedUploadService)
    client = _FakeShopifyClient()

    with pytest.raises(su_mod.GeneratedImageShopifyUploadError):
        await _upload(client)

    assert fake_audit.docs[0]["status"] == "released"
    assert "active_key" not in fake_audit.docs[0]
    assert _create_calls(client) == []

    monkeypatch.setattr(su_mod, "ShopifyStagedUploadService", _FakeStagedUploadService)
    result = await _upload(client)

    assert result["status"] == "applied"
    assert len(_create_calls(client)) == 1


@pytest.mark.asyncio
async def test_reorder_failure_preserves_media_id_for_manual_review(monkeypatch):
    fake_audit = _setup(monkeypatch, _FakeStagedUploadService)
    client = _FakeShopifyClient()
    client.reorder_error = RuntimeError("mock reorder failure")

    with pytest.raises(su_mod.GeneratedImageShopifyUploadError):
        await _upload(client)

    assert fake_audit.docs[0]["status"] == "manual_review"
    assert fake_audit.docs[0]["undo_available"] is False
    assert fake_audit.docs[0]["shopify_media_id"] == (
        "gid://shopify/MediaImage/999001"
    )
    assert len(_create_calls(client)) == 1


@pytest.mark.asyncio
async def test_reorder_verification_failure_does_not_mark_applied(monkeypatch):
    fake_audit = _setup(monkeypatch, _FakeStagedUploadService)
    client = _FakeShopifyClient()
    client.reorder_verified = False

    with pytest.raises(su_mod.GeneratedImageShopifyUploadError):
        await _upload(client)

    assert fake_audit.docs[0]["status"] == "manual_review"
    assert fake_audit.docs[0]["undo_available"] is False
    assert fake_audit.docs[0]["shopify_media_id"] == (
        "gid://shopify/MediaImage/999001"
    )
    assert len(_create_calls(client)) == 1

