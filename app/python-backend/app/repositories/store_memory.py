"""
Store-specific persistent memory repository.

Responsibilities:
- Manage long-term merchant memories beyond the last-10-message working conversation.
- Maintain strict multi-tenant isolation via (application_id, shop_domain).
- Provide CRUD, viewing, editing, and deletion for merchant corrections.
- Filter out sensitive credentials or access tokens before storing.
- Support relevant-memory queries by tags and keyword overlap.
"""

from __future__ import annotations

from datetime import datetime, timezone
import logging
import re
from typing import Any

from bson import ObjectId
from bson.errors import InvalidId
from pymongo import ASCENDING, ReturnDocument

from app.db.mongodb import database
from app.schemas.shopify_connection import normalize_shop_domain

logger = logging.getLogger(__name__)

store_memory_collection = database["store_memories"]

_CREDENTIAL_PATTERN = re.compile(
    r"(?:shpat_[a-zA-Z0-9]{32,}|shpca_[a-zA-Z0-9]{32,}|Bearer\s+[a-zA-Z0-9._\-]+|password\s*[:=]\s*[^\s]+)",
    re.IGNORECASE,
)


def current_time() -> datetime:
    return datetime.now(timezone.utc)


def sanitize_memory_text(text: str) -> str:
    """Redact any potential credentials, access tokens, or secrets."""
    if not text:
        return ""
    sanitized = _CREDENTIAL_PATTERN.sub("[REDACTED_CREDENTIAL]", text)
    return sanitized.strip()


def ensure_store_memory_indexes() -> None:
    """Create indexes for store_memories collection."""
    store_memory_collection.create_index(
        [
            ("application_id", ASCENDING),
            ("shop_domain", ASCENDING),
            ("status", ASCENDING),
        ],
        name="lookup_store_memories_status",
    )
    store_memory_collection.create_index(
        [
            ("application_id", ASCENDING),
            ("shop_domain", ASCENDING),
            ("tags", ASCENDING),
        ],
        name="lookup_store_memories_tags",
    )


def _safe_memory_dict(doc: dict[str, Any] | None) -> dict[str, Any] | None:
    if not doc:
        return None
    safe = dict(doc)
    safe["memory_id"] = str(safe.pop("_id"))
    return safe


def _parse_memory_id(memory_id: str) -> ObjectId:
    if not isinstance(memory_id, str) or not memory_id.strip():
        raise ValueError("Invalid memory ID.")
    try:
        return ObjectId(memory_id.strip())
    except (InvalidId, TypeError) as exc:
        raise ValueError("Invalid memory ID.") from exc


def create_memory(
    application_id: str,
    shop_domain: str,
    title: str,
    content: str,
    *,
    memory_type: str = "brand_preference",
    tags: list[str] | None = None,
    source: str = "merchant_instruction",
) -> dict[str, Any]:
    """Store a persistent memory record scoped to (application_id, shop_domain)."""
    if not application_id or not str(application_id).strip():
        raise ValueError("application_id is required.")
    if not shop_domain or not str(shop_domain).strip():
        raise ValueError("shop_domain is required.")

    clean_title = sanitize_memory_text(title)
    clean_content = sanitize_memory_text(content)

    if not clean_title or not clean_content:
        raise ValueError("Memory title and content cannot be empty.")

    app_id = str(application_id).strip()
    norm_shop = normalize_shop_domain(shop_domain)
    now = current_time()

    clean_tags = [
        str(t).strip().lower()
        for t in (tags or [])
        if str(t).strip()
    ]

    doc = {
        "application_id": app_id,
        "shop_domain": norm_shop,
        "memory_type": str(memory_type).strip().lower(),
        "title": clean_title,
        "content": clean_content,
        "tags": clean_tags,
        "source": str(source).strip(),
        "status": "active",
        "created_at": now,
        "updated_at": now,
    }

    result = store_memory_collection.insert_one(doc)
    doc["_id"] = result.inserted_id
    return _safe_memory_dict(doc) or {}


def list_memories(
    application_id: str,
    shop_domain: str,
    *,
    memory_type: str | None = None,
    status: str = "active",
    limit: int = 50,
) -> list[dict[str, Any]]:
    """List memory records for the authenticated store."""
    if not application_id or not shop_domain:
        return []

    app_id = str(application_id).strip()
    norm_shop = normalize_shop_domain(shop_domain)

    query: dict[str, Any] = {
        "application_id": app_id,
        "shop_domain": norm_shop,
    }
    if status != "all":
        query["status"] = status
    if memory_type:
        query["memory_type"] = memory_type.strip().lower()

    safe_limit = max(1, min(int(limit), 100))
    cursor = store_memory_collection.find(query).sort("created_at", ASCENDING).limit(safe_limit)
    return [_safe_memory_dict(doc) for doc in cursor if doc]


