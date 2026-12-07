"""Focused tests for Shopify-independent CSV SEO Management and separate Shopify apply."""

import csv
import io
import os
from types import SimpleNamespace

os.environ.setdefault("MONGODB_URI", "mongodb://127.0.0.1:27017/test_db")

from bson import ObjectId
from fastapi import HTTPException
import pytest

from app.api.v1 import agent_chat_routes
from app.services import csv_seo_service as csv_mod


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
        matched = [dict(d) for d in self.docs if all(d.get(k) == v for k, v in query.items())]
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


class _FakeCsvShopifyClient:
    def __init__(self, *, mode="ok", products=None):
        self.mode = mode
        self.mutations = []
        self.products = products if products is not None else {
            "gid://shopify/Product/101": {
                "id": "gid://shopify/Product/101",
                "handle": "coconut-water",
                "title": "Coconut Water",
                "descriptionHtml": "<p>Short.</p>",
                "productType": "Beverage",
                "vendor": "AyuSplash",
                "tags": ["hydration"],
                "seo": {"title": "", "description": ""},
            },
        }

    async def get_all_products(self):
        return [dict(p) for p in self.products.values()]

    async def get_product_by_id(self, product_id):
        return dict(self.products[product_id])

    async def update_product_fields(self, product_id, updates, *, return_response=False):
        self.mutations.append((product_id, updates))
        if self.mode == "mismatch":
            return {
                "product": dict(self.products[product_id]),
                "user_errors": [],
                "graphql_errors": [],
            }
        p = self.products[product_id]
        for k in ("title", "descriptionHtml", "productType", "tags"):
            if k in updates:
                p[k] = updates[k]
        if "seo" in updates:
            p["seo"] = {
                "title": updates["seo"].get("title", p["seo"]["title"]),
                "description": updates["seo"].get("description", p["seo"]["description"]),
            }
        return {"product": dict(p), "user_errors": [], "graphql_errors": []}


SHOP = "ayusplash.myshopify.com"


def test_csv_validation_rejects_invalid_file_size_encoding_and_headers():
    with pytest.raises(ValueError, match="Only .csv"):
        csv_mod.validate_and_decode_csv(b"Title,Description\na,b\n", filename="bad.xlsx")

    with pytest.raises(ValueError, match="empty"):
        csv_mod.validate_and_decode_csv(b"   ", filename="empty.csv")

    with pytest.raises(ValueError, match="maximum allowed size"):
        csv_mod.validate_and_decode_csv(b"a" * 50, filename="big.csv", max_bytes=20)

    with pytest.raises(ValueError, match="binary"):
        csv_mod.validate_and_decode_csv(b"Title\x00\n", filename="bin.csv")

    text, enc = csv_mod.validate_and_decode_csv(
        "\ufeffTitle,Vendor\nOrganic Green Tea,AyuSplash\n".encode("utf-8"),
        filename="bom.csv",
    )
    assert enc == "utf-8-sig"
    assert text.startswith("Title,Vendor")

    with pytest.raises(ValueError, match="product column"):
        csv_mod.parse_csv_headers_and_rows("Color,Size\nRed,M\n")


def test_csv_new_products_without_ids_or_handles_and_zero_shopify_matches():
    fake_col = _FakeAuditCollection()
    empty_shopify = _FakeCsvShopifyClient(products={})
    # Generic product CSV without Product ID, without Handle, and with optional columns missing
    csv_bytes = (
        "Title,Description,Vendor,SKU\n"
        "\"=Cold Pressed Strawberry Juice\",\"Fresh cold pressed juice\",AyuSplash,SKU-1\n"
        "\"Mango Nectar\",\"Sweet mango drink\",AyuSplash,SKU-2\n"
        "\"Hibiscus Tea\",\"Floral herbal tea\",AyuSplash,SKU-3\n"
    ).encode("utf-8")

    job = run_coroutine(
        csv_mod.create_csv_seo_job(
            raw_bytes=csv_bytes,
            filename="new_catalog.csv",
            shopify_client=empty_shopify,
            application_id="app_1",
            shop_domain=SHOP,
            chunk_size=2,
            audit_col=fake_col,
        )
    )

    # Zero Shopify matches must STILL produce complete AI SEO recommendations
    assert job["csv_counts"]["uploaded_rows"] == 3
    assert job["csv_counts"]["analyzed"] == 3
    assert job["csv_counts"]["recommendations_generated"] == 3
    assert job["csv_counts"]["awaiting_approval"] == 3
    assert job["csv_counts"]["approved"] == 0  # Never auto-approved!
    assert job["shopify_counts"]["matched"] == 0
    assert job["shopify_counts"]["unmatched"] == 3
    assert job["csv_counts"]["chunks_processed"] == 2

    items = job["items"]
    seo_titles = [it["proposed_values"]["seo_title"] for it in items]
    assert len(set(seo_titles)) == 3  # Unique SEO titles
    for it in items:
        assert 50 <= len(it["proposed_values"]["seo_title"]) <= 60
        assert 140 <= len(it["proposed_values"]["seo_description"]) <= 160
        assert it["original_values"]["title"] != ""
        assert it["csv_approval_status"] == "pending"

    # Individual field approval on row 1 (approve ONLY seo_title, leave descriptionHtml unapproved)
    row1, row2, row3 = items[0], items[1], items[2]
    csv_mod.decide_csv_seo_proposals(
        job_id=job["job_id"],
        decisions=[
            {
                "row_id": row1["row_id"],
                "action": "approve",
                "approved_fields": {"seo_title": row1["proposed_values"]["seo_title"]},
            },
            {"row_id": row2["row_id"], "action": "approve"},
            {"row_id": row3["row_id"], "action": "reject"},
        ],
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )

    updated_job = csv_mod.get_csv_seo_job(
        job_id=job["job_id"],
        shop_domain=SHOP,
        application_id="app_1",
        audit_col=fake_col,
    )
    assert updated_job["csv_counts"]["approved"] == 2
    assert updated_job["csv_counts"]["rejected"] == 1

    # Download Optimized CSV must work with ZERO Shopify matches and preserve row order & unapproved values
    exported_csv = csv_mod.export_updated_shopify_csv(
        job_id=job["job_id"],
        shop_domain=SHOP,
        application_id="app_1",
        audit_col=fake_col,
    )
    parsed_rows = list(csv.DictReader(io.StringIO(exported_csv)))
    assert len(parsed_rows) == 3
    # Row 1: formula-safe original title preserved, approved SEO Title applied, unapproved Description preserved
    assert parsed_rows[0]["Title"] == "'=Cold Pressed Strawberry Juice"
    assert parsed_rows[0]["Description"] == "Fresh cold pressed juice"
    assert parsed_rows[0]["SEO Title"] == csv_mod.sanitize_csv_cell(row1["proposed_values"]["seo_title"])
    assert parsed_rows[0]["SEO Description"] == ""  # Unapproved SEO Description was NOT written
    # Row 2: full row approved
    assert parsed_rows[1]["SEO Title"] == row2["proposed_values"]["seo_title"]
    assert parsed_rows[1]["SEO Description"] == row2["proposed_values"]["seo_description"]
    # Row 3: rejected -> original values preserved, no recommendations written
    assert parsed_rows[2]["Title"] == "Hibiscus Tea"
    assert parsed_rows[2]["SEO Title"] == ""


