"""Regression tests for robust planner JSON parsing, schema validation, retry, and safety."""

import os
os.environ.setdefault("MONGODB_URI", "mongodb://127.0.0.1:27017/test_db")

import asyncio
import json
from types import SimpleNamespace
import pytest

from app.agent import planner
from app.agent.intent_router import classify_message
from app.agent.workflows import merchant_request as mr_mod


def _valid_plan_json(**overrides):
    data = {
        "task_type": "audit_catalog",
        "scope": "all_products",
        "product_id": None,
        "product_names": [],
        "goals": ["Inspect catalog"],
        "requires_research": False,
        "requires_merchant_approval": False,
        "field_filters": {},
        "merchant_response": "I will inspect your catalog.",
    }
    data.update(overrides)
    return json.dumps(data, ensure_ascii=False)


def test_parse_valid_json_and_escaped_unicode():
    raw = _valid_plan_json(
        product_names=['Café "Special" — Line1\nLine2'],
        merchant_response="Ready for Café \"Special\"!",
    )
    parsed = planner.validate_planner_schema(planner.parse_planner_response(raw))
    assert parsed["task_type"] == "audit_catalog"
    assert parsed["product_names"] == ['Café "Special" — Line1\nLine2']


def test_parse_json_inside_markdown_fences_with_prose():
    raw = (
        "Sure! Here is the structured plan:\n"
        "```json\n"
        + _valid_plan_json(task_type="inspect_product", scope="specific_product")
        + "\n```\n"
        "Let me know if you want to proceed {with this}."
    )
    parsed = planner.parse_planner_response(raw)
    assert parsed["task_type"] == "inspect_product"


def test_parse_json_surrounded_by_explanatory_text_with_braces():
    raw = (
        "Note: placeholders like {title} are ignored.\n"
        + _valid_plan_json(task_type="general_question", scope="unknown")
        + "\nHope {this} helps!"
    )
    parsed = planner.parse_planner_response(raw)
    assert parsed["task_type"] == "general_question"


@pytest.mark.parametrize(
    "bad_raw, expected_fragment",
    [
        ('{"task_type": "audit_catalog",}', "invalid JSON"),           # trailing comma
        ("{'task_type': 'audit_catalog'}", "invalid JSON"),            # single-quoted JSON
        ('{"task_type": "audit_catalog", "scope": "all_', "invalid JSON"),  # truncated JSON
        ("   ", "empty response"),                                     # empty response
    ],
)
def test_malformed_json_variants_trigger_single_retry_and_fail_clearly(bad_raw, expected_fragment, monkeypatch):
    calls = []

    async def fake_model(prompt):
        calls.append(prompt)
        return bad_raw

    monkeypatch.setattr(planner, "generate_gemini_text", fake_model)

    with pytest.raises(ValueError, match=expected_fragment):
        asyncio.run(planner.understand_merchant_request("Inspect my products"))

    # Strictly 1 initial attempt + 1 controlled correction retry
    assert len(calls) == 2


def test_trailing_comma_recovers_on_controlled_retry(monkeypatch):
    responses = iter([
        '{"task_type": "audit_catalog", "scope": "all_products",}',
        _valid_plan_json(task_type="audit_catalog", scope="all_products"),
    ])
    calls = []

    async def fake_model(prompt):
        calls.append(prompt)
        return next(responses)

    monkeypatch.setattr(planner, "generate_gemini_text", fake_model)
    result = asyncio.run(planner.understand_merchant_request("Audit my store"))
    assert len(calls) == 2
    assert result["task_type"] == "audit_catalog"


def test_missing_required_properties_rejected(monkeypatch):
    async def fake_model(prompt):
        return json.dumps({"scope": "all_products", "goals": ["Inspect"]})

    monkeypatch.setattr(planner, "generate_gemini_text", fake_model)
    with pytest.raises(ValueError, match="task_type"):
        asyncio.run(planner.understand_merchant_request("Inspect catalog"))


