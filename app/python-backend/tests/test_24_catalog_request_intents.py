import asyncio
from types import SimpleNamespace

from app.agent.catalog_service import run_product_audit
from app.agent.catalog.issue_report import build_issue_report
from app.agent.intent_router import classify_message, normalize_message
from app.agent.workflows import merchant_request
from app.core.config import settings


class FakeAuditCollection:
    def insert_one(self, document):
        self.document = document
        return SimpleNamespace(inserted_id="audit-record")


class FakeShopifyClient:
    shop_domain = "greenroot-vaezy4pd.myshopify.com"

    async def scan_all_products(self, progress_callback=None):
        return {
            "products": [{"id": "gid://shopify/Product/1", "title": "Ficus"}],
            "scan_metadata": {
                "scanned_count": 1,
                "total_count": 1,
                "total_count_precision": "EXACT",
                "pages_fetched": 1,
                "progress_percent": 100,
                "pagination_complete": True,
                "scan_complete": True,
                "scan_error": None,
                "scan_error_type": None,
                "scan_warnings": [],
            },
        }


def test_catalog_audit_scans_products_and_persists_scoped_report():
    collection = FakeAuditCollection()

    result = asyncio.run(run_product_audit(
        FakeShopifyClient(),
        collection,
        settings,
        application_id="test-application",
    ))

    assert result["scanned_count"] == 1
    assert result["scan_complete"] is True
    assert result["audit_id"] == "audit-record"
    assert collection.document["store"] == "greenroot-vaezy4pd.myshopify.com"
    assert collection.document["application_id"] == "test-application"


def _report(results):
    return {
        "results": results,
        "scanned_count": len(results),
        "total_count": len(results),
        "total_count_precision": "EXACT",
        "pages_fetched": 1,
        "progress_percent": 100,
        "pagination_complete": True,
        "scan_complete": True,
        "scan_error": None,
        "scan_warnings": [],
    }


def test_catalog_product_count_reports_full_scan_total():
    report = _report([
        {"product_id": "1", "title": "Product one", "issues": [], "fields": []},
        {"product_id": "2", "title": "Product two", "issues": [], "fields": []},
    ])

    result = build_issue_report(
        report,
        "catalog_product_count",
        "How many products are in my Store?",
    )

    assert result["product_count"] == 2
    assert result["scan_complete"] is True
    assert "contains 2 products" in result["message"]
    assert "audit_results" not in result


def test_poor_seo_request_only_returns_seo_issues():
    report = _report([
        {
            "product_id": "1",
            "title": "SEO issue",
            "issues": [{"field": "seo_title", "message": "Missing SEO title"}],
            "fields": [],
        },
        {
            "product_id": "2",
            "title": "Description issue",
            "issues": [{"field": "description", "message": "Missing description"}],
            "fields": [],
        },
    ])

    result = build_issue_report(
        report,
        "catalog_issue_filter",
        "Show products with poor SEO.",
    )

    assert result["issue_filter"] == "seo"
    assert [product["title"] for product in result["audit_results"]] == [
        "SEO issue"
    ]


def test_low_readiness_description_request_builds_approval_gated_catalog_plan(monkeypatch):
    executed = {}

    async def execute_planned_task(message, conversation_id, plan, task_id, **kwargs):
        executed["plan"] = plan
        return {"status": "awaiting_research_permission", "plan": plan}

    async def search_products_by_name(*args, **kwargs):
        raise AssertionError("Catalog-wide improvement must not search a product title.")

    monkeypatch.setattr(
        merchant_request,
        "execute_planned_task",
        execute_planned_task,
    )

    async def no_op_async(*args, **kwargs):
        return {}

    async def run_request():
        return await merchant_request.run_merchant_request(
            "Improve descriptions for products with low readiness scores.",
            validate_conversation_fn=lambda *args, **kwargs: None,
            classify_message_fn=classify_message,
            save_message_fn=lambda *args, **kwargs: None,
            create_conversation_fn=lambda *args, **kwargs: "conversation",
            extract_product_limit_fn=lambda message, default=5, maximum=20: default,
            answer_catalog_suggestions_fn=no_op_async,
            is_selected_products_proposal_request_fn=lambda message: False,
            get_latest_task_fn=lambda *args, **kwargs: None,
            get_conversation_tasks_fn=lambda *args, **kwargs: [],
            get_proposal_status_fn=no_op_async,
            get_proposal_details_fn=no_op_async,
            selected_candidates_from_suggestion_task_fn=lambda *args, **kwargs: [],
            start_selected_products_proposal_workflow_fn=no_op_async,
            get_active_task_fn=lambda *args, **kwargs: None,
            task_result_fn=lambda task: task.get("result") or {},
            handle_active_task_fn=no_op_async,
            get_conversation_messages_fn=lambda *args, **kwargs: [],
            understand_merchant_request_fn=no_op_async,
            normalize_message_fn=normalize_message,
            create_task_fn=lambda message, plan, **kwargs: "task",
            supersede_stale_research_task_fn=lambda *args, **kwargs: None,
            update_task_fn=lambda *args, **kwargs: None,
            audit_catalog_tool_fn=no_op_async,
            prioritize_description_products_fn=lambda results: [],
            inspect_product_tool_fn=no_op_async,
            get_suggestions_tool_fn=no_op_async,
            search_products_by_name_fn=search_products_by_name,
            transition_task_fn=lambda *args, **kwargs: None,
            create_shopify_facts_proposal_fn=no_op_async,
        )

    result = asyncio.run(run_request())
    plan = executed["plan"]

    assert result["status"] == "awaiting_research_permission"
    assert plan["task_type"] == "improve_catalog"
    assert plan["scope"] == "all_products"
    assert plan["requires_research"] is True
    assert plan["requires_merchant_approval"] is True
    assert plan["target_fields"] == ["descriptionHtml"]
