import app.services.billing_service as bs
from app.services import ai_provider_service as aps


def test_internal_eligibility_check_does_not_rebuild_billing_summary(monkeypatch):
    def boom(**kwargs):
        raise AssertionError("get_billing_summary must not be called from the internal path")

    monkeypatch.setattr(bs, "get_billing_summary", boom)
    monkeypatch.setattr(
        bs,
        "renew_credits_if_due",
        lambda shop, app: {"plan_id": "pro", "subscription_status": "ACTIVE", "current_period_end": None},
    )
    res = aps.verify_pro_eligibility(
        shop_domain="x.myshopify.com",
        application_id="app_test",
        include_billing_summary=False,
    )
    assert res["eligible"] is True
    assert res["plan_id"] == "pro"
