"""
Persistent MongoDB Image Proposal Repository.

Phase 8 Implementation:
- Single collection: 'image_proposals'
- Multi-tenant store isolation: every lookup and mutation is strictly scoped by store_id and proposal_id.
- Store isolation compound indexes (store_id + proposal_id unique, store_id + product_id, store_id + status).
- Production-ready storage abstraction metadata: storage_provider, storage_key, thumbnail_storage_key, URLs.
- Comprehensive proposal lifecycle persistence: pending -> approved / rejected -> uploaded / failed.
- Strict credential redaction and zero binary blob persistence in MongoDB.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any

from bson import ObjectId
from bson.errors import InvalidId
from pymongo import ASCENDING, DESCENDING, ReturnDocument

from app.db.mongodb import database
from app.schemas.shopify_connection import normalize_shop_domain

logger = logging.getLogger(__name__)

# Active collection reference
image_proposal_collection = database["image_proposals"]

# Safe credential redaction pattern
_CREDENTIAL_PATTERN = re.compile(
    r"(?:shpat_[a-zA-Z0-9]{32,}|shpca_[a-zA-Z0-9]{32,}|Bearer\s+[a-zA-Z0-9._\-]+|password\s*[:=]\s*[^\s]+)",
    re.IGNORECASE,
)

# Valid lifecycle statuses
VALID_STATUSES = {"pending", "approved", "rejected", "uploaded", "failed"}


def current_utc_time() -> datetime:
    """Return timezone-aware current UTC datetime."""
    return datetime.now(timezone.utc)


def sanitize_text(text: str | None) -> str:
    """Redact potential credentials or access tokens before persistence."""
    if not text:
        return ""
    return _CREDENTIAL_PATTERN.sub("[REDACTED_CREDENTIAL]", str(text)).strip()


def normalize_store_id(store_domain: str) -> str:
    """Normalize and validate store identifier."""
    if not store_domain or not isinstance(store_domain, str) or not store_domain.strip():
        raise ValueError("Store identifier must be a non-empty string.")
    try:
        return normalize_shop_domain(store_domain)
    except ValueError as exc:
        raise ValueError(f"Invalid store domain '{store_domain}': {exc}") from exc


def ensure_image_proposal_indexes(col=None) -> None:
    """
    Safely and idempotently create required compound indexes on image_proposals.
    Enforces store isolation and performance optimization.
    """
    collection = col if col is not None else image_proposal_collection
    try:
        # 1. Unique compound index: store_id + proposal_id
        collection.create_index(
            [("store_id", ASCENDING), ("proposal_id", ASCENDING)],
            unique=True,
            name="uniq_image_proposals_store_proposal",
        )
        # 2. Scoped product lookup: store_id + product_id
        collection.create_index(
            [("store_id", ASCENDING), ("product_id", ASCENDING)],
            name="idx_image_proposals_store_product",
        )
        # 3. Scoped status filtering: store_id + status
        collection.create_index(
            [("store_id", ASCENDING), ("status", ASCENDING)],
            name="idx_image_proposals_store_status",
        )
        # 4. Scoped creation history: store_id + created_at
        collection.create_index(
            [("store_id", ASCENDING), ("created_at", DESCENDING)],
            name="idx_image_proposals_store_created_at",
        )
        logger.debug("Idempotent image_proposals indexes ensured successfully.")
    except Exception as exc:
        logger.warning("Could not create image_proposals indexes: %s", exc)


def _safe_image_proposal_dict(doc: dict[str, Any] | None) -> dict[str, Any] | None:
    """Convert raw MongoDB document to safe serializable dictionary."""
    if not doc:
        return None
    safe = dict(doc)
    if "_id" in safe:
        safe["id"] = str(safe.pop("_id"))
    # Ensure proposal_id string is always available
    if "proposal_id" not in safe and "id" in safe:
        safe["proposal_id"] = safe["id"]
    return safe


def build_image_proposal_document(
    store_id: str,
    product_id: str | int,
    product_title: str,
    image_url: str,
    prompt: str,
    storage_key: str,
    proposal_id: str | None = None,
    thumbnail_url: str | None = None,
    thumbnail_storage_key: str | None = None,
    storage_provider: str = "local",
    negative_prompt: str | None = None,
    model_name: str = "prompt-only",
    generation_mode: str = "prompt_only",
    seed: int | None = None,
    status: str = "pending",
    shopify_media_id: str | None = None,
    failure_reason: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Construct a validated, sanitized dictionary for insertion into image_proposals.
    Ensures all Phase 8 specification fields are present with correct UTC timestamps.
    """
    clean_store = normalize_store_id(store_id)
    clean_pid = str(product_id).strip()
    if not clean_pid:
        raise ValueError("Product ID cannot be empty.")

    clean_status = status.lower().strip()
    if clean_status not in VALID_STATUSES:
        clean_status = "pending"

    now = current_utc_time()
    clean_proposal_id = str(proposal_id).strip() if proposal_id else str(ObjectId())

    # Build safe document
    doc: dict[str, Any] = {
        "proposal_id": clean_proposal_id,
        "store_id": clean_store,
        "product_id": clean_pid,
        "product_title": sanitize_text(product_title),
        "image_url": str(image_url).strip(),
        "thumbnail_url": str(thumbnail_url).strip() if thumbnail_url else None,
        "storage_provider": str(storage_provider).strip(),
        "storage_key": str(storage_key).strip(),
        "thumbnail_storage_key": str(thumbnail_storage_key).strip() if thumbnail_storage_key else None,
        "prompt": sanitize_text(prompt),
        "negative_prompt": sanitize_text(negative_prompt) if negative_prompt else None,
        "model_name": sanitize_text(model_name),
        "generation_mode": str(generation_mode).strip(),
        "seed": int(seed) if seed is not None else None,
        "status": clean_status,
        "shopify_media_id": str(shopify_media_id).strip() if shopify_media_id else None,
        "created_at": now,
        "updated_at": now,
        "approved_at": None,
        "uploaded_at": None,
        "failure_reason": sanitize_text(failure_reason) if failure_reason else None,
    }

    if metadata and isinstance(metadata, dict):
        # Scrub any secrets from metadata
        doc["metadata"] = {k: v for k, v in metadata.items() if not any(s in k.lower() for s in ["token", "secret", "key", "password"])}

    return doc


