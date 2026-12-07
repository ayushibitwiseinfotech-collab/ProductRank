"""
Main Shopify GraphQL client interface.

Responsibilities:
- Main ShopifyClient class coordinating store authentication and GraphQL communications.
- HTTP POST request transport with 45-second timeout and automatic 401 token invalidation/renewal.
- Single-store and multi-tenant authentication injection.
- Delegation of product searches, catalog scanning, and mutations to dedicated modules.
- Preservation of existing public API contracts and exception exports.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from app.core.config import settings
from app.shopify.auth import MerchantTokenAuthProvider, ShopifyAuthManager
from app.shopify.catalog_scanner import (
    PRODUCT_FIELDS,
    ShopifyProductScanError,
    get_product_count as _get_product_count,
    get_products as _get_products,
    scan_all_products as _scan_all_products,
)
from app.shopify.mutations import (
    APPROVABLE_PRODUCT_FIELDS,
    ShopifyMutationError,
    create_product_media as _create_product_media,
    delete_product_media as _delete_product_media,
    reorder_product_media as _reorder_product_media,
    normalize_collection_id as _normalize_collection_id,
    normalize_product_id as _normalize_product_id,
    update_collection_fields as _update_collection_fields,
    update_product_description as _update_product_description,
    update_product_fields as _update_product_fields,
    update_product_media_alt as _update_product_media_alt,
    update_product_variant_prices as _update_product_variant_prices,
    update_product_variant_quality as _update_product_variant_quality,
    create_product as _create_product,
    create_product_variants as _create_product_variants,
)
from app.shopify.product_search import (
    ShopifyProductSearchError,
    ShopifyProductSearchResults,
    classify_shopify_search_error,
    search_products_by_title as _search_products_by_title,
)

logger = logging.getLogger(__name__)

__all__ = [
    "ShopifyClient",
    "ShopifyMutationError",
    "ShopifyProductSearchError",
    "ShopifyProductSearchResults",
    "ShopifyProductScanError",
    "classify_shopify_search_error",
    "APPROVABLE_PRODUCT_FIELDS",
]


class ShopifyClient:
    def __init__(
        self,
        shop_domain: str,
        auth: Any = None,
        access_token: str | None = None,
    ):
        if not shop_domain:
            raise ValueError(
                "Shop domain is required."
            )

        shop_domain = shop_domain.strip().lower()

        if (
            not shop_domain.endswith(".myshopify.com")
            or "://" in shop_domain
            or "/" in shop_domain
        ):
            raise ValueError(
                "Invalid Shopify store domain."
            )

        self.shop_domain = shop_domain

        self.url = (
            f"https://{self.shop_domain}"
            f"/admin/api/{settings.SHOPIFY_API_VERSION}/graphql.json"
        )

        if auth is not None:
            self.auth = auth
        elif access_token is not None:
            self.auth = MerchantTokenAuthProvider(access_token)
        else:
            # Every Shopify operation uses this same authentication manager.
            self.auth = ShopifyAuthManager(
                shop_domain=self.shop_domain,
                client_id=settings.SHOPIFY_CLIENT_ID,
                client_secret=(
                    settings.SHOPIFY_CLIENT_SECRET.get_secret_value()
                ),
            )

    # -------------------------------------------------
    # 1. COMMON GRAPHQL REQUEST
    # -------------------------------------------------

    async def aclose(self) -> None:
        client = getattr(self, "_http_client", None)
        if client is not None and not client.is_closed:
            await client.aclose()
        self._http_client = None

    async def graphql(
        self,
        query: str,
        variables: dict | None = None,
        *,
        include_response: bool = False,
    ):
        import asyncio
        import logging
        import re
        import time

        timing_log = logging.getLogger("timing")
        op_match = re.search(r"\b(?:query|mutation)\s+([A-Za-z0-9_]+)", query or "")
        op_name = op_match.group(1) if op_match else "GraphQL"

        async def _get_http_client() -> httpx.AsyncClient:
            client = getattr(self, "_http_client", None)
            if client is None or client.is_closed:
                client = httpx.AsyncClient(
                    timeout=httpx.Timeout(25.0, connect=5.0, read=25.0, write=25.0, pool=5.0)
                )
                self._http_client = client
            return client

        async def send_request(access_token: str):
            client = await _get_http_client()
            return await client.post(
                self.url,
                headers={
                    "X-Shopify-Access-Token": access_token,
                    "Content-Type": "application/json",
                },
                json={
                    "query": query,
                    "variables": variables or {},
                },
            )

        access_token = await self.auth.get_access_token()
        max_attempts = 3
        response = None
        result = None

        for attempt in range(1, max_attempts + 1):
            t0 = time.perf_counter()
            status_code = None
            throttled = False
            cost_info = None
            user_errors_count = 0
            try:
                response = await send_request(access_token)
                status_code = response.status_code

                if status_code == 401 and attempt == 1:
                    await self.auth.invalidate(access_token)
                    access_token = await self.auth.get_access_token()
                    response = await send_request(access_token)
                    status_code = response.status_code

                if status_code == 429 or status_code >= 500:
                    throttled = status_code == 429
                    timing_log.warning(
                        "[TIMING] shopify_graphql op=%s attempt=%s duration_ms=%.1f status=%s throttled=%s cost=%s userErrors=%s",
                        op_name,
                        attempt,
                        (time.perf_counter() - t0) * 1000.0,
                        status_code,
                        throttled,
                        cost_info,
                        user_errors_count,
                    )
                    if attempt < max_attempts:
                        await asyncio.sleep(1.0 * (2 ** (attempt - 1)))
                        continue
                    raise RuntimeError(f"Shopify API HTTP {status_code}.")

                if status_code != 200:
                    timing_log.warning(
                        "[TIMING] shopify_graphql op=%s attempt=%s duration_ms=%.1f status=%s throttled=%s cost=%s userErrors=%s",
                        op_name,
                        attempt,
                        (time.perf_counter() - t0) * 1000.0,
                        status_code,
                        throttled,
                        cost_info,
                        user_errors_count,
                    )
                    raise RuntimeError(f"Shopify API HTTP {status_code}.")

                result = response.json()
                errors = result.get("errors") or []
                throttled = any(
                    "THROTTLED" in str(e.get("extensions", {}).get("code", "")).upper()
                    or "THROTTLED" in str(e.get("message", "")).upper()
                    for e in errors
                    if isinstance(e, dict)
                )
                cost_info = ((result.get("extensions") or {}).get("cost") or {}).get("actualQueryCost")
                data_obj = result.get("data") or {}
                if isinstance(data_obj, dict):
                    for val in data_obj.values():
                        if isinstance(val, dict) and isinstance(val.get("userErrors"), list):
                            user_errors_count += len(val["userErrors"])

                timing_log.warning(
                    "[TIMING] shopify_graphql op=%s attempt=%s duration_ms=%.1f status=%s throttled=%s cost=%s userErrors=%s",
                    op_name,
                    attempt,
                    (time.perf_counter() - t0) * 1000.0,
                    status_code,
                    throttled,
                    cost_info,
                    user_errors_count,
                )

                if throttled and attempt < max_attempts:
                    await asyncio.sleep(1.0 * (2 ** (attempt - 1)))
                    continue
                break
            except (httpx.TimeoutException, httpx.TransportError) as net_exc:
                timing_log.warning(
                    "[TIMING] shopify_graphql op=%s attempt=%s duration_ms=%.1f status=%s throttled=%s err=%s",
                    op_name,
                    attempt,
                    (time.perf_counter() - t0) * 1000.0,
                    status_code or "timeout",
                    throttled,
                    type(net_exc).__name__,
                )
                if attempt < max_attempts:
                    await asyncio.sleep(1.0 * (2 ** (attempt - 1)))
                    continue
                raise RuntimeError(f"Shopify GraphQL {op_name} timed out: {net_exc}") from net_exc

        if result is None:
            raise RuntimeError("Shopify returned no GraphQL response.")

        if result.get("errors"):
            if not include_response:
                raise RuntimeError("Shopify returned GraphQL errors.")

        data = result.get("data")

        if data is None and not include_response:
            raise RuntimeError(
                "Shopify returned no GraphQL data."
            )

        return result if include_response else data

    # -------------------------------------------------
    # 2. NORMALIZE PRODUCT ID
    # -------------------------------------------------

    def normalize_product_id(self, product_id: str) -> str:
        return _normalize_product_id(product_id)

    # -------------------------------------------------
    # 3. TEST SHOPIFY CONNECTION
    # -------------------------------------------------

    async def test_connection(self):
        query = """
        query {
            shop {
                name
                myshopifyDomain
            }
        }
        """

        data = await self.graphql(query)
        return data["shop"]

    # -------------------------------------------------
    # 4. REUSABLE PRODUCT FIELDS
    # -------------------------------------------------

    def product_fields(self):
        return PRODUCT_FIELDS

    # -------------------------------------------------
    # 5. GET ONE EXACT PRODUCT
    # -------------------------------------------------

    async def get_product_by_id(self, product_id: str):
        product_gid = self.normalize_product_id(product_id)

        query = """
        query GetProductReadiness($id: ID!) {
            product(id: $id) {
                """ + self.product_fields() + """
            }
        }
        """

        data = await self.graphql(
            query,
            {"id": product_gid},
        )

        product = data.get("product")

        if not product:
            raise ValueError(
                f"Shopify product not found: {product_gid}"
            )

        if product.get("id") != product_gid:
            raise RuntimeError(
                "PRODUCT_ID_MISMATCH: Shopify returned a different product."
            )

        return product

    # -------------------------------------------------
    # 6. GET ALL PRODUCTS FOR AUDIT
    # -------------------------------------------------

    async def get_products(self, limit: int = 50):
        return await _get_products(self.graphql, limit=limit)

    async def get_product_count(self):
        return await _get_product_count(self.graphql)

    async def scan_all_products(self, progress_callback=None):
        """Fetch every product page and report whether the scan is complete."""
        return await _scan_all_products(
            self.graphql,
            self.shop_domain,
            progress_callback=progress_callback,
        )

    # -------------------------------------------------
    # 7. SEARCH PRODUCTS BY TITLE
    # -------------------------------------------------

    async def search_products_by_title(self, title: str):
        """Search all Shopify title matches, following every GraphQL page."""
        return await _search_products_by_title(
            self.graphql,
            self.shop_domain,
            title,
        )

    # -------------------------------------------------
    # 8. UPDATE ONLY PRODUCT DESCRIPTION
    # -------------------------------------------------

    async def update_product_description(
        self,
        product_id: str,
        description_html: str,
    ):
        return await _update_product_description(
            self.graphql,
            self.normalize_product_id,
            product_id,
            description_html,
        )

    # -------------------------------------------------
    # 9. UPDATE APPROVED PRODUCT FIELDS
    # -------------------------------------------------

    async def update_product_fields(
        self,
        product_id: str,
        updates: dict,
        *,
        return_response: bool = False,
    ):
        return await _update_product_fields(
            self.graphql,
            self.normalize_product_id,
            product_id,
            updates,
            return_response=return_response,
        )

    # -------------------------------------------------
    # 10. CREATE PRODUCT MEDIA (IMAGE ADDITION)
    # -------------------------------------------------

    async def create_product_media(
        self,
        product_id: str,
        media: dict | list,
        *,
        return_response: bool = False,
    ):
        return await _create_product_media(
            self.graphql,
            self.normalize_product_id,
            product_id,
            media,
            return_response=return_response,
        )


    async def reorder_product_media(
        self,
        product_id: str,
        media_id: str,
        *,
        timeout_seconds: float = 60.0,
        poll_interval_seconds: float = 1.0,
    ):
        return await _reorder_product_media(
            self.graphql,
            self.normalize_product_id,
            product_id,
            media_id,
            timeout_seconds=timeout_seconds,
            poll_interval_seconds=poll_interval_seconds,
        )

    async def delete_product_media(
        self,
        product_id: str,
        media_id: str,
    ):
        return await _delete_product_media(
            self.graphql,
            self.normalize_product_id,
            product_id,
            media_id,
        )

    def normalize_collection_id(self, collection_id: str) -> str:
        return _normalize_collection_id(collection_id)

    async def get_collection_by_id(self, collection_id: str):
        collection_gid = self.normalize_collection_id(collection_id)
        query = """
        query GetCollectionById($id: ID!) {
            collection(id: $id) {
                id
                title
                handle
                description
                descriptionHtml
                updatedAt
                productsCount { count }
                image { url altText }
                seo { title description }
                ruleSet { appliedDisjunctively }
            }
        }
        """
        data = await self.graphql(query, {"id": collection_gid})
        collection = (data or {}).get("collection")
        if not collection:
            raise ValueError(f"Shopify collection not found: {collection_gid}")
        if collection.get("id") != collection_gid:
            raise RuntimeError("COLLECTION_ID_MISMATCH: Shopify returned a different collection.")
        return collection

    async def update_collection_fields(
        self,
        collection_id: str,
        updates: dict,
        *,
        return_response: bool = False,
    ):
        return await _update_collection_fields(
            self.graphql,
            self.normalize_collection_id,
            collection_id,
            updates,
            return_response=return_response,
        )

    async def update_product_media_alt(
        self,
        product_id: str,
        media_updates: list[dict],
        *,
        return_response: bool = False,
    ):
        return await _update_product_media_alt(
            self.graphql,
            self.normalize_product_id,
            product_id,
            media_updates,
            return_response=return_response,
        )

    async def update_product_variant_prices(
        self,
        product_id: str,
        price_updates: Any,
        *,
        return_response: bool = False,
    ):
        return await _update_product_variant_prices(
            self.graphql,
            self.normalize_product_id,
            product_id,
            price_updates,
            return_response=return_response,
        )

    async def update_product_variant_quality(
        self,
        product_id: str,
        variant_updates: list[dict],
        *,
        return_response: bool = False,
    ):
        return await _update_product_variant_quality(
            self.graphql,
            self.normalize_product_id,
            product_id,
            variant_updates,
            return_response=return_response,
        )

    async def create_product(
        self,
        product_input: dict[str, Any],
        *,
        return_response: bool = False,
    ):
        return await _create_product(
            self.graphql,
            product_input,
            return_response=return_response,
        )

    async def create_product_variants(
        self,
        product_id: str,
        variants_spec: list[dict],
        *,
        return_response: bool = False,
    ):
        from app.shopify.mutations import ensure_product_options as _ensure_product_options

        live_prod = await self.get_product_by_id(product_id)
        existing_options = (live_prod or {}).get("options") if isinstance(live_prod, dict) else None
        opt_res = await _ensure_product_options(
            self.graphql,
            self.normalize_product_id,
            product_id,
            variants_spec,
            existing_options=existing_options,
        )
        if opt_res.get("user_errors") or opt_res.get("graphql_errors"):
            if return_response:
                return {
                    "variants": [],
                    "user_errors": opt_res.get("user_errors") or [],
                    "graphql_errors": opt_res.get("graphql_errors") or [],
                }
            raise RuntimeError(f"Failed to configure product options: {opt_res.get('user_errors') or opt_res.get('graphql_errors')}")
        return await _create_product_variants(
            self.graphql,
            self.normalize_product_id,
            product_id,
            variants_spec,
            return_response=return_response,
        )

    async def find_variants_by_sku(self, sku: str) -> list[dict]:
        """Find exact SKU matches across the store using Shopify's variant search."""
        normalized_sku = str(sku or "").strip()
        if not normalized_sku:
            return []
        escaped_sku = normalized_sku.replace("\\", "\\\\").replace('"', '\\"')
        query = """
        query FindVariantsBySku($first: Int!, $after: String, $query: String!) {
          productVariants(first: $first, after: $after, query: $query) {
            nodes {
              id
              sku
              product {
                id
                title
              }
            }
            pageInfo {
              hasNextPage
              endCursor
            }
          }
        }
        """
        search_query = f'sku:"{escaped_sku}"'
        matches = []
        cursor = None
        seen_cursors = set()
        while True:
            data = await self.graphql(
                query,
                {"first": 250, "after": cursor, "query": search_query},
            )
            connection = (data.get("productVariants") or {})
            nodes = connection.get("nodes")
            page_info = connection.get("pageInfo")
            if not isinstance(nodes, list) or not isinstance(page_info, dict):
                raise RuntimeError("Shopify returned malformed SKU search data.")
            matches.extend(
                variant
                for variant in nodes
                if isinstance(variant, dict)
                and str(variant.get("sku") or "").strip().casefold()
                == normalized_sku.casefold()
            )
            if page_info.get("hasNextPage") is not True:
                break
            next_cursor = page_info.get("endCursor")
            if (
                not isinstance(next_cursor, str)
                or not next_cursor
                or next_cursor == cursor
                or next_cursor in seen_cursors
            ):
                raise RuntimeError("Shopify SKU search pagination did not advance.")
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        return matches

    async def get_variant_sku_samples(self, limit: int = 50) -> list[str]:
        """Fetch a small sample of store SKUs to identify their formatting style."""
        query = """
        query GetVariantSkuSamples($first: Int!) {
          productVariants(first: $first) {
            nodes {
              sku
            }
          }
        }
        """
        data = await self.graphql(
            query,
            {"first": max(1, min(int(limit), 250))},
        )
        variants = ((data.get("productVariants") or {}).get("nodes") or [])
        if not isinstance(variants, list):
            raise RuntimeError("Shopify returned malformed SKU sample data.")
        return [
            str(variant.get("sku") or "").strip()
            for variant in variants
            if isinstance(variant, dict) and str(variant.get("sku") or "").strip()
        ]
