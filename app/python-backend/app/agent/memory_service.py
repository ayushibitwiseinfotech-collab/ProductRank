"""
Dynamic store memory and merchant intelligence service.

Responsibilities:
- Provide store-agnostic memory retrieval and prompt assembly for ANY connected Shopify store.
- Retrieve only relevant memories and active merchant guidelines for a specific product or task.
- Dynamically learn from explicit merchant instructions, approved proposals, and rejection feedback.
- Enforce strict credential sanitization (never save access tokens or secrets).
- Prevent prompt bloat via top-K relevance limits.
- Never invent product facts or override verified evidence.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from app.repositories.merchant_rules import get_active_rules
from app.repositories.store_memory import (
    create_memory,
    search_relevant_memories,
    sanitize_memory_text,
)

logger = logging.getLogger(__name__)

# Patterns that indicate explicit merchant instructions/preferences
_DIRECTIVE_PATTERNS = [
    re.compile(r"\b(?:always|never|do not|don't)\s+(?:use|include|mention|add|change|alter|write)\b", re.IGNORECASE),
    re.compile(r"\b(?:our brand|our tone|brand voice|our style)\s+(?:is|must be|should be)\b", re.IGNORECASE),
    re.compile(r"\b(?:we prefer|we always|we never|our policy is|rule:)\b", re.IGNORECASE),
    re.compile(r"\b(?:keep descriptions?|all descriptions?)\s+(?:under|short|concise|detailed|bulleted)\b", re.IGNORECASE),
    re.compile(r"\b(?:target audience is|our customers are)\b", re.IGNORECASE),
    re.compile(r"\b(?:prefer|preferring|always use|never use)\s+(?:natural lighting|studio lighting|white studio|studio backgrounds?|clean backgrounds?)\b", re.IGNORECASE),
    re.compile(r"\b(?:background|lighting|pot style|photo|image)\s+(?:is\s+too|looks\s+too|should\s+be|must\s+be)\b", re.IGNORECASE),
    re.compile(r"\b(?:background too dark|product looks artificial|wrong pot style|prefer natural lighting|prefer white studio backgrounds)\b", re.IGNORECASE),
]


def extract_keywords_from_product(product: dict[str, Any] | None) -> tuple[list[str], list[str]]:
    """Extract search terms and tags dynamically from any product data."""
    if not product or not isinstance(product, dict):
        return [], []

    tags = []
    raw_tags = product.get("tags") or []
    if isinstance(raw_tags, list):
        tags.extend([str(t).strip().lower() for t in raw_tags if str(t).strip()])
    elif isinstance(raw_tags, str):
        tags.extend([t.strip().lower() for t in raw_tags.split(",") if t.strip()])

    keywords = []
    title = str(product.get("title") or "").strip()
    if title:
        keywords.extend([w.lower() for w in re.findall(r"\b[a-zA-Z]{3,}\b", title)])

    ptype = str(product.get("productType") or "").strip()
    if ptype:
        keywords.append(ptype.lower())
        tags.append(ptype.lower())

    vendor = str(product.get("vendor") or "").strip()
    if vendor:
        keywords.append(vendor.lower())

    cat = product.get("category")
    if isinstance(cat, dict):
        cat_name = str(cat.get("name") or "").strip()
        if cat_name:
            keywords.append(cat_name.lower())
            tags.append(cat_name.lower())

    # Return de-duplicated lists
    return list(dict.fromkeys(keywords))[:15], list(dict.fromkeys(tags))[:10]


def retrieve_store_context_for_product(
    application_id: str,
    shop_domain: str,
    product: dict[str, Any] | None = None,
    task_intent: str | None = None,
    *,
    memory_limit: int = 4,
) -> dict[str, Any]:
    """
    Retrieve active rules and top-K relevant memories for the target product/task.
    Works dynamically for any product category (Pottery, Hardware, Audio, etc.).
    """
    if not application_id or not shop_domain:
        return {
            "active_rules": [],
            "relevant_memories": [],
            "prompt_context": "",
        }

    # 1. Active merchant guidelines
    active_rules = get_active_rules(application_id, shop_domain)

    # 2. Extract product tags & keywords for relevance search
    keywords, tags = extract_keywords_from_product(product)
    if task_intent:
        keywords.append(str(task_intent).lower())

    # 3. Retrieve relevant memories (top-K)
    relevant_memories = search_relevant_memories(
        application_id,
        shop_domain,
        query_keywords=keywords,
        tags=tags,
        limit=memory_limit,
    )

    # 4. Format concise prompt string
    context_lines = []
    if active_rules:
        context_lines.append("ACTIVE MERCHANT GUIDELINES & POLICIES:")
        for rule in active_rules:
            context_lines.append(f"- {rule}")

    if relevant_memories:
        context_lines.append("STORE PREFERENCES & LEARNED MERCHANT DECISIONS:")
        for mem in relevant_memories:
            m_title = mem.get("title") or "Merchant Preference"
            m_content = mem.get("content") or ""
            context_lines.append(f"- [{m_title}]: {m_content}")

    prompt_context = ""
    if context_lines:
        prompt_context = "\nSTORE-SPECIFIC GUIDELINES & PREFERENCES:\n" + "\n".join(context_lines) + "\n"

    return {
        "active_rules": active_rules,
        "relevant_memories": relevant_memories,
        "prompt_context": prompt_context,
    }


def learn_from_merchant_instruction(
    application_id: str,
    shop_domain: str,
    message: str,
) -> dict[str, Any] | None:
    """
    Conservative extraction: Detect if a merchant chat message explicitly states
    a durable preference or guideline.
    Casual instructions ('improve this description', 'ok', 'yes') are ignored.
    """
    clean_msg = sanitize_memory_text(message)
    if not clean_msg or len(clean_msg) < 10:
        return None

    is_directive = any(pattern.search(clean_msg) for pattern in _DIRECTIVE_PATTERNS)
    if not is_directive:
        return None

    title = clean_msg[:60].strip()
    if len(clean_msg) > 60:
        title = title.rsplit(" ", 1)[0] + "..."

    return create_memory(
        application_id=application_id,
        shop_domain=shop_domain,
        title=title,
        content=clean_msg,
        memory_type="brand_preference",
        tags=[],
        source="merchant_instruction",
    )


def learn_from_proposal_approval(
    application_id: str,
    shop_domain: str,
    proposal: dict[str, Any],
    product: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """
    Synthesize an approved decision pattern into persistent store memory.
    Captures what formatting or phrasing was accepted by the merchant.
    """
    if not proposal or not isinstance(proposal, dict):
        return None

    proposed_updates = proposal.get("proposed_updates") or {}
    product_title = proposal.get("product_title") or (product.get("title") if product else "") or "Product"
    
    # Check what was approved
    approved_parts = []
    if proposed_updates.get("descriptionHtml"):
        approved_parts.append("improved description structure")
    if proposed_updates.get("title"):
        approved_parts.append("title formatting")
    if proposed_updates.get("seo_title") or proposed_updates.get("seo_description"):
        approved_parts.append("SEO metadata")
    if proposed_updates.get("media"):
        approved_parts.append("product image candidate")

    if not approved_parts:
        return None

    _, tags = extract_keywords_from_product(product)
    if proposed_updates.get("media"):
        tags.extend(["media", "image", "hero_image"])

    title = f"Approved decision for {product_title[:40]}"
    content = (
        f"Merchant approved {', '.join(approved_parts)} for '{product_title}'. "
        "Verified specifications and grounded phrasing were accepted."
    )

    return create_memory(
        application_id=application_id,
        shop_domain=shop_domain,
        title=title,
        content=content,
        memory_type="approved_decision",
        tags=tags,
        source="proposal_approval",
    )


def learn_from_merchant_feedback(
    application_id: str,
    shop_domain: str,
    feedback_text: str,
    context: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """
    Save corrective feedback or critique from a merchant into memory.
    """
    clean_feedback = sanitize_memory_text(feedback_text)
    if not clean_feedback or len(clean_feedback) < 6:
        return None

    tags = []
    if context and isinstance(context, dict):
        p_tags = context.get("tags") or []
        if isinstance(p_tags, list):
            tags.extend([str(t).strip().lower() for t in p_tags if str(t).strip()])

    title = clean_feedback[:60].strip()
    if len(clean_feedback) > 60:
        title = title.rsplit(" ", 1)[0] + "..."

    return create_memory(
        application_id=application_id,
        shop_domain=shop_domain,
        title=f"Feedback: {title}",
        content=clean_feedback,
        memory_type="feedback_correction",
        tags=tags,
        source="merchant_feedback",
    )