def test_csv_apply_to_shopify_matched_unmatched_verification_pending_and_duplicates():
    fake_col = _FakeAuditCollection()
    client = _FakeCsvShopifyClient(mode="ok")
    csv_bytes = (
        "Handle,Title,Description\n"
        "coconut-water,Coconut Water,Natural coconut hydration.\n"
        "new-brand-product,New Brand Product,Brand new SKU.\n"
    ).encode("utf-8")

    job = run_coroutine(
        csv_mod.create_csv_seo_job(
            raw_bytes=csv_bytes,
            filename="mixed.csv",
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            target_fields=["seo_title", "seo_description"],
            audit_col=fake_col,
        )
    )
    matched_row, unmatched_row = job["items"][0], job["items"][1]
    assert matched_row["shopify_match_status"] == "matched"
    assert unmatched_row["shopify_match_status"] == "unmatched"

    # Approve both rows for CSV
    csv_mod.decide_csv_seo_proposals(
        job_id=job["job_id"],
        decisions=[
            {"row_id": matched_row["row_id"], "action": "approve"},
            {"row_id": unmatched_row["row_id"], "action": "approve"},
        ],
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )

    # Approval flag required
    with pytest.raises(ValueError, match="approval"):
        run_coroutine(
            csv_mod.apply_csv_seo_proposals(
                job_id=job["job_id"],
                approved=False,
                shopify_client=client,
                application_id="app_1",
                shop_domain=SHOP,
                audit_col=fake_col,
            )
        )

    applied = run_coroutine(
        csv_mod.apply_csv_seo_proposals(
            job_id=job["job_id"],
            approved=True,
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert applied["verified_count"] == 1
    assert applied["unmatched_count"] == 1
    assert len(client.mutations) == 1
    assert applied["job"]["items"][0]["shopify_sync_status"] == "verified"
    assert applied["job"]["items"][1]["shopify_sync_status"] == "unmatched"
    assert "Optimized CSV" in applied["job"]["items"][1]["error"]

    # Duplicate submission on verified row must be rejected
    with pytest.raises(ValueError, match="already been approved and verified"):
        run_coroutine(
            csv_mod.apply_csv_seo_proposals(
                job_id=job["job_id"],
                approved=True,
                approved_items=[{"row_id": matched_row["row_id"], "approved_fields": {"seo_title": "Duplicate"}}],
                shopify_client=client,
                application_id="app_1",
                shop_domain=SHOP,
                audit_col=fake_col,
            )
        )


def test_csv_verification_pending_blocks_repeat_mutation():
    fake_col = _FakeAuditCollection()
    client = _FakeCsvShopifyClient(mode="mismatch")
    csv_bytes = b"Handle,Title\ncoconut-water,Coconut Water\n"

    job = run_coroutine(
        csv_mod.create_csv_seo_job(
            raw_bytes=csv_bytes,
            filename="mismatch.csv",
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            target_fields=["seo_title"],
            audit_col=fake_col,
        )
    )
    row = job["items"][0]
    csv_mod.decide_csv_seo_proposals(
        job_id=job["job_id"],
        decisions=[{"row_id": row["row_id"], "action": "approve"}],
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )
    res = run_coroutine(
        csv_mod.apply_csv_seo_proposals(
            job_id=job["job_id"],
            approved=True,
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert res["verified_count"] == 0
    assert res["job"]["items"][0]["shopify_sync_status"] == "verification_pending"

    # Repeat mutation when verification_pending must be blocked
    with pytest.raises(ValueError, match="verification_pending"):
        run_coroutine(
            csv_mod.apply_csv_seo_proposals(
                job_id=job["job_id"],
                approved=True,
                approved_items=[{"row_id": row["row_id"], "approved_fields": {"seo_title": "Retry"}}],
                shopify_client=client,
                application_id="app_1",
                shop_domain=SHOP,
                audit_col=fake_col,
            )
        )


def test_csv_seo_routes_delegate_cleanly(monkeypatch):
    fake_col = _FakeAuditCollection()
    client = _FakeCsvShopifyClient(mode="ok")
    monkeypatch.setattr(csv_mod, "audit_history_collection", fake_col)

    async def _fake_run_blocking(name, fn, *args, pool="bg", proposal_id=None, operation_id=None, timeout=25.0, **kwargs):
        return fn(*args, **kwargs)

    monkeypatch.setattr(agent_chat_routes, "run_blocking", _fake_run_blocking)
    ctx = SimpleNamespace(application_id="app_1", shop_domain=SHOP, shopify_client=client)

    up_res = run_coroutine(
        agent_chat_routes.upload_csv_seo_route(
            payload={
                "filename": "products.csv",
                "content_type": "text/csv",
                "csv_content": "Handle,Title\ncoconut-water,Coconut Water\n",
                "target_fields": ["seo_title"],
                "chunk_size": 10,
            },
            context=ctx,
        )
    )
    job_id = up_res["job"]["job_id"]
    row_id = up_res["job"]["items"][0]["row_id"]

    dec_res = run_coroutine(
        agent_chat_routes.decide_csv_seo_job_route(
            job_id=job_id,
            payload={"decisions": [{"row_id": row_id, "action": "approve"}]},
            context=ctx,
        )
    )
    assert dec_res["job"]["csv_counts"]["approved"] == 1

    exp_csv = run_coroutine(agent_chat_routes.export_csv_seo_shopify_route(job_id=job_id, context=ctx))
    assert exp_csv.media_type == "text/csv; charset=utf-8"
    assert b"Coconut Water" in exp_csv.body

    apply_res = run_coroutine(
        agent_chat_routes.apply_csv_seo_job_route(
            job_id=job_id,
            payload={"approved": True},
            context=ctx,
        )
    )
    assert apply_res["verified_count"] == 1

    exp_rep = run_coroutine(agent_chat_routes.export_csv_seo_report_route(job_id=job_id, context=ctx))
    assert exp_rep.media_type == "text/csv; charset=utf-8"
    assert b"shopify_sync_status" in exp_rep.body


def test_csv_unmatched_new_product_creation_readback_retry_and_export_independence(monkeypatch):
    fake_col = _FakeAuditCollection()

    class _CreateProductShopifyClient:
        def __init__(self):
            self.created_calls = []
            self.products = {}
            self.fail_readback_handles = set()

        async def scan_all_products(self):
            return {"products": list(self.products.values()), "scan_complete": True}

        async def get_product_by_id(self, product_id):
            if product_id in self.fail_readback_handles:
                raise RuntimeError("Read-back timeout")
            return dict(self.products[product_id])

        async def create_product(self, product_input, *, return_response=False):
            self.created_calls.append(product_input)
            idx = len(self.created_calls)
            pid = f"gid://shopify/Product/8800{idx}"
            prod = {
                "id": pid,
                "title": product_input["title"],
                "handle": product_input["handle"],
                "descriptionHtml": product_input.get("descriptionHtml", ""),
                "productType": product_input.get("productType", ""),
                "tags": product_input.get("tags", []),
                "seo": product_input.get("seo", {}),
            }
            self.products[pid] = prod
            if product_input["handle"] == "sample-item-6":
                self.fail_readback_handles.add(pid)
            return {"product": prod, "user_errors": [], "graphql_errors": []}

    client = _CreateProductShopifyClient()
    rows_csv = "Handle,Title,Description,Type,Tags\n" + "\n".join(
        f"sample-item-{i},Sample Item {i},Pure organic item {i},Beverage,organic"
        for i in range(1, 7)
    )
    job = run_coroutine(
        csv_mod.create_csv_seo_job(
            raw_bytes=rows_csv.encode("utf-8"),
            filename="six_new_products.csv",
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert job["csv_counts"]["uploaded_rows"] == 6
    assert job["shopify_counts"]["matched"] == 0
    assert job["shopify_counts"]["unmatched"] == 6
    assert job["status"] == "awaiting_approval"

    # Approve all 6 unmatched rows -> status must be "approved" (NEVER "verification_failed")
    decisions = [{"row_id": it["row_id"], "action": "approve"} for it in job["items"]]
    dec = csv_mod.decide_csv_seo_proposals(
        job_id=job["job_id"],
        decisions=decisions,
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )
    assert dec["job"]["csv_counts"]["approved"] == 6
    assert dec["job"]["shopify_counts"]["ready_to_create"] == 6
    assert dec["job"]["status"] == "approved"

    # Export Optimized CSV works for all 6 unmatched rows and increments exported independently of verified
    exported = csv_mod.export_updated_shopify_csv(
        job_id=job["job_id"],
        shop_domain=SHOP,
        application_id="app_1",
        audit_col=fake_col,
    )
    assert len(list(csv.DictReader(io.StringIO(exported)))) == 6
    after_exp = csv_mod.get_csv_seo_job(
        job_id=job["job_id"],
        shop_domain=SHOP,
        application_id="app_1",
        audit_col=fake_col,
    )
    assert after_exp["csv_counts"]["exported"] == 1
    assert after_exp["shopify_counts"]["verified"] == 0

    # Creating products requires explicit approval and merchant-supplied price
    with pytest.raises(ValueError, match="approval"):
        run_coroutine(
            csv_mod.create_new_products_from_csv_job(
                job_id=job["job_id"],
                approved=False,
                shopify_client=client,
                application_id="app_1",
                shop_domain=SHOP,
                audit_col=fake_col,
            )
        )

    first_rid = job["items"][0]["row_id"]
    with pytest.raises(ValueError, match="price"):
        run_coroutine(
            csv_mod.create_new_products_from_csv_job(
                job_id=job["job_id"],
                approved=True,
                row_ids=[first_rid],
                product_inputs={first_rid: {}},
                shopify_client=client,
                application_id="app_1",
                shop_domain=SHOP,
                audit_col=fake_col,
            )
        )

    # Create first 5 (verified) + row 6 (read-back timeout -> verification_pending)
    product_inputs = {it["row_id"]: {"price": "9.99"} for it in job["items"]}
    monkeypatch.setattr(csv_mod, "audit_history_collection", fake_col)
    ctx = SimpleNamespace(application_id="app_1", shop_domain=SHOP, shopify_client=client)
    create_res = run_coroutine(
        agent_chat_routes.create_new_products_from_csv_route(
            job_id=job["job_id"],
            payload={"approved": True, "product_inputs": product_inputs},
            context=ctx,
        )
    )
    assert create_res["created_count"] == 6
    assert create_res["verified_count"] == 5
    assert create_res["verification_pending_count"] == 1
    assert create_res["job"]["shopify_counts"]["created"] == 6
    assert create_res["job"]["shopify_counts"]["verified"] == 5
    assert create_res["job"]["shopify_counts"]["verification_pending"] == 1
    assert create_res["job"]["status"] == "verification_pending"
    assert len(client.created_calls) == 6

    # Retrying creation on the same job must NOT create duplicate products for already created/pending rows
    retry_res = run_coroutine(
        csv_mod.create_new_products_from_csv_job(
            job_id=job["job_id"],
            approved=True,
            product_inputs=product_inputs,
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert retry_res["created_count"] == 0
    assert len(client.created_calls) == 6


def test_csv_ai_fill_never_invents_price_barcode_inventory_and_preserves_merchant_inputs(monkeypatch):
    fake_col = _FakeAuditCollection()

    class _AiFillShopifyClient:
        def __init__(self):
            self.created_calls = []
            self.existing_skus = {"SAMP-002-01"}
            self.products = {}

        async def scan_all_products(self):
            return {
                "products": [
                    {
                        "id": "gid://shopify/Product/1",
                        "title": "Existing Store Item",
                        "handle": "existing-store-item",
                        "variants": {"nodes": [{"id": "v1", "sku": "SAMP-002-01"}]},
                    }
                ],
                "scan_complete": True,
            }

        async def find_variants_by_sku(self, sku):
            if str(sku or "").strip().upper() in self.existing_skus:
                return [{"id": "v1", "sku": sku}]
            return []

        async def create_product(self, product_input, *, return_response=False):
            self.created_calls.append(product_input)
            return {"product": {"id": "gid://shopify/Product/99", **product_input}, "user_errors": [], "graphql_errors": []}

    client = _AiFillShopifyClient()
    rows_csv = "Handle,Title,Description,Type,Tags\n" + "\n".join(
        f"new-item-{i},Sample Product {i},Organic drink {i},Beverage,fresh"
        for i in range(1, 7)
    )
    job = run_coroutine(
        csv_mod.create_csv_seo_job(
            raw_bytes=rows_csv.encode("utf-8"),
            filename="six_unmatched.csv",
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    decisions = [{"row_id": it["row_id"], "action": "approve"} for it in job["items"]]
    csv_mod.decide_csv_seo_proposals(
        job_id=job["job_id"],
        decisions=decisions,
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )

    # Pre-supply merchant price & SKU for first row only; leave others blank
    first_rid = job["items"][0]["row_id"]
    monkeypatch.setattr(csv_mod, "audit_history_collection", fake_col)
    ctx = SimpleNamespace(application_id="app_1", shop_domain=SHOP, shopify_client=client)
    ai_res = run_coroutine(
        agent_chat_routes.ai_fill_csv_new_products_route(
            job_id=job["job_id"],
            payload={
                "existing_inputs": {
                    first_rid: {"price": "15.50", "sku": "MERCHANT-SKU-1"},
                }
            },
            context=ctx,
        )
    )
    assert ai_res["completed_count"] == 6
    assert ai_res["failed_count"] == 0
    assert client.created_calls == []  # AI Fill must NEVER create Shopify products

    filled_items = ai_res["job"]["items"]
    # First row preserves merchant-entered price & SKU
    ai_0 = filled_items[0]["ai_suggestions"]
    assert ai_0["fields"]["price"] == "15.50"
    assert ai_0["fields"]["sku"] == "MERCHANT-SKU-1"
    assert ai_0["price_status"] == "supplied"

    # Remaining rows never invent price, barcode, or inventory_quantity, and generate collision-checked SKUs
    for it in filled_items[1:]:
        ai = it["ai_suggestions"]
        assert ai["fields"]["price"] == ""
        assert ai["price_status"] == "merchant_input_required"
        assert ai["fields"]["barcode"] == ""
        assert ai["fields"]["inventory_quantity"] == ""
        assert ai["fields"]["sku"]
        assert ai["fields"]["sku"].upper() not in client.existing_skus
        assert ai["fields"]["seo_title"]
        assert ai["field_sources"]["price"]["requires_confirmation"] is True


def test_csv_without_image_column_and_blank_images_analysis_and_export():
    fake_col = _FakeAuditCollection()
    empty_shopify = _FakeCsvShopifyClient(products={})

    # 1 & 3 & 4: CSV without an image column + SEO analysis + Optimized CSV export
    csv_no_img_col = b"Title,Description,Vendor\nAlmond Saffron Drink,Creamy saffron drink,AyuSplash\n"
    job1 = run_coroutine(
        csv_mod.create_csv_seo_job(
            raw_bytes=csv_no_img_col,
            filename="no_image_col.csv",
            shopify_client=empty_shopify,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert job1["csv_counts"]["uploaded_rows"] == 1
    assert job1["csv_counts"]["analyzed"] == 1
    assert job1["image_counts"]["products_missing_images"] == 1
    assert "no image" in (job1.get("missing_image_notice") or "").lower()

    row1 = job1["items"][0]
    csv_mod.decide_csv_seo_proposals(
        job_id=job1["job_id"],
        decisions=[{"row_id": row1["row_id"], "action": "approve"}],
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )
    exported = csv_mod.export_updated_shopify_csv(
        job_id=job1["job_id"],
        shop_domain=SHOP,
        application_id="app_1",
        audit_col=fake_col,
    )
    assert "Almond Saffron Drink" in exported

    # 2: CSV with blank Image Src and preserved Image Src
    csv_blank_img = (
        "Title,Description,Image Src\n"
        "Blank Image Item,Desc one,\n"
        "With Image Item,Desc two,https://cdn.example.com/p2.png\n"
    ).encode("utf-8")
    job2 = run_coroutine(
        csv_mod.create_csv_seo_job(
            raw_bytes=csv_blank_img,
            filename="blank_images.csv",
            shopify_client=empty_shopify,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert job2["image_counts"]["products_missing_images"] == 1
    assert job2["image_counts"]["products_with_images"] == 1
    assert job2["items"][0]["image_state"]["existing_image_url"] == ""
    assert job2["items"][1]["image_state"]["existing_image_url"] == "https://cdn.example.com/p2.png"


def test_csv_image_generation_preview_approval_shopify_upload_and_isolation(monkeypatch):
    import base64

    fake_col = _FakeAuditCollection()
    client = _FakeCsvShopifyClient(mode="ok")
    csv_bytes = (
        "Handle,Title,Description,Image Src\n"
        "coconut-water,Coconut Water,Natural coconut hydration.,\n"
        "mango-drink,Mango Drink,Fresh mango beverage.,https://cdn.example.com/existing.png\n"
    ).encode("utf-8")
    job = run_coroutine(
        csv_mod.create_csv_seo_job(
            raw_bytes=csv_bytes,
            filename="images.csv",
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    row_no_img = job["items"][0]
    row_has_img = job["items"][1]

    # 5: Image generation & preview without mutating Shopify, and preserving existing images
    valid_png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32).decode("ascii")
    stored_records = {}

    async def _fake_gen(prompt):
        assert "Coconut Water" in prompt
        return valid_png

    def _fake_store(image_bytes, **kwargs):
        oid = str(ObjectId())
        stored_records[oid] = {"bytes": image_bytes, **kwargs}
        return oid

    gen_res = run_coroutine(
        csv_mod.generate_csv_product_images(
            job_id=job["job_id"],
            row_ids=None,
            application_id="app_1",
            shop_domain=SHOP,
            image_generator_fn=_fake_gen,
            store_image_fn=_fake_store,
            audit_col=fake_col,
        )
    )
    assert gen_res["generated_count"] == 1
    assert gen_res["skipped_existing_count"] == 1  # Existing image NOT overwritten automatically
    assert client.mutations == []  # No Shopify mutation during generation
    img_state = gen_res["job"]["items"][0]["image_state"]
    assert img_state["generated_image_id"] in stored_records
    assert img_state["generated_image_url"].endswith(img_state["generated_image_id"])
    assert img_state["image_approval_status"] == "pending_approval"
    assert gen_res["job"]["items"][1]["image_state"]["generated_image_id"] is None

    # 14: Application and shop isolation on image/job access
    with pytest.raises(ValueError, match="not found"):
        csv_mod.decide_csv_product_images(
            job_id=job["job_id"],
            decisions=[{"row_id": row_no_img["row_id"], "action": "approve"}],
            application_id="other_app",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    with pytest.raises(ValueError, match="not found"):
        csv_mod.decide_csv_product_images(
            job_id=job["job_id"],
            decisions=[{"row_id": row_no_img["row_id"], "action": "approve"}],
            application_id="app_1",
            shop_domain="other-shop.myshopify.com",
            audit_col=fake_col,
        )

    # 6 & 7: Explicit approval required before Shopify upload + read-back verification
    with pytest.raises(ValueError, match="approval"):
        run_coroutine(
            csv_mod.upload_csv_approved_images_to_shopify(
                job_id=job["job_id"],
                approved=False,
                shopify_client=client,
                application_id="app_1",
                shop_domain=SHOP,
                audit_col=fake_col,
            )
        )

    csv_mod.decide_csv_product_images(
        job_id=job["job_id"],
        decisions=[{"row_id": row_no_img["row_id"], "action": "approve"}],
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )

    monkeypatch.setattr(csv_mod, "_bind_generated_image_to_product", lambda **kwargs: None)
    upload_calls = []

    async def _fake_upload(**kwargs):
        upload_calls.append(kwargs)
        return {
            "audit_id": "aud_1",
            "media_id": "gid://shopify/MediaImage/999",
            "resource_url": "https://cdn.shopify.com/uploaded.png",
            "status": "applied",
            "featured_image_verified": True,
        }

    up_res = run_coroutine(
        csv_mod.upload_csv_approved_images_to_shopify(
            job_id=job["job_id"],
            approved=True,
            row_ids=[row_no_img["row_id"]],
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            upload_fn=_fake_upload,
            audit_col=fake_col,
        )
    )
    assert up_res["uploaded_count"] == 1
    assert up_res["verified_count"] == 1
    assert up_res["job"]["items"][0]["image_state"]["image_upload_status"] == "verified"
    assert len(upload_calls) == 1

    # Duplicate upload prevention
    with pytest.raises(ValueError, match="already has upload status"):
        run_coroutine(
            csv_mod.upload_csv_approved_images_to_shopify(
                job_id=job["job_id"],
                approved=True,
                row_ids=[row_no_img["row_id"]],
                shopify_client=client,
                application_id="app_1",
                shop_domain=SHOP,
                upload_fn=_fake_upload,
                audit_col=fake_col,
            )
        )


def test_csv_variant_parsing_manual_edit_duplicate_detection_commercial_and_creation():
    fake_col = _FakeAuditCollection()

    class _VariantShopifyClient:
        def __init__(self):
            self.products = {
                "gid://shopify/Product/101": {
                    "id": "gid://shopify/Product/101",
                    "handle": "coconut-water",
                    "title": "Coconut Water",
                    "descriptionHtml": "<p>Short.</p>",
                    "productType": "Beverage",
                    "vendor": "AyuSplash",
                    "tags": ["hydration"],
                    "seo": {"title": "", "description": ""},
                    "variants": {
                        "nodes": [
                            {
                                "id": "gid://shopify/ProductVariant/1",
                                "title": "250ml",
                                "sku": "COCO-250",
                                "price": "3.00",
                                "selectedOptions": [{"name": "Size", "value": "250ml"}],
                            }
                        ]
                    },
                }
            }
            self.created_products = []
            self.created_variants = []

        async def get_all_products(self):
            return list(self.products.values())

        async def get_product_by_id(self, product_id):
            return dict(self.products[product_id])

        async def find_variants_by_sku(self, sku):
            return [{"sku": sku}] if sku.upper() == "COCO-250" else []

        async def create_product(self, product_input, *, return_response=False):
            self.created_products.append(product_input)
            pid = f"gid://shopify/Product/{500 + len(self.created_products)}"
            self.products[pid] = {
                "id": pid,
                "handle": product_input["handle"],
                "title": product_input["title"],
                "descriptionHtml": product_input["descriptionHtml"],
                "productType": product_input["productType"],
                "tags": product_input["tags"],
                "seo": product_input["seo"],
                "variants": {"nodes": []},
            }
            return {"product": dict(self.products[pid]), "user_errors": [], "graphql_errors": []}

        async def create_product_variants(self, product_id, specs, *, return_response=False):
            self.created_variants.append((product_id, specs))
            nodes = self.products[product_id]["variants"]["nodes"]
            for s in specs:
                nodes.append({
                    "id": f"gid://shopify/ProductVariant/{900 + len(nodes)}",
                    "title": " / ".join(o["name"] for o in s["optionValues"]),
                    "sku": s.get("sku", ""),
                    "price": s.get("price", ""),
                    "selectedOptions": [{"name": o["optionName"], "value": o["name"]} for o in s["optionValues"]],
                })
            return {"user_errors": [], "graphql_errors": []}

    client = _VariantShopifyClient()
    # 9: CSV variant-column parsing (row 1 matched, row 2 unmatched without price)
    csv_bytes = (
        "Handle,Title,Description,Option1 Name,Option1 Value,Variant SKU,Variant Price\n"
        "coconut-water,Coconut Water,Natural hydration,Size,500ml,COCO-500,4.50\n"
        "saffron-milk,Saffron Milk,Rich saffron drink,Flavor,Cardamom,,\n"
    ).encode("utf-8")
    job = run_coroutine(
        csv_mod.create_csv_seo_job(
            raw_bytes=csv_bytes,
            filename="variants.csv",
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    matched_row, unmatched_row = job["items"][0], job["items"][1]
    assert len(matched_row["proposed_variants"]) == 1
    assert matched_row["proposed_variants"][0]["title"] == "500ml"
    assert matched_row["proposed_variants"][0]["price"] == "4.50"
    assert unmatched_row["proposed_variants"][0]["price"] is None  # 11: Never invented

    # 10: Duplicate variant option detection (against existing 250ml on Shopify)
    with pytest.raises(ValueError, match="Duplicate variant option"):
        csv_mod.save_csv_product_variants(
            job_id=job["job_id"],
            row_id=matched_row["row_id"],
            variants=[
                {
                    "optionValues": [{"optionName": "Size", "name": "250ml"}],
                    "price": "3.50",
                }
            ],
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )

    # 8: Manual variant addition and editing
    saved_v = csv_mod.save_csv_product_variants(
        job_id=job["job_id"],
        row_id=matched_row["row_id"],
        variants=[
            matched_row["proposed_variants"][0],
            {
                "variant_id": "manual_1l",
                "optionValues": [{"optionName": "Size", "name": "1L"}],
                "price": "7.00",
                "sku": "COCO-1L",
                "approval_status": "pending",
            },
        ],
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )
    assert saved_v["variant_counts"]["proposed_variants"] == 3

    # 12: Explicit approval required before Shopify variant creation
    with pytest.raises(ValueError, match="approval"):
        run_coroutine(
            csv_mod.create_csv_approved_variants_on_shopify(
                job_id=job["job_id"],
                approved=False,
                shopify_client=client,
                application_id="app_1",
                shop_domain=SHOP,
                audit_col=fake_col,
            )
        )

    # Approve matched row variant and create on Shopify with read-back verification
    csv_mod.decide_csv_product_variants(
        job_id=job["job_id"],
        row_id=matched_row["row_id"],
        variant_ids=["manual_1l"],
        action="approve",
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )
    var_res = run_coroutine(
        csv_mod.create_csv_approved_variants_on_shopify(
            job_id=job["job_id"],
            approved=True,
            row_ids=[matched_row["row_id"]],
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert var_res["created_count"] == 1
    assert var_res["verified_count"] == 1

    # 11 & 12 & 13: Unmatched new product creation requires SEO approval + explicit approval + price, and prevents duplicates
    csv_mod.decide_csv_seo_proposals(
        job_id=job["job_id"],
        decisions=[{"row_id": unmatched_row["row_id"], "action": "approve"}],
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )
    # Missing price fails
    with pytest.raises(ValueError, match="price"):
        run_coroutine(
            csv_mod.create_new_products_from_csv_job(
                job_id=job["job_id"],
                approved=True,
                row_ids=[unmatched_row["row_id"]],
                product_inputs={unmatched_row["row_id"]: {"handle": "saffron-milk"}},
                shopify_client=client,
                application_id="app_1",
                shop_domain=SHOP,
                audit_col=fake_col,
            )
        )
    # Valid price creates product
    created_res = run_coroutine(
        csv_mod.create_new_products_from_csv_job(
            job_id=job["job_id"],
            approved=True,
            row_ids=[unmatched_row["row_id"]],
            product_inputs={unmatched_row["row_id"]: {"price": "9.99", "handle": "saffron-milk"}},
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert created_res["created_count"] == 1
    assert created_res["verified_count"] == 1
    assert len(client.created_products) == 1


def test_csv_auto_add_variant_uses_verified_info_and_never_invents_commercial_data(monkeypatch):
    fake_col = _FakeAuditCollection()

    class _AutoAddShopifyClient:
        def __init__(self):
            self.created_variants = []

        async def get_all_products(self):
            return []

        async def find_variants_by_sku(self, sku):
            return [{"sku": sku}] if sku.endswith("-01") else []

        async def create_product_variants(self, *args, **kwargs):
            self.created_variants.append(args)
            return {}

    client = _AutoAddShopifyClient()
    csv_bytes = (
        "Title,Description,Vendor\n"
        "\"Kesar Badam Saffron Milk Bottle 300ml\",\"Rich saffron milk drink available in 300ml and 500ml bottles.\",AyuSplash\n"
        "\"Plain Ceramic Mug\",\"Simple everyday mug.\",AyuSplash\n"
    ).encode("utf-8")
    job = run_coroutine(
        csv_mod.create_csv_seo_job(
            raw_bytes=csv_bytes,
            filename="auto_variants.csv",
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    row_milk, row_mug = job["items"][0], job["items"][1]

    monkeypatch.setattr(csv_mod, "audit_history_collection", fake_col)
    ctx = SimpleNamespace(application_id="app_1", shop_domain=SHOP, shopify_client=client)

    res_milk = run_coroutine(
        agent_chat_routes.auto_add_csv_product_variants_route(
            job_id=job["job_id"],
            payload={"row_id": row_milk["row_id"]},
            context=ctx,
        )
    )
    assert res_milk["added_count"] == 2
    assert client.created_variants == []  # Never mutates Shopify automatically
    props = res_milk["job"]["items"][0]["proposed_variants"]
    assert [p["title"] for p in props] == ["300ml", "500ml"]
    for p in props:
        assert p["price"] is None  # Never invented
        assert p["barcode"] == ""  # Never invented
        assert p["inventory_quantity"] is None  # Never invented
        assert p["weight"] is None  # Never invented
        assert p["requires_merchant_input"] == ["price"]
        assert p["sku"] and not p["sku"].endswith("-01")  # Collision-checked SKU skipped -01

    # Calling Auto-Add again skips duplicates
    res_dup = run_coroutine(
        csv_mod.auto_add_csv_product_variants(
            job_id=job["job_id"],
            row_id=row_milk["row_id"],
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert res_dup["added_count"] == 0
    assert res_dup["skipped_duplicate_count"] == 2

    # Product with no verified option attributes does not invent variants
    res_mug = run_coroutine(
        csv_mod.auto_add_csv_product_variants(
            job_id=job["job_id"],
            row_id=row_mug["row_id"],
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert res_mug["added_count"] == 0
    assert res_mug["job"]["items"][1]["proposed_variants"] == []


def test_shopify_ensure_product_options_and_bulk_create_optional_commercial_fields():
    from app.shopify import mutations as shopify_mutations

    gql_calls = []

    async def _fake_graphql(query, variables=None, *, include_response=False):
        gql_calls.append((query, variables))
        if "productOptionsCreate" in query:
            return {
                "data": {
                    "productOptionsCreate": {
                        "product": {
                            "id": variables["productId"],
                            "options": [{"id": "opt_1", "name": "Size", "values": ["300ml"]}],
                        },
                        "userErrors": [],
                    }
                },
                "errors": [],
            }
        if "productVariantsBulkCreate" in query:
            return {
                "data": {
                    "productVariantsBulkCreate": {
                        "productVariants": [
                            {
                                "id": "gid://shopify/ProductVariant/9901",
                                "title": "300ml",
                                "sku": "",
                                "price": "4.99",
                                "barcode": "",
                                "selectedOptions": [{"name": "Size", "value": "300ml"}],
                            }
                        ],
                        "userErrors": [],
                    }
                },
                "errors": [],
            }
        return {"data": {}, "errors": []}

    # 1. Default-only product needs productOptionsCreate before productVariantsBulkCreate
    specs = [
        {
            "optionValues": [{"optionName": "Size", "name": "300ml"}],
            "price": "4.99",
            "compare_at_price": "5.99",
            "cost": "2.10",
            "tracked": False,
            "requires_shipping": True,
        }
    ]
    opt_res = run_coroutine(
        shopify_mutations.ensure_product_options(
            _fake_graphql,
            None,
            "gid://shopify/Product/777",
            specs,
            existing_options=[{"name": "Title", "values": ["Default Title"]}],
        )
    )
    assert opt_res["created"] is True
    assert gql_calls[0][1]["options"] == [{"name": "Size", "values": [{"name": "300ml"}]}]

    # 2. create_product_variants succeeds even when optional SKU, barcode, weight, and inventory_quantity are omitted
    var_res = run_coroutine(
        shopify_mutations.create_product_variants(
            _fake_graphql,
            None,
            "gid://shopify/Product/777",
            specs,
            return_response=True,
        )
    )
    assert var_res["user_errors"] == []
    assert len(var_res["variants"]) == 1
    sent_variant = gql_calls[1][1]["variants"][0]
    assert sent_variant["optionValues"] == [{"optionName": "Size", "name": "300ml"}]
    assert sent_variant["price"] == "4.99"
    assert sent_variant["compareAtPrice"] == "5.99"
    assert sent_variant["inventoryItem"]["cost"] == "2.10"
    assert sent_variant["inventoryItem"]["requiresShipping"] is True

    # 13: Duplicate creation prevention on retry
    with pytest.raises(ValueError, match="No approved unmatched CSV rows"):
        run_coroutine(
            csv_mod.create_new_products_from_csv_job(
                job_id=job["job_id"],
                approved=True,
                row_ids=[unmatched_row["row_id"]],
                product_inputs={unmatched_row["row_id"]: {"price": "9.99", "handle": "saffron-milk"}},
                shopify_client=client,
                application_id="app_1",
                shop_domain=SHOP,
                audit_col=fake_col,
            )
        )
    assert len(client.created_products) == 1


def test_csv_auto_add_variant_uses_verified_info_and_never_invents_commercial_data(monkeypatch):
    fake_col = _FakeAuditCollection()

    class _AutoAddShopifyClient:
        def __init__(self):
            self.created_variants = []

        async def get_all_products(self):
            return []

        async def find_variants_by_sku(self, sku):
            return [{"sku": sku}] if sku.endswith("-01") else []

        async def create_product_variants(self, *args, **kwargs):
            self.created_variants.append(args)
            return {}

    client = _AutoAddShopifyClient()
    csv_bytes = (
        "Title,Description,Vendor\n"
        "\"Kesar Badam Saffron Milk Bottle 300ml\",\"Rich saffron milk drink available in 300ml and 500ml bottles.\",AyuSplash\n"
        "\"Plain Ceramic Mug\",\"Simple everyday mug.\",AyuSplash\n"
    ).encode("utf-8")
    job = run_coroutine(
        csv_mod.create_csv_seo_job(
            raw_bytes=csv_bytes,
            filename="auto_variants.csv",
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    row_milk, row_mug = job["items"][0], job["items"][1]

    monkeypatch.setattr(csv_mod, "audit_history_collection", fake_col)
    ctx = SimpleNamespace(application_id="app_1", shop_domain=SHOP, shopify_client=client)

    res_milk = run_coroutine(
        agent_chat_routes.auto_add_csv_product_variants_route(
            job_id=job["job_id"],
            payload={"row_id": row_milk["row_id"]},
            context=ctx,
        )
    )
    assert res_milk["added_count"] == 2
    assert client.created_variants == []  # Never mutates Shopify automatically
    props = res_milk["job"]["items"][0]["proposed_variants"]
    assert [p["title"] for p in props] == ["300ml", "500ml"]
    for p in props:
        assert p["price"] is None  # Never invented
        assert p["barcode"] == ""  # Never invented
        assert p["inventory_quantity"] is None  # Never invented
        assert p["weight"] is None  # Never invented
        assert p["requires_merchant_input"] == ["price"]
        assert p["sku"] and not p["sku"].endswith("-01")  # Collision-checked SKU skipped -01

    # Calling Auto-Add again skips duplicates
    res_dup = run_coroutine(
        csv_mod.auto_add_csv_product_variants(
            job_id=job["job_id"],
            row_id=row_milk["row_id"],
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert res_dup["added_count"] == 0
    assert res_dup["skipped_duplicate_count"] == 2

    # Product with no verified option attributes does not invent variants
    res_mug = run_coroutine(
        csv_mod.auto_add_csv_product_variants(
            job_id=job["job_id"],
            row_id=row_mug["row_id"],
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert res_mug["added_count"] == 0
    assert res_mug["job"]["items"][1]["proposed_variants"] == []


def test_shopify_ensure_product_options_and_bulk_create_optional_commercial_fields():
    from app.shopify import mutations as shopify_mutations

    gql_calls = []

    async def _fake_graphql(query, variables=None, *, include_response=False):
        gql_calls.append((query, variables))
        if "productOptionsCreate" in query:
            return {
                "data": {
                    "productOptionsCreate": {
                        "product": {
                            "id": variables["productId"],
                            "options": [{"id": "opt_1", "name": "Size", "values": ["300ml"]}],
                        },
                        "userErrors": [],
                    }
                },
                "errors": [],
            }
        if "productVariantsBulkCreate" in query:
            return {
                "data": {
                    "productVariantsBulkCreate": {
                        "productVariants": [
                            {
                                "id": "gid://shopify/ProductVariant/9901",
                                "title": "300ml",
                                "sku": "",
                                "price": "4.99",
                                "barcode": "",
                                "selectedOptions": [{"name": "Size", "value": "300ml"}],
                            }
                        ],
                        "userErrors": [],
                    }
                },
                "errors": [],
            }
        return {"data": {}, "errors": []}

    # 1. Default-only product needs productOptionsCreate before productVariantsBulkCreate
    specs = [
        {
            "optionValues": [{"optionName": "Size", "name": "300ml"}],
            "price": "4.99",
            "compare_at_price": "5.99",
            "cost": "2.10",
            "tracked": False,
            "requires_shipping": True,
        }
    ]
    opt_res = run_coroutine(
        shopify_mutations.ensure_product_options(
            _fake_graphql,
            None,
            "gid://shopify/Product/777",
            specs,
            existing_options=[{"name": "Title", "values": ["Default Title"]}],
        )
    )
    assert opt_res["created"] is True
    assert gql_calls[0][1]["options"] == [{"name": "Size", "values": [{"name": "300ml"}]}]

    # 2. create_product_variants succeeds even when optional SKU, barcode, weight, and inventory_quantity are omitted
    var_res = run_coroutine(
        shopify_mutations.create_product_variants(
            _fake_graphql,
            None,
            "gid://shopify/Product/777",
            specs,
            return_response=True,
        )
    )
    assert var_res["user_errors"] == []
    assert len(var_res["variants"]) == 1
    sent_variant = gql_calls[1][1]["variants"][0]
    assert sent_variant["optionValues"] == [{"optionName": "Size", "name": "300ml"}]
    assert sent_variant["price"] == "4.99"
    assert sent_variant["compareAtPrice"] == "5.99"
    assert sent_variant["inventoryItem"]["cost"] == "2.10"
    assert sent_variant["inventoryItem"]["requiresShipping"] is True


def test_csv_variant_e2e_fields_readback_id_verification_pending_and_isolation():
    fake_col = _FakeAuditCollection()

    class _ReadbackShopifyClient:
        def __init__(self, *, omit_created_on_readback: bool = False):
            self.omit_created_on_readback = omit_created_on_readback
            self.products = {
                "gid://shopify/Product/201": {
                    "id": "gid://shopify/Product/201",
                    "handle": "herbal-elixir",
                    "title": "Herbal Elixir",
                    "descriptionHtml": "<p>Herbal drink.</p>",
                    "productType": "Beverage",
                    "vendor": "AyuSplash",
                    "tags": ["herbal"],
                    "seo": {"title": "", "description": ""},
                    "variants": {
                        "nodes": [
                            {
                                "id": "gid://shopify/ProductVariant/2010",
                                "title": "Default Title",
                                "sku": "HERB-DEF",
                                "price": "5.00",
                                "selectedOptions": [{"name": "Title", "value": "Default Title"}],
                            }
                        ]
                    },
                }
            }
            self.created_specs = []
            self.graphql_calls = []

        async def get_all_products(self):
            return list(self.products.values())

        async def get_product_by_id(self, product_id):
            prod = dict(self.products[product_id])
            if self.omit_created_on_readback:
                prod["variants"] = {"nodes": [prod["variants"]["nodes"][0]]}
            return prod

        async def find_variants_by_sku(self, sku):
            return [{"sku": sku}] if sku.upper() == "HERB-DEF" else []

        async def graphql(self, query, variables=None):
            self.graphql_calls.append((query, variables))
            if "locations(" in query:
                return {"locations": {"nodes": [{"id": "gid://shopify/Location/55"}]}}
            return {}

        async def create_product_variants(self, product_id, specs, *, return_response=False):
            self.created_specs.append((product_id, specs))
            nodes = self.products[product_id]["variants"]["nodes"]
            created = []
            for s in specs:
                v = {
                    "id": f"gid://shopify/ProductVariant/{3000 + len(nodes)}",
                    "title": " / ".join(o["name"] for o in s["optionValues"]),
                    "sku": s.get("sku", ""),
                    "price": s.get("price", ""),
                    "selectedOptions": [{"name": o["optionName"], "value": o["name"]} for o in s["optionValues"]],
                }
                nodes.append(v)
                created.append(v)
            return {"variants": created, "user_errors": [], "graphql_errors": []}

    client = _ReadbackShopifyClient()
    csv_bytes = (
        "Handle,Title,Description,"
        "Option1 Name,Option1 Value,Option2 Name,Option2 Value,Option3 Name,Option3 Value,"
        "Variant SKU,Variant Price,Variant Barcode,Variant Grams,Variant Inventory Qty\n"
        "herbal-elixir,Herbal Elixir,Natural herbal drink,"
        "Size,300ml,Flavor,Mint,Pack Size,Pack of 2,"
        "HERB-300-MINT-2,8.50,8901234567890,350,25\n"
    ).encode("utf-8")

    job = run_coroutine(
        csv_mod.create_csv_seo_job(
            raw_bytes=csv_bytes,
            filename="variants_full.csv",
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    row = job["items"][0]
    assert len(row["proposed_variants"]) == 1
    pv = row["proposed_variants"][0]
    assert pv["optionValues"] == [
        {"optionName": "Size", "name": "300ml"},
        {"optionName": "Flavor", "name": "Mint"},
        {"optionName": "Pack Size", "name": "Pack of 2"},
    ]
    assert pv["sku"] == "HERB-300-MINT-2"
    assert pv["price"] == "8.50"
    assert pv["barcode"] == "8901234567890"
    assert pv["weight"] == "350.00"
    assert pv["inventory_quantity"] == 25

    # Cross-store isolation: another shop_domain or application_id cannot access/modify this job
    with pytest.raises((KeyError, ValueError)):
        csv_mod.get_csv_seo_job(
            job_id=job["job_id"],
            application_id="app_other",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    with pytest.raises((KeyError, ValueError)):
        csv_mod.get_csv_seo_job(
            job_id=job["job_id"],
            application_id="app_1",
            shop_domain="other-shop.myshopify.com",
            audit_col=fake_col,
        )

    # Duplicate option rejection (duplicate optionValues within proposed variants)
    with pytest.raises(ValueError, match="Duplicate variant option"):
        csv_mod.save_csv_product_variants(
            job_id=job["job_id"],
            row_id=row["row_id"],
            variants=[
                pv,
                {
                    "variant_id": "dup_variant",
                    "optionValues": [
                        {"optionName": "Size", "name": "300ml"},
                        {"optionName": "Flavor", "name": "Mint"},
                        {"optionName": "Pack Size", "name": "Pack of 2"},
                    ],
                    "price": "8.50",
                },
            ],
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )

    # Missing price rejection when approving/creating
    csv_mod.save_csv_product_variants(
        job_id=job["job_id"],
        row_id=row["row_id"],
        variants=[
            pv,
            {
                "variant_id": "missing_price_v",
                "optionValues": [{"optionName": "Size", "name": "500ml"}],
                "price": None,
                "approval_status": "pending",
            },
        ],
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )
    csv_mod.decide_csv_product_variants(
        job_id=job["job_id"],
        row_id=row["row_id"],
        variant_ids=["missing_price_v"],
        action="approve",
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )
    res_missing_price = run_coroutine(
        csv_mod.create_csv_approved_variants_on_shopify(
            job_id=job["job_id"],
            approved=True,
            row_ids=[row["row_id"]],
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert res_missing_price["created_count"] == 0
    assert res_missing_price["failed_count"] == 1
    assert len(client.created_specs) == 0

    # Remove the unpriced variant, approve the full-field variant
    csv_mod.save_csv_product_variants(
        job_id=job["job_id"],
        row_id=row["row_id"],
        variants=[pv],
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )
    csv_mod.decide_csv_product_variants(
        job_id=job["job_id"],
        row_id=row["row_id"],
        variant_ids=[pv["variant_id"]],
        action="approve",
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )

    # Rejected creation when approved=False
    with pytest.raises(ValueError, match="approval"):
        run_coroutine(
            csv_mod.create_csv_approved_variants_on_shopify(
                job_id=job["job_id"],
                approved=False,
                shopify_client=client,
                application_id="app_1",
                shop_domain=SHOP,
                audit_col=fake_col,
            )
        )

    # Successful Shopify creation & read-back verification records shopify_variant_id
    res = run_coroutine(
        csv_mod.create_csv_approved_variants_on_shopify(
            job_id=job["job_id"],
            approved=True,
            row_ids=[row["row_id"]],
            shopify_client=client,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert res["created_count"] == 1
    assert res["verified_count"] == 1
    assert len(client.created_specs) == 1
    sent_spec = client.created_specs[0][1][0]
    assert sent_spec["barcode"] == "8901234567890"
    assert sent_spec["weight"] == {"value": 350.0, "unit": "GRAMS"}
    assert sent_spec["inventory_quantity"] == 25
    assert sent_spec["location_id"] == "gid://shopify/Location/55"

    refreshed_job = csv_mod.get_csv_seo_job(
        job_id=job["job_id"],
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )
    verified_pv = refreshed_job["items"][0]["proposed_variants"][0]
    assert verified_pv["shopify_status"] == "verified"
    assert verified_pv["shopify_variant_id"].startswith("gid://shopify/ProductVariant/")

    # Failed read-back marks variant as verification_pending (never verified or created)
    client_no_rb = _ReadbackShopifyClient(omit_created_on_readback=True)
    job_rb = run_coroutine(
        csv_mod.create_csv_seo_job(
            raw_bytes=csv_bytes,
            filename="variants_no_rb.csv",
            shopify_client=client_no_rb,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    row_rb = job_rb["items"][0]
    pv_rb = row_rb["proposed_variants"][0]
    csv_mod.decide_csv_product_variants(
        job_id=job_rb["job_id"],
        row_id=row_rb["row_id"],
        variant_ids=[pv_rb["variant_id"]],
        action="approve",
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )
    res_rb = run_coroutine(
        csv_mod.create_csv_approved_variants_on_shopify(
            job_id=job_rb["job_id"],
            approved=True,
            row_ids=[row_rb["row_id"]],
            shopify_client=client_no_rb,
            application_id="app_1",
            shop_domain=SHOP,
            audit_col=fake_col,
        )
    )
    assert res_rb["verified_count"] == 0
    refreshed_rb = csv_mod.get_csv_seo_job(
        job_id=job_rb["job_id"],
        application_id="app_1",
        shop_domain=SHOP,
        audit_col=fake_col,
    )
    assert refreshed_rb["items"][0]["proposed_variants"][0]["shopify_status"] == "verification_pending"
