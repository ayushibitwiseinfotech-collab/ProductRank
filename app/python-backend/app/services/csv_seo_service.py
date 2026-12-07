"""CSV SEO Management service.

CSV upload, validation, chunked parsing, AI/SEO analysis, Before/After
comparison, selective field/row approval & rejection, and Optimized CSV
export all work independently of Shopify product matching.

Shopify matching is only required for the separate "Apply Approved Changes
to Shopify" action, which revalidates product identity, applies only
explicitly approved fields, and verifies every update via live read-back.

Persists all job/audit records in `audit_history` (`record_type = "csv_seo_job"`).
"""

from __future__ import annotations

import csv
from datetime import datetime, timezone
import html
import io
import re
from typing import Any, Iterator
from uuid import uuid4

from bson import ObjectId
from bson.errors import InvalidId
from pymongo import DESCENDING

from app.db.mongodb import audit_history_collection
from app.schemas.shopify_connection import normalize_shop_domain

RECORD_TYPE_CSV_SEO_JOB = "csv_seo_job"

MAX_CSV_BYTES = 10 * 1024 * 1024  # 10 MB
DEFAULT_CHUNK_SIZE = 50
ALLOWED_CSV_FIELDS = frozenset({
    "title",
    "descriptionHtml",
    "seo_title",
    "seo_description",
    "tags",
    "productType",
})

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

_HEADER_ALIASES: dict[str, str] = {
    "id": "product_id",
    "product id": "product_id",
    "product_id": "product_id",
    "shopify id": "product_id",
    "handle": "handle",
    "url handle": "handle",
    "title": "title",
    "product title": "title",
    "name": "title",
    "body": "descriptionHtml",
    "body (html)": "descriptionHtml",
    "body html": "descriptionHtml",
    "description": "descriptionHtml",
    "descriptionhtml": "descriptionHtml",
    "description_html": "descriptionHtml",
    "seo title": "seo_title",
    "seo_title": "seo_title",
    "metafield: title_tag [string]": "seo_title",
    "meta title": "seo_title",
    "seo description": "seo_description",
    "seo_description": "seo_description",
    "metafield: description_tag [string]": "seo_description",
    "meta description": "seo_description",
    "tags": "tags",
    "type": "productType",
    "product type": "productType",
    "producttype": "productType",
    "product_type": "productType",
    "category": "productType",
    "vendor": "vendor",
    "brand": "vendor",
    "sku": "sku",
    "variant sku": "variant_sku",
    "variant_sku": "variant_sku",
    "image src": "image_url",
    "image_src": "image_url",
    "image url": "image_url",
    "image_url": "image_url",
    "image": "image_url",
    "product image": "image_url",
    "featured image": "image_url",
    "image alt text": "image_alt",
    "image alt": "image_alt",
    "image_alt": "image_alt",
    "option1 name": "option1_name",
    "option1_name": "option1_name",
    "option 1 name": "option1_name",
    "option1 value": "option1_value",
    "option1_value": "option1_value",
    "option 1 value": "option1_value",
    "option2 name": "option2_name",
    "option2_name": "option2_name",
    "option 2 name": "option2_name",
    "option2 value": "option2_value",
    "option2_value": "option2_value",
    "option 2 value": "option2_value",
    "option3 name": "option3_name",
    "option3_name": "option3_name",
    "option 3 name": "option3_name",
    "option3 value": "option3_value",
    "option3_value": "option3_value",
    "option 3 value": "option3_value",
    "variant price": "variant_price",
    "variant_price": "variant_price",
    "price": "variant_price",
    "variant barcode": "variant_barcode",
    "variant_barcode": "variant_barcode",
    "barcode": "variant_barcode",
    "variant grams": "variant_grams",
    "variant_grams": "variant_grams",
    "weight": "variant_grams",
    "variant inventory qty": "variant_inventory_qty",
    "variant_inventory_qty": "variant_inventory_qty",
    "inventory qty": "variant_inventory_qty",
    "inventory_quantity": "variant_inventory_qty",
}


def sanitize_csv_cell(value: Any) -> str:
    """Neutralize spreadsheet formula injection (=, +, -, @, tab, CR)."""
    text = "" if value is None else str(value)
    if not text:
        return ""
    stripped = text.lstrip(" ")
    if text[0] in _FORMULA_PREFIXES or (stripped and stripped[0] in _FORMULA_PREFIXES):
        return "'" + text
    return text


def _strip_html(value: Any) -> str:
    if not value:
        return ""
    text = html.unescape(str(value))
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _normalize_handle(value: Any) -> str:
    return str(value or "").strip().lower()


