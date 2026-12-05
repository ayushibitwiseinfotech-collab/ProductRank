
import json
import os
import urllib.request
import urllib.error

import pytest


API_URL = "http://127.0.0.1:8000/api/v1/agent/audit"


@pytest.fixture(scope="module")
def audit_result():
    """Run one authenticated, read-only catalog audit."""

    api_key = os.getenv("CATALOG_AUDIT_API_KEY")

    if not api_key:
        pytest.skip(
            "Optional live catalog audit integration test requires "
            "CATALOG_AUDIT_API_KEY."
        )

    request = urllib.request.Request(
        API_URL,
        data=json.dumps({}).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "X-API-Key": api_key,
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            assert response.status == 200
            return json.loads(response.read().decode("utf-8"))

    except urllib.error.HTTPError as error:
        pytest.fail(
            f"Catalog audit API returned HTTP {error.code}: "
            f"{error.read().decode('utf-8', errors='replace')}"
        )

    except urllib.error.URLError as error:
        pytest.fail(f"Could not connect to backend: {error}")

    except TimeoutError:
        pytest.fail("Catalog audit timed out after 300 seconds.")
        
def test_audit_returns_valid_response(audit_result):
    assert isinstance(audit_result, dict)
    print("\nAudit API returned a valid JSON object.")


def test_audit_scanned_products(audit_result):
    results = audit_result.get("results")

    assert isinstance(results, list), "Missing or invalid results list."

    scanned_count = audit_result.get("scanned_count")

    assert isinstance(scanned_count, int)
    assert scanned_count == len(results)

    assert scanned_count > 0

    print(f"\nProducts scanned: {scanned_count}")


def test_audit_pagination_completed(audit_result):
    assert audit_result.get("pagination_complete") is True
    assert audit_result.get("scan_complete") is True

    assert audit_result.get("scan_status") == "complete"

    assert audit_result.get("scan_error") is None

    print("\nCatalog pagination completed successfully.")


def test_audit_product_records(audit_result):
    results = audit_result["results"]

    for product in results:
        assert product.get("product_id"), (
            "Product record is missing Shopify product ID."
        )

        assert product.get("title"), (
            "Product record is missing title."
        )

        assert isinstance(product.get("issue_count"), int)
        assert product["issue_count"] >= 0

        assert isinstance(product.get("readiness_score"), (int, float))

    print(f"\nValidated {len(results)} product records.")


def test_audit_counts_are_consistent(audit_result):
    results = audit_result["results"]

    total_products = audit_result.get("total_products")
    ready_products = audit_result.get("ready_products")
    products_with_issues = audit_result.get("products_with_issues")
    total_issues = audit_result.get("total_issues")

    assert isinstance(total_products, int)
    assert isinstance(ready_products, int)
    assert isinstance(products_with_issues, int)
    assert isinstance(total_issues, int)

    assert total_products == len(results)

    assert ready_products + products_with_issues == total_products

    calculated_issues = sum(
        product["issue_count"] for product in results
    )

    assert calculated_issues == total_issues

    print(f"\nTotal products: {total_products}")
    print(f"Ready products: {ready_products}")
    print(f"Products with issues: {products_with_issues}")
    print(f"Total issues: {total_issues}")


if __name__ == "__main__":
    raise SystemExit(
        pytest.main([__file__, "-v", "-s"])
    )
#python -m pytest tests/test_05_catalog_audit.py -v -s