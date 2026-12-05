"""
Shopify product search module.

Responsibilities:
- Product title search query strategies.
- Unicode normalization and tokenization.
- Multi-status catalog searching (active, draft, archived, unlisted).
- Pagination and cursor advancement across search results.
- Unlisted product status fallback and graceful degradation.
- Search error classification and diagnostics reporting.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from typing import Any, Callable

import httpx

logger = logging.getLogger(__name__)


class ShopifyProductSearchError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        error_type: str,
        graphql_errors: bool = False,
    ):
        super().__init__(message)
        self.error_type = error_type
        self.graphql_errors = graphql_errors


class ShopifyProductSearchResults(list):
    def __init__(self, products: list[dict], diagnostics: dict):
        super().__init__(products)
        self.diagnostics = diagnostics


def classify_shopify_search_error(message: str, error_codes=()) -> str:
    normalized = str(message or "").casefold()
    normalized_codes = {
        str(code or "").casefold()
        for code in error_codes
    }
    if (
        "authentication failed" in normalized
        or "authentication service" in normalized
        or "http 401" in normalized
    ):
        return "authentication"
    if normalized_codes.intersection({"access_denied", "missing_scopes"}):
        return "permissions"
    if "http 403" in normalized:
        return "permissions"
    if "graphql errors" in normalized:
        return "graphql"
    if "pagination" in normalized:
        return "pagination"
    return "api"


def extract_search_terms(title: str) -> list[str]:
    """Normalize unicode characters and extract alphanumeric search tokens."""
    normalized_title = unicodedata.normalize("NFKD", str(title or "").strip())
    normalized_title = "".join(
        character
        for character in normalized_title
        if not unicodedata.combining(character)
    )
    return list(dict.fromkeys(
        re.findall(r"[a-z0-9]+", normalized_title.casefold())
    ))


def build_title_query(terms: list[str]) -> str:
    """Build Shopify title search query prefix terms."""
    return " AND ".join(f"title:{term}*" for term in terms)


async def search_products_by_title(
    graphql_fn: Callable[..., Any],
    shop_domain: str,
    title: str,
) -> ShopifyProductSearchResults:
    """
    Search all Shopify title matches, following every GraphQL page across product statuses.
    """
    title = str(title or "").strip()
    if not title:
        return ShopifyProductSearchResults([], {
            "title_query": "",
            "graphql_search_queries": [],
            "status_scope": [],
            "products_retrieved": 0,
            "pages_fetched": 0,
            "graphql_errors": [],
            "graphql_warnings": [],
            "pagination_complete": True,
        })

    title_terms = extract_search_terms(title)
    if not title_terms:
        return ShopifyProductSearchResults([], {
            "title_query": "",
            "graphql_search_queries": [],
            "status_scope": [],
            "products_retrieved": 0,
            "pages_fetched": 0,
            "graphql_errors": [],
            "graphql_warnings": [],
            "pagination_complete": True,
        })

    title_query = build_title_query(title_terms)
    query = """
    query SearchProductsByTitle($first: Int!, $after: String, $query: String!) {
        products(first: $first, after: $after, query: $query) {
            pageInfo {
                hasNextPage
                endCursor
            }
            nodes {
                id
                title
            }
        }
    }
    """
    products_by_id: dict[str, dict] = {}
    pages_retrieved = 0
    graphql_errors: list[str] = []
    graphql_warnings: list[str] = []
    status_scope: list[dict] = []
    statuses = ("active", "draft", "archived", "unlisted")

    logger.info(
        "Starting Shopify product title search",
        extra={
            "search_function": "search_products_by_title",
            "shop_domain": shop_domain,
            "title_query": title_query,
            "status_scope": list(statuses),
        },
    )

    for status in statuses:
        search_query = f"{title_query} AND status:{status}"
        cursor = None
        seen_cursors = set()
        status_pages = 0
        status_supported = True

        while True:
            try:
                response = await graphql_fn(
                    query,
                    {
                        "first": 100,
                        "after": cursor,
                        "query": search_query,
                    },
                    include_response=True,
                )
            except httpx.HTTPError as exc:
                logger.exception(
                    "Shopify product title search could not reach Shopify",
                    extra={
                        "search_function": "search_products_by_title",
                        "shop_domain": shop_domain,
                        "graphql_search_query": search_query,
                        "product_status_scope": status,
                        "pages_fetched": pages_retrieved,
                        "pagination_complete": False,
                    },
                )
                raise ShopifyProductSearchError(
                    "Shopify product search failed because the Shopify API could not be reached.",
                    error_type="network",
                ) from exc
            except RuntimeError as exc:
                error_type = classify_shopify_search_error(str(exc))
                logger.error(
                    "Shopify product title search request failed",
                    extra={
                        "search_function": "search_products_by_title",
                        "shop_domain": shop_domain,
                        "graphql_search_query": search_query,
                        "product_status_scope": status,
                        "pages_fetched": pages_retrieved,
                        "error_type": error_type,
                        "graphql_errors": error_type == "graphql",
                        "pagination_complete": False,
                    },
                )
                raise ShopifyProductSearchError(
                    (
                        "Shopify product search failed because the app is not authorized to search products."
                        if error_type == "permissions"
                        else "Shopify authentication failed during product search."
                        if error_type == "authentication"
                        else "Shopify returned GraphQL errors during product search."
                        if error_type == "graphql"
                        else "Shopify product search failed because the Shopify API returned an error."
                    ),
                    error_type=error_type,
                    graphql_errors=error_type == "graphql",
                ) from exc

            errors = response.get("errors") or []
            error_codes = [
                (item.get("extensions") or {}).get("code")
                for item in errors
                if isinstance(item, dict)
            ]
            error_messages = [
                str(item.get("message") or "")
                for item in errors
                if isinstance(item, dict)
            ]
            error_type = classify_shopify_search_error(
                " ".join(error_messages),
                error_codes,
            )
            if errors:
                graphql_errors.extend(error_codes or ["graphql_error"])
                unsupported_unlisted_filter = (
                    status == "unlisted"
                    and "unlisted" in " ".join(error_messages).casefold()
                    and any(
                        word in " ".join(error_messages).casefold()
                        for word in ("invalid", "unknown", "unsupported", "not supported")
                    )
                )
                if unsupported_unlisted_filter:
                    status_supported = False
                    graphql_warnings.append(
                        "The unlisted product status filter is unsupported by this store/API."
                    )
                    logger.warning(
                        "Shopify does not support the unlisted product status filter",
                        extra={
                            "search_function": "search_products_by_title",
                            "shop_domain": shop_domain,
                            "graphql_search_query": search_query,
                            "product_status_scope": status,
                            "graphql_error_codes": error_codes,
                            "pagination_complete": True,
                        },
                    )
                    break
                logger.error(
                    "Shopify returned GraphQL errors during product title search",
                    extra={
                        "search_function": "search_products_by_title",
                        "shop_domain": shop_domain,
                        "graphql_search_query": search_query,
                        "product_status_scope": status,
                        "graphql_error_codes": error_codes,
                        "error_type": error_type,
                        "pages_fetched": pages_retrieved,
                        "pagination_complete": False,
                    },
                )
                raise ShopifyProductSearchError(
                    (
                        "Shopify product search is missing required product permissions."
                        if error_type == "permissions"
                        else "Shopify returned GraphQL errors during product search."
                    ),
                    error_type=error_type,
                    graphql_errors=True,
                )

            extensions = response.get("extensions") or {}
            warnings = list(extensions.get("warnings") or [])
            for search_diagnostic in extensions.get("search") or []:
                if isinstance(search_diagnostic, dict):
                    warnings.extend(search_diagnostic.get("warnings") or [])
            if warnings:
                warning_text = " ".join(str(item) for item in warnings)
                graphql_warnings.extend(str(item) for item in warnings)
                unsupported_unlisted_filter = (
                    status == "unlisted"
                    and "unlisted" in warning_text.casefold()
                    and any(
                        word in warning_text.casefold()
                        for word in ("invalid", "unknown", "unsupported", "not supported")
                    )
                )
                if unsupported_unlisted_filter:
                    status_supported = False
                    logger.warning(
                        "Shopify warned that unlisted products are not searchable",
                        extra={
                            "search_function": "search_products_by_title",
                            "shop_domain": shop_domain,
                            "graphql_search_query": search_query,
                            "product_status_scope": status,
                            "graphql_warnings": warnings,
                            "pagination_complete": True,
                        },
                    )
                    break
                logger.warning(
                    "Shopify product title search returned search warnings",
                    extra={
                        "search_function": "search_products_by_title",
                        "shop_domain": shop_domain,
                        "graphql_search_query": search_query,
                        "product_status_scope": status,
                        "graphql_warnings": warnings,
                    },
                )

            data = response.get("data")
            connection = data.get("products") if isinstance(data, dict) else None
            if not isinstance(connection, dict):
                logger.error(
                    "Shopify product title search returned no product connection",
                    extra={
                        "search_function": "search_products_by_title",
                        "shop_domain": shop_domain,
                        "graphql_search_query": search_query,
                        "product_status_scope": status,
                        "pages_fetched": pages_retrieved,
                        "graphql_errors": [],
                        "pagination_complete": False,
                    },
                )
                raise ShopifyProductSearchError(
                    "Shopify returned no product search data.",
                    error_type="graphql",
                )
            nodes = connection.get("nodes")
            page_info = connection.get("pageInfo")
            if not isinstance(nodes, list) or not isinstance(page_info, dict):
                logger.error(
                    "Shopify product title search returned malformed pagination data",
                    extra={
                        "search_function": "search_products_by_title",
                        "shop_domain": shop_domain,
                        "graphql_search_query": search_query,
                        "product_status_scope": status,
                        "pages_fetched": pages_retrieved,
                        "graphql_errors": [],
                        "pagination_complete": False,
                    },
                )
                raise ShopifyProductSearchError(
                    "Shopify returned malformed product search pagination data.",
                    error_type="graphql",
                )
            for product in nodes:
                if isinstance(product, dict) and product.get("id"):
                    products_by_id.setdefault(str(product["id"]), product)
            pages_retrieved += 1
            status_pages += 1
            has_next_page = page_info.get("hasNextPage")
            if not isinstance(has_next_page, bool):
                logger.error(
                    "Shopify product title search returned invalid page state",
                    extra={
                        "search_function": "search_products_by_title",
                        "shop_domain": shop_domain,
                        "graphql_search_query": search_query,
                        "product_status_scope": status,
                        "pages_fetched": pages_retrieved,
                        "graphql_errors": [],
                        "pagination_complete": False,
                    },
                )
                raise ShopifyProductSearchError(
                    "Shopify returned malformed product search pagination data.",
                    error_type="pagination",
                )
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
                logger.error(
                    "Shopify product title search pagination did not advance",
                    extra={
                        "search_function": "search_products_by_title",
                        "shop_domain": shop_domain,
                        "graphql_search_query": search_query,
                        "product_status_scope": status,
                        "pages_fetched": pages_retrieved,
                        "products_retrieved": len(products_by_id),
                        "pagination_complete": False,
                    },
                )
                raise ShopifyProductSearchError(
                    "Shopify product search pagination did not complete.",
                    error_type="pagination",
                )
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        status_scope.append({
            "status": status,
            "pages_fetched": status_pages,
            "supported": status_supported,
        })

    products = list(products_by_id.values())
    diagnostics = {
        "title_query": title_query,
        "graphql_search_queries": [
            f"{title_query} AND status:{status}"
            for status in statuses
        ],
        "status_scope": status_scope,
        "products_retrieved": len(products),
        "pages_fetched": pages_retrieved,
        "graphql_errors": graphql_errors,
        "graphql_warnings": graphql_warnings,
        "pagination_complete": True,
    }
    logger.info(
        "Shopify product title search completed",
        extra={
            "search_function": "search_products_by_title",
            "shop_domain": shop_domain,
            "graphql_search_query": title_query,
            "product_status_scope": status_scope,
            "products_retrieved": len(products),
            "pages_fetched": pages_retrieved,
            "graphql_errors": graphql_errors,
            "graphql_warnings": graphql_warnings,
            "pagination_complete": True,
        },
    )
    return ShopifyProductSearchResults(products, diagnostics)
