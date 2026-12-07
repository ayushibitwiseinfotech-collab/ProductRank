"""
Shopify catalog scanner module.

Responsibilities:
- Product field GraphQL fragment definitions.
- Catalog pagination and cursor handling.
- Bounded product batch queries for audits.
- Full catalog scanning with progress tracking and callbacks.
- Exact product count validation and mismatch reporting.
"""

from __future__ import annotations

import inspect
import logging
from typing import Any, Callable

import httpx

from app.core.config import settings
from app.shopify.product_search import classify_shopify_search_error

logger = logging.getLogger(__name__)

PRODUCT_FIELDS = """
    id
    title
    handle
    descriptionHtml
    vendor
    productType
    status
    tags

    options {
        id
        name
        values
    }

    category {
        id
        fullName
    }

    seo {
        title
        description
    }

    featuredImage {
        url
        altText
    }

    images(first: 50) {
        pageInfo {
            hasNextPage
            endCursor
        }
        nodes {
            id
            url
            altText
        }
    }

    media(first: 50) {
        pageInfo {
            hasNextPage
            endCursor
        }
        nodes {
            id
            alt
            mediaContentType
            status
            ... on MediaImage {
                image {
                    url
                    altText
                }
            }
        }
    }

    metafields(first: 50) {
        nodes {
            id
            namespace
            key
            value
            type
        }
    }

    variants(first: 50) {
        pageInfo {
            hasNextPage
            endCursor
        }
        nodes {
            id
            title
            sku
            barcode
            price
            compareAtPrice
            availableForSale
            inventoryQuantity
            selectedOptions {
                name
                value
            }
            media(first: 10) {
                nodes {
                    id
                }
            }

            inventoryItem {
                tracked
                requiresShipping

                measurement {
                    weight {
                        value
                        unit
                    }
                }
            }
        }
    }

    priceRangeV2 {
        minVariantPrice {
            amount
            currencyCode
        }
        maxVariantPrice {
            amount
            currencyCode
        }
    }
"""


class ShopifyProductScanError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        products: list[dict],
        scan_metadata: dict,
    ):
        super().__init__(message)
        self.products = products
        self.scan_metadata = scan_metadata


async def get_product_count(graphql_fn: Callable[..., Any]) -> dict[str, Any]:
    """Retrieve total product count and count precision from Shopify."""
    query = """
    query GetProductCount {
        productsCount(limit: null) {
            count
            precision
        }
    }
    """
    data = await graphql_fn(query)
    count_result = data.get("productsCount")
    if not isinstance(count_result, dict):
        raise RuntimeError("Shopify returned no product count.")
    return {
        "count": int(count_result["count"]),
        "precision": str(count_result.get("precision") or "UNKNOWN"),
    }


async def get_products(
    graphql_fn: Callable[..., Any],
    limit: int = 50,
    max_audit_limit: int | None = None,
) -> list[dict]:
    """
    Fetch a bounded batch of products for auditing with cursor-based pagination.
    """
    effective_max = max_audit_limit if max_audit_limit is not None else settings.MAX_PRODUCTS_PER_AUDIT
    maximum = max(
        1,
        min(limit, effective_max),
    )

    query = """
    query GetProducts($first: Int!, $after: String) {
        products(first: $first, after: $after) {
            pageInfo {
                hasNextPage
                endCursor
            }

            nodes {
                """ + PRODUCT_FIELDS + """
            }
        }
    }
    """

    products = []
    cursor = None

    while len(products) < maximum:
        batch_size = min(25, maximum - len(products))

        data = await graphql_fn(
            query,
            {
                "first": batch_size,
                "after": cursor,
            },
        )

        connection = data["products"]
        nodes = connection["nodes"]

        products.extend(nodes)

        page_info = connection["pageInfo"]

        if not page_info["hasNextPage"] or not nodes:
            break

        cursor = page_info["endCursor"]

    return products