def get_memory(
    application_id: str,
    shop_domain: str,
    memory_id: str,
) -> dict[str, Any] | None:
    """Get a single memory, strictly isolated by store."""
    oid = _parse_memory_id(memory_id)
    app_id = str(application_id).strip()
    norm_shop = normalize_shop_domain(shop_domain)

    doc = store_memory_collection.find_one({
        "_id": oid,
        "application_id": app_id,
        "shop_domain": norm_shop,
    })
    return _safe_memory_dict(doc)


def update_memory(
    application_id: str,
    shop_domain: str,
    memory_id: str,
    *,
    title: str | None = None,
    content: str | None = None,
    tags: list[str] | None = None,
    status: str | None = None,
) -> dict[str, Any] | None:
    """Edit or correct a memory, strictly enforcing store ownership."""
    oid = _parse_memory_id(memory_id)
    app_id = str(application_id).strip()
    norm_shop = normalize_shop_domain(shop_domain)

    updates: dict[str, Any] = {"updated_at": current_time()}
    if title is not None:
        clean_title = sanitize_memory_text(title)
        if not clean_title:
            raise ValueError("title cannot be empty.")
        updates["title"] = clean_title
    if content is not None:
        clean_content = sanitize_memory_text(content)
        if not clean_content:
            raise ValueError("content cannot be empty.")
        updates["content"] = clean_content
    if tags is not None:
        updates["tags"] = [str(t).strip().lower() for t in tags if str(t).strip()]
    if status is not None:
        updates["status"] = "active" if status == "active" else "archived"

    doc = store_memory_collection.find_one_and_update(
        {
            "_id": oid,
            "application_id": app_id,
            "shop_domain": norm_shop,
        },
        {"$set": updates},
        return_document=ReturnDocument.AFTER,
    )
    return _safe_memory_dict(doc)


def delete_memory(
    application_id: str,
    shop_domain: str,
    memory_id: str,
) -> bool:
    """Remove a memory record for the authenticated store."""
    oid = _parse_memory_id(memory_id)
    app_id = str(application_id).strip()
    norm_shop = normalize_shop_domain(shop_domain)

    res = store_memory_collection.delete_one({
        "_id": oid,
        "application_id": app_id,
        "shop_domain": norm_shop,
    })
    return res.deleted_count > 0


def search_relevant_memories(
    application_id: str,
    shop_domain: str,
    *,
    query_keywords: list[str] | None = None,
    tags: list[str] | None = None,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """
    Retrieve top-K active memories matching the given tags or keywords.
    General store preferences (empty tags or broad tags) are also included.
    Never loads unrelated store memories.
    """
    if not application_id or not shop_domain:
        return []

    app_id = str(application_id).strip()
    norm_shop = normalize_shop_domain(shop_domain)

    # Fetch all active memories for this store
    all_active = list_memories(app_id, norm_shop, status="active", limit=100)
    if not all_active:
        return []

    # Scoring mechanism:
    # - Tag matches: +3
    # - Keyword in title/content: +1 per match
    # - General preferences (tags == []): baseline score +1 (so general brand voice is available)
    search_terms = set()
    for t in (tags or []):
        if t and str(t).strip():
            search_terms.add(str(t).strip().lower())
    for kw in (query_keywords or []):
        if kw and str(kw).strip():
            search_terms.add(str(kw).strip().lower())

    scored_memories = []
    for mem in all_active:
        score = 0
        mem_tags = set(mem.get("tags") or [])
        mem_type = mem.get("memory_type")

        # Product-specific approved decision memories MUST NOT leak to different products
        if mem_type == "approved_decision":
            # Only consider relevant if explicit product tag or title matches
            common_tags = search_terms.intersection(mem_tags)
            if not common_tags:
                continue
            score += len(common_tags) * 4
        else:
            # Direct tag match
            common_tags = search_terms.intersection(mem_tags)
            score += len(common_tags) * 3

        # Text keyword match
        mem_text = f"{mem.get('title', '')} {mem.get('content', '')}".lower()
        for term in search_terms:
            if len(term) >= 3 and term in mem_text:
                score += 1

        # General brand preferences without narrow tags have a default baseline
        if not mem_tags and mem_type != "approved_decision":
            score += 1

        if score > 0 or not search_terms:
            scored_memories.append((score, mem))

    # Sort descending by score, then by recency
    scored_memories.sort(key=lambda item: item[0], reverse=True)
    return [m for _, m in scored_memories[:max(1, limit)]]
