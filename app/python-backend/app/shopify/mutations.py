"""
Shopify mutations module.

Responsibilities:
- Strict field whitelist enforcement (APPROVABLE_PRODUCT_FIELDS).
- Input type and shape validation for product mutations.
- Safe execution of product description and approved field mutations.
- Verification of updated product IDs.
- Mutation userErrors handling and reporting via ShopifyMutationError.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from typing import Any, Callable

logger = logging.getLogger(__name__)

APPROVABLE_PRODUCT_FIELDS = frozenset({
    "title",
    "descriptionHtml",
    "productType",
    "tags",
    "seo",
    "media",
})


class ShopifyMutationError(RuntimeError):
    def __init__(self, message: str, user_errors: list[dict]):
        super().__init__(message)
        self.user_errors = user_errors


def normalize_product_id(product_id: str) -> str:
    """Validate and format a Shopify product ID as a global ID (gid)."""
    product_id = str(product_id).strip()

    if product_id.isdigit():
        return f"gid://shopify/Product/{product_id}"

    if product_id.startswith("gid://shopify/Product/"):
        return product_id

    raise ValueError("Invalid Shopify product ID.")


def validate_and_build_product_input(
    product_gid: str,
    updates: dict[str, Any],
) -> dict[str, Any]:
    """
    Validate updates against APPROVABLE_PRODUCT_FIELDS whitelist and construct
    the ProductUpdateInput dictionary for Shopify GraphQL.
    """
    if not updates:
        raise ValueError("No product fields were approved.")

    invalid_fields = set(updates.keys()) - APPROVABLE_PRODUCT_FIELDS
    if invalid_fields:
        raise ValueError(
            f"Unsupported product fields: {invalid_fields}"
        )

    product_input: dict[str, Any] = {
        "id": product_gid,
    }

    # Validate title
    if "title" in updates:
        if not isinstance(updates["title"], str) or not updates["title"].strip():
            raise ValueError("Invalid product title.")
        product_input["title"] = updates["title"].strip()

    # Validate description
    if "descriptionHtml" in updates:
        if not isinstance(updates["descriptionHtml"], str):
            raise ValueError("Invalid product description.")
        product_input["descriptionHtml"] = updates["descriptionHtml"]

    # Validate product type
    if "productType" in updates:
        if not isinstance(updates["productType"], str) or not updates["productType"].strip():
            raise ValueError("Invalid product type.")
        product_input["productType"] = updates["productType"].strip()

    # Validate tags
    if "tags" in updates:
        if not isinstance(updates["tags"], list):
            raise ValueError("Tags must be a list.")
        product_input["tags"] = updates["tags"]

    # Validate SEO
    if "seo" in updates:
        seo = updates["seo"]
        if not isinstance(seo, dict):
            raise ValueError("SEO must be an object.")
        if set(seo.keys()) - {"title", "description"}:
            raise ValueError("Unsupported SEO field.")
        product_input["seo"] = seo

    # Validate media (image url and alt)
    if "media" in updates:
        media_val = updates["media"]
        if isinstance(media_val, dict):
            url = media_val.get("url") or media_val.get("originalSource")
            if not url or not isinstance(url, str):
                raise ValueError("Invalid media URL in updates.")
        elif isinstance(media_val, list):
            for item in media_val:
                if not isinstance(item, dict) or not (item.get("url") or item.get("originalSource")):
                    raise ValueError("Invalid media item in updates list.")
        else:
            raise ValueError("Media updates must be a dictionary or list of media objects.")

    return product_input


async def create_product_media(
    graphql_fn: Callable[..., Any],
    normalize_id_fn: Callable[[str], str] | None,
    product_id: str,
    media: dict[str, Any] | list[dict[str, Any]],
    *,
    return_response: bool = False,
) -> dict[str, Any]:
    """Execute productCreateMedia mutation for product image additions."""
    norm_fn = normalize_id_fn or normalize_product_id
    product_gid = norm_fn(product_id)

    media_items = media if isinstance(media, list) else [media]
    create_media_input = []
    for item in media_items:
        if not isinstance(item, dict):
            continue
        url = item.get("url") or item.get("originalSource")
        alt = item.get("altText") or item.get("alt") or ""
        # If url is a local relative URL, convert or ensure it is valid
        if url:
            source_url = str(url).strip()
            # If local relative static url, Shopify requires a reachable HTTPS URL in production.
            # However in sandbox / staging or test environments, pass the source or staged URL.
            create_media_input.append({
                "originalSource": source_url,
                "alt": str(alt).strip(),
                "mediaContentType": "IMAGE",
            })

    if not create_media_input:
        raise ValueError("No valid media items provided for productCreateMedia.")

    query = """
    mutation CreateProductMedia($productId: ID!, $media: [CreateMediaInput!]!) {
        productCreateMedia(productId: $productId, media: $media) {
            media {
                id
                alt
                status
                mediaContentType
                ... on MediaImage {
                    id
                    alt
                    image {
                        url
                        altText
                    }
                }
            }
            mediaUserErrors {
                code
                field
                message
            }
            product {
                id
                title
            }
        }
    }
    """
    variables = {
        "productId": product_gid,
        "media": create_media_input,
    }

    if return_response:
        response = await graphql_fn(query, variables, include_response=True)
        mutation_result = (response.get("data") or {}).get("productCreateMedia") or {}
        user_errors = mutation_result.get("mediaUserErrors") or []
        return {
            "response": response,
            "product": mutation_result.get("product") or {"id": product_gid},
            "media": mutation_result.get("media"),
            "user_errors": user_errors,
            "graphql_errors": response.get("errors") or [],
        }

    data = await graphql_fn(query, variables)
    result = data.get("productCreateMedia") or {}
    user_errors = result.get("mediaUserErrors") or []
    if user_errors:
        raise ShopifyMutationError(
            f"Shopify productCreateMedia userErrors: {user_errors}",
            user_errors,
        )
    return result


async def update_product_description(
    graphql_fn: Callable[..., Any],
    normalize_id_fn: Callable[[str], str] | None,
    product_id: str,
    description_html: str,
) -> dict[str, Any]:
    """Execute product description update mutation with error and ID checks."""
    norm_fn = normalize_id_fn or normalize_product_id
    product_gid = norm_fn(product_id)

    query = """
    mutation UpdateProductDescription(
        $product: ProductUpdateInput!
    ) {
        productUpdate(product: $product) {
            product {
                id
                title
                descriptionHtml
            }

            userErrors {
                field
                message
            }
        }
    }
    """

    data = await graphql_fn(
        query,
        {
            "product": {
                "id": product_gid,
                "descriptionHtml": description_html,
            }
        },
    )

    result = data.get("productUpdate")
    if not isinstance(result, dict):
        raise RuntimeError(
            "Shopify productUpdate returned a malformed response."
        )

    user_errors = result.get("userErrors")
    if not isinstance(user_errors, list):
        raise RuntimeError(
            "Shopify productUpdate response omitted userErrors."
        )

    if user_errors:
        raise ShopifyMutationError(
            f"Shopify productUpdate userErrors: {user_errors}",
            user_errors,
        )

    updated_product = result.get("product")
    if not updated_product or updated_product.get("id") != product_gid:
        raise RuntimeError(
            "Shopify update verification failed."
        )

    return updated_product


async def update_product_fields(
    graphql_fn: Callable[..., Any],
    normalize_id_fn: Callable[[str], str] | None,
    product_id: str,
    updates: dict[str, Any],
    *,
    return_response: bool = False,
) -> dict[str, Any]:
    """Execute approved product fields update mutation with whitelist safety checks."""
    norm_fn = normalize_id_fn or normalize_product_id
    product_gid = norm_fn(product_id)

    has_media = "media" in updates
    media_val = updates.get("media")
    standard_updates = {k: v for k, v in updates.items() if k != "media"}

    media_result = None
    if has_media:
        media_result = await create_product_media(
            graphql_fn,
            norm_fn,
            product_id,
            media_val,
            return_response=return_response,
        )

    # If only media was updated, return media result directly
    if not standard_updates:
        if return_response:
            return media_result
        return media_result.get("product") if isinstance(media_result, dict) and "product" in media_result else {"id": product_gid}

    product_input = validate_and_build_product_input(product_gid, standard_updates)

    query = """
    mutation UpdateApprovedProductFields(
        $product: ProductUpdateInput!
    ) {
        productUpdate(product: $product) {
            product {
                id
                title
                descriptionHtml
                productType
                tags
                seo {
                    title
                    description
                }
            }

            userErrors {
                field
                message
            }
        }
    }
    """

    variables = {"product": product_input}
    if return_response:
        response = await graphql_fn(
            query,
            variables,
            include_response=True,
        )
        update_result = (response.get("data") or {}).get("productUpdate")
        user_errs = (
            update_result.get("userErrors")
            if isinstance(update_result, dict)
            else None
        ) or []
        if media_result and isinstance(media_result, dict):
            user_errs = [*user_errs, *(media_result.get("user_errors") or [])]
        return {
            "response": response,
            "product": (
                update_result.get("product")
                if isinstance(update_result, dict)
                else None
            ),
            "media": media_result.get("media") if isinstance(media_result, dict) else None,
            "user_errors": user_errs if user_errs else None,
            "graphql_errors": response.get("errors") or [],
        }

    data = await graphql_fn(query, variables)

    result = data.get("productUpdate")
    if not isinstance(result, dict):
        raise RuntimeError(
            "Shopify productUpdate returned a malformed response."
        )

    user_errors = result.get("userErrors")
    if not isinstance(user_errors, list):
        raise RuntimeError(
            "Shopify productUpdate response omitted userErrors."
        )

    if user_errors:
        raise ShopifyMutationError(
            f"Shopify productUpdate userErrors: {user_errors}",
            user_errors,
        )

    updated_product = result.get("product")
    if not updated_product or updated_product.get("id") != product_gid:
        raise RuntimeError(
            "Shopify product update verification failed."
        )

    return updated_product

async def delete_product_media(
    graphql_fn: Callable[..., Any],
    normalize_id_fn: Callable[[str], str] | None,
    product_id: str,
    media_id: str,
) -> dict[str, Any]:
    """
    Safely delete one exact media item from one exact Shopify product.

    The product/media relationship is verified immediately before deletion.
    No deletion is attempted when the relationship cannot be established.
    """
    norm_fn = normalize_id_fn or normalize_product_id
    product_gid = norm_fn(product_id)

    media_gid = str(media_id).strip()
    if not media_gid.startswith("gid://shopify/MediaImage/"):
        raise ValueError("Invalid Shopify media ID.")

    lookup_query = """
    query VerifyProductMediaOwnership($productId: ID!) {
        product(id: $productId) {
            id
            media(first: 250) {
                edges {
                    node {
                        id
                    }
                }
            }
        }
    }
    """

    lookup_response = await graphql_fn(
        lookup_query,
        {"productId": product_gid},
        include_response=True,
    )

    if lookup_response.get("errors"):
        raise RuntimeError(
            "Shopify media ownership lookup returned GraphQL errors."
        )

    lookup_data = lookup_response.get("data") or {}
    product = lookup_data.get("product")

    if not isinstance(product, dict) or product.get("id") != product_gid:
        raise RuntimeError(
            "MEDIA_OWNERSHIP_UNVERIFIED: Exact Shopify product was not verified."
        )

    media_connection = product.get("media") or {}
    edges = media_connection.get("edges")

    if not isinstance(edges, list):
        raise RuntimeError(
            "MEDIA_OWNERSHIP_UNVERIFIED: Shopify media list is unavailable."
        )

    attached_media_ids = {
        str((edge.get("node") or {}).get("id"))
        for edge in edges
        if isinstance(edge, dict) and isinstance(edge.get("node"), dict)
    }

    if media_gid not in attached_media_ids:
        raise RuntimeError(
            "MEDIA_OWNERSHIP_MISMATCH: Media does not belong to the requested product."
        )

    delete_query = """
    mutation DeleteExactProductMedia(
        $productId: ID!,
        $mediaIds: [ID!]!
    ) {
        productDeleteMedia(
            productId: $productId,
            mediaIds: $mediaIds
        ) {
            deletedMediaIds
            userErrors {
                field
                message
            }
        }
    }
    """

    response = await graphql_fn(
        delete_query,
        {
            "productId": product_gid,
            "mediaIds": [media_gid],
        },
        include_response=True,
    )

    mutation_result = (
        (response.get("data") or {}).get("productDeleteMedia") or {}
    )

    return {
        "response": response,
        "product_id": product_gid,
        "media_id": media_gid,
        "deleted_media_ids": mutation_result.get("deletedMediaIds") or [],
        "user_errors": mutation_result.get("userErrors") or [],
        "graphql_errors": response.get("errors") or [],
    }


async def reorder_product_media(
    graphql_fn: Callable[..., Any],
    normalize_id_fn: Callable[[str], str] | None,
    product_id: str,
    media_id: str,
    *,
    timeout_seconds: float = 60.0,
    poll_interval_seconds: float = 1.0,
) -> dict[str, Any]:
    """
    Move one exact uploaded image to position zero.

    Wait for Shopify's asynchronous Job and verify the final media order.
    Existing media are not deleted or recreated.
    """
    norm_fn = normalize_id_fn or normalize_product_id
    product_gid = norm_fn(product_id)

    media_gid = str(media_id).strip()
    if not media_gid.startswith("gid://shopify/MediaImage/"):
        raise ValueError("Invalid Shopify media ID.")

    reorder_query = """
    mutation ReorderProductMedia($id: ID!, $moves: [MoveInput!]!) {
        productReorderMedia(id: $id, moves: $moves) {
            job {
                id
            }
            mediaUserErrors {
                code
                field
                message
            }
            userErrors {
                field
                message
            }
        }
    }
    """

    response = await graphql_fn(
        reorder_query,
        {
            "id": product_gid,
            "moves": [
                {
                    "id": media_gid,
                    "newPosition": "0",
                }
            ],
        },
        include_response=True,
    )

    if not isinstance(response, dict) or response.get("errors"):
        raise RuntimeError("Shopify returned errors while requesting media reorder.")

    result = (
        (response.get("data") or {}).get("productReorderMedia") or {}
    )

    user_errors = (
        result.get("mediaUserErrors")
        or result.get("userErrors")
        or []
    )
    if user_errors:
        raise RuntimeError(
            f"Shopify rejected the media reorder: {user_errors}"
        )

    job = result.get("job") or {}
    job_id = job.get("id")
    if not job_id:
        raise RuntimeError(
            "Shopify did not return a reorder Job ID. Reorder is unconfirmed."
        )

    job_query = """
    query CheckProductMediaReorderJob($id: ID!) {
        node(id: $id) {
            ... on Job {
                id
                done
            }
        }
    }
    """

    deadline = time.monotonic() + timeout_seconds

    while True:
        job_response = await graphql_fn(
            job_query,
            {"id": job_id},
            include_response=True,
        )

        if not isinstance(job_response, dict) or job_response.get("errors"):
            raise RuntimeError(
                "Shopify reorder Job status could not be confirmed."
            )

        node = (job_response.get("data") or {}).get("node") or {}

        if node.get("id") != job_id:
            raise RuntimeError(
                "Shopify returned an unexpected reorder Job."
            )

        if node.get("done") is True:
            break

        if time.monotonic() >= deadline:
            raise TimeoutError(
                "Shopify reorder Job did not finish before the timeout."
            )

        await asyncio.sleep(poll_interval_seconds)

    verify_query = """
    query VerifyReorderedProductMedia($productId: ID!) {
        product(id: $productId) {
            id
            media(first: 250) {
                edges {
                    node {
                        id
                    }
                }
            }
        }
    }
    """

    verify_response = await graphql_fn(
        verify_query,
        {"productId": product_gid},
        include_response=True,
    )

    if not isinstance(verify_response, dict) or verify_response.get("errors"):
        raise RuntimeError(
            "Shopify media ordering could not be verified."
        )

    product = (
        (verify_response.get("data") or {}).get("product")
        or {}
    )

    if product.get("id") != product_gid:
        raise RuntimeError(
            "The exact Shopify product could not be verified."
        )

    edges = (product.get("media") or {}).get("edges")
    if not isinstance(edges, list) or not edges:
        raise RuntimeError(
            "Shopify returned an unavailable or empty product media list."
        )

    first_node = edges[0].get("node") if isinstance(edges[0], dict) else None
    first_media_id = first_node.get("id") if isinstance(first_node, dict) else None

    if first_media_id != media_gid:
        raise RuntimeError(
            "Shopify reorder finished, but the uploaded image is not first."
        )

    return {
        "product_id": product_gid,
        "media_id": media_gid,
        "job_id": job_id,
        "verified_first": True,
    }


APPROVABLE_COLLECTION_FIELDS = frozenset({
    "title",
    "descriptionHtml",
    "handle",
    "seo",
    "image",
})


def normalize_collection_id(collection_id: str) -> str:
    """Validate and normalize a Shopify collection ID to GID format."""
    if not collection_id:
        raise ValueError("Collection ID is required.")
    raw = str(collection_id).strip()
    if raw.startswith("gid://shopify/Collection/"):
        numeric = raw.split("/")[-1]
        if numeric.isdigit():
            return raw
    if raw.isdigit():
        return f"gid://shopify/Collection/{raw}"
    raise ValueError(f"Invalid Shopify collection ID: {collection_id}")


def validate_and_build_collection_input(
    collection_id: str,
    updates: dict[str, Any],
) -> dict[str, Any]:
    """Build a strict Shopify CollectionInput from whitelisted collection fields."""
    if not isinstance(updates, dict) or not updates:
        raise ValueError("Collection updates must be a non-empty dictionary.")

    collection_gid = normalize_collection_id(collection_id)
    col_input: dict[str, Any] = {"id": collection_gid}

    for field, value in updates.items():
        if field not in APPROVABLE_COLLECTION_FIELDS:
            raise ValueError(
                f"Field '{field}' is not allowed for collection updates."
            )
        if field == "title":
            clean_title = str(value or "").strip()
            if not clean_title:
                raise ValueError("Collection title cannot be empty.")
            col_input["title"] = clean_title
        elif field == "descriptionHtml":
            col_input["descriptionHtml"] = str(value or "")
        elif field == "handle":
            clean_handle = str(value or "").strip().lower()
            if not clean_handle:
                raise ValueError("Collection handle cannot be empty.")
            col_input["handle"] = clean_handle
        elif field == "seo":
            if not isinstance(value, dict):
                raise ValueError("Collection seo must be a dictionary.")
            seo_obj: dict[str, str] = {}
            if "title" in value:
                seo_obj["title"] = str(value.get("title") or "").strip()
            if "description" in value:
                seo_obj["description"] = str(value.get("description") or "").strip()
            if not seo_obj:
                raise ValueError("Collection seo must include title or description.")
            col_input["seo"] = seo_obj
        elif field == "image":
            if not isinstance(value, dict):
                raise ValueError("Collection image must be a dictionary.")
            img_obj: dict[str, str] = {}
            if value.get("src"):
                img_obj["src"] = str(value["src"]).strip()
            if "altText" in value:
                img_obj["altText"] = str(value.get("altText") or "").strip()
            if not img_obj:
                raise ValueError("Collection image must include src or altText.")
            col_input["image"] = img_obj

    if len(col_input) == 1:
        raise ValueError("No valid collection fields provided.")

    return col_input


async def update_collection_fields(
    graphql_fn: Callable[..., Any],
    normalize_id_fn: Callable[[str], str] | None,
    collection_id: str,
    updates: dict[str, Any],
    *,
    return_response: bool = False,
) -> dict[str, Any]:
    """Execute Shopify collectionUpdate mutation for approved collection fields."""
    norm_fn = normalize_id_fn or normalize_collection_id
    col_gid = norm_fn(collection_id)
    col_input = validate_and_build_collection_input(col_gid, updates)

    mutation = """
    mutation UpdateCollectionFields($input: CollectionInput!) {
      collectionUpdate(input: $input) {
        collection {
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
        userErrors {
          field
          message
        }
      }
    }
    """

    response = await graphql_fn(
        mutation,
        {"input": col_input},
        include_response=True,
    )
    mutation_result = (response.get("data") or {}).get("collectionUpdate") or {}
    user_errors = mutation_result.get("userErrors") or []
    graphql_errors = response.get("errors") or []

    if return_response:
        return {
            "response": response,
            "collection": mutation_result.get("collection"),
            "user_errors": user_errors,
            "graphql_errors": graphql_errors,
        }

    if graphql_errors:
        raise RuntimeError(f"Shopify collectionUpdate GraphQL errors: {graphql_errors}")
    if user_errors:
        raise ShopifyMutationError(
            f"Shopify collectionUpdate userErrors: {user_errors}",
            user_errors,
        )
    return mutation_result.get("collection") or {"id": col_gid}


async def update_product_media_alt(
    graphql_fn: Callable[..., Any],
    normalize_id_fn: Callable[[str], str] | None,
    product_id: str,
    media_updates: list[dict[str, Any]],
    *,
    return_response: bool = False,
) -> dict[str, Any]:
    """Update alt text on existing Shopify media assets using fileUpdate."""
    norm_fn = normalize_id_fn or normalize_product_id
    product_gid = norm_fn(product_id)

    media_input: list[dict[str, str]] = []
    for item in media_updates or []:
        if not isinstance(item, dict):
            continue
        mid = str(item.get("media_id") or item.get("id") or "").strip()
        alt = str(item.get("after_alt") if "after_alt" in item else (item.get("alt") or "")).strip()
        if mid:
            media_input.append({"id": mid, "alt": alt})

    if not media_input:
        raise ValueError("No valid media alt-text updates provided.")

    mutation = """
    mutation UpdateProductMediaAlt($files: [FileUpdateInput!]!) {
      fileUpdate(files: $files) {
        files {
          id
          alt
          fileStatus
        }
        userErrors {
          code
          field
          message
        }
      }
    }
    """

    response = await graphql_fn(
        mutation,
        {"files": media_input},
        include_response=True,
    )
    mutation_result = (response.get("data") or {}).get("fileUpdate") or {}
    user_errors = mutation_result.get("userErrors") or []
    graphql_errors = response.get("errors") or []

    if return_response:
        return {
            "response": response,
            "media": mutation_result.get("files") or [],
            "user_errors": user_errors,
            "graphql_errors": graphql_errors,
        }

    if graphql_errors:
        raise RuntimeError(f"Shopify fileUpdate GraphQL errors: {graphql_errors}")
    if user_errors:
        raise ShopifyMutationError(
            f"Shopify fileUpdate userErrors: {user_errors}",
            user_errors,
        )
    return mutation_result.get("files") or []


async def update_product_variant_prices(
    graphql_fn: Callable[..., Any],
    normalize_id_fn: Callable[[str], str] | None,
    product_id: str,
    price_updates: Any,
    *,
    return_response: bool = False,
) -> Any:
    """Update variant prices on an existing Shopify product using productVariantsBulkUpdate."""
    norm_fn = normalize_id_fn or normalize_product_id
    product_gid = norm_fn(product_id)

    raw_items = (
        price_updates.get("variants")
        if isinstance(price_updates, dict)
        else price_updates
    )
    if not isinstance(raw_items, list) or not raw_items:
        raise ValueError("At least one variant price update is required.")

    variants_input: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        raw_vid = str(item.get("variant_id") or item.get("id") or "").strip()
        if not raw_vid:
            raise ValueError("Each price update requires a Shopify variant ID.")
        vid = (
            f"gid://shopify/ProductVariant/{raw_vid}"
            if raw_vid.isdigit()
            else raw_vid
        )
        raw_price = item.get("after_price", item.get("price"))
        if raw_price is None or str(raw_price).strip() == "":
            raise ValueError(f"Price value is required for variant {vid}.")
        try:
            numeric_price = float(str(raw_price).strip())
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid price value '{raw_price}' for variant {vid}.") from exc
        if numeric_price < 0:
            raise ValueError(f"Price cannot be negative for variant {vid}.")
        variants_input.append({"id": vid, "price": f"{numeric_price:.2f}"})

    if not variants_input:
        raise ValueError("No valid variant price updates provided.")

    mutation = """
    mutation UpdateProductVariantPrices(
      $productId: ID!
      $variants: [ProductVariantsBulkInput!]!
    ) {
      productVariantsBulkUpdate(productId: $productId, variants: $variants) {
        product {
          id
        }
        productVariants {
          id
          title
          price
        }
        userErrors {
          field
          message
        }
      }
    }
    """

    response = await graphql_fn(
        mutation,
        {"productId": product_gid, "variants": variants_input},
        include_response=True,
    )
    mutation_result = (response.get("data") or {}).get("productVariantsBulkUpdate") or {}
    user_errors = mutation_result.get("userErrors") or []
    graphql_errors = response.get("errors") or []

    if return_response:
        return {
            "response": response,
            "product": mutation_result.get("product"),
            "variants": mutation_result.get("productVariants") or [],
            "user_errors": user_errors,
            "graphql_errors": graphql_errors,
        }

    if graphql_errors:
        raise RuntimeError(f"Shopify productVariantsBulkUpdate GraphQL errors: {graphql_errors}")
    if user_errors:
        raise ShopifyMutationError(
            f"Shopify productVariantsBulkUpdate userErrors: {user_errors}",
            user_errors,
        )
    return mutation_result.get("productVariants") or []


async def update_product_variant_quality(
    graphql_fn: Callable[..., Any],
    normalize_id_fn: Callable[[str], str] | None,
    product_id: str,
    variant_updates: list[dict[str, Any]],
    *,
    return_response: bool = False,
) -> dict[str, Any] | list[dict[str, Any]]:
    """Update approved variant SKU and/or merchant-measured weight values."""
    norm_fn = normalize_id_fn or normalize_product_id
    product_gid = norm_fn(product_id)
    if not isinstance(variant_updates, list) or not variant_updates:
        raise ValueError("At least one variant SKU or weight update is required.")

    variants_input: list[dict[str, Any]] = []
    for item in variant_updates:
        if not isinstance(item, dict):
            raise ValueError("Each variant quality update must be an object.")
        raw_variant_id = str(item.get("variant_id") or item.get("id") or "").strip()
        if not raw_variant_id:
            raise ValueError("Each variant quality update requires a variant ID.")
        variant_id = (
            f"gid://shopify/ProductVariant/{raw_variant_id}"
            if raw_variant_id.isdigit()
            else raw_variant_id
        )
        inventory_item: dict[str, Any] = {}
        if "after_sku" in item:
            sku = str(item.get("after_sku") or "").strip()
            if sku and (
                len(sku) > 64
                or not re.fullmatch(r"[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*", sku)
            ):
                raise ValueError(f"Invalid normalized SKU for variant {variant_id}.")
            inventory_item["sku"] = sku
        if "after_weight" in item:
            weight = item.get("after_weight")
            if weight is None:
                inventory_item["measurement"] = {"weight": None}
            else:
                if not isinstance(weight, dict):
                    raise ValueError(f"Invalid weight value for variant {variant_id}.")
                unit = str(weight.get("unit") or "").upper()
                if unit not in {"GRAMS", "KILOGRAMS", "OUNCES", "POUNDS"}:
                    raise ValueError(f"Invalid Shopify weight unit for variant {variant_id}.")
                try:
                    numeric_weight = float(str(weight.get("value")).strip())
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"Invalid weight value for variant {variant_id}.") from exc
                if not math.isfinite(numeric_weight) or numeric_weight <= 0:
                    if not item.get("allow_invalid_weight_restore"):
                        raise ValueError(
                            f"Weight must be a finite number greater than zero for variant {variant_id}."
                        )
                inventory_item["measurement"] = {
                    "weight": {"value": numeric_weight, "unit": unit}
                }
        if not inventory_item:
            raise ValueError(f"No SKU or weight change was supplied for variant {variant_id}.")
        variants_input.append({"id": variant_id, "inventoryItem": inventory_item})

    mutation = """
    mutation UpdateProductVariantQuality(
      $productId: ID!
      $variants: [ProductVariantsBulkInput!]!
    ) {
      productVariantsBulkUpdate(productId: $productId, variants: $variants) {
        productVariants {
          id
          sku
          inventoryItem {
            measurement {
              weight {
                value
                unit
              }
            }
          }
        }
        userErrors {
          field
          message
        }
      }
    }
    """
    response = await graphql_fn(
        mutation,
        {"productId": product_gid, "variants": variants_input},
        include_response=True,
    )
    mutation_result = (
        (response.get("data") or {}).get("productVariantsBulkUpdate") or {}
    )
    user_errors = mutation_result.get("userErrors") or []
    graphql_errors = response.get("errors") or []
    variants = mutation_result.get("productVariants") or []

    if return_response:
        return {
            "response": response,
            "variants": variants,
            "user_errors": user_errors,
            "graphql_errors": graphql_errors,
        }
    if graphql_errors:
        raise RuntimeError(
            f"Shopify productVariantsBulkUpdate GraphQL errors: {graphql_errors}"
        )
    if user_errors:
        raise ShopifyMutationError(
            f"Shopify productVariantsBulkUpdate userErrors: {user_errors}",
            user_errors,
        )
    return variants
