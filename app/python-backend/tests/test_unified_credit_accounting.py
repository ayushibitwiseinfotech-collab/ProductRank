"""Regression tests for Unified AI Credit Accounting (Platform + Merchant BYOK)."""

import os
os.environ.setdefault("MONGODB_URI", "mongodb://127.0.0.1:27017/test_db")

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.services import billing_service as bs


class _InMemoryStoreProfiles:
    def __init__(self, initial_doc):
        self.doc = initial_doc

    def find_one(self, query, *args, **kwargs):
        return self.doc

    def update_one(self, query, update, upsert=False):
        billing = self.doc.get("billing", {})
        rem_cond = query.get("billing.credits_remaining")
        if isinstance(rem_cond, dict) and "$gte" in rem_cond:
            if billing.get("credits_remaining", 0) < rem_cond["$gte"]:
                return SimpleNamespace(matched_count=0, modified_count=0)

        proc_cond = query.get("billing.processed_credit_requests")
        if isinstance(proc_cond, dict) and "$ne" in proc_cond:
            if proc_cond["$ne"] in (billing.get("processed_credit_requests") or []):
                return SimpleNamespace(matched_count=0, modified_count=0)

        if "$inc" in update:
            for k, v in update["$inc"].items():
                if k == "billing.credits_remaining":
                    billing["credits_remaining"] = billing.get("credits_remaining", 0) + v
        if "$push" in update:
            for k, v in update["$push"].items():
                if k == "billing.processed_credit_requests":
                    billing.setdefault("processed_credit_requests", []).append(v)
        return SimpleNamespace(matched_count=1, modified_count=1)


def _setup_pro_store(monkeypatch, initial_credits=30000):
    now = datetime.now(timezone.utc)
    doc = {
        "application_id": "app_1",
        "shop_domain": "ayusplash.myshopify.com",
        "billing": {
            "plan_id": "pro",
            "subscription_status": "ACTIVE",
            "credits_remaining": initial_credits,
            "billing_period_start": now.isoformat(),
            "next_reset_at": (now + timedelta(days=30)).isoformat(),
            "processed_credit_requests": [],
        },
    }
    fake_col = _InMemoryStoreProfiles(doc)
    monkeypatch.setattr(bs, "store_profile_collection", fake_col)
    monkeypatch.setattr(bs, "get_byok_status", lambda **kw: {"configured": True, "masked_key": "AIza...1234"})
    return doc


def test_unified_credit_deduction_and_idempotent_refund(monkeypatch):
    doc = _setup_pro_store(monkeypatch, initial_credits=30000)

    # 1. Deduct 50 credits (e.g., 8 + 12 + 10 + 20)
    res1 = bs.consume_credits(
        shop_domain="ayusplash.myshopify.com",
        application_id="app_1",
        cost=50,
        request_id="req_byok_1",
    )
    assert res1["credits"]["remaining"] == 29950
    assert res1["credits"]["consumed"] == 50

    # 2. Duplicate request_id does not double-deduct
    res2 = bs.consume_credits(
        shop_domain="ayusplash.myshopify.com",
        application_id="app_1",
        cost=50,
        request_id="req_byok_1",
    )
    assert res2["credits"]["remaining"] == 29950

    # 3. Idempotent refund restores credits
    res3 = bs.refund_credits(
        shop_domain="ayusplash.myshopify.com",
        application_id="app_1",
        cost=20,
        request_id="req_byok_1",
    )
    assert res3["credits"]["remaining"] == 29970

    # 4. Duplicate refund does not over-credit
    res4 = bs.refund_credits(
        shop_domain="ayusplash.myshopify.com",
        application_id="app_1",
        cost=20,
        request_id="req_byok_1",
    )
    assert res4["credits"]["remaining"] == 29970
    assert doc["billing"]["credits_remaining"] == 29970
