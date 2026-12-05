from __future__ import annotations

import logging
from datetime import datetime, timezone
from io import BytesIO
from typing import Any

from PIL import Image, ImageOps
from pymongo.errors import DuplicateKeyError

from app.db.mongodb import audit_history_collection
from app.services.generated_image_storage import (
    read_generated_image_bytes,
    normalize_shop_domain,
)
from app.services.image_generation.staged_uploads import (
    ShopifyStagedUploadService,
    StagedUploadError,
)

logger = logging.getLogger(__name__)

IMAGE_EXTENSIONS = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
}

AUDIT_EVENT_UPLOAD = "shopify_image_upload"
AUDIT_EVENT_UNDO = "shopify_image_upload_undo"

MAX_IMAGE_DIMENSION = 2400
MAX_OPTIMIZED_IMAGE_BYTES = 15 * 1024 * 1024


class GeneratedImageShopifyUploadError(Exception):
    """Raised when uploading a generated image to Shopify fails."""


def _canonical_product_id(value: Any) -> str:
    """Compare numeric Shopify IDs and GraphQL product GIDs consistently."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    return raw.rstrip("/").split("/")[-1]


def _optimize_image_copy(
    image_bytes: bytes,
    content_type: str,
) -> tuple[bytes, str, str]:
    """Optimize a separate copy; never modify the original GridFS bytes.

    Returns (optimized_bytes, mime_type, filename_extension).
    GIF is preserved unchanged to avoid accidentally removing animation.
    If Pillow cannot decode an image, the original is retained.
    """
    if content_type == "image/gif":
        return image_bytes, content_type, ".gif"

    try:
        with Image.open(BytesIO(image_bytes)) as source:
            image = ImageOps.exif_transpose(source)
            image.load()

            image.thumbnail(
                (MAX_IMAGE_DIMENSION, MAX_IMAGE_DIMENSION),
                Image.Resampling.LANCZOS,
            )

            output = BytesIO()

            if content_type == "image/jpeg":
                if image.mode not in ("RGB", "L"):
                    background = Image.new("RGB", image.size, "white")
                    if "A" in image.getbands():
                        background.paste(image, mask=image.getchannel("A"))
                    else:
                        background.paste(image.convert("RGB"))
                    image = background
                image.save(
                    output,
                    format="JPEG",
                    quality=88,
                    optimize=True,
                    progressive=True,
                )

            elif content_type == "image/png":
                image.save(
                    output,
                    format="PNG",
                    optimize=True,
                    compress_level=9,
                )

            elif content_type == "image/webp":
                image.save(
                    output,
                    format="WEBP",
                    quality=88,
                    method=6,
                )

            else:
                return (
                    image_bytes,
                    content_type,
                    IMAGE_EXTENSIONS[content_type],
                )

            optimized = output.getvalue()

            if not optimized:
                raise ValueError("Image optimization returned empty bytes.")

            # Do not increase the upload size unnecessarily.
            if len(optimized) > len(image_bytes):
                return (
                    image_bytes,
                    content_type,
                    IMAGE_EXTENSIONS[content_type],
                )

            if len(optimized) > MAX_OPTIMIZED_IMAGE_BYTES:
                raise ValueError("Optimized image exceeds the upload size limit.")

            return (
                optimized,
                content_type,
                IMAGE_EXTENSIONS[content_type],
            )

    except Exception as exc:
        logger.info(
            "Image optimization skipped; original bytes will be staged (%s).",
            type(exc).__name__,
        )
        return (
            image_bytes,
            content_type,
            IMAGE_EXTENSIONS[content_type],
        )


_INDEX_READY = False


def _ensure_indexes() -> None:
    """Unique index that makes the upload reservation atomic."""
    global _INDEX_READY
    if _INDEX_READY:
        return
    audit_history_collection.create_index(
        "active_key",
        unique=True,
        partialFilterExpression={"active_key": {"$type": "string"}},
        name="uniq_active_upload_key",
    )
    _INDEX_READY = True


def _active_key(shop_domain: str, application_id: str, image_id: str) -> str:
    return f"{shop_domain}:{application_id}:{image_id}"


def _find_existing_upload(
    *,
    image_id: str,
    application_id: str,
    shop_domain: str,
) -> dict | None:
    """Find an upload attempt that is neither undone nor released."""
    records = audit_history_collection.find({
        "event_type": AUDIT_EVENT_UPLOAD,
        "generated_image_id": str(image_id),
        "application_id": str(application_id),
        "shop_domain": normalize_shop_domain(shop_domain),
    })

    for record in records:
        if record.get("status") not in ("undone", "released"):
            return record

    return None


def _release_reservation(audit_id: Any, reason: str) -> None:
    """Free a reservation that never reached Shopify."""
    audit_history_collection.update_one(
        {"_id": audit_id, "status": "reserved"},
        {
            "$set": {
                "status": "released",
                "undo_available": False,
                "review_reason": reason,
                "updated_at": datetime.now(timezone.utc),
            },
            "$unset": {"active_key": ""},
        },
    )


def _update_audit(audit_id: Any, fields: dict[str, Any]) -> None:
    audit_history_collection.update_one(
        {"_id": audit_id},
        {
            "$set": {
                **fields,
                "updated_at": datetime.now(timezone.utc),
            }
        },
    )


async def upload_generated_image_to_shopify(
    *,
    image_id: str,
    product_id: str,
    shopify_client: Any,
    application_id: str,
    shop_domain: str,
    conversation_id: str | None = None,
    alt_text: str = "",
) -> dict[str, Any]:
    """Upload one approved GridFS image to its originally selected product.

    A pending audit is created before productCreateMedia. An uncertain
    Shopify response becomes manual_review and must never be retried blindly.
    """
    requested_product_id = str(product_id or "").strip()

    if not requested_product_id:
        raise ValueError("A Shopify product ID is required.")

    if not shopify_client:
        raise GeneratedImageShopifyUploadError(
            "Shopify store connection is unavailable."
        )

    image_bytes, content_type, metadata = read_generated_image_bytes(image_id)

    if metadata.get("application_id") != str(application_id):
        raise ValueError("Generated image does not belong to this application.")

    clean_shop = normalize_shop_domain(shop_domain)
    if normalize_shop_domain(metadata.get("shop_domain")) != clean_shop:
        raise ValueError("Generated image does not belong to this store.")

    stored_product_id = str(
        metadata.get("shopify_product_gid")
        or metadata.get("shopify_product_id")
        or metadata.get("product_id")
        or ""
    ).strip()

    if not stored_product_id:
        raise ValueError(
            "This generated image is not bound to a Shopify product. "
            "Generate a new image after selecting a product."
        )

    if _canonical_product_id(stored_product_id) != _canonical_product_id(
        requested_product_id
    ):
        raise ValueError(
            "The selected product does not match the product bound to this image."
        )

    existing = _find_existing_upload(
        image_id=image_id,
        application_id=application_id,
        shop_domain=clean_shop,
    )

    if existing:
        status = str(existing.get("status") or "unknown")
        raise ValueError(
            "An upload attempt already exists for this image "
            f"(status: {status}). Check its upload status before taking further action."
        )

    if content_type not in IMAGE_EXTENSIONS:
        raise GeneratedImageShopifyUploadError(
            f"Unsupported image content type: {content_type}"
        )

    _ensure_indexes()

    now = datetime.now(timezone.utc)
    audit_doc = {
        "event_type": AUDIT_EVENT_UPLOAD,
        "status": "reserved",
        "active_key": _active_key(clean_shop, str(application_id), str(image_id)),
        "undo_available": False,
        "undone_at": None,
        "application_id": str(application_id),
        "shop_domain": clean_shop,
        "conversation_id": str(conversation_id) if conversation_id else None,
        "generated_image_id": str(image_id),
        "shopify_product_id": stored_product_id,
        "product_title": metadata.get("product_title"),
        "shopify_media_id": None,
        "resource_url": None,
        "alt_text": alt_text or "",
        "created_at": now,
        "updated_at": now,
    }

    try:
        audit_id = audit_history_collection.insert_one(audit_doc).inserted_id
    except DuplicateKeyError:
        raise ValueError(
            "An upload attempt already exists for this image "
            "(status: in progress). Check its upload status before taking "
            "further action."
        ) from None

    try:
        optimized_bytes, upload_mime, extension = _optimize_image_copy(
            image_bytes,
            content_type,
        )

        filename = f"generated-{image_id}{extension}"
        staged_service = ShopifyStagedUploadService()

        try:
            staged = await staged_service.stage_image_bytes(
                shopify_client=shopify_client,
                image_bytes=optimized_bytes,
                filename=filename,
                mime_type=upload_mime,
            )
        except StagedUploadError as exc:
            logger.warning("Shopify staged upload failed: %s", exc)
            raise GeneratedImageShopifyUploadError(
                f"Shopify staged upload failed: {exc}"
            ) from None

        resource_url = staged.get("resourceUrl")
        if not resource_url:
            raise GeneratedImageShopifyUploadError(
                "Shopify did not return a staged image URL."
            )

        # From here on, the Shopify mutation may be sent: outcomes are uncertain.
        flip = audit_history_collection.update_one(
            {"_id": audit_id, "status": "reserved"},
            {
                "$set": {
                    "status": "pending",
                    "resource_url": resource_url,
                    "updated_at": datetime.now(timezone.utc),
                }
            },
        )
        if getattr(flip, "matched_count", 0) != 1:
            raise GeneratedImageShopifyUploadError(
                "Upload reservation was lost before sending to Shopify."
            )
    except BaseException:
        _release_reservation(audit_id, "Upload stopped before reaching Shopify.")
        raise

    try:
        media_result = await shopify_client.create_product_media(
            stored_product_id,
            {"url": resource_url, "altText": alt_text or ""},
            return_response=True,
        )
    except Exception as exc:
        logger.warning(
            "Shopify productCreateMedia response is uncertain (%s).",
            type(exc).__name__,
        )
        _update_audit(
            audit_id,
            {
                "status": "manual_review",
                "undo_available": False,
                "review_reason": "Shopify mutation response was uncertain.",
            },
        )
        raise GeneratedImageShopifyUploadError(
            "Shopify's upload result could not be confirmed. "
            "The attempt is marked for manual review. Do not retry this image."
        ) from None

    if not isinstance(media_result, dict):
        _update_audit(
            audit_id,
            {
                "status": "manual_review",
                "undo_available": False,
                "review_reason": "Shopify returned an invalid mutation response.",
            },
        )
        raise GeneratedImageShopifyUploadError(
            "Shopify returned an uncertain upload response. "
            "Manual review is required; do not retry."
        )

    graphql_errors = media_result.get("graphql_errors") or []
    user_errors = media_result.get("user_errors")
    if user_errors is None:
        user_errors = media_result.get("mediaUserErrors") or []

    media_items = media_result.get("media") or []
    uploaded_media_id = None

    if media_items and isinstance(media_items[0], dict):
        uploaded_media_id = media_items[0].get("id")

    if graphql_errors:
        _update_audit(
            audit_id,
            {
                "status": "manual_review",
                "undo_available": False,
                "shopify_media_id": uploaded_media_id,
                "review_reason": "Shopify returned GraphQL errors.",
            },
        )
        raise GeneratedImageShopifyUploadError(
            "Shopify returned GraphQL errors during upload. "
            "The result requires manual review; do not retry."
        )

    if user_errors:
        if uploaded_media_id:
            _update_audit(
                audit_id,
                {
                    "status": "manual_review",
                    "undo_available": False,
                    "shopify_media_id": uploaded_media_id,
                    "review_reason": "Shopify returned both a media ID and user errors.",
                },
            )
            raise GeneratedImageShopifyUploadError(
                "Shopify returned an ambiguous upload result. "
                "Manual review is required; do not retry."
            )

        _update_audit(
            audit_id,
            {
                "status": "rejected",
                "undo_available": False,
                "review_reason": "Shopify explicitly rejected the media upload.",
                "shopify_user_errors": user_errors,
            },
        )
        raise GeneratedImageShopifyUploadError(
            "Shopify rejected the image upload. Review the Shopify error before trying again."
        )

    if not uploaded_media_id:
        _update_audit(
            audit_id,
            {
                "status": "manual_review",
                "undo_available": False,
                "review_reason": "Shopify did not return a media ID.",
            },
        )
        raise GeneratedImageShopifyUploadError(
            "Shopify did not confirm the uploaded media ID. "
            "Manual review is required; do not retry."
        )

    # Preserve the exact Shopify media ID before attempting reorder.
    # If the reorder fails, manual review can still identify the uploaded image.
    _update_audit(
        audit_id,
        {
            "status": "reordering",
            "undo_available": False,
            "shopify_media_id": uploaded_media_id,
            "resource_url": resource_url,
        },
    )

    try:
        reorder_result = await shopify_client.reorder_product_media(
            stored_product_id,
            uploaded_media_id,
        )

        if (
            not isinstance(reorder_result, dict)
            or reorder_result.get("verified_first") is not True
        ):
            raise RuntimeError(
                "Shopify did not confirm the uploaded image is first."
            )

    except Exception as exc:
        logger.warning(
            "Shopify image reorder or verification failed (%s): %s | result=%r",
            type(exc).__name__,
            exc,
            locals().get("reorder_result"),
        )
        reconciled_first = False
        try:
            readback = await _check_shopify_media_position(
                shopify_client,
                stored_product_id,
                uploaded_media_id,
            )
            reconciled_first = bool(readback.get("is_first"))
        except Exception:
            reconciled_first = False

        if not reconciled_first:
            _update_audit(
                audit_id,
                {
                    "status": "manual_review",
                    "verification_state": "verification_pending",
                    "undo_available": False,
                    "shopify_media_id": uploaded_media_id,
                    "review_reason": (
                        "Image uploaded, but setting it as the main image "
                        "could not be confirmed."
                    ),
                },
            )
            raise GeneratedImageShopifyUploadError(
                "The image was uploaded, but Shopify could not confirm it "
                "as the main image. Retry verification instead of uploading it again."
            ) from None

    # Only a completed Shopify Job and verified first position reach here.
    _update_audit(
        audit_id,
        {
            "status": "applied",
            "undo_available": True,
            "shopify_media_id": uploaded_media_id,
            "resource_url": resource_url,
            "featured_image_verified": True,
        },
    )

    logger.info(
        "Uploaded generated image %s to product %s (media %s, audit %s)",
        image_id,
        stored_product_id,
        uploaded_media_id,
        audit_id,
    )

    return {
        "audit_id": str(audit_id),
        "media_id": uploaded_media_id,
        "image_id": str(image_id),
        "product_id": stored_product_id,
        "product_title": metadata.get("product_title"),
        "resource_url": resource_url,
        "status": "applied",
        "undo_available": True,
        "featured_image_verified": True,
    }


async def _check_shopify_media_position(
    shopify_client: Any,
    product_id: str,
    media_id: str,
) -> dict[str, Any]:
    """Read-only Shopify media check; never creates or mutates product media."""
    product = await shopify_client.get_product_by_id(product_id)
    if not isinstance(product, dict):
        raise RuntimeError("Shopify did not return product media details.")

    media_ids: list[str] = []
    media_conn = product.get("media")
    if isinstance(media_conn, dict):
        for edge in media_conn.get("edges") or []:
            node = edge.get("node") if isinstance(edge, dict) else None
            if isinstance(node, dict) and node.get("id"):
                media_ids.append(str(node["id"]))
        for node in media_conn.get("nodes") or []:
            if isinstance(node, dict) and node.get("id"):
                media_ids.append(str(node["id"]))
    elif isinstance(media_conn, list):
        for node in media_conn:
            if isinstance(node, dict) and node.get("id"):
                media_ids.append(str(node["id"]))

    ordered_ids = list(dict.fromkeys(media_ids))
    target = str(media_id).strip()
    return {
        "present": target in ordered_ids,
        "is_first": bool(ordered_ids and ordered_ids[0] == target),
        "first_media_id": ordered_ids[0] if ordered_ids else None,
        "media_count": len(ordered_ids),
    }


async def verify_generated_image_upload(
    *,
    image_id: str,
    shopify_client: Any,
    application_id: str,
    shop_domain: str,
) -> dict[str, Any]:
    """Read-only Shopify reconciliation for an existing upload; never re-uploads."""
    if not shopify_client:
        raise GeneratedImageShopifyUploadError(
            "Shopify store connection is unavailable."
        )

    clean_image_id = str(image_id or "").strip()
    clean_shop = normalize_shop_domain(shop_domain)
    record = _find_existing_upload(
        image_id=clean_image_id,
        application_id=application_id,
        shop_domain=clean_shop,
    )
    if not record:
        raise ValueError("No active upload record found for this generated image.")

    audit_id = record["_id"]
    status = str(record.get("status") or "manual_review")
    product_id = record.get("shopify_product_id")
    media_id = record.get("shopify_media_id")

    if status == "applied" and record.get("featured_image_verified") is True:
        return {
            "audit_id": str(audit_id),
            "image_id": clean_image_id,
            "product_id": product_id,
            "product_title": record.get("product_title"),
            "media_id": media_id,
            "status": "applied",
            "undo_available": record.get("undo_available") is True,
            "featured_image_verified": True,
            "can_verify": False,
            "message": "Success — Verified in Shopify as the main product image.",
        }

    if not product_id or not media_id:
        return {
            "audit_id": str(audit_id),
            "image_id": clean_image_id,
            "product_id": product_id,
            "product_title": record.get("product_title"),
            "media_id": media_id,
            "status": "manual_review",
            "undo_available": False,
            "featured_image_verified": False,
            "can_verify": False,
            "message": "Upload outcome is unknown because no Shopify media ID was recorded.",
        }

    try:
        state = await _check_shopify_media_position(shopify_client, product_id, media_id)
    except Exception as exc:
        logger.warning(
            "Read-only Shopify media verification temporarily failed for %s (%s)",
            clean_image_id,
            type(exc).__name__,
        )
        _update_audit(
            audit_id,
            {
                "status": "verification_pending",
                "undo_available": False,
                "review_reason": "Verification pending: Shopify media state could not be confirmed yet.",
            },
        )
        return {
            "audit_id": str(audit_id),
            "image_id": clean_image_id,
            "product_id": product_id,
            "product_title": record.get("product_title"),
            "media_id": media_id,
            "status": "verification_pending",
            "undo_available": False,
            "featured_image_verified": False,
            "can_verify": True,
            "message": "Verification pending: Shopify could not be reached to confirm the main image. Retry verification without re-uploading.",
        }

    if state["is_first"]:
        _update_audit(
            audit_id,
            {
                "status": "applied",
                "undo_available": True,
                "featured_image_verified": True,
                "review_reason": None,
            },
        )
        return {
            "audit_id": str(audit_id),
            "image_id": clean_image_id,
            "product_id": product_id,
            "product_title": record.get("product_title"),
            "media_id": media_id,
            "status": "applied",
            "undo_available": True,
            "featured_image_verified": True,
            "can_verify": False,
            "message": "Success — Verified in Shopify as the main product image.",
        }

    reason = (
        "Image is uploaded in the Shopify gallery, but is not currently the main (first) image."
        if state["present"]
        else "Uploaded media ID was not found in the Shopify product gallery."
    )
    _update_audit(
        audit_id,
        {
            "status": "manual_review",
            "undo_available": False,
            "featured_image_verified": False,
            "review_reason": reason,
        },
    )
    return {
        "audit_id": str(audit_id),
        "image_id": clean_image_id,
        "product_id": product_id,
        "product_title": record.get("product_title"),
        "media_id": media_id,
        "status": "manual_review",
        "undo_available": False,
        "featured_image_verified": False,
        "can_verify": True,
        "message": reason,
    }


async def undo_shopify_image_upload(
    *,
    audit_id: str,
    shopify_client: Any,
    application_id: str,
    shop_domain: str,
) -> dict[str, Any]:
    """Remove only the exact confirmed Shopify media recorded in the audit."""
    from bson import ObjectId
    from bson.errors import InvalidId

    if not shopify_client:
        raise GeneratedImageShopifyUploadError(
            "Shopify store connection is unavailable."
        )

    try:
        object_id = ObjectId(audit_id)
    except (InvalidId, TypeError):
        raise ValueError("Audit record not found.") from None

    record = audit_history_collection.find_one({
        "_id": object_id,
        "event_type": AUDIT_EVENT_UPLOAD,
        "application_id": str(application_id),
        "shop_domain": normalize_shop_domain(shop_domain),
    })

    if not record:
        raise ValueError("Upload record not found.")

    if record.get("status") != "applied":
        raise ValueError(
            "Undo is available only for a confirmed, applied Shopify upload."
        )

    if record.get("undo_available") is not True:
        raise ValueError("Undo is not available for this upload.")

    product_id = record.get("shopify_product_id")
    media_id = record.get("shopify_media_id")

    if not product_id or not media_id:
        raise GeneratedImageShopifyUploadError(
            "Upload record is missing its exact product or media ID."
        )

    try:
        result = await shopify_client.delete_product_media(product_id, media_id)
    except Exception as exc:
        logger.warning(
            "Shopify delete_product_media failed for %s / %s (%s)",
            product_id,
            media_id,
            type(exc).__name__,
        )
        raise GeneratedImageShopifyUploadError(
            "Shopify could not confirm removal. The upload remains available for review."
        ) from None

    if isinstance(result, dict):
        errors = result.get("mediaUserErrors") or result.get("user_errors") or []
        deleted_ids = result.get("deletedMediaIds")

        if errors:
            raise GeneratedImageShopifyUploadError(
                "Shopify rejected the media removal. Undo was not marked complete."
            )

        if deleted_ids is not None and media_id not in deleted_ids:
            raise GeneratedImageShopifyUploadError(
                "Shopify did not confirm removal of the recorded media ID."
            )

    now = datetime.now(timezone.utc)

    update_result = audit_history_collection.update_one(
        {
            "_id": object_id,
            "status": "applied",
            "undo_available": True,
        },
        {
            "$set": {
                "status": "undone",
                "undo_available": False,
                "undone_at": now,
                "updated_at": now,
            },
            "$unset": {"active_key": ""},
        },
    )

    if getattr(update_result, "matched_count", 0) != 1:
        raise GeneratedImageShopifyUploadError(
            "Shopify media was removed, but the audit status could not be confirmed. "
            "Manual review is required."
        )

    logger.info(
        "Undid Shopify media %s on product %s (audit %s)",
        media_id,
        product_id,
        audit_id,
    )

    return {
        "audit_id": audit_id,
        "media_id": media_id,
        "product_id": product_id,
        "image_id": record.get("generated_image_id"),
        "status": "undone",
    }
