"""Regression tests for zero-products / catalog audit status classification."""

import os
os.environ.setdefault("MONGODB_URI", "mongodb://127.0.0.1:27017/test_db")

from types import SimpleNamespace
from bson import ObjectId

from app.agent import catalog_service as cs
from app.shopify.catalog_scanner import ShopifyProductScanError


def run_coroutine(coro):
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


class _InMemoryAuditCollection:
    def __init__(self):
        self.docs = []

    def insert_one(self, doc):
        d = dict(doc)
        d["_id"] = ObjectId()
        self.docs.append(d)
        return SimpleNamespace(inserted_id=d["_id"])


class _FakeShopifyClient:
    def __init__(self, *, products=None, error=None, scan_complete=True):
        self.shop_domain = "ayusplash.myshopify.com"
        self._products = products or []
        self._error = error
        self._scan_complete = scan_complete

    async def scan_all_products(self, progress_callback=None):
        if self._error:
            raise self._error
        return {
            "products": self._products,
            "scan_metadata": {
                "scan_complete": self._scan_complete,
                "pagination_complete": self._scan_complete,
            },
        }


def _sample_product(pid="gid://shopify/Product/1"):
    return {
        "id": pid,
        "title": "Fresh Strawberry Juice",
        "descriptionHtml": "<p>Cold pressed juice.</p>",
        "tags": ["juice"],
        "seo": {"title": "Fresh Strawberry Juice", "description": "Cold pressed juice."},
        "variants": {"nodes": [{"id": "gid://shopify/ProductVariant/1", "sku": "SJ-1"}]},
        "media": {"nodes": []},
    }


def test_audit_completed_with_products():
    client = _FakeShopifyClient(products=[_sample_product()])
    col = _InMemoryAuditCollection()
    settings = SimpleNamespace(SHOPIFY_STORE_DOMAIN="ayusplash.myshopify.com")

    report = run_coroutine(cs.run_product_audit(client, col, settings, application_id="app_1"))
    assert report["scanned_count"] == 1
    assert report["audit_status"] in {"completed", "completed_with_no_issues"}
    assert report["scan_complete"] is True


def test_audit_genuine_empty_catalog():
    client = _FakeShopifyClient(products=[], scan_complete=True)
    col = _InMemoryAuditCollection()
    settings = SimpleNamespace(SHOPIFY_STORE_DOMAIN="ayusplash.myshopify.com")

    report = run_coroutine(cs.run_product_audit(client, col, settings, application_id="app_1"))
    assert report["scanned_count"] == 0
    assert report["audit_status"] == "empty_catalog"
    assert report["catalog_health_score"] is None
    assert report["health_score"] is None


def test_audit_failed_retrieval_never_marked_complete():
    err = ShopifyProductScanError(
        "Shopify authentication failed",
        products=[],
        scan_metadata={"scan_complete": False, "pagination_complete": False},
    )
    client = _FakeShopifyClient(error=err)
    col = _InMemoryAuditCollection()
    settings = SimpleNamespace(SHOPIFY_STORE_DOMAIN="ayusplash.myshopify.com")

    report = run_coroutine(cs.run_product_audit(client, col, settings, application_id="app_1"))
    assert report["scanned_count"] == 0
    assert report["audit_status"] == "failed"
    assert report["scan_complete"] is False
    assert report["catalog_health_score"] is None
    assert "authentication failed" in report["scan_error"].lower()


def test_audit_partial_scan_marked_partial():
    err = ShopifyProductScanError(
        "Timeout on page 2",
        products=[_sample_product()],
        scan_metadata={"scan_complete": False, "pagination_complete": False},
    )
    client = _FakeShopifyClient(error=err)
    col = _InMemoryAuditCollection()
    settings = SimpleNamespace(SHOPIFY_STORE_DOMAIN="ayusplash.myshopify.com")

    report = run_coroutine(cs.run_product_audit(client, col, settings, application_id="app_1"))
    assert report["scanned_count"] == 1
    assert report["audit_status"] == "partial"
    assert report["scan_complete"] is False


def test_audit_inspection_exception_marked_failed(monkeypatch):
    client = _FakeShopifyClient(products=[_sample_product()])
    col = _InMemoryAuditCollection()
    settings = SimpleNamespace(SHOPIFY_STORE_DOMAIN="ayusplash.myshopify.com")

    def _boom(_products):
        raise RuntimeError("Normalization error")

    monkeypatch.setattr(cs, "audit_products", _boom)
    report = run_coroutine(cs.run_product_audit(client, col, settings, application_id="app_1"))
    assert report["audit_status"] == "failed"
    assert report["scan_complete"] is False
    assert report["catalog_health_score"] is None
