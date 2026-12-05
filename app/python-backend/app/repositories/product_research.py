"""
Reusable Product Research Repository.

Responsibilities:
- Persist live research records in MongoDB scoped strictly by (application_id, store).
- Track source names, source URLs, timestamps, version, verification_status, and freshness.
- Reuse valid, fresh saved research for the same store/product to avoid redundant lookups.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from pymongo import DESCENDING

from app.db.mongodb import database
from app.schemas.shopify_connection import normalize_shop_domain

product_research_collection = database["product_research"]

RESEARCH_TTL_HOURS = 24


def _normalize_numeric_id(value: Any) -> str:
    return str(value or "").strip().rstrip("/").split("/")[-1]


def _extract_sources(research: dict[str, Any] | None) -> tuple[list[str], list[str]]:
    names: list[str] = []
    urls: list[str] = []
    for item in (research or {}).get("sources") or []:
        if isinstance(item, dict):
            name = str(item.get("title") or item.get("source") or item.get("name") or "").strip()
            url = str(item.get("url") or item.get("link") or "").strip()
            if name and name not in names:
                names.append(name)
            if url and url not in urls:
                urls.append(url)
        elif isinstance(item, str) and item.strip():
            if item.strip() not in urls:
                urls.append(item.strip())
    return names, urls


def save_product_research(
    *,
    shop_domain: str,
    application_id: str | None,
    product_id: str,
    product_handle: str = "",
    research_query: str = "",
    research_findings: dict[str, Any],
    evidence: dict[str, Any] | None = None,
    research_col=None,
) -> dict[str, Any]:
    col = research_col if research_col is not None else product_research_collection
    norm_shop = normalize_shop_domain(shop_domain) if shop_domain else ""
    num_pid = _normalize_numeric_id(product_id)
    now = datetime.now(timezone.utc)

    source_names, source_urls = _extract_sources(research_findings)
    existing_latest = col.find_one(
        {
            "store": norm_shop,
            "numeric_product_id": num_pid,
            **({"application_id": str(application_id).strip()} if application_id is not None else {}),
        },
        sort=[("research_version", DESCENDING)],
    )
    next_version = int((existing_latest or {}).get("research_version") or 0) + 1

    doc = {
        "store": norm_shop,
        "application_id": str(application_id).strip() if application_id is not None else None,
        "product_id": str(product_id),
        "numeric_product_id": num_pid,
        "product_handle": product_handle or "",
        "research_query": research_query,
        "research_findings": research_findings,
        "evidence": evidence or {},
        "source_names": source_names,
        "source_urls": source_urls,
        "research_timestamp": now,
        "research_version": next_version,
        "verification_status": (evidence or {}).get("validation_status", "unverified"),
        "freshness_status": "fresh",
    }
    res = col.insert_one(doc)
    doc["research_id"] = str(res.inserted_id)
    doc.pop("_id", None)
    return doc


def get_saved_product_research(
    *,
    shop_domain: str,
    application_id: str | None,
    product_id: str,
    max_age_hours: int = RESEARCH_TTL_HOURS,
    research_col=None,
) -> dict[str, Any] | None:
    col = research_col if research_col is not None else product_research_collection
    norm_shop = normalize_shop_domain(shop_domain) if shop_domain else ""
    num_pid = _normalize_numeric_id(product_id)

    query: dict[str, Any] = {
        "store": norm_shop,
        "numeric_product_id": num_pid,
    }
    if application_id is not None:
        query["application_id"] = str(application_id).strip()

    doc = col.find_one(query, sort=[("research_timestamp", DESCENDING)])
    if not doc:
        return None

    ts = doc.get("research_timestamp")
    is_fresh = False
    if isinstance(ts, datetime):
        ts_utc = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
        is_fresh = (datetime.now(timezone.utc) - ts_utc) <= timedelta(hours=max_age_hours)

    safe = dict(doc)
    safe["research_id"] = str(safe.pop("_id", ""))
    safe["freshness_status"] = "fresh" if is_fresh else "stale"
    return safe
