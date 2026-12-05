"""Store generated chat images in MongoDB GridFS with store ownership metadata."""

from datetime import datetime, timezone
import re
from io import BytesIO

from bson import ObjectId
from bson.errors import InvalidId
from gridfs import GridFSBucket

from app.db.mongodb import database


BUCKET_NAME = "generated_chat_images"

IMAGE_FORMATS = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
}


def detect_image_format(image_bytes: bytes) -> tuple[str, str]:
    """Detect a supported image format using its binary signature."""

    if not image_bytes:
        raise ValueError("Generated image is empty.")

    if image_bytes.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", ".jpg"

    if image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", ".png"

    if (
        len(image_bytes) >= 12
        and image_bytes.startswith(b"RIFF")
        and image_bytes[8:12] == b"WEBP"
    ):
        return "image/webp", ".webp"

    if image_bytes.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif", ".gif"

    raise ValueError(
        "Cloudflare returned an unsupported image format. "
        "Supported formats are JPEG, PNG, WebP and GIF."
    )




def normalize_shop_domain(value: str | None) -> str:
    """Normalize a Shopify domain for consistent ownership comparisons."""
    domain = (value or "").strip().lower()
    domain = re.sub(r"^https?://", "", domain)
    return domain.rstrip("/")


def store_generated_image(
    image_bytes: bytes,
    *,
    application_id: str,
    shop_domain: str,
    conversation_id: str,
    prompt: str,
    content_type: str = "image/png",
    product_id: str | None = None,
    product_title: str | None = None,
    product_handle: str | None = None,
    generation_prompt: str | None = None,
    product_metadata: dict | None = None,
) -> str:
    """Persist image bytes and return their GridFS identifier."""
    if not image_bytes:
        raise ValueError("Cannot store an empty generated image.")

    if not application_id or not shop_domain or not conversation_id:
        raise ValueError("Image ownership information is incomplete.")

    if content_type not in IMAGE_FORMATS:
        raise ValueError("Unsupported generated image content type.")

    filename = f"generated-image{IMAGE_FORMATS[content_type]}"

    bucket = GridFSBucket(database, bucket_name=BUCKET_NAME)

    clean_product_id = str(product_id).strip() if product_id else None
    numeric_product_id = (
        clean_product_id.rstrip("/").split("/")[-1]
        if clean_product_id
        else None
    )
    product_gid = (
        clean_product_id
        if clean_product_id and clean_product_id.startswith("gid://")
        else (f"gid://shopify/Product/{numeric_product_id}" if numeric_product_id else None)
    )
    created_at = datetime.now(timezone.utc).isoformat()

    metadata = {
        "application_id": str(application_id),
        "shop_domain": normalize_shop_domain(shop_domain),
        "conversation_id": str(conversation_id),
        "prompt": prompt,
        "content_type": content_type,
        "product_id": clean_product_id,
        "shopify_product_id": numeric_product_id,
        "shopify_product_gid": product_gid,
        "product_title": str(product_title) if product_title else None,
        "product_handle": str(product_handle) if product_handle else None,
        "generation_status": "completed",
        "upload_status": "none",
        "created_at": created_at,
    }
    if generation_prompt:
        metadata["generation_prompt"] = str(generation_prompt)
    if isinstance(product_metadata, dict) and product_metadata:
        metadata["product_metadata"] = product_metadata

    file_id = bucket.upload_from_stream(
        filename,
        BytesIO(image_bytes),
        metadata=metadata,
    )

    return str(file_id)


def open_generated_image(image_id: str):
    """Open a stored image by its GridFS identifier."""
    try:
        object_id = ObjectId(image_id)
    except (InvalidId, TypeError):
        raise ValueError("Generated image was not found.") from None

    bucket = GridFSBucket(database, bucket_name=BUCKET_NAME)

    try:
        return bucket.open_download_stream(object_id)
    except Exception as exc:
        from gridfs.errors import NoFile

        if isinstance(exc, NoFile):
            raise ValueError("Generated image was not found.") from None
        raise

def read_generated_image_bytes(image_id: str) -> tuple[bytes, str, dict]:
    """Read a generated image fully into memory.

    Returns (image_bytes, content_type, metadata).
    Raises ValueError if not found or metadata is incomplete.
    """
    stream = open_generated_image(image_id)
    try:
        metadata = dict(stream.metadata or {})
        image_bytes = stream.read()
    finally:
        stream.close()

    if not image_bytes:
        raise ValueError("Generated image is empty.")

    content_type = metadata.get("content_type") or "image/png"
    return image_bytes, content_type, metadata


def get_generated_image_metadata(image_id: str) -> dict:
    """Return GridFS metadata without reading image bytes."""
    try:
        object_id = ObjectId(image_id)
    except (InvalidId, TypeError):
        raise ValueError("Generated image was not found.") from None

    bucket = GridFSBucket(database, bucket_name=BUCKET_NAME)
    try:
        files = list(bucket.find({"_id": object_id}).limit(1))
    except Exception:
        files = []

    if not files:
        raise ValueError("Generated image was not found.")

    return dict(files[0].get("metadata") or {})