def create_image_proposal(
    doc: dict[str, Any],
    collection=None,
) -> dict[str, Any]:
    """
    Persist a new image proposal document into the image_proposals collection.
    Enforces store_id and proposal_id uniqueness.
    """
    col = collection if collection is not None else image_proposal_collection
    store_id = normalize_store_id(doc.get("store_id", ""))
    proposal_id = str(doc.get("proposal_id", "")).strip()

    if not proposal_id:
        raise ValueError("Proposal ID must be provided.")

    payload = dict(doc)
    payload["store_id"] = store_id
    payload["proposal_id"] = proposal_id
    if "updated_at" not in payload:
        payload["updated_at"] = current_utc_time()
    if "created_at" not in payload:
        payload["created_at"] = payload["updated_at"]

    # Deduplicate / upsert on store_id + proposal_id
    res = col.find_one_and_update(
        {"store_id": store_id, "proposal_id": proposal_id},
        {"$set": payload},
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    return _safe_image_proposal_dict(res) or payload


def get_image_proposal(
    store_id: str,
    proposal_id: str,
    collection=None,
) -> dict[str, Any] | None:
    """
    Retrieve an image proposal strictly scoped by store_id and proposal_id.
    Guarantees Store A cannot access Store B's proposal.
    """
    col = collection if collection is not None else image_proposal_collection
    clean_store = normalize_store_id(store_id)
    clean_prop_id = str(proposal_id).strip()
    if not clean_prop_id:
        return None

    doc = col.find_one({"store_id": clean_store, "proposal_id": clean_prop_id})
    return _safe_image_proposal_dict(doc)


def list_image_proposals(
    store_id: str,
    product_id: str | int | None = None,
    status: str | None = None,
    limit: int = 50,
    skip: int = 0,
    collection=None,
) -> list[dict[str, Any]]:
    """
    List image proposals strictly scoped to the store_id with optional product and status filtering.
    """
    col = collection if collection is not None else image_proposal_collection
    clean_store = normalize_store_id(store_id)
    query: dict[str, Any] = {"store_id": clean_store}

    if product_id is not None:
        query["product_id"] = str(product_id).strip()

    if status:
        clean_status = str(status).lower().strip()
        if clean_status in VALID_STATUSES:
            query["status"] = clean_status

    cursor = (
        col.find(query)
        .sort("created_at", DESCENDING)
        .skip(max(0, skip))
        .limit(min(max(1, limit), 200))
    )

    results = []
    for doc in cursor:
        safe = _safe_image_proposal_dict(doc)
        if safe:
            results.append(safe)
    return results


def count_image_proposals(
    store_id: str,
    product_id: str | int | None = None,
    status: str | None = None,
    collection=None,
) -> int:
    """Count image proposals for a store matching optional product and status filters."""
    col = collection if collection is not None else image_proposal_collection
    clean_store = normalize_store_id(store_id)
    query: dict[str, Any] = {"store_id": clean_store}

    if product_id is not None:
        query["product_id"] = str(product_id).strip()

    if status:
        clean_status = str(status).lower().strip()
        if clean_status in VALID_STATUSES:
            query["status"] = clean_status

    return col.count_documents(query)


def update_image_proposal_status(
    store_id: str,
    proposal_id: str,
    status: str,
    *,
    shopify_media_id: str | None = None,
    failure_reason: str | None = None,
    approved_at: datetime | None = None,
    uploaded_at: datetime | None = None,
    collection=None,
) -> dict[str, Any] | None:
    """
    Update proposal lifecycle status with strict store_id + proposal_id scoping.
    Guarantees Store A cannot update Store B's proposal.
    """
    col = collection if collection is not None else image_proposal_collection
    clean_store = normalize_store_id(store_id)
    clean_prop_id = str(proposal_id).strip()
    clean_status = str(status).lower().strip()

    if clean_status not in VALID_STATUSES:
        raise ValueError(f"Invalid proposal status '{status}'. Must be one of: {sorted(VALID_STATUSES)}")

    now = current_utc_time()
    set_fields: dict[str, Any] = {
        "status": clean_status,
        "updated_at": now,
    }

    if clean_status == "approved":
        set_fields["approved_at"] = approved_at or now

    if clean_status == "uploaded":
        set_fields["uploaded_at"] = uploaded_at or now
        if shopify_media_id:
            set_fields["shopify_media_id"] = str(shopify_media_id).strip()

    if clean_status == "failed" and failure_reason:
        set_fields["failure_reason"] = sanitize_text(failure_reason)

    updated_doc = col.find_one_and_update(
        {"store_id": clean_store, "proposal_id": clean_prop_id},
        {"$set": set_fields},
        return_document=ReturnDocument.AFTER,
    )
    return _safe_image_proposal_dict(updated_doc)


def delete_image_proposal(
    store_id: str,
    proposal_id: str,
    collection=None,
) -> bool:
    """
    Delete an image proposal record strictly scoped by store_id and proposal_id.
    """
    col = collection if collection is not None else image_proposal_collection
    clean_store = normalize_store_id(store_id)
    clean_prop_id = str(proposal_id).strip()

    res = col.delete_one({"store_id": clean_store, "proposal_id": clean_prop_id})
    return res.deleted_count == 1
