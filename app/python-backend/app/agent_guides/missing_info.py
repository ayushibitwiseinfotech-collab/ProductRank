"""
Missing information and factual product readiness analyzer.

Classifies each product field:
- Present
- Missing
- Incomplete
- Conflicting

Identifies unverified factual gaps (material, dimensions, capacity, care instructions, features)
and determines whether enough verified facts exist for a grounded proposal.
"""

from __future__ import annotations

import re
from typing import Any

from app.agent.workflows.product_matcher import detect_title_description_conflict


def classify_product_field_completeness(product: dict[str, Any]) -> dict[str, Any]:
    """
    Inspect product fields individually and classify each as:
    - present
    - missing
    - incomplete
    - conflicting
    """
    title = str(product.get("title") or "").strip()
    raw_desc = str(product.get("descriptionHtml") or "").strip()
    clean_desc = re.sub(r"<[^>]*>", " ", raw_desc).strip()
    vendor = str(product.get("vendor") or "").strip()
    product_type = str(product.get("productType") or "").strip()
    tags = product.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]

    images = (product.get("images") or {}).get("nodes", []) if isinstance(product.get("images"), dict) else (product.get("images") or [])
    variants = (product.get("variants") or {}).get("nodes", []) if isinstance(product.get("variants"), dict) else (product.get("variants") or [])
    seo = product.get("seo") or {}
    seo_title = str(seo.get("title") or "").strip()
    seo_desc = str(seo.get("description") or "").strip()

    # 1. Title
    title_conflict = detect_title_description_conflict(title, clean_desc)
    if not title:
        title_status = "missing"
    elif title_conflict.get("conflict"):
        title_status = "conflicting"
    elif len(title) < 5 or title.lower() in {"product", "untitled", "new product"}:
        title_status = "incomplete"
    else:
        title_status = "present"

    # 2. Description
    if not clean_desc:
        desc_status = "missing"
    elif title_conflict.get("conflict"):
        desc_status = "conflicting"
    elif len(clean_desc.split()) < 15 or clean_desc.lower() in {"good product", "best quality", "item"}:
        desc_status = "incomplete"
    else:
        desc_status = "present"

    # 3. Product Type
    pt_status = "present" if product_type else "missing"

    # 4. Vendor / Brand
    vendor_status = "present" if vendor else "missing"

    # 5. Tags
    tags_status = "present" if len(tags) >= 2 else ("incomplete" if len(tags) == 1 else "missing")

    # 6. Images
    if not images:
        images_status = "missing"
    elif any(not (img.get("altText") or "").strip() for img in images if isinstance(img, dict)):
        images_status = "incomplete"
    else:
        images_status = "present"

    # 7. SEO Title
    if not seo_title:
        seo_title_status = "missing"
    elif len(seo_title) < 20 or len(seo_title) > 70:
        seo_title_status = "incomplete"
    else:
        seo_title_status = "present"

    # 8. SEO Description
    if not seo_desc:
        seo_desc_status = "missing"
    elif len(seo_desc) < 80 or len(seo_desc) > 160:
        seo_desc_status = "incomplete"
    else:
        seo_desc_status = "present"

    # 9. Variants and Options
    if not variants:
        variants_status = "missing"
    else:
        # Check if single default variant or real configured variants
        has_real_sku = any(bool(v.get("sku")) for v in variants if isinstance(v, dict))
        variants_status = "present" if has_real_sku or len(variants) > 1 else "incomplete"

    field_classifications = {
        "title": {"status": title_status, "value": title},
        "description": {"status": desc_status, "value": clean_desc},
        "product_type": {"status": pt_status, "value": product_type},
        "vendor": {"status": vendor_status, "value": vendor},
        "tags": {"status": tags_status, "value": tags},
        "images": {"status": images_status, "count": len(images)},
        "seo_title": {"status": seo_title_status, "value": seo_title},
        "seo_description": {"status": seo_desc_status, "value": seo_desc},
        "variants": {"status": variants_status, "count": len(variants)},
    }

    # Identify unverified e-commerce attribute gaps that cannot be safely invented
    desc_lower = clean_desc.lower()
    unverified_facts_missing = []
    if not any(k in desc_lower for k in ["made of", "material", "crafted from", "cotton", "ceramic", "metal", "plastic", "wood", "silk"]):
        unverified_facts_missing.append("Material or construction composition is not specified.")
    if not any(k in desc_lower for k in ["cm", "inch", "dimension", "size", "height", "width", "capacity", "ml", "litres", "grams"]):
        unverified_facts_missing.append("Dimensions, capacity, or physical sizing are not documented.")
    if any(k in title.lower() for k in ["plant", "flower", "tree", "seeds"]):
        if not any(k in desc_lower for k in ["water", "sunlight", "soil", "care", "indoor", "outdoor"]):
            unverified_facts_missing.append("Plant care instructions (watering, light needs) are not documented.")

    # Determine proposal readiness decision:
    # A. enough_facts: title and basic product context exist, no conflicts
    # B. partial_facts: title exists, some gaps, but safe retail description is possible
    # C. critical_missing_or_conflicting: title missing or conflict detected -> do not invent
    if title_conflict.get("conflict"):
        decision = "critical_missing_or_conflicting"
        can_generate = False
        summary_reason = title_conflict["reason"]
    elif not title or title_status == "missing":
        decision = "critical_missing_or_conflicting"
        can_generate = False
        summary_reason = "Product title is missing; cannot generate grounded product proposals."
    elif desc_status == "present" and pt_status == "present" and vendor_status == "present":
        decision = "enough_facts"
        can_generate = True
        summary_reason = "Sufficient verified facts present for high-quality proposal drafting."
    else:
        decision = "partial_facts"
        can_generate = True
        summary_reason = "Core product identity verified; drafting grounded proposal while noting unverified specification gaps."

    return {
        "product_id": product.get("id"),
        "product_title": title,
        "field_classifications": field_classifications,
        "unverified_facts_missing": unverified_facts_missing,
        "conflict": title_conflict,
        "proposal_decision": decision,
        "can_generate_proposal": can_generate,
        "summary_reason": summary_reason,
    }
