"""Application service for researching and validating one Shopify product with reusable persistence."""

from __future__ import annotations

from urllib.parse import urlparse

from app.agent.evidence_validator import validate_research_evidence
from app.agent.recommender import build_verified_product_facts
from app.agent.researcher import research_product
from app.repositories.product_research import (
    get_saved_product_research,
    save_product_research,
)


def has_inspected_external_sources(research: dict | None) -> bool:
    if not isinstance(research, dict):
        return False
    if research.get("research_status") != "completed":
        return False
    sources = research.get("sources")
    if not isinstance(sources, list):
        return False
    for source in sources:
        if not isinstance(source, dict):
            continue
        if source.get("fetch_status") != "inspected":
            continue
        content = source.get("page_content")
        if not isinstance(content, str) or not content.strip():
            continue
        url = str(source.get("url") or "").strip()
        try:
            parsed = urlparse(url)
            if parsed.scheme in ("http", "https") and parsed.netloc:
                return True
        except ValueError:
            continue
    return False


def has_validated_external_research(research: dict | None, evidence: dict | None) -> bool:
    if not has_inspected_external_sources(research):
        return False
    if not isinstance(evidence, dict):
        return False
    if evidence.get("validation_status") not in ("review_required", "verified_match"):
        return False
    if evidence.get("product_identity_match") is False:
        return False
    return True


async def research_product_evidence(
    product_id: str,
    shopify_client,
    *,
    shop_domain: str | None = None,
    application_id: str | None = None,
    force_refresh: bool = False,
    research_col=None,
):
    import time as _t, logging as _lg
    _t0 = _t.perf_counter()
    product = await shopify_client.get_product_by_id(product_id)
    _lg.getLogger("timing").warning("[TIMING] research: shopify fetch %.2fs", _t.perf_counter() - _t0)
    store = shop_domain or getattr(shopify_client, "shop_domain", None) or ""

    if store and not force_refresh:
        try:
            saved = get_saved_product_research(
                shop_domain=store,
                application_id=application_id,
                product_id=product.get("id") or product_id,
                research_col=research_col,
            )
            if (
                saved
                and saved.get("freshness_status") == "fresh"
                and has_validated_external_research(
                    saved.get("research_findings"),
                    saved.get("evidence"),
                )
            ):
                return {
                    "product_id": product["id"],
                    "product_title": product["title"],
                    "research": saved.get("research_findings") or {},
                    "evidence": saved.get("evidence") or {},
                    "research_source_indicator": "Reused Saved Research",
                    "research_record": saved,
                }
        except Exception:
            pass

    product_facts = build_verified_product_facts(product)
    _t1 = _t.perf_counter()
    research = await research_product(product_facts)
    _lg.getLogger("timing").warning("[TIMING] research: research_product %.2fs", _t.perf_counter() - _t1)
    _t2 = _t.perf_counter()
    evidence = await validate_research_evidence(
        product_facts=product_facts,
        research=research,
    )
    _lg.getLogger("timing").warning("[TIMING] research: validate_evidence %.2fs", _t.perf_counter() - _t2)

    is_live_validated = has_validated_external_research(research, evidence)
    saved_record = None
    if store and is_live_validated:
        try:
            saved_record = save_product_research(
                shop_domain=store,
                application_id=application_id,
                product_id=product.get("id") or product_id,
                product_handle=product.get("handle") or "",
                research_query=product.get("title") or "",
                research_findings=research,
                evidence=evidence,
                research_col=research_col,
            )
        except Exception:
            saved_record = None

    return {
        "product_id": product["id"],
        "product_title": product["title"],
        "research": research,
        "evidence": evidence,
        "research_source_indicator": (
            "Fresh Live Research" if is_live_validated else "Shopify Product Facts"
        ),
        "research_record": saved_record,
    }