async def scan_all_products(
    graphql_fn: Callable[..., Any],
    shop_domain: str,
    progress_callback: Callable[[dict[str, Any]], Any] | None = None,
) -> dict[str, Any]:
    """Fetch every product page and report whether the scan is complete."""
    total_count = None
    total_count_precision = "UNKNOWN"
    scan_warnings = []
    try:
        count_result = await get_product_count(graphql_fn)
    except (httpx.HTTPError, RuntimeError, TypeError, ValueError, KeyError):
        logger.warning(
            "Shopify product count is unavailable; scanning pages to completion",
            extra={
                "search_function": "scan_all_products",
                "shop_domain": shop_domain,
                "total_count": None,
                "pagination_complete": False,
            },
            exc_info=True,
        )
        scan_warnings.append(
            "Shopify total product count was unavailable; completion will be based on pagination."
        )
    else:
        total_count = count_result["count"]
        total_count_precision = count_result["precision"]

    query = """
    query ScanAllProducts($first: Int!, $after: String) {
        products(first: $first, after: $after) {
            pageInfo {
                hasNextPage
                endCursor
            }
            nodes {
                """ + PRODUCT_FIELDS + """
            }
        }
    }
    """
    products_by_id = {}
    cursor = None
    seen_cursors = set()
    pages_fetched = 0

    def progress_snapshot(*, pagination_complete, scan_complete=False):
        scanned_count = len(products_by_id)
        progress_percent = None
        if total_count is not None:
            progress_percent = (
                100
                if total_count == 0
                else round(min(100, scanned_count * 100 / total_count), 1)
            )
        return {
            "scanned_count": scanned_count,
            "total_count": total_count,
            "total_count_precision": total_count_precision,
            "pages_fetched": pages_fetched,
            "progress_percent": progress_percent,
            "pagination_complete": pagination_complete,
            "scan_complete": scan_complete,
        }

    def incomplete_scan(message: str, error_type: str):
        metadata = progress_snapshot(pagination_complete=False)
        metadata.update({
            "scan_complete": False,
            "scan_error_type": error_type,
            "scan_warnings": list(scan_warnings),
        })
        logger.error(
            "Shopify catalog scan did not complete",
            extra={
                "search_function": "scan_all_products",
                "shop_domain": shop_domain,
                **metadata,
            },
        )
        return ShopifyProductScanError(
            message,
            products=list(products_by_id.values()),
            scan_metadata=metadata,
        )

    while True:
        data = None
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                data = await graphql_fn(
                    query,
                    {
                        "first": 10,
                        "after": cursor,
                    },
                )
                last_exc = None
                break
            except httpx.HTTPError as exc:
                last_exc = exc
                if attempt < 2:
                    import asyncio
                    await asyncio.sleep(0.5 * (attempt + 1))
                    continue
                raise incomplete_scan(
                    "Shopify could not finish fetching the product catalog.",
                    "network",
                ) from exc
            except RuntimeError as exc:
                last_exc = exc
                err_kind = classify_shopify_search_error(str(exc))
                if err_kind == "throttled" and attempt < 2:
                    import asyncio
                    await asyncio.sleep(1.0 * (attempt + 1))
                    continue
                raise incomplete_scan(
                    "Shopify could not finish fetching the product catalog.",
                    err_kind,
                ) from exc

        connection = data.get("products") if isinstance(data, dict) else None
        if not isinstance(connection, dict):
            raise incomplete_scan(
                "Shopify returned malformed product scan data.",
                "graphql",
            )
        nodes = connection.get("nodes")
        page_info = connection.get("pageInfo")
        if not isinstance(nodes, list) or not isinstance(page_info, dict):
            raise incomplete_scan(
                "Shopify returned malformed product scan pagination data.",
                "pagination",
            )
        for product in nodes:
            if not isinstance(product, dict) or not product.get("id"):
                raise incomplete_scan(
                    "Shopify returned a product without a valid ID.",
                    "graphql",
                )
            products_by_id.setdefault(str(product["id"]), product)

        pages_fetched += 1
        has_next_page = page_info.get("hasNextPage")
        if not isinstance(has_next_page, bool):
            raise incomplete_scan(
                "Shopify returned an invalid product pagination state.",
                "pagination",
            )

        logger.info(
            "Shopify catalog scan progress",
            extra={
                "search_function": "scan_all_products",
                "shop_domain": shop_domain,
                **progress_snapshot(
                    pagination_complete=not has_next_page,
                ),
            },
        )
        if progress_callback:
            progress = progress_snapshot(
                pagination_complete=not has_next_page,
            )
            callback_result = progress_callback(progress)
            if inspect.isawaitable(callback_result):
                await callback_result

        if not has_next_page:
            break

        next_cursor = page_info.get("endCursor")
        if (
            not nodes
            or not isinstance(next_cursor, str)
            or not next_cursor
            or next_cursor == cursor
            or next_cursor in seen_cursors
        ):
            raise incomplete_scan(
                "Shopify product scan pagination did not advance.",
                "pagination",
            )
        seen_cursors.add(next_cursor)
        cursor = next_cursor

    products = list(products_by_id.values())
    for product in products:
        v_conn = product.get("variants")
        if isinstance(v_conn, dict) and isinstance(v_conn.get("pageInfo"), dict) and v_conn["pageInfo"].get("hasNextPage"):
            v_nodes = list(v_conn.get("nodes") or [])
            v_cursor = v_conn["pageInfo"].get("endCursor")
            v_seen: set[str] = set()
            while v_cursor and v_cursor not in v_seen:
                v_seen.add(v_cursor)
                v_query = """
                query ProductVariantsPage($id: ID!, $after: String) {
                    product(id: $id) {
                        variants(first: 50, after: $after) {
                            pageInfo {
                                hasNextPage
                                endCursor
                            }
                            nodes {
                                id
                                title
                                sku
                                barcode
                                price
                                compareAtPrice
                                availableForSale
                                inventoryQuantity
                                selectedOptions {
                                    name
                                    value
                                }
                                media(first: 10) {
                                    nodes {
                                        id
                                    }
                                }
                                inventoryItem {
                                    tracked
                                    requiresShipping
                                    measurement {
                                        weight {
                                            value
                                            unit
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
                """
                v_data = await graphql_fn(v_query, {"id": product["id"], "after": v_cursor})
                next_v = ((v_data or {}).get("product") or {}).get("variants") or {}
                v_nodes.extend(next_v.get("nodes") or [])
                next_pi = next_v.get("pageInfo") or {}
                if not next_pi.get("hasNextPage"):
                    break
                v_cursor = next_pi.get("endCursor")
            v_conn["nodes"] = v_nodes
            v_conn["pageInfo"] = {"hasNextPage": False, "endCursor": v_cursor}
    scan_complete = True
    scan_error = None
    if (
        total_count is not None
        and total_count_precision.casefold() == "exact"
        and len(products) != total_count
    ):
        scan_complete = False
        scan_error = (
            "The Shopify product count changed or did not match the scanned IDs."
        )
        scan_warnings.append(scan_error)

    metadata = progress_snapshot(
        pagination_complete=True,
        scan_complete=scan_complete,
    )
    metadata.update({
        "scan_error": scan_error,
        "scan_error_type": "count_mismatch" if scan_error else None,
        "scan_warnings": scan_warnings,
    })
    logger.info(
        "Shopify catalog scan completed",
        extra={
            "search_function": "scan_all_products",
            "shop_domain": shop_domain,
            **metadata,
        },
    )
    if progress_callback:
        callback_result = progress_callback(metadata)
        if inspect.isawaitable(callback_result):
            await callback_result
    return {
        "products": products,
        "scan_metadata": metadata,
    }