def _normalize_product_id(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    if raw.startswith("gid://shopify/Product/"):
        return raw
    if raw.isdigit():
        return f"gid://shopify/Product/{raw}"
    return raw


def _parse_tags(value: Any) -> list[str]:
    if isinstance(value, list):
        seen: set[str] = set()
        out: list[str] = []
        for t in value:
            clean = str(t).strip()
            if clean and clean.lower() not in seen:
                seen.add(clean.lower())
                out.append(clean)
        return out
    raw = str(value or "").strip()
    if not raw:
        return []
    seen_s: set[str] = set()
    res: list[str] = []
    for part in raw.split(","):
        clean = part.strip()
        if clean and clean.lower() not in seen_s:
            seen_s.add(clean.lower())
            res.append(clean)
    return res


def validate_and_decode_csv(
    raw_bytes: bytes,
    *,
    filename: str = "upload.csv",
    content_type: str | None = None,
    max_bytes: int = MAX_CSV_BYTES,
) -> tuple[str, str]:
    """Validate file extension/type/size/encoding and return (decoded_text, encoding)."""
    clean_name = str(filename or "").strip()
    if not clean_name.lower().endswith(".csv"):
        raise ValueError("Invalid file type. Only .csv files are supported.")

    if content_type:
        ct = content_type.split(";")[0].strip().lower()
        allowed_ct = {
            "text/csv",
            "application/csv",
            "application/vnd.ms-excel",
            "text/plain",
            "application/octet-stream",
        }
        if ct not in allowed_ct:
            raise ValueError(f"Unsupported CSV content type: {ct}")

    if not raw_bytes or not raw_bytes.strip():
        raise ValueError("Uploaded CSV file is empty.")

    if len(raw_bytes) > max_bytes:
        raise ValueError(
            f"CSV file exceeds maximum allowed size of {max_bytes // (1024 * 1024)} MB."
        )

    if b"\x00" in raw_bytes:
        raise ValueError("Invalid CSV file: binary null bytes detected.")

    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = raw_bytes.decode(enc)
            return text, enc
        except UnicodeDecodeError:
            continue

    raise ValueError("Could not decode CSV file. Please save as UTF-8 CSV.")


def parse_csv_headers_and_rows(
    csv_text: str,
) -> tuple[list[str], dict[str, str], list[dict[str, Any]]]:
    """Parse CSV headers and rows. Works with Shopify or generic product CSVs."""
    stream = io.StringIO(csv_text)
    reader = csv.reader(stream)
    try:
        raw_headers = next(reader)
    except StopIteration:
        raise ValueError("CSV file has no header row.")

    headers = [str(h or "").strip() for h in raw_headers]
    if not any(headers):
        raise ValueError("CSV header row is empty.")

    header_map: dict[str, str] = {}
    for h in headers:
        canonical = _HEADER_ALIASES.get(h.lower())
        if canonical and canonical not in header_map:
            header_map[h] = canonical

    mapped_canonicals = set(header_map.values())
    if not (mapped_canonicals & {"handle", "product_id", "title", "sku", "variant_sku", "descriptionHtml"}):
        raise ValueError(
            "CSV must include at least one product column (e.g., Title, Handle, ID, SKU, or Description)."
        )

    rows: list[dict[str, Any]] = []
    for row_num, raw_row in enumerate(reader, start=2):
        if not any(str(cell or "").strip() for cell in raw_row):
            continue
        raw_dict: dict[str, str] = {}
        canonical_dict: dict[str, str] = {}
        for idx, h in enumerate(headers):
            val = raw_row[idx] if idx < len(raw_row) else ""
            raw_dict[h] = val
            canon = header_map.get(h)
            if canon and canon not in canonical_dict:
                canonical_dict[canon] = str(val or "").strip()
        rows.append({
            "row_number": row_num,
            "raw": raw_dict,
            "canonical": canonical_dict,
        })

    if not rows:
        raise ValueError("CSV file contains headers but no data rows.")

    return headers, header_map, rows


def iter_chunks(items: list[Any], chunk_size: int = DEFAULT_CHUNK_SIZE) -> Iterator[list[Any]]:
    size = max(1, int(chunk_size or DEFAULT_CHUNK_SIZE))
    for i in range(0, len(items), size):
        yield items[i : i + size]


def _extract_shopify_snapshot(product: dict[str, Any]) -> dict[str, Any]:
    seo = product.get("seo") if isinstance(product.get("seo"), dict) else {}
    tags_list = _parse_tags(product.get("tags") or [])
    return {
        "product_id": str(product.get("id") or ""),
        "handle": str(product.get("handle") or "").strip(),
        "title": str(product.get("title") or "").strip(),
        "descriptionHtml": str(product.get("descriptionHtml") or "").strip(),
        "seo_title": str(seo.get("title") or "").strip(),
        "seo_description": str(seo.get("description") or "").strip(),
        "tags": tags_list,
        "productType": str(product.get("productType") or "").strip(),
        "vendor": str(product.get("vendor") or "").strip(),
    }


def _build_shopify_lookup(products: list[dict[str, Any]]) -> dict[str, Any]:
    by_id: dict[str, dict[str, Any]] = {}
    by_handle: dict[str, dict[str, Any]] = {}
    by_title_counts: dict[str, int] = {}
    by_title: dict[str, dict[str, Any]] = {}

    for p in products:
        if not isinstance(p, dict) or not p.get("id"):
            continue
        pid = _normalize_product_id(p["id"])
        by_id[pid] = p
        handle = _normalize_handle(p.get("handle"))
        if handle:
            by_handle[handle] = p
        title_key = str(p.get("title") or "").strip().lower()
        if title_key:
            by_title_counts[title_key] = by_title_counts.get(title_key, 0) + 1
            by_title[title_key] = p

    unique_by_title = {k: v for k, v in by_title.items() if by_title_counts.get(k, 0) == 1}
    return {"by_id": by_id, "by_handle": by_handle, "by_title": unique_by_title}


def _match_row_to_product(canonical: dict[str, str], lookup: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    raw_pid = canonical.get("product_id", "")
    if raw_pid:
        norm_pid = _normalize_product_id(raw_pid)
        if norm_pid in lookup["by_id"]:
            return lookup["by_id"][norm_pid], "product_id"
        return None, "unmatched_id"

    handle = _normalize_handle(canonical.get("handle"))
    if handle:
        if handle in lookup["by_handle"]:
            return lookup["by_handle"][handle], "handle"
        return None, "unmatched_handle"

    title_key = str(canonical.get("title") or "").strip().lower()
    if title_key:
        if title_key in lookup["by_title"]:
            return lookup["by_title"][title_key], "title"
        return None, "unmatched_title"

    return None, "missing_identifier"


def _fit_seo_title(title: str, ptype: str, vendor: str, used_seo_titles: set[str], row_num: int) -> str:
    """Build a unique 50-60 character SEO title from verified product facts without stuffing."""
    base = re.sub(r"\s+", " ", str(title or "").strip())
    if not base:
        return ""
    parts = [base]
    if ptype and ptype.lower() not in base.lower():
        parts.append(ptype)
    if vendor and vendor.lower() not in base.lower() and vendor.lower() != ptype.lower():
        parts.append(vendor)

    candidate = " | ".join(parts)
    if len(candidate) < 50:
        for filler in ("Official Store Quality", "Shop Online Today", "Premium Selection"):
            extended = f"{candidate} - {filler}"
            if 50 <= len(extended) <= 60:
                candidate = extended
                break
            if len(extended) < 50:
                candidate = extended
            else:
                candidate = extended[:60].rsplit(" ", 1)[0].rstrip(" -|,;:")
                break

    if len(candidate) > 60:
        candidate = candidate[:60].rsplit(" ", 1)[0].rstrip(" -|,;:")
        if len(candidate) < 50 and len(base) <= 60:
            candidate = f"{base} | Shop Now"[:60]

    # Ensure uniqueness across the CSV batch
    final_cand = candidate
    if final_cand.lower() in used_seo_titles:
        suffix = f" #{row_num}"
        trimmed = final_cand[: max(10, 60 - len(suffix))].rstrip(" -|,;:")
        final_cand = f"{trimmed}{suffix}"
    used_seo_titles.add(final_cand.lower())
    return final_cand


def _fit_meta_description(
    title: str,
    ptype: str,
    vendor: str,
    desc_text: str,
    tags: list[str],
    instructions: str = "",
) -> str:
    """Build a 140-160 character meta description from verified product facts only."""
    segments: list[str] = []
    if title:
        segments.append(title)
    if ptype and ptype.lower() not in title.lower():
        segments.append(f"({ptype})")
    if vendor and vendor.lower() not in title.lower():
        segments.append(f"by {vendor}")

    lead = " ".join(segments).strip()
    body_parts: list[str] = []
    if lead:
        body_parts.append(f"Explore {lead}.")
    if desc_text:
        clean_desc = re.sub(r"\s+", " ", desc_text).strip().rstrip(".")
        body_parts.append(f"{clean_desc}.")
    if tags:
        clean_tags = [t for t in tags[:4] if t.lower() not in (desc_text or "").lower()]
        if clean_tags:
            body_parts.append(f"Highlights: {', '.join(clean_tags)}.")
    if instructions.strip():
        body_parts.append(instructions.strip().rstrip(".") + ".")

    text = " ".join(body_parts).strip()
    if len(text) < 140:
        pad = " Available now with verified catalog details for easy online ordering and fast store fulfillment."
        text = (text + pad).strip()
    if len(text) > 160:
        text = text[:157].rsplit(" ", 1)[0].rstrip(".,;:") + "..."
    return text


def _analyze_csv_row(
    csv_canon: dict[str, str],
    target_fields: list[str],
    used_seo_titles: set[str],
    row_num: int,
    instructions: str = "",
) -> tuple[dict[str, Any], dict[str, Any], dict[str, str], list[str]]:
    """Analyze a single CSV row independently of Shopify and generate Before/After proposals."""
    orig_title = csv_canon.get("title", "").strip()
    orig_desc_raw = csv_canon.get("descriptionHtml", "").strip()
    orig_desc_text = _strip_html(orig_desc_raw)
    orig_seo_title = csv_canon.get("seo_title", "").strip()
    orig_seo_desc = csv_canon.get("seo_description", "").strip()
    orig_tags = _parse_tags(csv_canon.get("tags"))
    orig_type = csv_canon.get("productType", "").strip()
    vendor = csv_canon.get("vendor", "").strip()

    original_values = {
        "title": orig_title,
        "descriptionHtml": orig_desc_raw,
        "seo_title": orig_seo_title,
        "seo_description": orig_seo_desc,
        "tags": orig_tags,
        "productType": orig_type,
    }

    proposed: dict[str, Any] = {}
    reasons: dict[str, str] = {}
    issues: list[str] = []

    effective_title = orig_title or csv_canon.get("handle", "").replace("-", " ").title() or "Product"

    for field in target_fields:
        if field == "title":
            if not orig_title:
                issues.append("Missing product title in CSV.")
            elif len(orig_title) < 10:
                issues.append("Product title is very short.")
                suffix = f" - {orig_type}" if orig_type and orig_type.lower() not in orig_title.lower() else ""
                if suffix:
                    proposed["title"] = f"{orig_title}{suffix}"[:255]
                    reasons["title"] = "Expanded short title using existing product type."

        elif field == "descriptionHtml":
            if len(orig_desc_text) < 40:
                issues.append("Product description is missing or too short for SEO.")
                parts = [effective_title]
                if orig_type:
                    parts.append(f"({orig_type})")
                if vendor:
                    parts.append(f"from {vendor}")
                if orig_desc_text:
                    parts.append(f"- {orig_desc_text}")
                if orig_tags:
                    parts.append(f"Tags: {', '.join(orig_tags[:5])}.")
                if instructions.strip():
                    parts.append(instructions.strip())
                draft = " ".join(parts).strip()
                if draft and draft != orig_desc_text:
                    proposed["descriptionHtml"] = f"<p>{html.escape(draft)}</p>"
                    reasons["descriptionHtml"] = "Improved product description using verified CSV facts."

        elif field == "seo_title":
            if not orig_seo_title or len(orig_seo_title) < 50 or len(orig_seo_title) > 60:
                issues.append("SEO title is missing or outside 50-60 character target.")
                cand = _fit_seo_title(effective_title, orig_type, vendor, used_seo_titles, row_num)
                if cand and cand != orig_seo_title:
                    proposed["seo_title"] = cand
                    reasons["seo_title"] = f"Generated unique SEO title ({len(cand)} chars)."

        elif field == "seo_description":
            if not orig_seo_desc or len(orig_seo_desc) < 140 or len(orig_seo_desc) > 160:
                issues.append("Meta description is missing or outside 140-160 character target.")
                cand = _fit_meta_description(
                    effective_title,
                    orig_type,
                    vendor,
                    orig_desc_text,
                    orig_tags,
                    instructions=instructions,
                )
                if cand and cand != orig_seo_desc:
                    proposed["seo_description"] = cand
                    reasons["seo_description"] = f"Generated meta description ({len(cand)} chars) from existing facts."

        elif field == "tags":
            if len(orig_tags) < 2:
                issues.append("Product has fewer than 2 non-repetitive tags.")
                candidates = list(orig_tags)
                for raw_tok in [orig_type, vendor]:
                    clean_tok = str(raw_tok or "").strip()
                    if clean_tok and clean_tok.lower() not in {t.lower() for t in candidates}:
                        candidates.append(clean_tok)
                for word in re.findall(r"[A-Za-z0-9]{4,}", effective_title):
                    if word.lower() not in {t.lower() for t in candidates} and len(candidates) < 5:
                        candidates.append(word.lower())
                if candidates and candidates != orig_tags:
                    proposed["tags"] = candidates
                    reasons["tags"] = f"Suggested {len(candidates)} relevant, non-repetitive tags."

        elif field == "productType":
            if not orig_type:
                issues.append("Missing product type.")
                inferred = ""
                if orig_tags:
                    inferred = orig_tags[0].title()
                if inferred:
                    proposed["productType"] = inferred
                    reasons["productType"] = "Suggested product type from existing CSV tags."

    return original_values, proposed, reasons, issues


def _compute_job_counts(
    items: list[dict[str, Any]],
    chunks_processed: int,
    *,
    exported_count: int = 0,
) -> tuple[dict[str, int], dict[str, int]]:
    csv_counts = {
        "uploaded_rows": len(items),
        "analyzed": sum(1 for i in items if i.get("analyzed")),
        "recommendations_generated": sum(1 for i in items if i.get("proposed_values")),
        "awaiting_approval": sum(1 for i in items if i.get("csv_approval_status") == "pending"),
        "approved": sum(1 for i in items if i.get("csv_approval_status") in {"approved", "partially_approved"}),
        "rejected": sum(1 for i in items if i.get("csv_approval_status") == "rejected"),
        "exported": int(exported_count),
        "chunks_processed": chunks_processed,
    }
    ready_to_update = sum(
        1
        for i in items
        if i.get("shopify_match_status") == "matched"
        and i.get("csv_approval_status") in {"approved", "partially_approved"}
        and i.get("shopify_sync_status") in {"matched", "ready_to_apply", "ready_to_update"}
    )
    ready_to_create = sum(
        1
        for i in items
        if i.get("shopify_match_status") == "unmatched"
        and i.get("csv_approval_status") in {"approved", "partially_approved"}
        and i.get("shopify_sync_status") in {"unmatched", "ready_to_create"}
    )
    shopify_counts = {
        "matched": sum(1 for i in items if i.get("shopify_match_status") == "matched"),
        "unmatched": sum(1 for i in items if i.get("shopify_match_status") == "unmatched"),
        "ready_to_update": ready_to_update,
        "ready_to_create": ready_to_create,
        "ready_to_apply": ready_to_update,
        "applied": sum(
            1
            for i in items
            if i.get("creation_mode") != "created"
            and i.get("shopify_sync_status") in {"applied", "verified"}
        ),
        "created": sum(
            1
            for i in items
            if i.get("creation_mode") == "created"
            and i.get("shopify_sync_status") in {"created", "verified", "verification_pending"}
        ),
        "verified": sum(1 for i in items if i.get("shopify_sync_status") == "verified"),
        "failed": sum(1 for i in items if i.get("shopify_sync_status") == "failed"),
        "verification_pending": sum(1 for i in items if i.get("shopify_sync_status") == "verification_pending"),
    }
    return csv_counts, shopify_counts


def _compute_job_status(csv_counts: dict[str, int], shopify_counts: dict[str, int]) -> str:
    """Single consistent backend job-state model separating CSV approval from Shopify sync."""
    if shopify_counts.get("verification_pending", 0) > 0:
        return "verification_pending"
    if shopify_counts.get("failed", 0) > 0 and shopify_counts.get("verified", 0) == 0:
        return "failed"
    if (
        shopify_counts.get("verified", 0) > 0
        and shopify_counts.get("ready_to_update", 0) == 0
        and shopify_counts.get("ready_to_create", 0) == 0
        and shopify_counts.get("failed", 0) == 0
    ):
        return "completed"
    if shopify_counts.get("verified", 0) > 0:
        return "partially_completed"
    if csv_counts.get("approved", 0) > 0 and csv_counts.get("awaiting_approval", 0) == 0:
        return "approved"
    if csv_counts.get("approved", 0) > 0:
        return "partially_approved"
    if csv_counts.get("rejected", 0) > 0 and csv_counts.get("awaiting_approval", 0) == 0:
        return "rejected"
    if csv_counts.get("awaiting_approval", 0) > 0:
        return "awaiting_approval"
    return "completed"


def _strip_default_title(value: Any) -> str:
    text = str(value or "").strip()
    if text.lower() in {"default title", "(default title)"}:
        return ""
    text = re.sub(r"\s*\(Default Title\)\s*$", "", text, flags=re.IGNORECASE).strip()
    return text


def _extract_shopify_image_url(product: dict[str, Any] | None) -> str:
    if not isinstance(product, dict):
        return ""
    featured = product.get("featuredImage")
    if isinstance(featured, dict) and featured.get("url"):
        return str(featured["url"]).strip()
    image = product.get("image")
    if isinstance(image, dict) and (image.get("src") or image.get("url")):
        return str(image.get("src") or image.get("url")).strip()
    images = product.get("images")
    nodes = images.get("nodes", []) if isinstance(images, dict) else (images if isinstance(images, list) else [])
    for node in nodes:
        if isinstance(node, dict) and (node.get("url") or node.get("src")):
            return str(node.get("url") or node.get("src")).strip()
    return ""


def _extract_shopify_variants(product: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(product, dict):
        return []
    variants_raw = product.get("variants")
    nodes = (
        variants_raw.get("nodes", [])
        if isinstance(variants_raw, dict)
        else (variants_raw if isinstance(variants_raw, list) else [])
    )
    extracted: list[dict[str, Any]] = []
    for idx, v in enumerate(nodes, start=1):
        if not isinstance(v, dict):
            continue
        selected_opts = v.get("selectedOptions") or []
        option_values = [
            {
                "optionName": str(o.get("name") or "").strip(),
                "name": str(o.get("value") or "").strip(),
            }
            for o in selected_opts
            if isinstance(o, dict)
            and str(o.get("name") or "").strip()
            and str(o.get("value") or "").strip()
            and str(o.get("value") or "").strip().lower() != "default title"
        ]
        raw_title = str(v.get("title") or "").strip()
        display_title = _strip_default_title(raw_title)
        if not display_title and option_values:
            display_title = " / ".join(o["name"] for o in option_values)
        extracted.append({
            "variant_key": f"existing_{idx}",
            "variant_id": str(v.get("id") or ""),
            "title": display_title or "Default",
            "is_default": raw_title.lower() == "default title" and not option_values,
            "optionValues": option_values,
            "sku": str(v.get("sku") or "").strip(),
            "price": str(v.get("price") or "").strip(),
            "barcode": str(v.get("barcode") or "").strip(),
            "inventory_quantity": v.get("inventoryQuantity") if v.get("inventoryQuantity") is not None else v.get("inventory_quantity"),
            "weight": v.get("weight"),
        })
    return extracted


def _variant_combo_key(option_values: list[dict[str, Any]]) -> tuple[tuple[str, str], ...]:
    pairs = []
    for opt in option_values or []:
        if not isinstance(opt, dict):
            continue
        oname = str(opt.get("optionName") or opt.get("name_key") or "").strip().lower()
        oval = str(opt.get("name") or opt.get("value") or "").strip().lower()
        if oname and oval:
            pairs.append((oname, oval))
    return tuple(sorted(pairs))


def _parse_optional_non_negative_float(raw: Any) -> str | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        val = float(text)
    except ValueError:
        return None
    if val < 0:
        return None
    return f"{val:.2f}"


def _parse_optional_int(raw: Any) -> int | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return int(float(text))
    except ValueError:
        return None


def _parse_csv_row_variants(canon: dict[str, str], row_num: int) -> list[dict[str, Any]]:
    """Parse optional CSV variant columns without inventing missing options or commercial fields."""
    option_values: list[dict[str, str]] = []
    for idx in (1, 2, 3):
        oname = str(canon.get(f"option{idx}_name") or "").strip()
        oval = str(canon.get(f"option{idx}_value") or "").strip()
        if oname and oval and oval.lower() != "default title":
            option_values.append({"optionName": oname, "name": oval})
    if not option_values:
        return []

    price = _parse_optional_non_negative_float(canon.get("variant_price"))
    sku = str(canon.get("variant_sku") or canon.get("sku") or "").strip()
    barcode = str(canon.get("variant_barcode") or "").strip()
    weight = _parse_optional_non_negative_float(canon.get("variant_grams"))
    inventory_qty = _parse_optional_int(canon.get("variant_inventory_qty"))

    return [{
        "variant_id": f"var_{row_num}_1",
        "source": "csv",
        "title": " / ".join(o["name"] for o in option_values),
        "optionValues": option_values,
        "price": price,
        "sku": sku,
        "barcode": barcode,
        "weight": weight,
        "inventory_quantity": inventory_qty,
        "approval_status": "pending",
        "shopify_status": "pending",
        "error": None,
    }]


def _build_initial_image_state(canon: dict[str, str], matched_prod: dict[str, Any] | None) -> dict[str, Any]:
    csv_img = str(canon.get("image_url") or "").strip()
    shopify_img = _extract_shopify_image_url(matched_prod)
    existing_img = shopify_img or csv_img
    return {
        "csv_image_url": csv_img,
        "shopify_image_url": shopify_img,
        "existing_image_url": existing_img,
        "has_existing_image": bool(existing_img),
        "image_alt": str(canon.get("image_alt") or "").strip(),
        "generated_image_id": None,
        "generated_image_url": None,
        "generated_prompt": None,
        "image_source": None,
        "image_generation_status": "none",
        "image_approval_status": "none",
        "image_upload_status": "none",
        "shopify_media_id": None,
        "image_upload_audit_id": None,
        "image_error": None,
    }


def _compute_media_and_variant_counts(items: list[dict[str, Any]]) -> tuple[dict[str, int], dict[str, int]]:
    products_with_images = 0
    products_missing_images = 0
    images_generated = 0
    images_awaiting_approval = 0
    images_approved = 0
    images_uploaded = 0
    images_verified = 0
    images_failed = 0

    products_with_variants = 0
    proposed_variants = 0
    approved_variants = 0
    variants_created = 0
    variants_verified = 0
    variants_failed = 0

    for item in items:
        img = item.get("image_state") or {}
        has_any_img = bool(img.get("existing_image_url") or img.get("generated_image_id"))
        if has_any_img:
            products_with_images += 1
        else:
            products_missing_images += 1

        if img.get("generated_image_id"):
            images_generated += 1
        if img.get("image_approval_status") == "pending_approval":
            images_awaiting_approval += 1
        elif img.get("image_approval_status") == "approved":
            images_approved += 1

        up_status = img.get("image_upload_status")
        if up_status in {"uploaded", "verified", "verification_pending"}:
            images_uploaded += 1
        if up_status == "verified":
            images_verified += 1
        elif up_status in {"failed", "manual_review"}:
            images_failed += 1

        existing_vars = item.get("existing_variants") or []
        prop_vars = item.get("proposed_variants") or []
        meaningful_existing = [v for v in existing_vars if not v.get("is_default")]
        if meaningful_existing or prop_vars:
            products_with_variants += 1
        proposed_variants += len(prop_vars)
        for pv in prop_vars:
            if pv.get("approval_status") == "approved":
                approved_variants += 1
            vs = pv.get("shopify_status")
            if vs in {"created", "verified", "verification_pending"}:
                variants_created += 1
            if vs == "verified":
                variants_verified += 1
            elif vs == "failed":
                variants_failed += 1

    image_counts = {
        "products_with_images": products_with_images,
        "products_missing_images": products_missing_images,
        "images_generated": images_generated,
        "images_awaiting_approval": images_awaiting_approval,
        "images_approved": images_approved,
        "images_uploaded": images_uploaded,
        "images_verified": images_verified,
        "images_failed": images_failed,
    }
    variant_counts = {
        "products_with_variants": products_with_variants,
        "proposed_variants": proposed_variants,
        "approved_variants": approved_variants,
        "variants_created": variants_created,
        "variants_verified": variants_verified,
        "variants_failed": variants_failed,
    }
    return image_counts, variant_counts


def _persist_csv_job_state(
    col: Any,
    oid: ObjectId,
    job: dict[str, Any],
    items: list[dict[str, Any]],
) -> tuple[dict[str, int], dict[str, int], dict[str, int], dict[str, int], str]:
    chunks = int((job.get("csv_counts") or {}).get("chunks_processed") or 1)
    exported_prev = int((job.get("csv_counts") or {}).get("exported") or 0)
    csv_counts, shopify_counts = _compute_job_counts(items, chunks, exported_count=exported_prev)
    image_counts, variant_counts = _compute_media_and_variant_counts(items)
    job_status = _compute_job_status(csv_counts, shopify_counts)
    missing_count = image_counts["products_missing_images"]
    missing_notice = (
        f"{missing_count} product(s) in this CSV have no image. You can still review, approve, and export SEO, or generate/attach images below."
        if missing_count > 0
        else None
    )
    now = datetime.now(timezone.utc)
    merged_counts = {**csv_counts, **shopify_counts, **image_counts, **variant_counts}
    col.update_one(
        {"_id": oid},
        {
            "$set": {
                "items": items,
                "csv_counts": csv_counts,
                "shopify_counts": shopify_counts,
                "image_counts": image_counts,
                "variant_counts": variant_counts,
                "counts": merged_counts,
                "missing_image_notice": missing_notice,
                "status": job_status,
                "updated_at": now,
            }
        },
    )
    job["items"] = items
    job["csv_counts"] = csv_counts
    job["shopify_counts"] = shopify_counts
    job["image_counts"] = image_counts
    job["variant_counts"] = variant_counts
    job["counts"] = merged_counts
    job["missing_image_notice"] = missing_notice
    job["status"] = job_status
    job["updated_at"] = now
    job["job_id"] = str(oid)
    job["_id"] = str(oid)
    return csv_counts, shopify_counts, image_counts, variant_counts, job_status


async def create_csv_seo_job(
    *,
    raw_bytes: bytes,
    filename: str,
    content_type: str | None = None,
    shopify_client: Any = None,
    application_id: str,
    shop_domain: str,
    target_fields: list[str] | None = None,
    instructions: str = "",
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Validate CSV, analyze all rows independently of Shopify, and optionally tag Shopify matches."""
    norm_shop = normalize_shop_domain(shop_domain)
    col = audit_col if audit_col is not None else audit_history_collection

    csv_text, encoding = validate_and_decode_csv(
        raw_bytes,
        filename=filename,
        content_type=content_type,
    )
    headers, header_map, rows = parse_csv_headers_and_rows(csv_text)

    requested_fields = [
        f
        for f in (target_fields or ["title", "descriptionHtml", "seo_title", "seo_description", "tags", "productType"])
        if f in ALLOWED_CSV_FIELDS
    ]
    if not requested_fields:
        requested_fields = ["seo_title", "seo_description"]

    # Best-effort Shopify catalog lookup ONLY for status tagging; never blocks CSV analysis
    lookup = {"by_id": {}, "by_handle": {}, "by_title": {}}
    if shopify_client is not None:
        try:
            if hasattr(shopify_client, "scan_all_products"):
                scan_res = await shopify_client.scan_all_products()
                catalog_products = scan_res.get("products", []) if isinstance(scan_res, dict) else (scan_res or [])
            elif hasattr(shopify_client, "get_all_products"):
                catalog_products = await shopify_client.get_all_products()
            else:
                catalog_products = await shopify_client.get_products(limit=250)
            lookup = _build_shopify_lookup(catalog_products or [])
        except Exception:
            lookup = {"by_id": {}, "by_handle": {}, "by_title": {}}

    used_seo_titles: set[str] = set()
    items: list[dict[str, Any]] = []
    chunks_processed = 0

    for chunk in iter_chunks(rows, chunk_size=chunk_size):
        chunks_processed += 1
        for row in chunk:
            row_num = row["row_number"]
            canon = row["canonical"]
            raw_row = row["raw"]

            original_values, proposed_updates, field_reasons, issues = _analyze_csv_row(
                canon,
                requested_fields,
                used_seo_titles,
                row_num,
                instructions=instructions,
            )

            matched_prod, match_reason = _match_row_to_product(canon, lookup)
            shopify_match_status = "matched" if matched_prod is not None else "unmatched"
            has_changes = bool(proposed_updates)
            image_state = _build_initial_image_state(canon, matched_prod)
            existing_variants = _extract_shopify_variants(matched_prod)
            proposed_variants = _parse_csv_row_variants(canon, row_num)

            items.append({
                "row_id": f"row_{row_num}",
                "row_number": row_num,
                "analyzed": True,
                "handle": canon.get("handle", ""),
                "title": original_values["title"] or canon.get("handle", "") or f"Row {row_num}",
                "original_values": original_values,
                "csv_values": canon,
                "proposed_values": proposed_updates,
                "approved_fields": {},
                "rejected_fields": [],
                "field_reasons": field_reasons,
                "issues": issues,
                "csv_approval_status": "pending" if has_changes else "no_changes",
                "shopify_match_status": shopify_match_status,
                "shopify_match_by": match_reason,
                "product_id": str(matched_prod["id"]) if matched_prod is not None else None,
                "creation_eligible": matched_prod is None,
                "creation_mode": None,
                "shopify_sync_status": "matched" if matched_prod is not None else "unmatched",
                "verified_values": {},
                "applied_fields": [],
                "failed_fields": [],
                "error": None,
                "image_state": image_state,
                "existing_variants": existing_variants,
                "proposed_variants": proposed_variants,
                "raw_row": raw_row,
            })

    csv_counts, shopify_counts = _compute_job_counts(items, chunks_processed)
    image_counts, variant_counts = _compute_media_and_variant_counts(items)
    missing_count = image_counts["products_missing_images"]
    missing_notice = (
        f"{missing_count} product(s) in this CSV have no image. You can still review, approve, and export SEO, or generate/attach images below."
        if missing_count > 0
        else None
    )
    now = datetime.now(timezone.utc)
    job_doc = {
        "record_type": RECORD_TYPE_CSV_SEO_JOB,
        "operation_id": f"csvseo_{uuid4().hex[:12]}",
        "application_id": str(application_id),
        "store": norm_shop,
        "filename": filename,
        "encoding": encoding,
        "headers": headers,
        "header_map": header_map,
        "target_fields": requested_fields,
        "chunk_size": max(1, int(chunk_size or DEFAULT_CHUNK_SIZE)),
        "status": "awaiting_approval" if csv_counts["awaiting_approval"] > 0 else "completed",
        "csv_counts": csv_counts,
        "shopify_counts": shopify_counts,
        "image_counts": image_counts,
        "variant_counts": variant_counts,
        "counts": {**csv_counts, **shopify_counts, **image_counts, **variant_counts},
        "missing_image_notice": missing_notice,
        "items": items,
        "created_at": now,
        "updated_at": now,
    }
    res = col.insert_one(job_doc)
    job_doc["job_id"] = str(res.inserted_id)
    job_doc["_id"] = job_doc["job_id"]
    return job_doc


def _load_csv_job(job_id: str, *, shop_domain: str, application_id: str, col: Any) -> tuple[ObjectId, dict[str, Any]]:
    try:
        oid = ObjectId(job_id)
    except (InvalidId, TypeError) as exc:
        raise ValueError(f"Invalid CSV SEO job ID: {job_id}") from exc
    norm_shop = normalize_shop_domain(shop_domain)
    doc = col.find_one({
        "_id": oid,
        "record_type": RECORD_TYPE_CSV_SEO_JOB,
        "store": norm_shop,
        "application_id": str(application_id),
    })
    if not doc:
        raise ValueError(f"CSV SEO job not found: {job_id}")
    return oid, doc


def decide_csv_seo_proposals(
    *,
    job_id: str,
    decisions: list[dict[str, Any]],
    application_id: str,
    shop_domain: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Explicitly approve or reject individual rows or individual fields without requiring Shopify."""
    if not decisions:
        raise ValueError("Provide at least one row or field decision.")
    col = audit_col if audit_col is not None else audit_history_collection
    oid, job = _load_csv_job(job_id, shop_domain=shop_domain, application_id=application_id, col=col)
    items = list(job.get("items") or [])
    by_row = {str(it.get("row_id") or ""): it for it in items}

    for entry in decisions:
        if not isinstance(entry, dict) or not entry.get("row_id"):
            continue
        row_id = str(entry["row_id"])
        item = by_row.get(row_id)
        if not item:
            continue
        if item.get("shopify_sync_status") == "verified":
            raise ValueError(f"Row {row_id} has already been applied and verified on Shopify.")

        action = str(entry.get("action") or "").lower()
        proposed = item.get("proposed_values") or {}

        if action == "reject":
            fields = entry.get("fields")
            if isinstance(fields, list) and fields:
                rej = set(item.get("rejected_fields") or [])
                app_fields = dict(item.get("approved_fields") or {})
                for f in fields:
                    if f in proposed:
                        rej.add(f)
                        app_fields.pop(f, None)
                item["rejected_fields"] = sorted(rej)
                item["approved_fields"] = app_fields
                if app_fields:
                    item["csv_approval_status"] = "partially_approved"
                elif len(rej) >= len(proposed):
                    item["csv_approval_status"] = "rejected"
                else:
                    item["csv_approval_status"] = "pending"
            else:
                item["approved_fields"] = {}
                item["rejected_fields"] = list(proposed.keys())
                item["csv_approval_status"] = "rejected"
        elif action == "approve":
            approved_fields_in = entry.get("approved_fields")
            if isinstance(approved_fields_in, dict) and approved_fields_in:
                clean_approved = {
                    k: v for k, v in approved_fields_in.items() if k in ALLOWED_CSV_FIELDS
                }
            else:
                clean_approved = dict(proposed)

            if not clean_approved:
                continue
            app_fields = dict(item.get("approved_fields") or {})
            app_fields.update(clean_approved)
            rej = [f for f in (item.get("rejected_fields") or []) if f not in app_fields]
            item["approved_fields"] = app_fields
            item["rejected_fields"] = rej
            if len(app_fields) >= len(proposed):
                item["csv_approval_status"] = "approved"
            else:
                item["csv_approval_status"] = "partially_approved"
            if item.get("shopify_match_status") == "matched" and item.get("shopify_sync_status") == "matched":
                item["shopify_sync_status"] = "ready_to_update"
            elif item.get("shopify_match_status") == "unmatched" and item.get("shopify_sync_status") == "unmatched":
                item["shopify_sync_status"] = "ready_to_create"
        else:
            raise ValueError(f"Unsupported decision action '{action}'. Use 'approve' or 'reject'.")

    chunks = int((job.get("csv_counts") or {}).get("chunks_processed") or 1)
    exported_prev = int((job.get("csv_counts") or {}).get("exported") or 0)
    csv_counts, shopify_counts = _compute_job_counts(items, chunks, exported_count=exported_prev)
    job_status = _compute_job_status(csv_counts, shopify_counts)
    now = datetime.now(timezone.utc)
    col.update_one(
        {"_id": oid},
        {
            "$set": {
                "items": items,
                "csv_counts": csv_counts,
                "shopify_counts": shopify_counts,
                "counts": {**csv_counts, **shopify_counts},
                "status": job_status,
                "updated_at": now,
            }
        },
    )
    job["items"] = items
    job["csv_counts"] = csv_counts
    job["shopify_counts"] = shopify_counts
    job["counts"] = {**csv_counts, **shopify_counts}
    job["status"] = job_status
    job["job_id"] = str(oid)
    job["_id"] = str(oid)
    return {"job": job}


def _build_shopify_product_updates(selected_fields: dict[str, Any], original_values: dict[str, Any]) -> dict[str, Any]:
    updates: dict[str, Any] = {}
    seo_payload: dict[str, str] = {}

    if "title" in selected_fields:
        updates["title"] = str(selected_fields["title"])
    if "descriptionHtml" in selected_fields:
        updates["descriptionHtml"] = str(selected_fields["descriptionHtml"])
    if "productType" in selected_fields:
        updates["productType"] = str(selected_fields["productType"])
    if "tags" in selected_fields:
        updates["tags"] = _parse_tags(selected_fields["tags"])
    if "seo_title" in selected_fields:
        seo_payload["title"] = str(selected_fields["seo_title"])
    if "seo_description" in selected_fields:
        seo_payload["description"] = str(selected_fields["seo_description"])
    if seo_payload:
        if "title" not in seo_payload:
            seo_payload["title"] = str(original_values.get("seo_title") or "")
        if "description" not in seo_payload:
            seo_payload["description"] = str(original_values.get("seo_description") or "")
        updates["seo"] = seo_payload
    return updates


def _verify_product_readback(
    saved_product: dict[str, Any],
    selected_fields: dict[str, Any],
) -> tuple[bool, list[str], dict[str, Any]]:
    snap = _extract_shopify_snapshot(saved_product)
    failed: list[str] = []
    for field, expected in selected_fields.items():
        if field == "tags":
            exp_set = {t.strip().lower() for t in _parse_tags(expected) if t.strip()}
            obs_set = {t.strip().lower() for t in (snap.get("tags") or []) if str(t).strip()}
            if exp_set != obs_set:
                failed.append(field)
        elif field == "descriptionHtml":
            if " ".join(_strip_html(expected).split()) != " ".join(_strip_html(snap["descriptionHtml"]).split()):
                failed.append(field)
        else:
            exp_norm = " ".join(str(expected or "").split())
            obs_norm = " ".join(str(snap.get(field) or "").split())
            if exp_norm != obs_norm:
                failed.append(field)
    return len(failed) == 0, failed, snap


async def apply_csv_seo_proposals(
    *,
    job_id: str,
    approved: bool,
    approved_items: list[dict[str, Any]] | None = None,
    shopify_client: Any,
    application_id: str,
    shop_domain: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Separate Shopify action: match existing Shopify products, apply approved fields, and verify via read-back."""
    if not approved:
        raise ValueError("Explicit merchant approval is required before updating Shopify.")
    if not shopify_client:
        raise ValueError("Shopify client is required.")

    col = audit_col if audit_col is not None else audit_history_collection
    oid, job = _load_csv_job(job_id, shop_domain=shop_domain, application_id=application_id, col=col)
    items = list(job.get("items") or [])

    explicit_map: dict[str, dict[str, Any]] = {}
    for entry in approved_items or []:
        if isinstance(entry, dict) and entry.get("row_id"):
            fields = entry.get("approved_fields") or {}
            if isinstance(fields, dict) and fields:
                explicit_map[str(entry["row_id"])] = {
                    k: v for k, v in fields.items() if k in ALLOWED_CSV_FIELDS
                }

    # Build fresh Shopify lookup to match & revalidate identity right before mutation
    if hasattr(shopify_client, "scan_all_products"):
        scan_res = await shopify_client.scan_all_products()
        catalog_products = scan_res.get("products", []) if isinstance(scan_res, dict) else (scan_res or [])
    elif hasattr(shopify_client, "get_all_products"):
        catalog_products = await shopify_client.get_all_products()
    else:
        catalog_products = await shopify_client.get_products(limit=250)
    lookup = _build_shopify_lookup(catalog_products or [])

    targets: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for item in items:
        row_id = str(item.get("row_id") or "")
        if explicit_map:
            if row_id not in explicit_map:
                continue
            selected_fields = explicit_map[row_id]
        else:
            if item.get("csv_approval_status") not in {"approved", "partially_approved"}:
                continue
            selected_fields = dict(item.get("approved_fields") or {})
        if not selected_fields:
            continue

        if item.get("shopify_sync_status") == "verified":
            raise ValueError(f"Row {row_id} has already been approved and verified on Shopify.")
        if item.get("shopify_sync_status") == "verification_pending":
            raise ValueError(f"Row {row_id} is verification_pending; do not repeat Shopify mutation.")

        targets.append((item, selected_fields))

    if not targets:
        raise ValueError("No approved CSV proposals are selected for Shopify application.")

    applied_count = 0
    verified_count = 0
    failed_count = 0
    unmatched_count = 0

    for item, selected_fields in targets:
        # Re-match / revalidate product identity immediately before mutation
        matched_prod, match_reason = _match_row_to_product(item.get("csv_values") or {}, lookup)
        if matched_prod is None:
            item["shopify_match_status"] = "unmatched"
            item["shopify_sync_status"] = "unmatched"
            item["error"] = (
                "No existing Shopify product matched this row. "
                "You can still download it in the Optimized CSV, but it cannot be applied as an existing-product update."
            )
            unmatched_count += 1
            continue

        pid = str(matched_prod["id"])
        item["product_id"] = pid
        item["shopify_match_status"] = "matched"
        item["shopify_match_by"] = match_reason
        item["approved_fields"] = selected_fields
        item["csv_approval_status"] = (
            "approved"
            if len(selected_fields) >= len(item.get("proposed_values") or {})
            else "partially_approved"
        )

        shopify_before = _extract_shopify_snapshot(matched_prod)
        updates = _build_shopify_product_updates(selected_fields, shopify_before)
        if not updates:
            continue

        item["applied_fields"] = list(selected_fields.keys())
        try:
            mut_res = await shopify_client.update_product_fields(
                product_id=pid,
                updates=updates,
                return_response=True,
            )
            user_errors = (mut_res or {}).get("user_errors") or []
            gql_errors = (mut_res or {}).get("graphql_errors") or []
            if user_errors or gql_errors:
                item["shopify_sync_status"] = "failed"
                item["failed_fields"] = list(selected_fields.keys())
                item["error"] = f"Shopify errors: {user_errors or gql_errors}"
                failed_count += 1
                continue

            applied_count += 1
            saved_product = await shopify_client.get_product_by_id(pid)
            ok, failed_fields, verified_snap = _verify_product_readback(saved_product, selected_fields)
            item["verified_values"] = verified_snap
            if ok:
                item["shopify_sync_status"] = "verified"
                item["failed_fields"] = []
                item["error"] = None
                verified_count += 1
            else:
                item["shopify_sync_status"] = "verification_pending"
                item["failed_fields"] = failed_fields
                item["error"] = f"Read-back did not confirm fields: {', '.join(failed_fields)}"
                failed_count += 1
        except Exception as exc:
            item["shopify_sync_status"] = "verification_pending" if applied_count > 0 else "failed"
            item["failed_fields"] = list(selected_fields.keys())
            item["error"] = str(exc)
            failed_count += 1

    chunks = int((job.get("csv_counts") or {}).get("chunks_processed") or 1)
    exported_prev = int((job.get("csv_counts") or {}).get("exported") or 0)
    csv_counts, shopify_counts = _compute_job_counts(items, chunks, exported_count=exported_prev)
    job_status = _compute_job_status(csv_counts, shopify_counts)
    now = datetime.now(timezone.utc)
    col.update_one(
        {"_id": oid},
        {
            "$set": {
                "items": items,
                "csv_counts": csv_counts,
                "shopify_counts": shopify_counts,
                "counts": {**csv_counts, **shopify_counts},
                "status": job_status,
                "updated_at": now,
            }
        },
    )
    job["items"] = items
    job["csv_counts"] = csv_counts
    job["shopify_counts"] = shopify_counts
    job["counts"] = {**csv_counts, **shopify_counts}
    job["status"] = job_status
    job["job_id"] = str(oid)
    job["_id"] = str(oid)
    return {
        "job_id": str(oid),
        "status": job_status,
        "applied_count": applied_count,
        "verified_count": verified_count,
        "failed_count": failed_count,
        "unmatched_count": unmatched_count,
        "csv_counts": csv_counts,
        "shopify_counts": shopify_counts,
        "job": job,
    }


async def verify_csv_new_products_readback(
    *,
    job_id: str,
    row_ids: list[str] | None = None,
    shopify_client: Any,
    application_id: str,
    shop_domain: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Retry Shopify read-back verification for verification_pending CSV rows without repeating mutations."""
    if not shopify_client:
        raise ValueError("Shopify client is required.")
    col = audit_col if audit_col is not None else audit_history_collection
    oid, job = _load_csv_job(job_id, shop_domain=shop_domain, application_id=application_id, col=col)
    items = list(job.get("items") or [])
    target_ids = {str(r).strip() for r in (row_ids or []) if str(r).strip()}
    pending_items = [
        it
        for it in items
        if it.get("shopify_sync_status") == "verification_pending"
        and it.get("product_id")
        and (not target_ids or str(it.get("row_id")) in target_ids)
    ]
    if not pending_items:
        raise ValueError("No verification-pending CSV products found to verify.")

    verified_count = 0
    still_pending = 0
    for item in pending_items:
        pid = str(item["product_id"])
        approved_fields = dict(item.get("approved_fields") or {})
        orig_vals = dict(item.get("original_values") or {})
        expected_verify = {
            "title": str(approved_fields.get("title") or orig_vals.get("title") or "").strip(),
            "descriptionHtml": str(approved_fields.get("descriptionHtml") or orig_vals.get("descriptionHtml") or ""),
            "seo_title": str(approved_fields.get("seo_title") or orig_vals.get("seo_title") or "").strip(),
            "seo_description": str(approved_fields.get("seo_description") or orig_vals.get("seo_description") or "").strip(),
            "tags": approved_fields.get("tags") if "tags" in approved_fields else orig_vals.get("tags") or [],
            "productType": str(approved_fields.get("productType") or orig_vals.get("productType") or "").strip(),
        }
        try:
            saved_prod = await shopify_client.get_product_by_id(pid)
            ok, failed_fields, verified_snap = _verify_product_readback(saved_prod, expected_verify)
            item["verified_values"] = verified_snap
            if ok:
                item["shopify_sync_status"] = "verified"
                item["shopify_match_status"] = "matched"
                item["failed_fields"] = []
                item["error"] = None
                verified_count += 1
            else:
                item["shopify_sync_status"] = "verification_pending"
                item["failed_fields"] = failed_fields
                item["error"] = f"Read-back mismatch: {', '.join(failed_fields)}"
                still_pending += 1
        except Exception as exc:
            item["shopify_sync_status"] = "verification_pending"
            item["error"] = f"Read-back failed: {exc}"
            still_pending += 1

    chunks = int((job.get("csv_counts") or {}).get("chunks_processed") or 1)
    exported_prev = int((job.get("csv_counts") or {}).get("exported") or 0)
    csv_counts, shopify_counts = _compute_job_counts(items, chunks, exported_count=exported_prev)
    job_status = _compute_job_status(csv_counts, shopify_counts)
    now = datetime.now(timezone.utc)
    col.update_one(
        {"_id": oid},
        {
            "$set": {
                "items": items,
                "csv_counts": csv_counts,
                "shopify_counts": shopify_counts,
                "counts": {**csv_counts, **shopify_counts},
                "status": job_status,
                "updated_at": now,
            }
        },
    )
    job["items"] = items
    job["csv_counts"] = csv_counts
    job["shopify_counts"] = shopify_counts
    job["counts"] = {**csv_counts, **shopify_counts}
    job["status"] = job_status
    job["job_id"] = str(oid)
    job["_id"] = str(oid)
    return {
        "job_id": str(oid),
        "status": job_status,
        "verified_count": verified_count,
        "verification_pending_count": still_pending,
        "job": job,
    }


async def ai_fill_csv_new_products(
    *,
    job_id: str,
    row_ids: list[str] | None = None,
    existing_inputs: dict[str, dict[str, Any]] | None = None,
    shopify_client: Any = None,
    application_id: str,
    shop_domain: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Populate available fields for unmatched CSV products without inventing price, barcode, inventory, or weight."""
    col = audit_col if audit_col is not None else audit_history_collection
    oid, job = _load_csv_job(job_id, shop_domain=shop_domain, application_id=application_id, col=col)
    items = list(job.get("items") or [])
    target_ids = {str(r).strip() for r in (row_ids or []) if str(r).strip()}
    supplied_map = existing_inputs or {}

    # Collect existing store SKUs for global collision checks (read-only)
    used_skus_lower: set[str] = set()
    find_sku_fn = getattr(shopify_client, "find_variants_by_sku", None) if shopify_client else None
    if shopify_client is not None:
        try:
            if hasattr(shopify_client, "scan_all_products"):
                scan_res = await shopify_client.scan_all_products()
                catalog_products = scan_res.get("products", []) if isinstance(scan_res, dict) else (scan_res or [])
            elif hasattr(shopify_client, "get_all_products"):
                catalog_products = await shopify_client.get_all_products()
            else:
                catalog_products = await shopify_client.get_products(limit=250)
            for prod in catalog_products or []:
                v_raw = prod.get("variants")
                v_nodes = (
                    (v_raw.get("nodes") or v_raw.get("edges") or [])
                    if isinstance(v_raw, dict)
                    else (v_raw if isinstance(v_raw, list) else [])
                )
                for v in v_nodes:
                    s = str((v or {}).get("sku") or "").strip()
                    if s:
                        used_skus_lower.add(s.lower())
        except Exception:
            pass

    candidates = [
        it
        for it in items
        if it.get("shopify_match_status") == "unmatched"
        and (not target_ids or str(it.get("row_id")) in target_ids)
        and it.get("shopify_sync_status") not in {"created", "verified"}
    ]
    if not candidates:
        raise ValueError("No eligible unmatched CSV products found for AI Fill.")

    completed_count = 0
    failed_count = 0
    results: list[dict[str, Any]] = []

    for idx, item in enumerate(candidates):
        rid = str(item.get("row_id") or "")
        try:
            merchant_vals = dict(supplied_map.get(rid) or {})
            approved = dict(item.get("approved_fields") or {})
            orig = dict(item.get("original_values") or {})
            raw_row = dict(item.get("raw_row") or {})
            csv_vals = dict(item.get("csv_values") or {})

            def _csv_val(keys: tuple[str, ...]) -> str:
                for k in keys:
                    if k in raw_row and str(raw_row[k] or "").strip():
                        return str(raw_row[k]).strip()
                for k, v in raw_row.items():
                    if str(k).strip().lower() in {x.lower() for x in keys} and str(v or "").strip():
                        return str(v).strip()
                return ""

            title_val = str(approved.get("title") or orig.get("title") or item.get("title") or "").strip()
            desc_val = str(approved.get("descriptionHtml") or orig.get("descriptionHtml") or "").strip()
            seo_title_val = str(approved.get("seo_title") or orig.get("seo_title") or "").strip()
            seo_desc_val = str(approved.get("seo_description") or orig.get("seo_description") or "").strip()
            handle_val = str(merchant_vals.get("handle") or item.get("handle") or orig.get("handle") or "").strip()
            type_val = str(approved.get("productType") or orig.get("productType") or "").strip()
            tags_val = approved.get("tags") if "tags" in approved else orig.get("tags") or []

            # Price: NEVER invent; use merchant-supplied or reliable CSV price only
            merchant_price = str(merchant_vals.get("price") or "").strip()
            csv_price = _csv_val(("price", "variant price", "selling price"))
            reliable_price = ""
            price_source = None
            for candidate_p, src_label in ((merchant_price, "Merchant input"), (csv_price, "CSV price column")):
                if candidate_p:
                    try:
                        import math
                        p_num = float(candidate_p)
                        if math.isfinite(p_num) and p_num >= 0:
                            reliable_price = f"{p_num:.2f}"
                            price_source = src_label
                            break
                    except (TypeError, ValueError):
                        pass

            # Barcode & Inventory Quantity: NEVER invent; use supplied verified CSV/merchant data only
            barcode_val = str(merchant_vals.get("barcode") or _csv_val(("barcode", "variant barcode", "upc", "ean"))).strip()
            inv_val = str(
                merchant_vals.get("inventory_quantity")
                if merchant_vals.get("inventory_quantity") not in (None, "")
                else _csv_val(("inventory_quantity", "variant inventory qty", "inventory", "quantity", "stock"))
            ).strip()

            # SKU: preserve merchant/CSV SKU if valid, else generate collision-checked SKU suggestion
            merchant_sku = str(merchant_vals.get("sku") or "").strip()
            csv_sku = str(csv_vals.get("sku") or _csv_val(("sku", "variant sku"))).strip()
            if merchant_sku:
                sku_val = merchant_sku
                sku_source = "Merchant input"
                sku_source_type = "merchant_supplied"
            elif csv_sku:
                sku_val = csv_sku
                sku_source = "Existing CSV SKU column"
                sku_source_type = "csv_data"
            else:
                tokens = [re.sub(r"[^A-Za-z0-9]", "", t).upper() for t in re.split(r"[\s\-_]+", title_val or handle_val or "NEW") if t]
                prefix = "-".join([t[:4] for t in tokens if t][:2]) or "NEW"
                seq = idx + 1
                sku_val = f"{prefix}-{item.get('row_number', idx + 1):03d}-{seq:02d}"
                while sku_val.lower() in used_skus_lower or (callable(find_sku_fn) and await find_sku_fn(sku_val)):
                    seq += 1
                    sku_val = f"{prefix}-{item.get('row_number', idx + 1):03d}-{seq:02d}"
                used_skus_lower.add(sku_val.lower())
                sku_source = "AI collision-checked SKU suggestion"
                sku_source_type = "ai_suggestion"

            field_sources = {
                "title": {
                    "value": title_val,
                    "source": "Approved CSV recommendation" if "title" in approved else "Original CSV title",
                    "source_type": "approved_recommendation" if "title" in approved else "csv_data",
                    "requires_confirmation": False,
                    "confidence": "high",
                },
                "descriptionHtml": {
                    "value": desc_val,
                    "source": "Approved CSV recommendation" if "descriptionHtml" in approved else "Original CSV description",
                    "source_type": "approved_recommendation" if "descriptionHtml" in approved else "csv_data",
                    "requires_confirmation": False,
                    "confidence": "high",
                },
                "seo_title": {
                    "value": seo_title_val,
                    "source": "Approved SEO recommendation" if "seo_title" in approved else "Original CSV SEO title",
                    "source_type": "approved_recommendation" if "seo_title" in approved else "csv_data",
                    "requires_confirmation": False,
                    "confidence": "high",
                },
                "seo_description": {
                    "value": seo_desc_val,
                    "source": "Approved SEO recommendation" if "seo_description" in approved else "Original CSV meta description",
                    "source_type": "approved_recommendation" if "seo_description" in approved else "csv_data",
                    "requires_confirmation": False,
                    "confidence": "high",
                },
                "handle": {
                    "value": handle_val,
                    "source": "Merchant input" if merchant_vals.get("handle") else "Original CSV handle preserved",
                    "source_type": "merchant_supplied" if merchant_vals.get("handle") else "csv_data",
                    "requires_confirmation": False,
                    "confidence": "high",
                },
                "productType": {
                    "value": type_val,
                    "source": "Approved CSV data" if "productType" in approved else "Existing CSV product type",
                    "source_type": "approved_recommendation" if "productType" in approved else "csv_data",
                    "requires_confirmation": False,
                    "confidence": "high" if type_val else "none",
                },
                "tags": {
                    "value": tags_val,
                    "source": "Approved SEO recommendations" if "tags" in approved else "Existing CSV tags",
                    "source_type": "approved_recommendation" if "tags" in approved else "csv_data",
                    "requires_confirmation": False,
                    "confidence": "high" if tags_val else "none",
                },
                "price": {
                    "value": reliable_price,
                    "source": price_source or "Merchant input required",
                    "source_type": "supplied" if reliable_price else "missing_required",
                    "requires_confirmation": not bool(reliable_price),
                    "confidence": "high" if reliable_price else "none",
                },
                "sku": {
                    "value": sku_val,
                    "source": sku_source,
                    "source_type": sku_source_type,
                    "requires_confirmation": sku_source_type == "ai_suggestion",
                    "confidence": "medium" if sku_source_type == "ai_suggestion" else "high",
                },
                "barcode": {
                    "value": barcode_val,
                    "source": "Supplied verified data" if barcode_val else "Not supplied (never invented)",
                    "source_type": "csv_data" if barcode_val else "unavailable",
                    "requires_confirmation": False,
                    "confidence": "high" if barcode_val else "none",
                },
                "inventory_quantity": {
                    "value": inv_val,
                    "source": "Supplied verified data" if inv_val else "Not supplied (never invented)",
                    "source_type": "csv_data" if inv_val else "unavailable",
                    "requires_confirmation": False,
                    "confidence": "high" if inv_val else "none",
                },
            }

            item["ai_suggestions"] = {
                "fields": {
                    "title": title_val,
                    "descriptionHtml": desc_val,
                    "seo_title": seo_title_val,
                    "seo_description": seo_desc_val,
                    "handle": handle_val,
                    "productType": type_val,
                    "tags": tags_val,
                    "price": reliable_price,
                    "sku": sku_val,
                    "barcode": barcode_val,
                    "inventory_quantity": inv_val,
                },
                "field_sources": field_sources,
                "price_status": "supplied" if reliable_price else "merchant_input_required",
                "price_explanation": (
                    ""
                    if reliable_price
                    else "AI cannot determine the selling price from the available product data. Merchant input required."
                ),
                "generated_at": datetime.now(timezone.utc).isoformat(),
            }
            completed_count += 1
            results.append({"row_id": rid, "status": "completed", "price_status": item["ai_suggestions"]["price_status"]})
        except Exception as exc:
            failed_count += 1
            results.append({"row_id": rid, "status": "failed", "error": str(exc)})

    now = datetime.now(timezone.utc)
    col.update_one({"_id": oid}, {"$set": {"items": items, "updated_at": now}})
    job["items"] = items
    job["job_id"] = str(oid)
    job["_id"] = str(oid)
    return {
        "job_id": str(oid),
        "completed_count": completed_count,
        "failed_count": failed_count,
        "results": results,
        "job": job,
    }


async def create_new_products_from_csv_job(
    *,
    job_id: str,
    approved: bool,
    row_ids: list[str] | None = None,
    product_inputs: dict[str, dict[str, Any]] | None = None,
    shopify_client: Any,
    application_id: str,
    shop_domain: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Create explicitly approved unmatched CSV rows as new Shopify products and verify via read-back."""
    if not approved:
        raise ValueError("Explicit merchant approval is required before creating Shopify products.")
    if not shopify_client:
        raise ValueError("Shopify client is required.")

    col = audit_col if audit_col is not None else audit_history_collection
    oid, job = _load_csv_job(job_id, shop_domain=shop_domain, application_id=application_id, col=col)
    items = list(job.get("items") or [])
    target_row_ids = {str(r).strip() for r in (row_ids or []) if str(r).strip()}
    supplied_inputs = product_inputs or {}

    # Re-fetch live Shopify catalog to check handle conflicts & prevent duplicate creation
    if hasattr(shopify_client, "scan_all_products"):
        scan_res = await shopify_client.scan_all_products()
        catalog_products = scan_res.get("products", []) if isinstance(scan_res, dict) else (scan_res or [])
    elif hasattr(shopify_client, "get_all_products"):
        catalog_products = await shopify_client.get_all_products()
    else:
        catalog_products = await shopify_client.get_products(limit=250)
    lookup = _build_shopify_lookup(catalog_products or [])

    candidates = [
        it
        for it in items
        if (not target_row_ids or str(it.get("row_id")) in target_row_ids)
        and it.get("shopify_match_status") == "unmatched"
        and it.get("csv_approval_status") in {"approved", "partially_approved"}
    ]
    if not candidates:
        raise ValueError("No approved unmatched CSV rows are ready for new product creation.")

    created_count = 0
    verified_count = 0
    failed_count = 0
    verification_pending_count = 0

    for item in candidates:
        rid = str(item.get("row_id") or "")
        # Duplicate prevention on retry: never re-create if product_id already exists or already created/pending
        if item.get("product_id") or item.get("shopify_sync_status") in {"created", "verified", "verification_pending"}:
            continue

        merchant_data = supplied_inputs.get(rid) or {}
        if "price" not in merchant_data or merchant_data.get("price") in (None, ""):
            raise ValueError(f"Row {rid} ({item.get('title')}) requires a merchant-confirmed price before creation.")
        try:
            import math
            price_num = float(str(merchant_data["price"]).strip())
            if not math.isfinite(price_num) or price_num < 0:
                raise ValueError("negative")
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Row {rid} ({item.get('title')}) has an invalid price.") from exc

        approved_fields = dict(item.get("approved_fields") or {})
        orig_vals = dict(item.get("original_values") or {})
        final_title = str(merchant_data.get("title") or approved_fields.get("title") or orig_vals.get("title") or "").strip()
        if not final_title:
            raise ValueError(f"Row {rid} requires a non-empty product title.")

        final_handle = _normalize_handle(
            merchant_data.get("handle")
            or item.get("handle")
            or orig_vals.get("handle")
            or re.sub(r"[^a-z0-9]+", "-", final_title.lower()).strip("-")
        )
        if final_handle in lookup["by_handle"]:
            item["shopify_sync_status"] = "failed"
            item["error"] = f"Handle conflict: handle '{final_handle}' already exists in Shopify."
            failed_count += 1
            continue

        supplied_sku = str(merchant_data.get("sku") or "").strip()
        if supplied_sku:
            find_sku_fn = getattr(shopify_client, "find_variants_by_sku", None)
            if callable(find_sku_fn) and await find_sku_fn(supplied_sku):
                item["shopify_sync_status"] = "failed"
                item["error"] = f"SKU collision: '{supplied_sku}' already exists in Shopify."
                failed_count += 1
                continue

        final_desc = str(approved_fields.get("descriptionHtml") or orig_vals.get("descriptionHtml") or "")
        final_type = str(approved_fields.get("productType") or orig_vals.get("productType") or "")
        final_vendor = str(merchant_data.get("vendor") or orig_vals.get("vendor") or "")
        final_tags = approved_fields.get("tags") if "tags" in approved_fields else orig_vals.get("tags") or []
        final_seo_title = str(approved_fields.get("seo_title") or orig_vals.get("seo_title") or "")
        final_seo_desc = str(approved_fields.get("seo_description") or orig_vals.get("seo_description") or "")

        product_input: dict[str, Any] = {
            "title": final_title,
            "handle": final_handle,
            "descriptionHtml": final_desc,
            "productType": final_type,
            "tags": final_tags if isinstance(final_tags, list) else _parse_tags(final_tags),
            "seo": {"title": final_seo_title, "description": final_seo_desc},
        }
        if final_vendor:
            product_input["vendor"] = final_vendor

        try:
            mut_res = await shopify_client.create_product(product_input, return_response=True)
            user_errors = (mut_res or {}).get("user_errors") or []
            gql_errors = (mut_res or {}).get("graphql_errors") or []
            created_prod = (mut_res or {}).get("product") or {}
            if user_errors or gql_errors or not created_prod.get("id"):
                item["shopify_sync_status"] = "failed"
                item["error"] = f"Shopify errors: {user_errors or gql_errors or 'Missing created product ID'}"
                failed_count += 1
                continue

            created_pid = str(created_prod["id"])
            item["product_id"] = created_pid
            item["handle"] = str(created_prod.get("handle") or final_handle)
            item["creation_mode"] = "created"
            item["shopify_sync_status"] = "created"
            item["commercial_fields"] = {
                "price": f"{price_num:.2f}",
                "sku": str(merchant_data.get("sku") or "").strip(),
                "barcode": str(merchant_data.get("barcode") or "").strip(),
                "inventory_quantity": merchant_data.get("inventory_quantity"),
            }
            created_count += 1

            # Apply merchant-supplied price/SKU to the created default variant when available
            v_nodes = ((created_prod.get("variants") or {}).get("nodes")) or []
            if v_nodes and v_nodes[0].get("id"):
                default_vid = str(v_nodes[0]["id"])
                if hasattr(shopify_client, "update_product_variant_prices"):
                    try:
                        await shopify_client.update_product_variant_prices(
                            created_pid,
                            [{"variantId": default_vid, "price": f"{price_num:.2f}"}],
                            return_response=True,
                        )
                    except Exception:
                        pass
                if supplied_sku and hasattr(shopify_client, "update_product_variant_quality"):
                    try:
                        await shopify_client.update_product_variant_quality(
                            created_pid,
                            [{"variant_id": default_vid, "after_sku": supplied_sku}],
                            return_response=True,
                        )
                    except Exception:
                        pass

            # Create any explicitly approved proposed variants on the newly created product
            approved_row_variants = [
                pv for pv in (item.get("proposed_variants") or [])
                if pv.get("approval_status") == "approved"
                and pv.get("shopify_status") not in {"created", "verified", "verification_pending"}
            ]
            if approved_row_variants and hasattr(shopify_client, "create_product_variants"):
                try:
                    _, _, _, refreshed_vars = await _create_and_verify_variants_for_product(
                        pid=created_pid,
                        approved_variants=approved_row_variants,
                        shopify_client=shopify_client,
                        col=col,
                        oid=oid,
                        shop_domain=shop_domain,
                        application_id=application_id,
                        row_id=rid,
                    )
                    item["existing_variants"] = refreshed_vars
                except Exception as var_exc:
                    for pv in approved_row_variants:
                        pv["shopify_status"] = "failed"
                        pv["error"] = str(var_exc)

            # Read back created product from Shopify to verify saved fields
            try:
                saved_prod = await shopify_client.get_product_by_id(created_pid)
                expected_verify = {
                    "title": final_title,
                    "descriptionHtml": final_desc,
                    "seo_title": final_seo_title,
                    "seo_description": final_seo_desc,
                    "tags": product_input["tags"],
                    "productType": final_type,
                }
                ok, failed_fields, verified_snap = _verify_product_readback(saved_prod, expected_verify)
                item["verified_values"] = verified_snap
                if ok:
                    item["shopify_sync_status"] = "verified"
                    item["shopify_match_status"] = "matched"
                    item["failed_fields"] = []
                    item["error"] = None
                    verified_count += 1
                    col.insert_one({
                        "record_type": "csv_new_product_creation_audit",
                        "store": normalize_shop_domain(shop_domain),
                        "application_id": str(application_id),
                        "job_id": str(oid),
                        "row_id": rid,
                        "product_id": created_pid,
                        "handle": item["handle"],
                        "verified": True,
                        "created_at": datetime.now(timezone.utc),
                    })
                else:
                    item["shopify_sync_status"] = "verification_pending"
                    item["failed_fields"] = failed_fields
                    item["error"] = f"Created product read-back mismatch: {', '.join(failed_fields)}"
                    verification_pending_count += 1
            except Exception as readback_exc:
                item["shopify_sync_status"] = "verification_pending"
                item["error"] = f"Created product read-back failed: {readback_exc}"
                verification_pending_count += 1
        except Exception as exc:
            item["shopify_sync_status"] = "failed"
            item["error"] = str(exc)
            failed_count += 1

    csv_counts, shopify_counts, image_counts, variant_counts, job_status = _persist_csv_job_state(col, oid, job, items)
    return {
        "job_id": str(oid),
        "status": job_status,
        "created_count": created_count,
        "verified_count": verified_count,
        "verification_pending_count": verification_pending_count,
        "failed_count": failed_count,
        "csv_counts": csv_counts,
        "shopify_counts": shopify_counts,
        "image_counts": image_counts,
        "variant_counts": variant_counts,
        "job": job,
    }


async def verify_csv_new_products_readback(
    *,
    job_id: str,
    row_ids: list[str] | None = None,
    shopify_client: Any,
    application_id: str,
    shop_domain: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Retry Shopify read-back verification for verification_pending CSV rows without repeating mutations."""
    if not shopify_client:
        raise ValueError("Shopify client is required.")
    col = audit_col if audit_col is not None else audit_history_collection
    oid, job = _load_csv_job(job_id, shop_domain=shop_domain, application_id=application_id, col=col)
    items = list(job.get("items") or [])
    target_ids = {str(r).strip() for r in (row_ids or []) if str(r).strip()}
    pending_items = [
        it
        for it in items
        if it.get("shopify_sync_status") == "verification_pending"
        and it.get("product_id")
        and (not target_ids or str(it.get("row_id")) in target_ids)
    ]
    if not pending_items:
        raise ValueError("No verification-pending CSV products found to verify.")

    verified_count = 0
    still_pending = 0
    for item in pending_items:
        pid = str(item["product_id"])
        approved_fields = dict(item.get("approved_fields") or {})
        orig_vals = dict(item.get("original_values") or {})
        expected_verify = {
            "title": str(approved_fields.get("title") or orig_vals.get("title") or "").strip(),
            "descriptionHtml": str(approved_fields.get("descriptionHtml") or orig_vals.get("descriptionHtml") or ""),
            "seo_title": str(approved_fields.get("seo_title") or orig_vals.get("seo_title") or "").strip(),
            "seo_description": str(approved_fields.get("seo_description") or orig_vals.get("seo_description") or "").strip(),
            "tags": approved_fields.get("tags") if "tags" in approved_fields else orig_vals.get("tags") or [],
            "productType": str(approved_fields.get("productType") or orig_vals.get("productType") or "").strip(),
        }
        try:
            saved_prod = await shopify_client.get_product_by_id(pid)
            ok, failed_fields, verified_snap = _verify_product_readback(saved_prod, expected_verify)
            item["verified_values"] = verified_snap
            if ok:
                item["shopify_sync_status"] = "verified"
                item["shopify_match_status"] = "matched"
                item["failed_fields"] = []
                item["error"] = None
                verified_count += 1
            else:
                item["shopify_sync_status"] = "verification_pending"
                item["failed_fields"] = failed_fields
                item["error"] = f"Read-back mismatch: {', '.join(failed_fields)}"
                still_pending += 1
        except Exception as exc:
            item["shopify_sync_status"] = "verification_pending"
            item["error"] = f"Read-back failed: {exc}"
            still_pending += 1

    chunks = int((job.get("csv_counts") or {}).get("chunks_processed") or 1)
    exported_prev = int((job.get("csv_counts") or {}).get("exported") or 0)
    csv_counts, shopify_counts = _compute_job_counts(items, chunks, exported_count=exported_prev)
    job_status = _compute_job_status(csv_counts, shopify_counts)
    now = datetime.now(timezone.utc)
    col.update_one(
        {"_id": oid},
        {
            "$set": {
                "items": items,
                "csv_counts": csv_counts,
                "shopify_counts": shopify_counts,
                "counts": {**csv_counts, **shopify_counts},
                "status": job_status,
                "updated_at": now,
            }
        },
    )
    job["items"] = items
    job["csv_counts"] = csv_counts
    job["shopify_counts"] = shopify_counts
    job["counts"] = {**csv_counts, **shopify_counts}
    job["status"] = job_status
    job["job_id"] = str(oid)
    job["_id"] = str(oid)
    return {
        "job_id": str(oid),
        "status": job_status,
        "verified_count": verified_count,
        "verification_pending_count": still_pending,
        "job": job,
    }


def _build_grounded_product_for_image(item: dict[str, Any]) -> dict[str, Any]:
    """Build a grounded product payload from verified CSV/approved fields without inventing claims."""
    orig = dict(item.get("original_values") or {})
    approved = dict(item.get("approved_fields") or {})
    raw_row = dict(item.get("raw_row") or {})
    title = str(approved.get("title") or orig.get("title") or item.get("title") or "").strip()
    desc = str(approved.get("descriptionHtml") or orig.get("descriptionHtml") or "").strip()
    ptype = str(approved.get("productType") or orig.get("productType") or "").strip()
    vendor = str(orig.get("vendor") or (item.get("csv_values") or {}).get("vendor") or "").strip()
    tags = approved.get("tags") if "tags" in approved else (orig.get("tags") or [])
    if isinstance(tags, str):
        tags = _parse_tags(tags)
    extra_attrs: list[str] = []
    for k, v in raw_row.items():
        lk = str(k or "").strip().lower()
        if any(tok in lk for tok in ("ingredient", "flavor", "flavour", "size", "weight", "volume", "material")):
            val = str(v or "").strip()
            if val and val not in extra_attrs:
                extra_attrs.append(f"{k}: {val}")
    if extra_attrs:
        desc = f"{desc} ({'; '.join(extra_attrs)})".strip()
    return {
        "id": item.get("product_id"),
        "title": title,
        "descriptionHtml": desc,
        "productType": ptype,
        "vendor": vendor,
        "tags": list(tags or []),
    }


def _bind_generated_image_to_product(
    *,
    image_id: str,
    product_id: str,
    product_title: str | None,
    product_handle: str | None,
    application_id: str,
    shop_domain: str,
) -> None:
    """Bind a GridFS image to a newly created Shopify product within the same app/store."""
    from app.db.mongodb import database
    from app.services.generated_image_storage import BUCKET_NAME

    try:
        img_oid = ObjectId(str(image_id))
    except (InvalidId, TypeError):
        return
    clean_pid = str(product_id or "").strip()
    if not clean_pid:
        return
    numeric_pid = clean_pid.rstrip("/").split("/")[-1]
    product_gid = clean_pid if clean_pid.startswith("gid://") else f"gid://shopify/Product/{numeric_pid}"
    norm_shop = normalize_shop_domain(shop_domain)
    database[f"{BUCKET_NAME}.files"].update_one(
        {
            "_id": img_oid,
            "metadata.application_id": str(application_id),
            "metadata.shop_domain": norm_shop,
        },
        {
            "$set": {
                "metadata.product_id": clean_pid,
                "metadata.shopify_product_id": numeric_pid,
                "metadata.shopify_product_gid": product_gid,
                "metadata.product_title": product_title,
                "metadata.product_handle": product_handle,
            }
        },
    )


async def generate_csv_product_images(
    *,
    job_id: str,
    row_ids: list[str] | None = None,
    instructions: str = "",
    force_regenerate: bool = False,
    application_id: str,
    shop_domain: str,
    image_generator_fn: Any = None,
    store_image_fn: Any = None,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Generate GridFS product images for CSV rows without mutating Shopify."""
    import base64
    from app.cloudflare_image_generation.image_generator import (
        build_product_image_prompt,
        generate_image_free,
    )
    from app.services.generated_image_storage import (
        detect_image_format,
        store_generated_image,
    )

    col = audit_col if audit_col is not None else audit_history_collection
    oid, job = _load_csv_job(job_id, shop_domain=shop_domain, application_id=application_id, col=col)
    items = list(job.get("items") or [])
    target_ids = {str(r).strip() for r in (row_ids or []) if str(r).strip()}

    gen_fn = image_generator_fn or generate_image_free
    save_fn = store_image_fn or store_generated_image

    generated_count = 0
    skipped_existing_count = 0
    failed_count = 0

    for item in items:
        rid = str(item.get("row_id") or "")
        if target_ids and rid not in target_ids:
            continue
        img_state = dict(item.get("image_state") or _build_initial_image_state(item.get("csv_values") or {}, None))

        # Never overwrite an existing image automatically unless merchant explicitly requests regeneration
        if img_state.get("existing_image_url") and not force_regenerate:
            skipped_existing_count += 1
            continue
        if img_state.get("image_upload_status") in {"uploaded", "verified", "verification_pending", "manual_review"} and not force_regenerate:
            skipped_existing_count += 1
            continue

        product_ctx = _build_grounded_product_for_image(item)
        if not product_ctx["title"]:
            img_state["image_error"] = "Product title is required to generate an image."
            item["image_state"] = img_state
            failed_count += 1
            continue

        user_prompt = str(instructions or "").strip() or (
            "Clean studio product photography on a neutral background, accurately depicting the product with no invented labels or claims."
        )
        prompt = build_product_image_prompt(user_prompt, product_ctx)

        try:
            b64_img = await gen_fn(prompt)
            image_bytes = base64.b64decode(b64_img, validate=True)
            content_type, _ = detect_image_format(image_bytes)
            image_id = save_fn(
                image_bytes,
                application_id=str(application_id),
                shop_domain=normalize_shop_domain(shop_domain),
                conversation_id=f"csv_seo_{oid}",
                prompt=user_prompt,
                content_type=content_type,
                product_id=item.get("product_id"),
                product_title=product_ctx["title"],
                product_handle=item.get("handle"),
                generation_prompt=prompt,
                product_metadata={
                    "title": product_ctx["title"],
                    "productType": product_ctx["productType"],
                    "vendor": product_ctx["vendor"],
                    "tags": product_ctx["tags"],
                },
            )
            img_state.update({
                "generated_image_id": str(image_id),
                "generated_image_url": f"/api/v1/agent-chat/generated-images/{image_id}",
                "generated_prompt": prompt,
                "image_source": "ai_generated",
                "image_generation_status": "completed",
                "image_approval_status": "pending_approval",
                "image_upload_status": "none",
                "shopify_media_id": None,
                "image_upload_audit_id": None,
                "image_error": None,
            })
            item["image_state"] = img_state
            generated_count += 1
        except Exception as exc:
            img_state["image_generation_status"] = "failed"
            img_state["image_error"] = str(exc)
            item["image_state"] = img_state
            failed_count += 1

    csv_counts, shopify_counts, image_counts, variant_counts, job_status = _persist_csv_job_state(col, oid, job, items)
    return {
        "job_id": str(oid),
        "status": job_status,
        "generated_count": generated_count,
        "skipped_existing_count": skipped_existing_count,
        "failed_count": failed_count,
        "csv_counts": csv_counts,
        "shopify_counts": shopify_counts,
        "image_counts": image_counts,
        "variant_counts": variant_counts,
        "job": job,
    }


def attach_csv_product_image(
    *,
    job_id: str,
    row_id: str,
    image_base64: str,
    filename: str = "upload.png",
    application_id: str,
    shop_domain: str,
    store_image_fn: Any = None,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Attach a merchant-uploaded image file to a CSV row in GridFS for preview and approval."""
    import base64
    from app.services.generated_image_storage import (
        detect_image_format,
        store_generated_image,
    )

    col = audit_col if audit_col is not None else audit_history_collection
    oid, job = _load_csv_job(job_id, shop_domain=shop_domain, application_id=application_id, col=col)
    items = list(job.get("items") or [])
    target = next((it for it in items if str(it.get("row_id")) == str(row_id)), None)
    if target is None:
        raise ValueError(f"Row {row_id} not found in CSV SEO job.")

    raw_b64 = str(image_base64 or "").strip()
    if "," in raw_b64 and raw_b64.lower().startswith("data:image/"):
        raw_b64 = raw_b64.split(",", 1)[1]
    if not raw_b64:
        raise ValueError("Image data is required.")
    try:
        image_bytes = base64.b64decode(raw_b64, validate=True)
    except Exception as exc:
        raise ValueError("Invalid base64 image payload.") from exc

    content_type, _ = detect_image_format(image_bytes)
    save_fn = store_image_fn or store_generated_image
    product_ctx = _build_grounded_product_for_image(target)
    image_id = save_fn(
        image_bytes,
        application_id=str(application_id),
        shop_domain=normalize_shop_domain(shop_domain),
        conversation_id=f"csv_seo_{oid}",
        prompt=f"Merchant uploaded image ({filename})",
        content_type=content_type,
        product_id=target.get("product_id"),
        product_title=product_ctx["title"],
        product_handle=target.get("handle"),
    )
    img_state = dict(target.get("image_state") or _build_initial_image_state(target.get("csv_values") or {}, None))
    img_state.update({
        "generated_image_id": str(image_id),
        "generated_image_url": f"/api/v1/agent-chat/generated-images/{image_id}",
        "generated_prompt": None,
        "image_source": "merchant_uploaded",
        "image_generation_status": "attached",
        "image_approval_status": "pending_approval",
        "image_upload_status": "none",
        "shopify_media_id": None,
        "image_upload_audit_id": None,
        "image_error": None,
    })
    target["image_state"] = img_state

    csv_counts, shopify_counts, image_counts, variant_counts, job_status = _persist_csv_job_state(col, oid, job, items)
    return {
        "job_id": str(oid),
        "status": job_status,
        "image_id": str(image_id),
        "image_counts": image_counts,
        "job": job,
    }


def decide_csv_product_images(
    *,
    job_id: str,
    decisions: list[dict[str, Any]],
    application_id: str,
    shop_domain: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Approve or reject generated/attached images for CSV rows."""
    col = audit_col if audit_col is not None else audit_history_collection
    oid, job = _load_csv_job(job_id, shop_domain=shop_domain, application_id=application_id, col=col)
    items = list(job.get("items") or [])
    by_row = {str(it.get("row_id")): it for it in items}

    for dec in decisions or []:
        if not isinstance(dec, dict):
            continue
        rid = str(dec.get("row_id") or "").strip()
        action = str(dec.get("action") or "").strip().lower()
        item = by_row.get(rid)
        if not item or action not in {"approve", "reject"}:
            continue
        img_state = dict(item.get("image_state") or {})
        if action == "approve":
            if not img_state.get("generated_image_id"):
                raise ValueError(f"Row {rid} has no generated or attached image to approve.")
            img_state["image_approval_status"] = "approved"
            if img_state.get("image_upload_status") in {None, "none", "failed"}:
                img_state["image_upload_status"] = "ready_to_upload"
            img_state["image_error"] = None
        else:
            img_state["image_approval_status"] = "rejected"
            if img_state.get("image_upload_status") == "ready_to_upload":
                img_state["image_upload_status"] = "none"
        item["image_state"] = img_state

    csv_counts, shopify_counts, image_counts, variant_counts, job_status = _persist_csv_job_state(col, oid, job, items)
    return {
        "job_id": str(oid),
        "status": job_status,
        "csv_counts": csv_counts,
        "shopify_counts": shopify_counts,
        "image_counts": image_counts,
        "variant_counts": variant_counts,
        "job": job,
    }


async def upload_csv_approved_images_to_shopify(
    *,
    job_id: str,
    approved: bool,
    row_ids: list[str] | None = None,
    shopify_client: Any,
    application_id: str,
    shop_domain: str,
    upload_fn: Any = None,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Upload explicitly approved CSV product images to Shopify with read-back verification."""
    from app.services.image_generation.shopify_upload import (
        GeneratedImageShopifyUploadError,
        upload_generated_image_to_shopify,
    )

    if not approved:
        raise ValueError("Explicit merchant approval is required before uploading images to Shopify.")
    if not shopify_client:
        raise ValueError("Shopify client is required.")

    col = audit_col if audit_col is not None else audit_history_collection
    oid, job = _load_csv_job(job_id, shop_domain=shop_domain, application_id=application_id, col=col)
    items = list(job.get("items") or [])
    target_ids = {str(r).strip() for r in (row_ids or []) if str(r).strip()}
    uploader = upload_fn or upload_generated_image_to_shopify

    targets: list[dict[str, Any]] = []
    for item in items:
        rid = str(item.get("row_id") or "")
        if target_ids and rid not in target_ids:
            continue
        img_state = item.get("image_state") or {}
        if img_state.get("image_approval_status") != "approved" or not img_state.get("generated_image_id"):
            continue
        if img_state.get("image_upload_status") in {"verified", "verification_pending", "manual_review"}:
            raise ValueError(f"Image for row {rid} already has upload status '{img_state.get('image_upload_status')}'; do not upload twice.")
        if not item.get("product_id"):
            raise ValueError(
                f"Row {rid} ({item.get('title')}) must be matched or created in Shopify before uploading its image."
            )
        targets.append(item)

    if not targets:
        raise ValueError("No approved images are ready for Shopify upload.")

    uploaded_count = 0
    verified_count = 0
    failed_count = 0

    for item in targets:
        img_state = dict(item.get("image_state") or {})
        pid = str(item.get("product_id") or "").strip()
        image_id = str(img_state.get("generated_image_id") or "").strip()
        try:
            # Recheck product identity in Shopify before upload
            live_product = await shopify_client.get_product_by_id(pid)
            if not isinstance(live_product, dict) or not live_product.get("id"):
                raise ValueError("Target Shopify product could not be verified before image upload.")
            verified_pid = str(live_product["id"])
            item["product_id"] = verified_pid

            _bind_generated_image_to_product(
                image_id=image_id,
                product_id=verified_pid,
                product_title=str(live_product.get("title") or item.get("title") or ""),
                product_handle=str(live_product.get("handle") or item.get("handle") or ""),
                application_id=application_id,
                shop_domain=shop_domain,
            )

            alt_text = img_state.get("image_alt") or str(item.get("title") or "").strip()
            res = await uploader(
                image_id=image_id,
                product_id=verified_pid,
                shopify_client=shopify_client,
                application_id=str(application_id),
                shop_domain=normalize_shop_domain(shop_domain),
                conversation_id=f"csv_seo_{oid}",
                alt_text=alt_text,
            )
            uploaded_count += 1
            if res.get("featured_image_verified") is True:
                img_state["image_upload_status"] = "verified"
                img_state["image_error"] = None
                verified_count += 1
            else:
                img_state["image_upload_status"] = "verification_pending"
                img_state["image_error"] = "Image uploaded but Shopify read-back could not confirm featured position."
                failed_count += 1
            img_state["shopify_media_id"] = res.get("media_id")
            img_state["image_upload_audit_id"] = res.get("audit_id")
            if res.get("resource_url"):
                img_state["existing_image_url"] = res["resource_url"]
                img_state["has_existing_image"] = True
        except GeneratedImageShopifyUploadError as exc:
            msg = str(exc)
            if "manual review" in msg.lower() or "retry verification" in msg.lower():
                img_state["image_upload_status"] = "manual_review"
            else:
                img_state["image_upload_status"] = "failed"
            img_state["image_error"] = msg
            failed_count += 1
        except Exception as exc:
            img_state["image_upload_status"] = "failed"
            img_state["image_error"] = str(exc)
            failed_count += 1
        item["image_state"] = img_state

    csv_counts, shopify_counts, image_counts, variant_counts, job_status = _persist_csv_job_state(col, oid, job, items)
    return {
        "job_id": str(oid),
        "status": job_status,
        "uploaded_count": uploaded_count,
        "verified_count": verified_count,
        "failed_count": failed_count,
        "image_counts": image_counts,
        "job": job,
    }


def save_csv_product_variants(
    *,
    job_id: str,
    row_id: str,
    variants: list[dict[str, Any]],
    application_id: str,
    shop_domain: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Save/edit/remove proposed variants for a CSV row with duplicate option validation and commercial protection."""
    col = audit_col if audit_col is not None else audit_history_collection
    oid, job = _load_csv_job(job_id, shop_domain=shop_domain, application_id=application_id, col=col)
    items = list(job.get("items") or [])
    target = next((it for it in items if str(it.get("row_id")) == str(row_id)), None)
    if target is None:
        raise ValueError(f"Row {row_id} not found in CSV SEO job.")

    existing_combos = {
        _variant_combo_key(v.get("optionValues") or [])
        for v in (target.get("existing_variants") or [])
        if not v.get("is_default") and _variant_combo_key(v.get("optionValues") or [])
    }
    locked_variants = [
        v for v in (target.get("proposed_variants") or [])
        if v.get("shopify_status") in {"created", "verified", "verification_pending"}
    ]
    locked_ids = {str(v.get("variant_id")) for v in locked_variants}
    seen_combos = set(existing_combos) | {
        _variant_combo_key(v.get("optionValues") or [])
        for v in locked_variants
        if _variant_combo_key(v.get("optionValues") or [])
    }

    cleaned: list[dict[str, Any]] = list(locked_variants)
    for idx, raw_v in enumerate(variants or [], start=1):
        if not isinstance(raw_v, dict):
            continue
        vid = str(raw_v.get("variant_id") or f"var_{target.get('row_number', 1)}_{uuid4().hex[:6]}")
        if vid in locked_ids:
            continue
        raw_opts = raw_v.get("optionValues") or []
        option_values: list[dict[str, str]] = []
        for opt in raw_opts:
            if not isinstance(opt, dict):
                continue
            oname = str(opt.get("optionName") or "").strip()
            oval = str(opt.get("name") or "").strip()
            if oname and oval:
                option_values.append({"optionName": oname, "name": oval})
        if not option_values:
            raise ValueError(f"Variant #{idx} must specify at least one option name and value.")

        combo = _variant_combo_key(option_values)
        if combo in seen_combos:
            label = " / ".join(o["name"] for o in option_values)
            raise ValueError(f"Duplicate variant option combination: {label}")
        seen_combos.add(combo)

        raw_price = raw_v.get("price")
        price_val = None
        if raw_price not in (None, ""):
            price_val = _parse_optional_non_negative_float(raw_price)
            if price_val is None:
                raise ValueError(f"Variant '{' / '.join(o['name'] for o in option_values)}' has an invalid price.")

        raw_weight = raw_v.get("weight")
        weight_val = None
        if raw_weight not in (None, ""):
            weight_val = _parse_optional_non_negative_float(raw_weight)
            if weight_val is None:
                raise ValueError(f"Variant '{' / '.join(o['name'] for o in option_values)}' has an invalid weight.")

        raw_inv = raw_v.get("inventory_quantity")
        inv_val = _parse_optional_int(raw_inv) if raw_inv not in (None, "") else None

        compare_at_val = (
            _parse_optional_non_negative_float(raw_v.get("compare_at_price"))
            if raw_v.get("compare_at_price") not in (None, "")
            else None
        )
        cost_val = (
            _parse_optional_non_negative_float(raw_v.get("cost"))
            if raw_v.get("cost") not in (None, "")
            else None
        )
        w_unit = str(raw_v.get("weight_unit") or "GRAMS").strip().upper()
        if w_unit not in {"GRAMS", "KILOGRAMS", "OUNCES", "POUNDS"}:
            w_unit = "GRAMS"

        approval = str(raw_v.get("approval_status") or "pending").strip().lower()
        if approval not in {"pending", "approved", "rejected"}:
            approval = "pending"

        cleaned.append({
            "variant_id": vid,
            "source": str(raw_v.get("source") or "manual"),
            "title": " / ".join(o["name"] for o in option_values),
            "optionValues": option_values,
            "price": price_val,
            "compare_at_price": compare_at_val,
            "cost": cost_val,
            "sku": str(raw_v.get("sku") or "").strip(),
            "barcode": str(raw_v.get("barcode") or "").strip(),
            "tracked": bool(raw_v.get("tracked", inv_val is not None)),
            "physical_product": bool(raw_v.get("physical_product", True)),
            "weight": weight_val,
            "weight_unit": w_unit,
            "dimensions": raw_v.get("dimensions") if isinstance(raw_v.get("dimensions"), dict) else None,
            "inventory_quantity": inv_val,
            "approval_status": approval,
            "shopify_status": "pending",
            "error": None,
        })

    target["proposed_variants"] = cleaned
    csv_counts, shopify_counts, image_counts, variant_counts, job_status = _persist_csv_job_state(col, oid, job, items)
    return {
        "job_id": str(oid),
        "status": job_status,
        "variant_counts": variant_counts,
        "job": job,
    }


async def suggest_csv_variant_sku(
    *,
    job_id: str,
    row_id: str,
    option_values: list[dict[str, Any]],
    shopify_client: Any = None,
    application_id: str,
    shop_domain: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Generate a collision-checked SKU suggestion for a proposed CSV variant."""
    col = audit_col if audit_col is not None else audit_history_collection
    _, job = _load_csv_job(job_id, shop_domain=shop_domain, application_id=application_id, col=col)
    items = list(job.get("items") or [])
    target = next((it for it in items if str(it.get("row_id")) == str(row_id)), None)
    if target is None:
        raise ValueError(f"Row {row_id} not found in CSV SEO job.")

    title_tokens = [
        re.sub(r"[^A-Z0-9]", "", w.upper())[:4]
        for w in str(target.get("title") or "PROD").split()
        if re.sub(r"[^A-Z0-9]", "", w.upper())
    ]
    opt_tokens = [
        re.sub(r"[^A-Z0-9]", "", str(o.get("name") or "").upper())[:4]
        for o in (option_values or [])
        if isinstance(o, dict) and re.sub(r"[^A-Z0-9]", "", str(o.get("name") or "").upper())
    ]
    prefix = "-".join((title_tokens[:2] or ["PROD"]) + opt_tokens[:2])
    local_skus = {
        str(v.get("sku") or "").strip().upper()
        for v in (target.get("existing_variants") or []) + (target.get("proposed_variants") or [])
        if str(v.get("sku") or "").strip()
    }
    find_sku_fn = getattr(shopify_client, "find_variants_by_sku", None) if shopify_client else None

    suggested = ""
    for seq in range(1, 100):
        cand = f"{prefix}-{seq:02d}"
        if cand.upper() in local_skus:
            continue
        if callable(find_sku_fn):
            matches = await find_sku_fn(cand)
            if matches:
                continue
        suggested = cand
        break
    if not suggested:
        suggested = f"{prefix}-{uuid4().hex[:4].upper()}"

    return {
        "suggested_sku": suggested,
        "collision_checked": bool(callable(find_sku_fn)),
    }


def decide_csv_product_variants(
    *,
    job_id: str,
    row_id: str,
    variant_ids: list[str],
    action: str,
    application_id: str,
    shop_domain: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Approve or reject selected proposed variants on a CSV product row."""
    col = audit_col if audit_col is not None else audit_history_collection
    oid, job = _load_csv_job(job_id, shop_domain=shop_domain, application_id=application_id, col=col)
    items = list(job.get("items") or [])
    target = next((it for it in items if str(it.get("row_id")) == str(row_id)), None)
    if target is None:
        raise ValueError(f"Row {row_id} not found in CSV SEO job.")

    clean_action = str(action or "").strip().lower()
    if clean_action not in {"approve", "reject"}:
        raise ValueError("Action must be 'approve' or 'reject'.")
    id_set = {str(v).strip() for v in (variant_ids or []) if str(v).strip()}
    if not id_set:
        raise ValueError("Select at least one variant.")

    for pv in target.get("proposed_variants") or []:
        if str(pv.get("variant_id")) in id_set:
            if pv.get("shopify_status") in {"created", "verified", "verification_pending"}:
                continue
            pv["approval_status"] = "approved" if clean_action == "approve" else "rejected"
            pv["error"] = None

    csv_counts, shopify_counts, image_counts, variant_counts, job_status = _persist_csv_job_state(col, oid, job, items)
    return {
        "job_id": str(oid),
        "status": job_status,
        "variant_counts": variant_counts,
        "job": job,
    }


async def _create_and_verify_variants_for_product(
    *,
    pid: str,
    approved_variants: list[dict[str, Any]],
    shopify_client: Any,
    col: Any,
    oid: ObjectId,
    shop_domain: str,
    application_id: str,
    row_id: str,
) -> tuple[int, int, int, list[dict[str, Any]]]:
    """Create approved variants on Shopify for one product and verify via read-back."""
    created_count = 0
    verified_count = 0
    failed_count = 0

    live_before = await shopify_client.get_product_by_id(pid)
    live_existing = _extract_shopify_variants(live_before)
    live_combos = {
        _variant_combo_key(v.get("optionValues") or [])
        for v in live_existing
        if not v.get("is_default") and _variant_combo_key(v.get("optionValues") or [])
    }

    find_sku_fn = getattr(shopify_client, "find_variants_by_sku", None)
    default_location_id = None
    if hasattr(shopify_client, "graphql") and any(
        pv.get("inventory_quantity") is not None for pv in approved_variants
    ):
        try:
            loc_data = await shopify_client.graphql("query { locations(first: 1) { nodes { id } } }")
            loc_nodes = ((loc_data or {}).get("locations") or {}).get("nodes") or []
            if loc_nodes and loc_nodes[0].get("id"):
                default_location_id = str(loc_nodes[0]["id"])
        except Exception:
            default_location_id = None

    specs: list[dict[str, Any]] = []
    for pv in approved_variants:
        if pv.get("price") in (None, ""):
            raise ValueError(
                f"Variant '{pv.get('title')}' requires a merchant-confirmed price before creation."
            )
        combo = _variant_combo_key(pv.get("optionValues") or [])
        if combo in live_combos:
            raise ValueError(f"Variant option combination '{pv.get('title')}' already exists in Shopify.")
        sku = str(pv.get("sku") or "").strip()
        if sku and callable(find_sku_fn):
            matches = await find_sku_fn(sku)
            if matches:
                raise ValueError(f"SKU '{sku}' already exists in Shopify.")
        spec: dict[str, Any] = {
            "optionValues": pv.get("optionValues") or [],
            "price": str(pv["price"]),
            "tracked": bool(pv.get("tracked", pv.get("inventory_quantity") is not None)),
        }
        if pv.get("physical_product") is not None:
            spec["requires_shipping"] = bool(pv["physical_product"])
        if pv.get("compare_at_price") not in (None, ""):
            spec["compare_at_price"] = str(pv["compare_at_price"])
        if pv.get("cost") not in (None, ""):
            spec["cost"] = str(pv["cost"])
        if sku:
            spec["sku"] = sku
        if pv.get("barcode"):
            spec["barcode"] = str(pv["barcode"]).strip()
        if pv.get("weight") not in (None, ""):
            spec["weight"] = {
                "value": float(pv["weight"]),
                "unit": str(pv.get("weight_unit") or "GRAMS").upper(),
            }
        if pv.get("inventory_quantity") is not None:
            spec["inventory_quantity"] = int(pv["inventory_quantity"])
            if default_location_id:
                spec["location_id"] = default_location_id
        specs.append(spec)

    for pv in approved_variants:
        pv["shopify_status"] = "creating"
    mut_res = await shopify_client.create_product_variants(pid, specs, return_response=True)
    u_errs = (mut_res or {}).get("user_errors") or []
    g_errs = (mut_res or {}).get("graphql_errors") or []
    if u_errs or g_errs:
        raise ValueError(f"Shopify variant errors: {u_errs or g_errs}")

    created_count += len(approved_variants)
    try:
        live_after = await shopify_client.get_product_by_id(pid)
    except Exception:
        live_after = None
    refreshed_existing = _extract_shopify_variants(live_after) if live_after else live_existing
    after_by_combo = {
        _variant_combo_key(v.get("optionValues") or []): v
        for v in refreshed_existing
        if not v.get("is_default") and _variant_combo_key(v.get("optionValues") or [])
    }
    for pv in approved_variants:
        combo = _variant_combo_key(pv.get("optionValues") or [])
        matched_v = after_by_combo.get(combo)
        price_ok = (
            matched_v is not None
            and (
                not str(matched_v.get("price") or "").strip()
                or abs(float(matched_v["price"]) - float(pv["price"])) < 0.01
            )
        )
        sku_ok = (
            matched_v is not None
            and (not pv.get("sku") or str(matched_v.get("sku") or "").strip() == str(pv["sku"]).strip())
        )
        if matched_v is not None and price_ok and sku_ok:
            pv["shopify_status"] = "verified"
            if matched_v.get("variant_id"):
                pv["shopify_variant_id"] = str(matched_v["variant_id"])
            pv["error"] = None
            verified_count += 1
        else:
            pv["shopify_status"] = "verification_pending"
            pv["error"] = "Shopify read-back did not confirm the created variant."
            failed_count += 1

    if verified_count > 0:
        col.insert_one({
            "record_type": "csv_variant_creation_audit",
            "store": normalize_shop_domain(shop_domain),
            "application_id": str(application_id),
            "job_id": str(oid),
            "row_id": row_id,
            "product_id": pid,
            "created_variants": specs,
            "verified": failed_count == 0,
            "created_at": datetime.now(timezone.utc),
        })
    return created_count, verified_count, failed_count, refreshed_existing


async def create_csv_approved_variants_on_shopify(
    *,
    job_id: str,
    approved: bool,
    row_ids: list[str] | None = None,
    shopify_client: Any,
    application_id: str,
    shop_domain: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Create explicitly approved variants on Shopify for matched or created CSV products."""
    if not approved:
        raise ValueError("Explicit merchant approval is required before creating Shopify variants.")
    if not shopify_client:
        raise ValueError("Shopify client is required.")

    col = audit_col if audit_col is not None else audit_history_collection
    oid, job = _load_csv_job(job_id, shop_domain=shop_domain, application_id=application_id, col=col)
    items = list(job.get("items") or [])
    target_ids = {str(r).strip() for r in (row_ids or []) if str(r).strip()}

    total_created = 0
    total_verified = 0
    total_failed = 0
    found_any = False

    for item in items:
        rid = str(item.get("row_id") or "")
        if target_ids and rid not in target_ids:
            continue
        approved_vars = [
            pv for pv in (item.get("proposed_variants") or [])
            if pv.get("approval_status") == "approved"
            and pv.get("shopify_status") not in {"created", "verified", "verification_pending"}
        ]
        if not approved_vars:
            continue
        found_any = True
        pid = str(item.get("product_id") or "").strip()
        if not pid:
            raise ValueError(
                f"Row {rid} ({item.get('title')}) must be matched or created in Shopify before creating variants."
            )
        try:
            c_cnt, v_cnt, f_cnt, refreshed = await _create_and_verify_variants_for_product(
                pid=pid,
                approved_variants=approved_vars,
                shopify_client=shopify_client,
                col=col,
                oid=oid,
                shop_domain=shop_domain,
                application_id=application_id,
                row_id=rid,
            )
            item["existing_variants"] = refreshed
            total_created += c_cnt
            total_verified += v_cnt
            total_failed += f_cnt
        except Exception as exc:
            for pv in approved_vars:
                pv["shopify_status"] = "failed"
                pv["error"] = str(exc)
            total_failed += len(approved_vars)

    if not found_any:
        raise ValueError("No approved variants are ready to create on Shopify.")

    csv_counts, shopify_counts, image_counts, variant_counts, job_status = _persist_csv_job_state(col, oid, job, items)
    return {
        "job_id": str(oid),
        "status": job_status,
        "created_count": total_created,
        "verified_count": total_verified,
        "failed_count": total_failed,
        "variant_counts": variant_counts,
        "job": job,
    }


def _extract_verified_variant_candidates(item: dict[str, Any]) -> list[list[dict[str, str]]]:
    """Extract legitimate variant option combinations supported strictly by verified CSV product info."""
    orig = dict(item.get("original_values") or {})
    canon = dict(item.get("csv_values") or {})
    raw_row = dict(item.get("raw_row") or {})

    # 1. Explicit CSV Option columns first
    explicit_opts: list[dict[str, str]] = []
    for idx in (1, 2, 3):
        oname = str(canon.get(f"option{idx}_name") or "").strip()
        oval = str(canon.get(f"option{idx}_value") or "").strip()
        if oname and oval and oval.lower() != "default title":
            explicit_opts.append({"optionName": oname, "name": oval})
    if explicit_opts:
        return [explicit_opts]

    title = str(orig.get("title") or item.get("title") or "").strip()
    desc_text = _strip_html(orig.get("descriptionHtml") or "")
    tags_text = " ".join(_parse_tags(orig.get("tags") or []))
    combined_text = f"{title} {desc_text} {tags_text}".strip()

    # 2. Check explicit attribute columns in raw_row (Size, Flavor, Color, Material)
    attr_map: list[tuple[str, list[str]]] = []
    for col_name, raw_val in raw_row.items():
        val_str = str(raw_val or "").strip()
        if not val_str:
            continue
        lk = str(col_name or "").strip().lower()
        for opt_label, keywords in (
            ("Size", ("size", "volume", "pack size", "capacity")),
            ("Flavor", ("flavor", "flavour")),
            ("Color", ("color", "colour")),
            ("Material", ("material", "fabric")),
        ):
            if any(k == lk or k in lk for k in keywords):
                parts = [p.strip() for p in re.split(r"[,/|;]+", val_str) if p.strip() and p.strip().lower() != "default title"]
                if parts:
                    attr_map.append((opt_label, list(dict.fromkeys(parts))))
                break

    # 3. Extract verified size/volume tokens from title & description (e.g. 300ml, 500ml, 1L, 250g, 1kg)
    size_matches = re.findall(r"\b(\d+(?:\.\d+)?\s?(?:ml|l|g|kg|oz|lb|pcs|pack))\b", combined_text, flags=re.IGNORECASE)
    unique_sizes: list[str] = []
    seen_sizes: set[str] = set()
    for m in size_matches:
        norm = re.sub(r"\s+", "", m).lower()
        if norm not in seen_sizes:
            seen_sizes.add(norm)
            unique_sizes.append(re.sub(r"\s+", "", m))

    if unique_sizes and not any(lbl == "Size" for lbl, _ in attr_map):
        attr_map.append(("Size", unique_sizes))

    if not attr_map:
        return []

    # Build combinations from at most 2 verified option dimensions without inventing attributes
    if len(attr_map) == 1:
        opt_name, vals = attr_map[0]
        return [[{"optionName": opt_name, "name": v}] for v in vals[:6]]

    (n1, v1), (n2, v2) = attr_map[0], attr_map[1]
    combos: list[list[dict[str, str]]] = []
    for a in v1[:4]:
        for b in v2[:4]:
            combos.append([
                {"optionName": n1, "name": a},
                {"optionName": n2, "name": b},
            ])
            if len(combos) >= 8:
                return combos
    return combos


async def auto_add_csv_product_variants(
    *,
    job_id: str,
    row_id: str,
    shopify_client: Any = None,
    application_id: str,
    shop_domain: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    """Analyze verified CSV product data to prepare variant proposals without inventing commercial data or mutating Shopify."""
    col = audit_col if audit_col is not None else audit_history_collection
    oid, job = _load_csv_job(job_id, shop_domain=shop_domain, application_id=application_id, col=col)
    items = list(job.get("items") or [])
    target = next((it for it in items if str(it.get("row_id")) == str(row_id)), None)
    if target is None:
        raise ValueError(f"Row {row_id} not found in CSV SEO job.")

    candidates = _extract_verified_variant_candidates(target)
    if not candidates:
        return {
            "job_id": str(oid),
            "status": job.get("status", "completed"),
            "added_count": 0,
            "skipped_duplicate_count": 0,
            "message": "No verified multi-option or size/flavor/color attributes were found in this product's CSV data. Add variants manually if needed.",
            "variant_counts": job.get("variant_counts") or {},
            "job": job,
        }

    existing_combos = {
        _variant_combo_key(v.get("optionValues") or [])
        for v in (target.get("existing_variants") or [])
        if not v.get("is_default") and _variant_combo_key(v.get("optionValues") or [])
    }
    current_proposed = list(target.get("proposed_variants") or [])
    seen_combos = set(existing_combos) | {
        _variant_combo_key(v.get("optionValues") or [])
        for v in current_proposed
        if _variant_combo_key(v.get("optionValues") or [])
    }

    added_count = 0
    skipped_dup = 0
    canon = dict(target.get("csv_values") or {})
    supplied_price = _parse_optional_non_negative_float(canon.get("variant_price")) if len(candidates) == 1 else None

    for opt_values in candidates:
        combo = _variant_combo_key(opt_values)
        if not combo or combo in seen_combos:
            skipped_dup += 1
            continue
        seen_combos.add(combo)

        sku_res = await suggest_csv_variant_sku(
            job_id=str(oid),
            row_id=str(row_id),
            option_values=opt_values,
            shopify_client=shopify_client,
            application_id=application_id,
            shop_domain=shop_domain,
            audit_col=col,
        )
        # Keep local proposed_variants updated so next SKU suggestion avoids collision
        new_variant = {
            "variant_id": f"auto_{target.get('row_number', 1)}_{uuid4().hex[:6]}",
            "source": "auto_verified",
            "title": " / ".join(o["name"] for o in opt_values),
            "optionValues": opt_values,
            "price": supplied_price,  # Never invent prices
            "sku": sku_res.get("suggested_sku") or "",
            "barcode": "",  # Never invent barcodes
            "weight": None,  # Never invent packaged weights
            "inventory_quantity": None,  # Never invent inventory quantities
            "requires_merchant_input": [] if supplied_price is not None else ["price"],
            "approval_status": "pending",
            "shopify_status": "pending",
            "error": None,
        }
        current_proposed.append(new_variant)
        target["proposed_variants"] = current_proposed
        added_count += 1

    csv_counts, shopify_counts, image_counts, variant_counts, job_status = _persist_csv_job_state(col, oid, job, items)
    return {
        "job_id": str(oid),
        "status": job_status,
        "added_count": added_count,
        "skipped_duplicate_count": skipped_dup,
        "message": (
            f"Prepared {added_count} variant proposal(s) from verified product attributes. Confirm Price before approval and Shopify creation."
            if added_count > 0
            else "All verified variant combinations from this product's CSV data are already listed."
        ),
        "variant_counts": variant_counts,
        "job": job,
    }


def list_csv_seo_jobs(
    *,
    shop_domain: str,
    application_id: str,
    limit: int = 20,
    audit_col: Any = None,
) -> list[dict[str, Any]]:
    col = audit_col if audit_col is not None else audit_history_collection
    norm_shop = normalize_shop_domain(shop_domain)
    docs = list(
        col.find(
            {
                "record_type": RECORD_TYPE_CSV_SEO_JOB,
                "store": norm_shop,
                "application_id": str(application_id),
            },
            {"items": 0},
        )
        .sort("created_at", DESCENDING)
        .limit(max(1, min(limit, 50)))
    )
    for d in docs:
        d["job_id"] = str(d.get("_id", ""))
        d["_id"] = d["job_id"]
        for ts_key in ("created_at", "updated_at"):
            dt = d.get(ts_key)
            if isinstance(dt, datetime) and dt.tzinfo is None:
                d[ts_key] = dt.replace(tzinfo=timezone.utc)
    return docs


def get_csv_seo_job(
    *,
    job_id: str,
    shop_domain: str,
    application_id: str,
    audit_col: Any = None,
) -> dict[str, Any]:
    col = audit_col if audit_col is not None else audit_history_collection
    oid, doc = _load_csv_job(job_id, shop_domain=shop_domain, application_id=application_id, col=col)
    items = list(doc.get("items") or [])
    if "image_counts" not in doc or "variant_counts" not in doc:
        image_counts, variant_counts = _compute_media_and_variant_counts(items)
        doc["image_counts"] = image_counts
        doc["variant_counts"] = variant_counts
        if "missing_image_notice" not in doc and image_counts["products_missing_images"] > 0:
            doc["missing_image_notice"] = (
                f"{image_counts['products_missing_images']} product(s) in this CSV have no image. "
                "You can still review, approve, and export SEO, or generate/attach images below."
            )
    doc["job_id"] = str(oid)
    doc["_id"] = str(oid)
    for ts_key in ("created_at", "updated_at"):
        dt = doc.get(ts_key)
        if isinstance(dt, datetime) and dt.tzinfo is None:
            doc[ts_key] = dt.replace(tzinfo=timezone.utc)
    return doc


def export_updated_shopify_csv(
    *,
    job_id: str,
    shop_domain: str,
    application_id: str,
    audit_col: Any = None,
) -> str:
    """Download Optimized CSV independently of Shopify matching.

    Preserves every original column, row order, and original handles; adds SEO
    columns if missing; replaces only approved fields; protects against formula injection.
    """
    col = audit_col if audit_col is not None else audit_history_collection
    oid, job = _load_csv_job(job_id, shop_domain=shop_domain, application_id=application_id, col=col)

    orig_headers = list(job.get("headers") or [])
    header_map = dict(job.get("header_map") or {})
    mapped_canon = set(header_map.values())

    # Add SEO columns if missing from the uploaded CSV
    export_headers = list(orig_headers)
    extra_cols = [
        ("SEO Title", "seo_title"),
        ("SEO Description", "seo_description"),
        ("Body (HTML)", "descriptionHtml"),
        ("Tags", "tags"),
        ("Type", "productType"),
    ]
    for col_label, canon_key in extra_cols:
        if canon_key not in mapped_canon and col_label not in export_headers:
            export_headers.append(col_label)
            header_map[col_label] = canon_key

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow([sanitize_csv_cell(h) for h in export_headers])

    items = list(job.get("items") or [])
    approved_rows = 0
    changed_rows = 0

    for item in items:
        raw_row = dict(item.get("raw_row") or {})
        orig_vals = dict(item.get("original_values") or {})
        is_approved = item.get("csv_approval_status") in {"approved", "partially_approved"}
        approved_fields = dict(item.get("approved_fields") or {}) if is_approved else {}
        if is_approved and approved_fields:
            approved_rows += 1
            changed_rows += 1

        row_cells: list[str] = []
        for h in export_headers:
            canon = header_map.get(h)
            if canon and canon in approved_fields:
                val = approved_fields[canon]
            elif h in raw_row:
                val = raw_row[h]
            elif canon and canon in orig_vals:
                val = orig_vals[canon]
            else:
                val = ""
            if isinstance(val, list):
                val = ", ".join(val)
            row_cells.append(sanitize_csv_cell(val))
        writer.writerow(row_cells)

    csv_counts = dict(job.get("csv_counts") or {})
    csv_counts["exported"] = int(csv_counts.get("exported") or 0) + 1
    csv_counts["last_export_approved_rows"] = approved_rows
    csv_counts["last_export_changed_rows"] = changed_rows
    shopify_counts = dict(job.get("shopify_counts") or {})
    col.update_one(
        {"_id": oid},
        {
            "$set": {
                "csv_counts": csv_counts,
                "counts": {**csv_counts, **shopify_counts},
                "updated_at": datetime.now(timezone.utc),
            }
        },
    )
    return buf.getvalue()


def export_csv_optimization_report(
    *,
    job_id: str,
    shop_domain: str,
    application_id: str,
    audit_col: Any = None,
) -> str:
    """Export separate Before/After & Shopify sync report CSV with formula-injection protection."""
    job = get_csv_seo_job(job_id=job_id, shop_domain=shop_domain, application_id=application_id, audit_col=audit_col)
    report_headers = [
        "row_id",
        "row_number",
        "handle",
        "product_id",
        "csv_approval_status",
        "shopify_match_status",
        "shopify_sync_status",
        "approved_fields",
        "rejected_fields",
        "before_title",
        "after_title",
        "before_seo_title",
        "after_seo_title",
        "before_seo_description",
        "after_seo_description",
        "error",
    ]
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(report_headers)

    for item in job.get("items") or []:
        orig = item.get("original_values") or {}
        approved = item.get("approved_fields") or {}
        verified = item.get("verified_values") or {}
        after = verified if item.get("shopify_sync_status") == "verified" else approved
        row = [
            item.get("row_id", ""),
            item.get("row_number", ""),
            item.get("handle", ""),
            item.get("product_id") or "",
            item.get("csv_approval_status", ""),
            item.get("shopify_match_status", ""),
            item.get("shopify_sync_status", ""),
            ", ".join(approved.keys()),
            ", ".join(item.get("rejected_fields") or []),
            orig.get("title", ""),
            after.get("title", orig.get("title", "")),
            orig.get("seo_title", ""),
            after.get("seo_title", orig.get("seo_title", "")),
            orig.get("seo_description", ""),
            after.get("seo_description", orig.get("seo_description", "")),
            item.get("error") or "",
        ]
        writer.writerow([sanitize_csv_cell(cell) for cell in row])

    return buf.getvalue()