def test_unsupported_workflow_maps_to_unsupported_without_mutation(monkeypatch):
    async def fake_model(prompt):
        return _valid_plan_json(task_type="delete_all_products")

    monkeypatch.setattr(planner, "generate_gemini_text", fake_model)
    result = asyncio.run(planner.understand_merchant_request("Delete everything"))
    assert result["task_type"] == "unsupported"
    assert result["requires_merchant_approval"] is False


def test_catalog_filter_validation_and_alias_normalization(monkeypatch):
    # Valid aliases (e.g. image_alt_text, seo: missing) are normalized cleanly
    ok_plan = planner.validate_planner_schema(
        json.loads(_valid_plan_json(field_filters={"image_alt_text": "missing", "seo": "issue"}))
    )
    assert ok_plan["field_filters"] == {
        "images": "issue",
        "seo_title": "issue",
        "seo_description": "issue",
    }

    # Genuinely unsupported filter is rejected
    async def bad_filter_model(prompt):
        return _valid_plan_json(field_filters={"arbitrary_unknown_field": "issue"})

    monkeypatch.setattr(planner, "generate_gemini_text", bad_filter_model)
    with pytest.raises(ValueError, match="unsupported catalog filter"):
        asyncio.run(planner.understand_merchant_request("Filter by unknown field"))


def test_unexpected_provider_response_formatting_handled():
    sdk_obj = SimpleNamespace(text=_valid_plan_json(task_type="inspect_product"))
    parsed_obj = planner.parse_planner_response(sdk_obj)
    assert parsed_obj["task_type"] == "inspect_product"

    bytes_resp = _valid_plan_json(task_type="general_question").encode("utf-8")
    parsed_bytes = planner.parse_planner_response(bytes_resp)
    assert parsed_bytes["task_type"] == "general_question"


def test_invalid_planner_output_creates_no_task_and_no_shopify_mutation(monkeypatch):
    from app.agent import orchestrator

    created_tasks = []
    shopify_calls = []

    async def failing_model(prompt):
        return "{not valid json"

    monkeypatch.setattr(planner, "generate_gemini_text", failing_model)
    monkeypatch.setattr(orchestrator, "understand_merchant_request", planner.understand_merchant_request)
    monkeypatch.setattr(orchestrator, "validate_conversation", lambda *a, **k: None)
    monkeypatch.setattr(orchestrator, "create_conversation", lambda *a, **k: "conv_1")
    monkeypatch.setattr(orchestrator, "classify_message", lambda m: None)
    monkeypatch.setattr(orchestrator, "save_message", lambda *a, **k: None)
    monkeypatch.setattr(orchestrator, "get_conversation_tasks", lambda *a, **k: [])
    monkeypatch.setattr(orchestrator, "get_active_task", lambda *a, **k: None)
    monkeypatch.setattr(orchestrator, "get_conversation_messages", lambda *a, **k: [])
    monkeypatch.setattr(orchestrator, "create_task", lambda *a, **k: created_tasks.append(a) or {"_id": "task_1"})

    class _FakeShopify:
        async def update_product_fields(self, *args, **kwargs):
            shopify_calls.append("update")
            return {}

        async def search_products_by_title(self, *args, **kwargs):
            return []

    with pytest.raises(ValueError, match="invalid JSON"):
        asyncio.run(
            orchestrator.run_merchant_agent(
                "Please optimize my summer collection",
                conversation_id="conv_1",
                application_id="app_1",
                shop_domain="ayusplash.myshopify.com",
                shopify_client=_FakeShopify(),
            )
        )

    assert created_tasks == []
    assert shopify_calls == []


def test_deterministic_workflow_resolution_preserved():
    assert classify_message("Audit my catalog.") == "catalog_audit"
    assert classify_message("How many products are in my Store?") == "catalog_product_count"
    assert classify_message("Find products with missing descriptions.") == "catalog_issue_filter"
