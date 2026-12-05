import pytest
from unittest.mock import AsyncMock

from app.agent.workflows.task_execution import (
    _format_product_inspection_message,
    execute_planned_task,
)


def test_inspection_message_excludes_shopify_id_and_gid():
    product_details = {
        "id": "gid://shopify/Product/15404499337451",
        "title": "Traditional Spiced Masala Chaas 350ml",
        "featuredImage": {
            "url": "https://cdn.shopify.com/s/files/1/chaas.jpg",
            "altText": "",
        },
        "images": {
            "nodes": [
                {
                    "id": "gid://shopify/ProductImage/1",
                    "url": "https://cdn.shopify.com/s/files/1/chaas.jpg",
                    "altText": "",
                }
            ]
        },
        "seo": {"title": "", "description": ""},
        "tags": [],
        "productType": "Beverage",
    }
    readiness = {
        "product_id": "gid://shopify/Product/15404499337451",
        "title": "Traditional Spiced Masala Chaas 350ml",
        "readiness_score": 47,
        "has_description": True,
        "description_status": "weak",
        "description_word_count": 13,
        "has_images": True,
        "images_count": 1,
    }

    msg, missing, weak, recs = _format_product_inspection_message(product_details, readiness)
    assert "15404499337451" not in msg
    assert "gid://shopify/Product" not in msg
    assert "Shopify ID" not in msg
    assert "GID:" not in msg
    assert "Readiness Score" in msg
    assert "47%" in msg
    assert "SEO title is missing." in missing
    assert any("alt text" in w.lower() for w in weak)


@pytest.mark.asyncio
async def test_execute_inspect_product_preserves_internal_ids_and_extracts_image():
    gid = "gid://shopify/Product/15404499337451"
    img_url = "https://cdn.shopify.com/s/files/1/chaas.jpg"

    product_report = {
        "readiness": {
            "product_id": gid,
            "title": "Traditional Spiced Masala Chaas 350ml",
            "readiness_score": 47,
            "issue_count": 3,
            "is_ready": False,
            "has_description": True,
            "description_status": "weak",
            "description_word_count": 13,
            "has_images": True,
            "images_count": 1,
            "issues": [],
            "fields": [],
        },
        "product": {
            "id": gid,
            "title": "Traditional Spiced Masala Chaas 350ml",
            "featuredImage": {"url": img_url, "altText": ""},
            "images": {"nodes": [{"url": img_url, "altText": ""}]},
            "seo": {"title": "", "description": ""},
            "tags": [],
            "productType": "Beverage",
        },
    }

    res = await execute_planned_task(
        message="Inspect Traditional Spiced Masala Chaas 350ml",
        conversation_id="conv-1",
        plan={"task_type": "inspect_product", "product_id": gid},
        task_id="task-1",
        update_task_fn=lambda *a, **k: None,
        audit_catalog_tool_fn=AsyncMock(),
        prioritize_description_products_fn=lambda x: x,
        extract_product_limit_fn=lambda *a, **k: 10,
        inspect_product_tool_fn=AsyncMock(return_value=product_report),
        get_suggestions_tool_fn=AsyncMock(),
        save_message_fn=lambda *a, **k: None,
    )

    result = res["result"]
    # Internal IDs preserved
    assert result["product_id"] == gid
    assert result["current_product_id"] == gid
    # Image extracted even when altText is empty
    assert result["image_url"] == img_url
    assert result["image_alt_text"] == ""
    # Merchant-facing message does NOT expose IDs
    assert "15404499337451" not in result["message"]
    assert "gid://shopify/Product" not in result["message"]


@pytest.mark.asyncio
async def test_execute_inspect_product_without_image_returns_none_image_url():
    gid = "gid://shopify/Product/999"
    product_report = {
        "readiness": {
            "product_id": gid,
            "title": "No Image Product",
            "readiness_score": 20,
            "issue_count": 1,
            "is_ready": False,
            "has_images": False,
            "images_count": 0,
            "issues": [],
            "fields": [],
        },
        "product": {
            "id": gid,
            "title": "No Image Product",
            "featuredImage": None,
            "images": {"nodes": []},
            "seo": {"title": "", "description": ""},
            "tags": [],
        },
    }

    res = await execute_planned_task(
        message="Inspect No Image Product",
        conversation_id="conv-1",
        plan={"task_type": "inspect_product", "product_id": gid},
        task_id="task-2",
        update_task_fn=lambda *a, **k: None,
        audit_catalog_tool_fn=AsyncMock(),
        prioritize_description_products_fn=lambda x: x,
        extract_product_limit_fn=lambda *a, **k: 10,
        inspect_product_tool_fn=AsyncMock(return_value=product_report),
        get_suggestions_tool_fn=AsyncMock(),
        save_message_fn=lambda *a, **k: None,
    )

    assert res["result"]["image_url"] is None
