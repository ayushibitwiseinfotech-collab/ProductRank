
import html
import json
import re

from app.agent.gemini_client import generate_gemini_text


def clean_description(text: str) -> str:
    """Keep only customer-facing description text."""

    if not text:
        return ""

    text = re.sub(r"```(?:html|text)?", "", text, flags=re.IGNORECASE)
    text = text.replace("```", "").strip()

    unwanted_sections = [
        "merchant information needed",
        "missing information",
        "information needed from merchant",
        "additional information required",
        "internal notes",
    ]

    lower_text = text.lower()

    positions = [
        lower_text.find(section)
        for section in unwanted_sections
        if lower_text.find(section) >= 0
    ]

    if positions:
        text = text[:min(positions)]

    # Filter out metadata filler artifacts
    text = re.sub(r"\bavailable at a price of\s+[0-9.$]+", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\boffered by\s+[a-zA-Z0-9_\-\s]+", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\bDefault Title\b", "", text, flags=re.IGNORECASE)

    # Clean dangling copula / incomplete sentence endings caused by stripping or bad AI output
    text = re.sub(r"\s+\b(?:is|are|was|were|features|has|with|a|an|the)\s*\.", ".", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+\b(?:is|are|was|were|features|has|with|a|an|the)\s*$", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\b(?:is|are|was|were|features|has|with|a|an|the)\s*\.\s*", ". ", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+\.", ".", text)
    text = re.sub(r"\.{2,}", ".", text)

    lines = []

    for line in text.splitlines():
        line = line.strip()

        if not line:
            continue

        if line.lower() in {
            "description:",
            "product description:",
            "improved description:",
            "customer-facing description:",
        }:
            continue

        is_bullet = bool(re.match(r"^[-*•]\s*", line))
        line = re.sub(r"^[-*•]\s*", "- " if is_bullet else "", line)
        line = re.sub(r"^#{1,6}\s*", "", line)
        line = line.replace("**", "").replace("__", "")
        line = re.sub(r"\b(?:is|are|was|were|features|has|with|a|an|the)\s*\.?$", "", line, flags=re.IGNORECASE).strip()
        if not line or line in {".", ",", ";", "-"}:
            continue

        lines.append(line)

    return "\n".join(lines).strip()


def format_rich_description_html(text: str) -> str:
    """Convert text with paragraphs and bullet points into clean, valid Shopify HTML."""
    if not text:
        return ""
    text = text.strip()
    if re.search(r"<(?:p|ul|li|div|br)[^>]*>", text, re.IGNORECASE):
        return text

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    html_parts = []
    current_list_items = []

    def flush_list():
        nonlocal current_list_items
        if current_list_items:
            items_str = "".join(f"<li>{html.escape(item)}</li>" for item in current_list_items)
            html_parts.append(f"<ul>{items_str}</ul>")
            current_list_items = []

    for line in lines:
        bullet_match = re.match(r"^[-*•]\s+(.*)$", line)
        if bullet_match:
            current_list_items.append(bullet_match.group(1).strip())
        else:
            flush_list()
            html_parts.append(f"<p>{html.escape(line)}</p>")

    flush_list()
    return "".join(html_parts) if html_parts else f"<p>{html.escape(text)}</p>"


def text_to_html(text: str) -> str:
    """Convert customer-facing text into safe paragraph HTML."""

    if not text:
        return ""

    text = html.unescape(str(text))
    text = re.sub(r"<[^>]*>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()

    if not text:
        return ""

    return f"<p>{html.escape(text)}</p>"


def is_meaningful_description_improvement(current_desc: str, proposed_desc: str) -> bool:
    """
    Check if the proposed description is a substantive improvement rather than
    a trivial rewording, capitalization change, or minor stopword swap.
    """
    if not proposed_desc or not proposed_desc.strip():
        return False
    if not current_desc or not current_desc.strip():
        return True

    def _normalize_tokens(text: str) -> list[str]:
        clean = re.sub(r"<[^>]*>", " ", text)
        clean = html.unescape(clean)
        tokens = re.findall(r"\b[a-z0-9]+\b", clean.lower())
        stopwords = {"a", "an", "the"}
        return [t for t in tokens if t not in stopwords]

    tokens_curr = _normalize_tokens(current_desc)
    tokens_prop = _normalize_tokens(proposed_desc)

    if not tokens_prop:
        return False
    if not tokens_curr:
        return True

    # If normalized tokens are identical (ignoring articles/case)
    if tokens_curr == tokens_prop:
        return False

    set_curr = set(tokens_curr)
    set_prop = set(tokens_prop)

    # If vocabulary is identical with minor reordering/length difference
    if set_curr == set_prop and abs(len(tokens_curr) - len(tokens_prop)) <= 2:
        return False

    intersection = len(set_curr & set_prop)
    union = len(set_curr | set_prop)
    similarity = intersection / union if union > 0 else 1.0

    # If 85%+ vocabulary match and word count difference is <= 3, treat as trivial
    if similarity >= 0.85 and abs(len(tokens_curr) - len(tokens_prop)) <= 3:
        return False

    # Do not overwrite a detailed existing description (20+ words) with a short generic template or stub
    if len(tokens_curr) >= 20 and len(tokens_prop) < len(tokens_curr) * 0.75:
        return False

    # Reject proposed descriptions that look like robotic metadata templates (e.g. "[Title] by [Vendor]. Product type: ...")
    clean_prop_lower = proposed_desc.lower()
    if "product type:" in clean_prop_lower or "vendor:" in clean_prop_lower or "sku:" in clean_prop_lower:
        return False
    if len(tokens_curr) >= 15 and len(tokens_prop) < 25:
        return False

    return True


def suggest_store_aligned_tags(
    product: dict,
    store_profile: dict | None = None,
    raw_suggested_tags: list | None = None,
) -> list[str]:
    """
    Generate relevant tags strictly based on verified product information,
    preferring existing store vocabulary and avoiding unsupported attributes.
    """
    current_tags = product.get("tags") or []
    existing_tag_set = {str(t).lower(): str(t) for t in current_tags}

    store_vocab = {}
    if store_profile and isinstance(store_profile, dict):
        vocab_list = (
            store_profile.get("existing_tags")
            or store_profile.get("tag_vocabulary")
            or store_profile.get("store_tags")
            or []
        )
        for t in vocab_list:
            if isinstance(t, str) and t.strip():
                store_vocab[t.strip().lower()] = t.strip()

    candidates = []

    # 1. Product type
    ptype = (product.get("productType") or "").strip()
    if ptype and len(ptype) >= 2:
        candidates.append(ptype)

    # 2. Category name tokens
    cat_fullName = ((product.get("category") or {}).get("fullName") or "").strip()
    if cat_fullName:
        for part in cat_fullName.split(">"):
            p = part.strip()
            if p and len(p) >= 3 and p.lower() not in {"home", "goods", "general"}:
                candidates.append(p)

    # 3. Vendor / Brand
    vendor = (product.get("vendor") or "").strip()
    if vendor and vendor.lower() not in {"unknown", "default", "vendor"} and len(vendor) >= 2:
        candidates.append(vendor)

    # 4. Product Title significant tokens (e.g. "Bonsai", "Planter", "Fern")
    title = (product.get("title") or "").strip()
    if title:
        for w in title.split():
            clean_w = re.sub(r"[^a-zA-Z0-9]", "", w)
            if len(clean_w) >= 4 and clean_w.lower() not in {"with", "from", "inch", "pack", "size", "best", "good"}:
                candidates.append(clean_w.title())

    # 5. Raw suggested tags from AI if provided
    if raw_suggested_tags and isinstance(raw_suggested_tags, list):
        for t in raw_suggested_tags:
            if isinstance(t, str) and t.strip():
                candidates.append(t.strip())

    # Reconcile candidates against store vocabulary or format cleanly
    result_tags = list(current_tags)
    for c in candidates:
        c_clean = c.strip()
        c_lower = c_clean.lower()
        if not c_clean or c_lower in existing_tag_set:
            continue
        # If matches store vocabulary case-insensitively, use store exact casing
        if c_lower in store_vocab:
            aligned_tag = store_vocab[c_lower]
        else:
            aligned_tag = c_clean.title() if c_clean.islower() else c_clean
        result_tags.append(aligned_tag)
        existing_tag_set[c_lower] = aligned_tag

    return result_tags[:12]


def parse_ai_json(text: str) -> dict:
    """Parse a JSON object returned by the AI."""

    text = (text or "").strip()

    text = re.sub(
        r"^```(?:json)?\s*",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"\s*```$", "", text)

    start = text.find("{")
    end = text.rfind("}")

    if start < 0 or end < start:
        raise ValueError("AI did not return valid JSON suggestions.")

    try:
        result = json.loads(text[start:end + 1])
    except json.JSONDecodeError as exc:
        raise ValueError("AI returned invalid JSON.") from exc

    if not isinstance(result, dict):
        raise ValueError("AI response must be a JSON object.")

    return result


def _extract_verified_metafields(product: dict, limit: int = 12) -> list[dict]:
    """Extract non-empty verified product metafields cleanly."""
    raw = product.get("metafields")
    nodes = raw.get("nodes", []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
    extracted = []
    for item in nodes:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip()
        val = str(item.get("value") or "").strip()
        if not key or not val:
            continue
        ns = str(item.get("namespace") or "").strip()
        extracted.append({
            "namespace": ns,
            "key": key,
            "value": val[:200],
        })
        if len(extracted) >= limit:
            break
    return extracted


def validate_seo_and_title_fields(
    product: dict,
    *,
    seo_title: str | None = None,
    seo_description: str | None = None,
    proposed_title: str | None = None,
) -> dict:
    """
    Validate SEO title, SEO meta description, and proposed product title before saving proposals.
    Enforces bounds, strips HTML/placeholders/unsupported claims, and rejects trivial/invalid values.
    """
    title = str(product.get("title") or "").strip()
    vendor = str(product.get("vendor") or "").strip()
    product_type = str(product.get("productType") or "").strip()
    tags = product.get("tags") or []
    existing_desc = html.unescape(re.sub(r"<[^>]*>", " ", str(product.get("descriptionHtml") or "")))
    facts_corpus = f"{title} {vendor} {product_type} {' '.join(str(t) for t in tags)} {existing_desc}".lower()

    placeholder_tokens = {"tbd", "n/a", "none", "null", "placeholder", "test product", "sample product"}
    unsupported_claims = [
        "beautiful blooms", "easy-care", "easy care", "durable",
        "top-rated", "best-selling", "luxury", "guaranteed to",
    ]

    def _clean_text(val: str | None) -> str:
        text = html.unescape(re.sub(r"<[^>]*>", " ", str(val or "")))
        return re.sub(r"\s+", " ", text).strip().strip('"\'')

    def _strip_unsupported(text: str) -> str:
        for claim in unsupported_claims:
            if claim in text.lower() and claim not in facts_corpus:
                text = re.sub(re.escape(claim), "", text, flags=re.IGNORECASE)
                text = re.sub(r"\s+", " ", text).strip(" ,;-")
        return text

    validated_seo_title = None
    if seo_title is not None:
        cand = _strip_unsupported(_clean_text(seo_title)).rstrip(" |-–—:/,;.")
        if cand and cand.lower() not in placeholder_tokens and len(cand) >= 4:
            if len(cand) > 60:
                clipped = cand[:60]
                if " " in clipped:
                    clipped = clipped.rsplit(" ", 1)[0]
                cand = clipped.rstrip(" |-–—:/,;.")
            if cand and len(cand) >= 4:
                validated_seo_title = cand

    validated_seo_desc = None
    if seo_description is not None:
        cand = _strip_unsupported(_clean_text(seo_description))
        if cand and cand.lower() not in placeholder_tokens and len(cand) >= 20:
            if len(cand) > 160:
                words = cand[:156].split()
                truncated = " ".join(words[:-1]) if len(words) > 1 else cand[:156].rstrip(" ,;.")
                cand = truncated.rstrip(" ,;.") + "..."
            validated_seo_desc = cand

    validated_title = None
    if proposed_title is not None:
        cand = _strip_unsupported(_clean_text(proposed_title))
        if cand and cand.lower() not in placeholder_tokens and 3 <= len(cand) <= 100 and re.search(r"[a-zA-Z0-9]", cand):
            validated_title = cand

    return {
        "seo_title": validated_seo_title,
        "seo_description": validated_seo_desc,
        "title": validated_title,
    }


def build_verified_product_facts(product: dict) -> dict:
    """Pass actual Shopify facts to the AI, not invented facts."""

    variants = (product.get("variants") or {}).get("nodes", [])
    images = (product.get("images") or {}).get("nodes", [])
    category = product.get("category") or {}
    seo = product.get("seo") or {}
    metafields = _extract_verified_metafields(product)

    variant_facts = []
    for variant in variants:
        if not isinstance(variant, dict):
            continue
        v_entry = {
            "title": variant.get("title") if (variant.get("title") or "").strip().lower() not in {"default title", "default"} else "",
            "requires_shipping": variant.get("requiresShipping"),
            "sku": variant.get("sku"),
            "barcode": variant.get("barcode"),
            "price": variant.get("price"),
            "compare_at_price": variant.get("compareAtPrice"),
        }
        if variant.get("weight") is not None:
            v_entry["weight"] = variant.get("weight")
            v_entry["weight_unit"] = variant.get("weightUnit")
        variant_facts.append(v_entry)

    facts = {
        "id": product.get("id"),
        "title": product.get("title"),
        "vendor": product.get("vendor"),
        "product_type": product.get("productType"),
        "category": category.get("fullName"),
        "tags": product.get("tags") or [],
        "existing_description": product.get("descriptionHtml") or "",
        "seo_title": seo.get("title"),
        "seo_description": seo.get("description"),
        "images": [
            {
                "alt_text": image.get("altText"),
            }
            for image in images
        ],
        "variants": variant_facts,
    }
    if metafields:
        facts["metafields"] = metafields
    return facts


def build_description_safe_product_facts(product: dict) -> dict:
    """Return verified product facts without commercial variant metadata."""
    facts = build_verified_product_facts(product)

    excluded_fields = {
        "sku",
        "barcode",
        "price",
        "compare_at_price",
    }

    facts["variants"] = [
        {
            key: value
            for key, value in variant.items()
            if key not in excluded_fields
        }
        for variant in facts.get("variants", [])
    ]

    return facts


def _empty_suggestions() -> dict:
    """Return a consistent empty suggestion structure."""

    return {
        "title_suggestion": "",
        "description_suggestion": "",
        "product_type_suggestion": "",
        "category_suggestion": "",
        "tags_suggestion": [],
        "seo_title_suggestion": "",
        "seo_description_suggestion": "",
        "image_alt_suggestions": [],
        "missing_information": [],
        "explanations": [],
    }


def _get_safe_verified_claims(evidence: dict) -> list:
    """
    Extract facts accepted by the evidence validator.

    The validator must already have checked source content and product
    identity. This function applies additional structural checks.
    """

    if (
        evidence.get("validation_status") != "review_required"
        or evidence.get("product_identity_match") is not True
    ):
        return []

    verified_facts = evidence.get("verified_facts", [])

    if not isinstance(verified_facts, list):
        return []

    safe_claims = []

    for item in verified_facts:
        if not isinstance(item, dict):
            continue

        fact = item.get("fact")
        source_urls = item.get("source_urls")

        if not isinstance(fact, str) or not fact.strip():
            continue

        if not isinstance(source_urls, list) or not source_urls:
            continue

        # Only accept claims with at least one non-empty source URL.
        valid_sources = [
            url.strip()
            for url in source_urls
            if isinstance(url, str) and url.strip()
        ]

        if not valid_sources:
            continue

        safe_claims.append(fact.strip())

    return list(dict.fromkeys(safe_claims))


async def generate_product_suggestions(
    product: dict,
    evidence: dict | None = None,
    store_profile: dict | None = None,
    active_rules: list[str] | None = None,
    relevant_memories: list[dict] | None = None,
    prompt_context: str | None = None,
) -> dict:
    """
    Generate safe product suggestions.

    When evidence is supplied, use only validated, product-matched
    research. Do not manufacture product copy from Shopify identity fields.

    When evidence is omitted, retain the legacy Gemini suggestion path.
    Integrates dynamic store profile, active merchant rules, and relevant memories
    without hardcoding any industry-specific rules or product categories.
    """

    facts = build_description_safe_product_facts(product)

    business_context_str = ""
    context_lines = []

    if store_profile and isinstance(store_profile, dict):
        b_name = store_profile.get("business_name") or ""
        b_cat = store_profile.get("business_category") or ""
        cat_status = store_profile.get("category_status", "confirmed")
        cat_note = f" (Catalog suggestion: {b_cat})" if cat_status == "suggested" else f" ({b_cat})"
        rules = list(store_profile.get("rules") or [])
        prefs = store_profile.get("merchant_preferences") or {}

        if b_name:
            context_lines.append(f"Store Name: {b_name}")
        if b_cat:
            context_lines.append(f"Industry / Category: {b_cat}{cat_note}")
        if prefs:
            context_lines.append(f"Merchant Preferences: {json.dumps(prefs)}")

        # Merge active rules from parameter or database lookup
        combined_rules = list(rules)
        if active_rules:
            for r in active_rules:
                if r and r not in combined_rules:
                    combined_rules.append(r)

        # Dynamic memory & rules lookup if (application_id, shop_domain) present and not pre-fetched
        app_id = store_profile.get("application_id")
        shop = store_profile.get("shop_domain")
        fetched_memories = list(relevant_memories or [])
        if app_id and shop and not active_rules and not relevant_memories:
            try:
                from app.agent.memory_service import retrieve_store_context_for_product
                ctx = retrieve_store_context_for_product(app_id, shop, product=product)
                for r in ctx.get("active_rules") or []:
                    if r and r not in combined_rules:
                        combined_rules.append(r)
                if ctx.get("relevant_memories"):
                    fetched_memories.extend(ctx["relevant_memories"])
            except Exception:
                pass
        if (
            wants_seo_desc
            and "description" not in seo_updates
            and not current_values.get("seo_description")
        ):
            title_part = str(current_values.get("title") or "").strip()
            ptype_part = str(current_values.get("productType") or "").strip()
            vendor_part = str(product.get("vendor") or "").strip()
            tag_parts = [str(t).strip() for t in (current_values.get("tags") or []) if str(t).strip()][:4]
            detail_bits = [p for p in [ptype_part, vendor_part] if p and p.casefold() not in title_part.casefold()]
            parts = [title_part] if title_part else []
            if detail_bits:
                parts.append(f"({', '.join(detail_bits)})")
            if tag_parts:
                parts.append(f"Features: {', '.join(tag_parts)}.")
            draft_desc = " ".join(parts).strip()
            if draft_desc:
                if len(draft_desc) > 155:
                    draft_desc = draft_desc[:152].rsplit(" ", 1)[0].rstrip(".,;:") + "..."
                seo_updates["description"] = draft_desc
                field_reasons["seo_description"] = (
                    f"Generated SEO meta description ({len(draft_desc)} chars) from verified title, type, vendor, and tags."
                )

        if combined_rules:
            context_lines.append("Store-Specific Merchant Rules & Policies:")
            for r in combined_rules:
                context_lines.append(f"- {r}")

        if fetched_memories:
            context_lines.append("Relevant Store Memory & Learned Merchant Preferences:")
            for m in fetched_memories:
                m_title = m.get("title") or "Merchant Preference"
                m_content = m.get("content") or ""
                context_lines.append(f"- [{m_title}]: {m_content}")

    elif active_rules or relevant_memories:
        if active_rules:
            context_lines.append("Store-Specific Merchant Rules & Policies:")
            for r in active_rules:
                context_lines.append(f"- {r}")
        if relevant_memories:
            context_lines.append("Relevant Store Memory & Learned Merchant Preferences:")
            for m in relevant_memories:
                m_title = m.get("title") or "Merchant Preference"
                m_content = m.get("content") or ""
                context_lines.append(f"- [{m_title}]: {m_content}")

    if prompt_context:
        context_lines.append(prompt_context.strip())

    if context_lines:
        business_context_str = "\nSTORE BUSINESS CONTEXT & ACTIVE GUIDELINES:\n" + "\n".join(context_lines) + "\n"

    # Shopify-data-only proposals may use Gemini to improve wording, but
    # the prompt is restricted to the supplied Shopify fields and does not
    # claim external research or verified facts.
    if (
        evidence is None
        or evidence.get("validation_status") == "shopify_data_only"
    ):
        from app.agent.system_instructions import build_shopify_only_suggestion_instructions

        prompt = build_shopify_only_suggestion_instructions(
            facts=facts,
            business_context_str=business_context_str,
        )

        from app.services.ai_usage_service import ai_usage_scope

        with ai_usage_scope(
            feature="Product Optimization",
            sub_feature="Product Description & SEO Generation",
        ):
            raw = await generate_gemini_text(prompt)
        result = parse_ai_json(raw)

        description = clean_description(
            str(result.get("description_suggestion") or "")
        )
        validated_meta = validate_seo_and_title_fields(
            product,
            seo_title=result.get("seo_title_suggestion"),
            seo_description=result.get("seo_description_suggestion"),
            proposed_title=result.get("title_suggestion"),
        )

        return {
            "product_id": product.get("id"),
            "product_title": product.get("title"),
            "title_suggestion": validated_meta.get("title") or "",
            "description_suggestion": description,
            "product_type_suggestion": str(
                result.get("product_type_suggestion") or ""
            ).strip(),
            "category_suggestion": str(
                result.get("category_suggestion") or ""
            ).strip(),
            "tags_suggestion": (
                result.get("tags_suggestion")
                if isinstance(result.get("tags_suggestion"), list)
                else []
            ),
            "seo_title_suggestion": validated_meta.get("seo_title") or "",
            "seo_description_suggestion": validated_meta.get("seo_description") or "",
            "image_alt_suggestions": (
                result.get("image_alt_suggestions")
                if isinstance(result.get("image_alt_suggestions"), list)
                else []
            ),
            "missing_information": (
                result.get("missing_information")
                if isinstance(result.get("missing_information"), list)
                else []
            ),
            "explanations": (
                result.get("explanations")
                if isinstance(result.get("explanations"), list)
                else []
            ),
        }

    # Validated external evidence remains handled conservatively below.
    if not isinstance(evidence, dict):
        evidence = {}

    result = _empty_suggestions()

    safe_claims = _get_safe_verified_claims(evidence)

    existing_description = str(
        facts.get("existing_description") or ""
    )

    existing_text = html.unescape(existing_description)
    existing_text = re.sub(r"<[^>]*>", " ", existing_text)
    existing_text = re.sub(r"\s+", " ", existing_text).strip()

    # Only add verified claims that are not already in the description.
    new_claims = [
        claim
        for claim in safe_claims
        if claim.casefold() not in existing_text.casefold()
    ]

    if new_claims:
        result["description_suggestion"] = " ".join(
            part
            for part in [existing_text, *new_claims]
            if part
        )

        result["explanations"] = [
            "Only validated, product-matched research facts were used.",
            "No unsupported product specifications or marketing claims were added.",
        ]

    title = str(facts.get("title") or "").strip()
    existing_seo_title = str(facts.get("seo_title") or "").strip()
    if title and not existing_seo_title:
        result["seo_title_suggestion"] = title
        result["explanations"].append(
            "Uses the verified Shopify product title to fill the missing SEO title."
        )

    existing_seo_description = str(facts.get("seo_description") or "").strip()
    if existing_text and not existing_seo_description:
        seo_text = re.sub(r"\s+", " ", existing_text).strip()
        if seo_text:
            result["seo_description_suggestion"] = (
                seo_text[:157].rstrip(" .,;:") + "..."
                if len(seo_text) > 160
                else seo_text
            )
            result["explanations"].append(
                "Reuses only the existing Shopify description to fill missing SEO metadata."
            )

    missing_information = evidence.get("missing_information", [])
    result["missing_information"] = (
        list(missing_information)
        if isinstance(missing_information, list)
        else []
    )
    if not existing_text and not safe_claims:
        result["missing_information"].append(
            "Provide accurate product features or specifications before drafting a new product description."
        )

    if not result["explanations"]:
        result["explanations"].append(
            "No safe field changes were found from the available Shopify data and validated research."
        )

    return {
        "product_id": product.get("id"),
        "product_title": product.get("title"),
        "title_suggestion": result["title_suggestion"],
        "description_suggestion": clean_description(
            result["description_suggestion"]
        ),
        "product_type_suggestion": result["product_type_suggestion"],
        "category_suggestion": result["category_suggestion"],
        "tags_suggestion": result["tags_suggestion"],
        "seo_title_suggestion": result["seo_title_suggestion"],
        "seo_description_suggestion": result["seo_description_suggestion"],
        "image_alt_suggestions": result["image_alt_suggestions"],
        "missing_information": result["missing_information"],
        "explanations": result["explanations"],
    }


def _build_core_field_assessments(
    current_values: dict,
    proposed_updates: dict,
    field_reasons: dict,
    *,
    evaluated_fields: set[str],
    title_eval: dict | None = None,
    desc_eval: dict | None = None,
    seo_eval: dict | None = None,
    include_all_core: bool = False,
) -> list[dict]:
    """
    Build structured field_assessments for ProposalCard / ProposalDetailsModal
    so all evaluated core fields (title, descriptionHtml, seo_title, seo_description)
    are returned with BEFORE, AFTER, status, and reason.
    """
    assessments: list[dict] = []
    seo_updates = proposed_updates.get("seo") if isinstance(proposed_updates.get("seo"), dict) else {}

    def _add(key: str, label: str, before: str, after: str, reason: str, is_good: bool):
        changed = bool(after and after != before)
        assessments.append({
            "key": key,
            "label": label,
            "category": "editable",
            "is_editable": True,
            "field_status": "needs_improvement" if changed else "no_change_required",
            "before": before,
            "after": after if changed else "",
            "reason": reason if changed else (reason or f"Existing {label.lower()} meets quality standards. No change required."),
        })

    if include_all_core or "title" in evaluated_fields or "title" in proposed_updates:
        t_before = current_values.get("title") or ""
        t_after = proposed_updates.get("title") or ""
        t_reason = field_reasons.get("title") or "Existing product title is well-formatted and meets retail standards. No change required."
        _add("title", "Product Title", t_before, t_after, t_reason, not bool(t_after))

    if include_all_core or "descriptionHtml" in evaluated_fields or "descriptionHtml" in proposed_updates:
        d_before = current_values.get("descriptionHtml") or ""
        d_after = proposed_updates.get("descriptionHtml") or ""
        d_words = (desc_eval or {}).get("word_count", 0)
        d_reason = field_reasons.get("descriptionHtml") or (
            f"Existing description is already {(desc_eval or {}).get('status', 'good').upper()} ({d_words} words) and meets quality standards. No change required."
        )
        _add("descriptionHtml", "Product Description", d_before, d_after, d_reason, not bool(d_after))

    if include_all_core or "seo" in evaluated_fields or "seo" in proposed_updates:
        st_before = current_values.get("seo_title") or ""
        st_after = seo_updates.get("title") or ""
        st_reason = field_reasons.get("seo_title") or field_reasons.get("seo") or "Existing SEO title meets search optimization standards. No change required."
        _add("seo_title", "SEO Title", st_before, st_after, st_reason, not bool(st_after))

        sd_before = current_values.get("seo_description") or ""
        sd_after = seo_updates.get("description") or ""
        sd_reason = field_reasons.get("seo_description") or field_reasons.get("seo") or "Existing meta description meets search optimization standards. No change required."
        _add("seo_description", "Meta Description", sd_before, sd_after, sd_reason, not bool(sd_after))

    return assessments


def _evaluate_quality_guidance(product: dict, evidence: dict | None = None) -> dict:
    try:
        from app.agent_guides.dispatcher import get_guidance_dispatcher
        return get_guidance_dispatcher().evaluate_product(product, evidence=evidence)
    except Exception:
        return {}


async def prepare_description_proposal(
    product: dict,
    evidence: dict | None = None,
    research: dict | None = None,
    store_profile: dict | None = None,
    active_rules: list[str] | None = None,
    relevant_memories: list[dict] | None = None,
    prompt_context: str | None = None,
    improvement_type: str | None = None,
    target_fields: list[str] | None = None,
    message: str | None = None,
) -> dict:
    """
    Prepare a product proposal using validated evidence and specific target fields.

    Supports distinct workflows:
    - image inspection and improvement
    - description improvement
    - SEO improvement
    - tags and product type improvement
    - combined full improvement

    This function does not update Shopify. It only prepares a pending
    proposal for later individual merchant approval.
    """

    if not isinstance(evidence, dict):
        evidence = {}

    # Explicit UI field selections are authoritative.
    # Natural-language intent must not add or remove selected fields.
    effective_improvement = (improvement_type or "").strip().lower()
    explicit_fields_supplied = bool(target_fields)

    field_aliases = {
        "description": "descriptionHtml",
        "descriptionhtml": "descriptionHtml",
        "seo_title": "seo_title",
        "seo_description": "seo_description",
        "seo": "seo",
        "tags": "tags",
        "title": "title",
        "producttype": "productType",
        "product_type": "productType",
        "media": "media",
        "image": "media",
        "images": "media",
        "image_alt_text": "image_alt_text",
        "sku": "sku",
        "weight": "weight",
    }

    fields_to_change = {
        field_aliases.get(str(field).strip().lower(), str(field).strip())
        for field in (target_fields or [])
        if str(field).strip()
    }

    if not explicit_fields_supplied:
        if effective_improvement == "image":
            fields_to_change = {"media"}
        elif effective_improvement == "description":
            fields_to_change = {"descriptionHtml"}
        elif effective_improvement == "seo":
            fields_to_change = {"seo"}
        elif effective_improvement == "seo_title":
            fields_to_change = {"seo_title"}
        elif effective_improvement == "seo_description":
            fields_to_change = {"seo_description"}
        elif effective_improvement == "title":
            fields_to_change = {"title"}
        elif effective_improvement == "tags":
            fields_to_change = {"tags"}
        elif effective_improvement == "tags_and_type":
            fields_to_change = {"tags", "productType"}
        elif effective_improvement in {"image_and_description", "image_description"}:
            fields_to_change = {"descriptionHtml", "media"}
        elif effective_improvement in {"description_and_seo", "description_seo"}:
            fields_to_change = {"descriptionHtml", "seo"}
        elif effective_improvement in {"combined", "all"}:
            fields_to_change = {
                "descriptionHtml",
                "seo",
                "tags",
                "title",
                "productType",
                "media",
                "image_alt_text",
            }
        elif effective_improvement == "product_quality":
            fields_to_change = set()
            if re.search(r"\balt[\s-]*text\b", (message or ""), re.IGNORECASE):
                fields_to_change.add("image_alt_text")
            if re.search(r"\bskus?\b", (message or ""), re.IGNORECASE):
                fields_to_change.add("sku")
            if re.search(r"\bweights?\b", (message or ""), re.IGNORECASE):
                fields_to_change.add("weight")
        elif not fields_to_change:
            msg_lower = (message or "").lower()
            if re.search(r"\b(description|descriptions|copy|writeup)\b", msg_lower) and not re.search(r"\b(seo|meta|all|everything)\b", msg_lower):
                fields_to_change = {"descriptionHtml"}
            elif re.search(r"\b(seo|meta|search engine)\b", msg_lower) and not re.search(r"\b(description|descriptions|copy|writeup|all|everything)\b", msg_lower):
                fields_to_change = {"seo"}
            elif re.search(r"\b(titles?|headline|product name)\b", msg_lower) and not re.search(r"\b(?:meta|seo)\b", msg_lower):
                fields_to_change = {"title"}
            elif re.search(r"\b(image|images|photos?|pictures?)\b", msg_lower):
                fields_to_change = {"media"}
            elif re.search(r"\btags?\b", msg_lower) and not re.search(r"\bmeta\b", msg_lower):
                fields_to_change = {"tags"}
            else:
                fields_to_change = {"descriptionHtml", "seo"}

    # Apply conversational safeguards only when the caller did not
    # provide an explicit field selection.
    msg_lower = (message or "").lower()
    is_full_optimization = bool(
        not explicit_fields_supplied
        and (
            effective_improvement in {"combined", "all"}
            or re.search(
                r"\b(full\s+proper|fully\s+optimized|entire\s+product|ready\s+for\s+customers|"
                r"not\s+only\s+title|not\s+just\s+title|optimize\s+all|fix\s+everything|"
                r"make\s+(?:this\s+)?product\s+ready|want\s+(?:this\s+)?product\s+.*\bready)\b",
                msg_lower,
            )
        )
    )

    if not explicit_fields_supplied:
        if is_full_optimization:
            fields_to_change.update({"title", "descriptionHtml", "seo"})

        if not is_full_optimization:
            if re.search(r"\b(description|descriptions|copy|writeup)\b", msg_lower) and not re.search(r"\b(seo|meta|all|everything|all issues)\b", msg_lower):
                fields_to_change.discard("seo")
                fields_to_change.discard("media")
                fields_to_change.discard("title")
                fields_to_change.discard("tags")
            if re.search(r"\b(seo|meta|search engine)\b", msg_lower) and not re.search(r"\b(description|descriptions|copy|writeup|all|everything|all issues)\b", msg_lower):
                fields_to_change.discard("descriptionHtml")
                fields_to_change.discard("media")
                fields_to_change.discard("title")
                fields_to_change.discard("tags")
            if re.search(r"\b(image|images|photos?|pictures?)\b", msg_lower) and not re.search(r"\b(description|descriptions|copy|seo|all|everything|all issues)\b", msg_lower):
                fields_to_change.discard("descriptionHtml")
                fields_to_change.discard("seo")
                fields_to_change.discard("title")
                fields_to_change.discard("tags")
            if re.search(r"\b(titles?|headline|product name)\b", msg_lower) and not re.search(r"\b(?:meta|seo)\b", msg_lower) and not re.search(r"\b(description|descriptions|copy|seo|all|everything|all issues)\b", msg_lower):
                fields_to_change.discard("descriptionHtml")
                fields_to_change.discard("seo")
                fields_to_change.discard("media")
                fields_to_change.discard("tags")
            if re.search(r"\btags?\b", msg_lower) and not re.search(r"\bmeta\b", msg_lower) and not re.search(r"\b(description|descriptions|copy|seo|all|everything|all issues)\b", msg_lower):
                fields_to_change.discard("descriptionHtml")
                fields_to_change.discard("seo")
                fields_to_change.discard("media")
                fields_to_change.discard("title")
    # Conflict detection between title and description
    from app.agent.workflows.product_matcher import detect_title_description_conflict
    conflict = detect_title_description_conflict(product.get("title"), product.get("descriptionHtml"))
    if conflict.get("conflict") and "descriptionHtml" in fields_to_change:
        current_seo = product.get("seo") or {}
        current_values = {
            "title": product.get("title") or "",
            "descriptionHtml": product.get("descriptionHtml") or "",
            "productType": product.get("productType") or "",
            "tags": product.get("tags") or [],
            "seo_title": current_seo.get("title") or "",
            "seo_description": current_seo.get("description") or "",
        }
        return {
            "status": "needs_information",
            "approval_status": "needs_information",
            "lifecycle_status": "needs_information",
            "product_id": product.get("id"),
            "product_title": product.get("title"),
            "proposed_updates": {},
            "current_values": current_values,
            "missing_information": [conflict["reason"]],
            "field_reasons": {"conflict": conflict["reason"]},
            "reason": conflict["reason"],
            "is_updated": False,
        }

    # Quality check: evaluate whether requested fields are already good/excellent
    from app.agent_guides.description.evaluator import DescriptionEvaluator
    from app.agent_guides.seo.evaluator import SeoEvaluator
    from app.agent_guides.title.evaluator import TitleEvaluator

    desc_eval = DescriptionEvaluator.evaluate(product, evidence=evidence)
    seo_eval = SeoEvaluator.evaluate(product)
    title_eval = TitleEvaluator.evaluate(product)

    is_force_rewrite = bool(
        message and re.search(r"\b(rewrite|replace|regenerate|redo|force)\b", message, re.IGNORECASE)
    )
    requested_fields_snapshot = set(fields_to_change)

    already_good_explanations = []

    # Preserve already good description
    if "descriptionHtml" in fields_to_change and not is_force_rewrite:
        if desc_eval.get("is_already_good") or desc_eval.get("status") in {"good", "excellent"}:
            fields_to_change.discard("descriptionHtml")
            already_good_explanations.append(
                f"Existing description is already {desc_eval['status'].upper()} ({desc_eval.get('word_count', 0)} words) and meets quality standards."
            )

    # Preserve already good SEO
    if "seo" in fields_to_change and not is_force_rewrite:
        if seo_eval.get("is_already_good") or not seo_eval.get("needs_improvement"):
            fields_to_change.discard("seo")
            already_good_explanations.append(
                "Existing SEO title and description are already well-optimized."
            )

    # Preserve already good title
    if "title" in fields_to_change and not is_force_rewrite:
        if not title_eval.get("needs_improvement") and title_eval.get("status") in {"good", "ok"}:
            fields_to_change.discard("title")
            already_good_explanations.append(
                "Existing product title is well-formatted and meets retail standards."
            )

    # Preserve healthy images when not missing, unless explicitly requested to improve/change/suggest image
    existing_images = (product.get("images") or {}).get("nodes", [])
    has_featured = bool((product.get("featuredImage") or {}).get("url"))
    has_existing_images = bool(existing_images or has_featured)
    is_explicit_image_request = (
        effective_improvement in {"image", "image_and_description"}
        or "media" in requested_fields_snapshot
        or bool(
            message and re.search(
                r"\b(image|images|photo|photos|picture|pictures|media|photography)\b",
                message,
                re.IGNORECASE,
            )
        )
    )
    if "media" in fields_to_change and not is_force_rewrite and not is_explicit_image_request:
        if (len(existing_images) > 0 or has_featured) and not product.get("images_missing"):
            fields_to_change.discard("media")
            already_good_explanations.append(
                f"Product already has existing product photography ({len(existing_images)} images)."
            )

    # Evaluate tag quality instead of assuming that tag count means quality.
    tag_analysis = None
    if "tags" in fields_to_change:
        from app.agent.tag_optimizer import (
            _selected_tags_from_message,
            analyze_and_recommend_tags,
        )

        selected_tags = _selected_tags_from_message(message)
        tag_analysis = analyze_and_recommend_tags(
            product,
            research=research,
            evidence=evidence,
            selected_tags=selected_tags,
        )
        has_tag_changes = bool(
            tag_analysis.get("tags_to_add")
            or tag_analysis.get("tags_to_remove")
        )
        if not has_tag_changes and not is_force_rewrite:
            fields_to_change.discard("tags")
            already_good_explanations.append(
                "Existing product tags already meet the tag quality standards."
            )

    research_tag_details = (
        tag_analysis.get("tag_details", [])
        if tag_analysis
        else []
    )
    if not research_tag_details and research:
        from app.agent.tag_optimizer import analyze_and_recommend_tags

        research_tag_details = analyze_and_recommend_tags(
            product,
            research=research,
            evidence=evidence,
        ).get("tag_details", [])
    research_keyword_lines = []
    for item in research_tag_details:
        if not isinstance(item, dict) or not item.get("tag"):
            continue
        sources = item.get("research_sources") or []
        source_url = sources[0].get("url", "unavailable") if sources else "unavailable"
        research_keyword_lines.append(
            f"- {item.get('tag')} ({item.get('keyword_type', 'related')}; "
            f"{item.get('search_intent', 'intent unavailable')}; source: {source_url})"
        )
    research_keyword_context = "\n".join(research_keyword_lines)
    effective_prompt_context = "\n".join(
        part
        for part in (
            prompt_context,
            (
                "Validated external search phrases for this product "
                "(use only when appropriate; do not infer search metrics):\n"
                + research_keyword_context
            ) if research_keyword_context else None,
        )
        if part
    ) or None

    if not fields_to_change:
        current_seo = product.get("seo") or {}
        current_tags = product.get("tags") or []
        featured_img = product.get("featuredImage") or {}
        existing_images = (product.get("images") or {}).get("nodes", [])
        first_img = existing_images[0] if existing_images else {}
        current_img_url = featured_img.get("url") or first_img.get("url") or ""
        current_img_alt = featured_img.get("altText") or first_img.get("altText") or ""
        current_values = {
            "title": product.get("title") or "",
            "descriptionHtml": product.get("descriptionHtml") or "",
            "productType": product.get("productType") or "",
            "tags": current_tags,
            "seo_title": current_seo.get("title") or "",
            "seo_description": current_seo.get("description") or "",
            "media": {
                "url": current_img_url,
                "altText": current_img_alt,
            },
        }
        already_good_assessments = _build_core_field_assessments(
            current_values,
            {},
            {},
            evaluated_fields=requested_fields_snapshot,
            title_eval=title_eval,
            desc_eval=desc_eval,
            seo_eval=seo_eval,
            include_all_core=is_full_optimization,
        )
        return {
            "status": "already_good",
            "approval_status": "already_good",
            "lifecycle_status": "no_change_required",
            "product_id": product.get("id"),
            "product_title": product.get("title"),
            "improvement_type": effective_improvement or "general",
            "target_fields": sorted(requested_fields_snapshot),
            "current_values": current_values,
            "proposed_updates": {},
            "before_and_after": {},
            "field_assessments": already_good_assessments,
            "tag_details": tag_analysis.get("tag_details", []) if tag_analysis else [],
            "research_timestamp": (
                tag_analysis.get("research_timestamp")
                if tag_analysis
                else (research or {}).get("research_timestamp")
            ),
            "research_sources": (
                tag_analysis.get("research_sources", [])
                if tag_analysis
                else []
            ),
            "missing_information": [],
            "explanations": already_good_explanations or (
                ["No additional high-relevance tags were found in the available product and validated research data."]
                if requested_fields_snapshot == {"tags"}
                else [f"Product '{product.get('title')}' already meets readiness standards."]
            ),
            "field_reasons": {},
            "evidence": {
                "validation_status": "shopify_data_only",
                "product_identity_match": True,
                "verified_facts": [{"fact": f"Product {product.get('title')} meets readiness standards", "source": "Shopify product record"}],
                "uncertain_facts": [],
                "missing_information": [],
                "conflicts": [],
            },
            "quality_guidance": _evaluate_quality_guidance(product, evidence),
            "is_already_good": True,
        }

    if fields_to_change == {"tags"}:
        # Tag recommendations are deterministic and grounded in Shopify facts.
        suggestions = _empty_suggestions()
    elif "descriptionHtml" not in fields_to_change and "seo" not in fields_to_change and "tags" not in fields_to_change:
        suggestions = _empty_suggestions()
    else:
        suggestions = await generate_product_suggestions(
            product,
            evidence=evidence,
            store_profile=store_profile,
            active_rules=active_rules,
            relevant_memories=relevant_memories,
            prompt_context=effective_prompt_context,
        )

    current_seo = product.get("seo") or {}
    current_tags = product.get("tags") or []
    featured_img = product.get("featuredImage") or {}
    existing_images = (product.get("images") or {}).get("nodes", [])
    first_img = existing_images[0] if existing_images else {}
    current_img_url = featured_img.get("url") or first_img.get("url") or ""
    current_img_alt = featured_img.get("altText") or first_img.get("altText") or ""

    price_range = product.get("priceRangeV2") if isinstance(product.get("priceRangeV2"), dict) else {}
    min_price_obj = price_range.get("minVariantPrice") if isinstance(price_range.get("minVariantPrice"), dict) else {}
    currency_code = str(min_price_obj.get("currencyCode") or "").strip()
    variant_nodes = (product.get("variants") or {}).get("nodes", []) if isinstance(product.get("variants"), dict) else []
    variant_prices = []
    price_parts = []
    for v in variant_nodes:
        if not isinstance(v, dict):
            continue
        raw_p = v.get("price")
        if raw_p is None or str(raw_p).strip() == "":
            continue
        try:
            p_str = f"{float(str(raw_p).strip()):.2f}"
        except (TypeError, ValueError):
            p_str = str(raw_p).strip()
        v_title = str(v.get("title") or "").strip()
        variant_prices.append({
            "variant_id": str(v.get("id") or "").strip(),
            "title": v_title,
            "price": p_str,
            "currency": currency_code,
        })
        formatted = f"{p_str} {currency_code}".strip() if currency_code else p_str
        if len(variant_nodes) > 1 and v_title and v_title.lower() != "default title":
            price_parts.append(f"{v_title}: {formatted}")
        else:
            price_parts.append(formatted)

    current_values = {
        "title": product.get("title") or "",
        "descriptionHtml": product.get("descriptionHtml") or "",
        "productType": product.get("productType") or "",
        "tags": current_tags,
        "seo_title": current_seo.get("title") or "",
        "seo_description": current_seo.get("description") or "",
        "currency": currency_code,
        "variant_prices": variant_prices,
        "price": " | ".join(price_parts) if price_parts else "",
        "media": {
            "url": current_img_url,
            "altText": current_img_alt,
        },
    }

    verified_shopify_facts = [
        {
            "fact": f"Shopify product title: {current_values['title']}",
            "source": "Shopify product record",
        }
    ]
    if current_values["descriptionHtml"]:
        verified_shopify_facts.append({
            "fact": "Existing Shopify product description",
            "source": "Shopify product record",
        })
    if current_img_url:
        verified_shopify_facts.append({
            "fact": f"Existing Shopify product image: {current_img_url}",
            "source": "Shopify product media",
        })

    shopify_only_draft = (
        evidence.get("validation_status") == "shopify_data_only"
    )

    proposed_updates = {}
    field_reasons = {}

    # 1. Description improvement
    if "descriptionHtml" in fields_to_change:
        new_description = suggestions.get("description_suggestion", "")
        if not new_description and evidence.get("validation_status") != "insufficient_evidence":
            try:
                from app.agent_guides.description.generator import DescriptionGenerator
                desc_res = await DescriptionGenerator.generate_proposal(
                    product,
                    evidence=evidence,
                    store_profile=store_profile,
                    active_rules=active_rules,
                    message=message,
                )
                if desc_res.get("is_updated") and desc_res.get("proposed_value"):
                    new_description = desc_res["proposed_value"]
            except Exception:
                pass
        if (
            wants_seo_desc
            and "description" not in seo_updates
            and not current_values.get("seo_description")
        ):
            title_part = str(current_values.get("title") or "").strip()
            ptype_part = str(current_values.get("productType") or "").strip()
            vendor_part = str(product.get("vendor") or "").strip()
            tag_parts = [str(t).strip() for t in (current_values.get("tags") or []) if str(t).strip()][:4]
            detail_bits = [p for p in [ptype_part, vendor_part] if p and p.casefold() not in title_part.casefold()]
            parts = [title_part] if title_part else []
            if detail_bits:
                parts.append(f"({', '.join(detail_bits)})")
            if tag_parts:
                parts.append(f"Features: {', '.join(tag_parts)}.")
            draft_desc = " ".join(parts).strip()
            if draft_desc:
                if len(draft_desc) > 155:
                    draft_desc = draft_desc[:152].rsplit(" ", 1)[0].rstrip(".,;:") + "..."
                seo_updates["description"] = draft_desc
                field_reasons["seo_description"] = (
                    f"Generated SEO meta description ({len(draft_desc)} chars) from verified title, type, vendor, and tags."
                )

        if new_description:
            new_description_html = (
                new_description
                if new_description.strip().startswith("<")
                else format_rich_description_html(new_description)
            )
            is_meaningful = is_meaningful_description_improvement(
                current_values.get("descriptionHtml") or "",
                new_description,
            )
            if new_description_html and new_description_html != current_values["descriptionHtml"] and is_meaningful:
                proposed_updates["descriptionHtml"] = new_description_html
                field_reasons["descriptionHtml"] = (
                    "AI-drafted using only facts present in the Shopify product record."
                    if shopify_only_draft
                    else "Uses the existing description and validated, product-matched facts only."
                )
            elif not is_meaningful and new_description:
                # Discard trivial fallback so it is never presented as a meaningful improvement
                missing_info_list = suggestions.get("missing_information")
                if not isinstance(missing_info_list, list):
                    missing_info_list = []
                    suggestions["missing_information"] = missing_info_list
                note = "Current description is too brief to improve safely without additional verified product details (e.g. features, dimensions, or materials)."
                if note not in missing_info_list:
                    missing_info_list.append(note)

    # 2. SEO improvement
    seo_metadata = {}
    wants_seo_all = "seo" in fields_to_change
    wants_seo_title = wants_seo_all or "seo_title" in fields_to_change
    wants_seo_desc = wants_seo_all or "seo_description" in fields_to_change
    if wants_seo_title or wants_seo_desc:
        seo_updates = {}
        validated_sugg = validate_seo_and_title_fields(
            product,
            seo_title=suggestions.get("seo_title_suggestion"),
            seo_description=suggestions.get("seo_description_suggestion"),
        )
        seo_title = validated_sugg.get("seo_title")
        if wants_seo_title and seo_title and seo_title != current_values["seo_title"]:
            seo_updates["title"] = seo_title
            field_reasons["seo_title"] = (
                f"AI-drafted ({len(seo_title)} chars) using verified facts present in the Shopify product record."
                if shopify_only_draft
                else f"Fills missing SEO title ({len(seo_title)} chars) using verified product details."
            )
        seo_description = validated_sugg.get("seo_description")
        if wants_seo_desc and seo_description and seo_description != current_values["seo_description"]:
            seo_updates["description"] = seo_description
            field_reasons["seo_description"] = (
                f"AI-drafted ({len(seo_description)} chars) using verified facts present in the Shopify product record."
                if shopify_only_draft
                else f"Reuses existing verified details ({len(seo_description)} chars) within optimal search length."
            )
        if (
            ((wants_seo_title and "title" not in seo_updates) or (wants_seo_desc and "description" not in seo_updates))
            and (wants_seo_title or wants_seo_desc)
            and evidence.get("validation_status") != "insufficient_evidence"
        ):
            try:
                from app.agent_guides.seo.generator import SeoGenerator
                combined_msg = "\n".join(part for part in [message, effective_prompt_context] if part) or None
                seo_res = await SeoGenerator.generate_proposal(
                    product,
                    evidence=evidence,
                    store_profile=store_profile,
                    active_rules=active_rules,
                    message=combined_msg,
                )
                if seo_res.get("is_updated") and seo_res.get("proposed_updates", {}).get("seo"):
                    guide_seo = seo_res["proposed_updates"]["seo"]
                    for k, v in guide_seo.items():
                        if k == "title" and not wants_seo_title:
                            continue
                        if k == "description" and not wants_seo_desc:
                            continue
                        if k not in seo_updates:
                            seo_updates[k] = v
                    field_reasons.update(seo_res.get("field_reasons", {}))
                if seo_res.get("seo_metadata"):
                    seo_metadata = seo_res["seo_metadata"]
            except Exception:
                pass
        if (
            wants_seo_desc
            and "description" not in seo_updates
            and not current_values.get("seo_description")
        ):
            title_part = str(current_values.get("title") or "").strip()
            ptype_part = str(current_values.get("productType") or "").strip()
            vendor_part = str(product.get("vendor") or "").strip()
            tag_parts = [str(t).strip() for t in (current_values.get("tags") or []) if str(t).strip()][:4]
            detail_bits = [p for p in [ptype_part, vendor_part] if p and p.casefold() not in title_part.casefold()]
            parts = [title_part] if title_part else []
            if detail_bits:
                parts.append(f"({', '.join(detail_bits)})")
            if tag_parts:
                parts.append(f"Features: {', '.join(tag_parts)}.")
            draft_desc = " ".join(parts).strip()
            if draft_desc:
                if len(draft_desc) > 155:
                    draft_desc = draft_desc[:152].rsplit(" ", 1)[0].rstrip(".,;:") + "..."
                seo_updates["description"] = draft_desc
                field_reasons["seo_description"] = (
                    f"Generated SEO meta description ({len(draft_desc)} chars) from verified title, type, vendor, and tags."
                )
        if seo_updates:
            final_seo_check = validate_seo_and_title_fields(
                product,
                seo_title=seo_updates.get("title"),
                seo_description=seo_updates.get("description"),
            )
            if "title" in seo_updates and not final_seo_check.get("seo_title"):
                seo_updates.pop("title", None)
            elif "title" in seo_updates:
                seo_updates["title"] = final_seo_check["seo_title"]
            if "description" in seo_updates and not final_seo_check.get("seo_description"):
                seo_updates.pop("description", None)
            elif "description" in seo_updates:
                seo_updates["description"] = final_seo_check["seo_description"]
        if seo_updates:
            proposed_updates["seo"] = seo_updates

    # 3. Tags & Product Type improvement
    if "tags" in fields_to_change:
        if tag_analysis is None:
            from app.agent.tag_optimizer import analyze_and_recommend_tags
            tag_analysis = analyze_and_recommend_tags(product, evidence=evidence)

        recommended_tags = tag_analysis.get("recommended_tags") or []
        if recommended_tags != current_tags:
            proposed_updates["tags"] = recommended_tags
            field_reasons["tags"] = (
                "Tags cleaned and enriched using verified product facts. "
                f"Recommended additions: {tag_analysis.get('tags_to_add', [])}. "
                f"Recommended removals: {tag_analysis.get('tags_to_remove', [])}."
            )

    if "productType" in fields_to_change:
        suggested_type = suggestions.get("product_type_suggestion")
        if suggested_type and suggested_type != current_values["productType"]:
            proposed_updates["productType"] = suggested_type
            field_reasons["productType"] = "Standardized product type based on catalog classification."

    # 3b. Product Title improvement
    if "title" in fields_to_change:
        from app.agent_guides.title.suggester import TitleSuggester
        title_res = await TitleSuggester.suggest_proposal(
            product,
            evidence=evidence,
            store_profile=store_profile,
            active_rules=active_rules,
            research_keywords=research_tag_details,
        )
        if title_res.get("is_updated") and title_res.get("proposed_value"):
            proposed_updates["title"] = title_res["proposed_value"]
            field_reasons["title"] = title_res["reason"]

    # 4. Product Image Improvement (only when explicitly requested)
    is_explicit_image_for_proposal = (
        effective_improvement in {"image", "image_and_description"}
        or "media" in requested_fields_snapshot
        or bool(
            message and re.search(
                r"\b(image|images|photo|photos|picture|pictures|media|photography)\b",
                message,
                re.IGNORECASE,
            )
        )
    )
    if "media" in fields_to_change and is_explicit_image_for_proposal:
        from app.agent.image_service import prepare_product_image_proposal
        image_result = await prepare_product_image_proposal(
            product,
            message=message,
            verified_facts=verified_shopify_facts,
        )
        if image_result.get("url"):
            proposed_updates["media"] = {
                "url": image_result["url"],
                "altText": image_result["altText"],
            }
            field_reasons["media"] = image_result["reason"]
        else:
            # Prompt-only image workflow: prompt generated without static or external image generation API
            field_reasons["media"] = (
                image_result.get("reason")
                or "AI prompt generated for external product photography."
            )

    # 4b. Image Alt Text improvement (for existing Shopify product images)
    if "image_alt_text" in fields_to_change:
        media_nodes = (product.get("media") or {}).get("nodes") or []
        images_nodes = (product.get("images") or {}).get("nodes") or []
        featured_node = product.get("featuredImage") or {}

        candidate_images: list[dict[str, str]] = []
        seen_urls: set[str] = set()
        media_id_by_url: dict[str, str] = {}
        for m in media_nodes:
            if not isinstance(m, dict):
                continue
            mid = str(m.get("id") or "").strip()
            img_obj = m.get("image") if isinstance(m.get("image"), dict) else {}
            url = str(img_obj.get("url") or "").strip()
            alt = str(m.get("alt") or img_obj.get("altText") or "").strip()
            if mid.startswith("gid://shopify/MediaImage/"):
                if url:
                    media_id_by_url[url] = mid
                    seen_urls.add(url)
                candidate_images.append({"media_id": mid, "url": url, "alt": alt})

        for img in images_nodes:
            if not isinstance(img, dict):
                continue
            url = str(img.get("url") or "").strip()
            if url and url in seen_urls:
                continue
            raw_id = str(img.get("id") or "").strip()
            resolved_mid = (
                raw_id
                if raw_id.startswith("gid://shopify/MediaImage/")
                else media_id_by_url.get(url, "")
            )
            if not resolved_mid:
                continue
            if url:
                seen_urls.add(url)
            candidate_images.append({
                "media_id": resolved_mid,
                "url": url,
                "alt": str(img.get("altText") or "").strip(),
            })

        if not candidate_images and isinstance(featured_node, dict) and featured_node.get("url"):
            featured_url = str(featured_node.get("url") or "").strip()
            featured_raw_id = str(featured_node.get("id") or "").strip()
            featured_mid = (
                featured_raw_id
                if featured_raw_id.startswith("gid://shopify/MediaImage/")
                else media_id_by_url.get(featured_url, "")
            )
            if featured_mid:
                candidate_images.append({
                    "media_id": featured_mid,
                    "url": featured_url,
                    "alt": str(featured_node.get("altText") or "").strip(),
                })

        if not candidate_images:
            if fields_to_change == {"image_alt_text"}:
                raise ValueError(
                    f"Product '{current_values.get('title') or product.get('id')}' has no eligible Shopify images for alt text."
                )
        else:
            def _cap_first(text: str) -> str:
                s = str(text or "").strip()
                if not s:
                    return ""
                return s[0].upper() + s[1:] if s[0].islower() else s

            def _clean_alt_text(raw_alt: str) -> str:
                s = re.sub(r"\s+", " ", str(raw_alt or "")).strip()
                # Strip dangling Default Title / Default
                s = re.sub(r"(?:\s*[—\-|]\s*|\b)default\s*title\b", "", s, flags=re.IGNORECASE).strip()
                s = re.sub(r"\s+", " ", s).strip(" —-|,;:")
                # Strip store name if present in store_profile
                for store_key in ("shop_name", "store_name", "brand_name", "name"):
                    sname = str((store_profile or {}).get(store_key) or "").strip()
                    if sname and len(sname) >= 3 and sname.casefold() not in title_clean.casefold():
                        s = re.sub(rf"(?:\s*[—\-|,]\s*|\(\s*|\b){re.escape(sname)}(?:\s*\))?", "", s, flags=re.IGNORECASE)
                s = re.sub(r"\(\s*\)", "", s)
                s = re.sub(r"\s+", " ", s).strip(" —-|,;:")
                s = _cap_first(s)
                if len(s) > 125:
                    clipped = s[:125]
                    if " " in clipped:
                        clipped = clipped.rsplit(" ", 1)[0]
                    s = clipped.rstrip(" —-|,;:")
                return s

            title_clean = _cap_first(str(current_values.get("title") or "").strip())
            ptype_clean = str(current_values.get("productType") or "").strip()
            context_parts = [p for p in [ptype_clean] if p and p.casefold() not in title_clean.casefold()]
            base_alt = title_clean
            if context_parts:
                base_alt = f"{title_clean} ({', '.join(context_parts[:1])})"

            _ignored_variant_labels = {"", "default title", "default"}
            variant_labels_by_media: dict[str, list[str]] = {}
            for variant in (product.get("variants") or {}).get("nodes") or []:
                if not isinstance(variant, dict):
                    continue
                label = str(variant.get("title") or "").strip()
                if label.casefold() in _ignored_variant_labels:
                    options = variant.get("selectedOptions") or []
                    label = ", ".join(
                        str(option.get("value") or "").strip()
                        for option in options
                        if isinstance(option, dict)
                        and str(option.get("value") or "").strip().casefold() not in _ignored_variant_labels
                    )
                if not label or label.casefold() in _ignored_variant_labels:
                    continue
                for media_item in (variant.get("media") or {}).get("nodes") or []:
                    if isinstance(media_item, dict) and media_item.get("id"):
                        variant_labels_by_media.setdefault(
                            str(media_item["id"]).strip(), []
                        ).append(label)

            alt_updates: list[dict[str, str]] = []
            used_alts: set[str] = set()
            for idx, item in enumerate(candidate_images, start=1):
                existing_alt = item["alt"].strip()
                is_placeholder = bool(re.fullmatch(r"(?:img|image|dsc|photo|untitled)[_-]?\d*", existing_alt, re.IGNORECASE))
                if existing_alt and len(existing_alt) >= 5 and not is_placeholder and not is_force_rewrite:
                    used_alts.add(existing_alt.casefold())
                    continue
                variant_labels = variant_labels_by_media.get(
                    item["media_id"], []
                )
                if not variant_labels and len(variant_nodes) == 1:
                    only_variant = variant_nodes[0]
                    only_label = str(only_variant.get("title") or "").strip()
                    if only_label.casefold() not in _ignored_variant_labels:
                        variant_labels = [only_label]
                    elif only_variant.get("selectedOptions"):
                        variant_labels = [
                            str(option.get("value") or "").strip()
                            for option in only_variant["selectedOptions"]
                            if isinstance(option, dict)
                            and str(option.get("value") or "").strip().casefold() not in _ignored_variant_labels
                        ]
                alt_parts = [base_alt]
                if variant_labels:
                    alt_parts.append(", ".join(dict.fromkeys(variant_labels)))
                candidate_alt = _clean_alt_text(" — ".join(part for part in alt_parts if part))
                if candidate_alt.casefold() in used_alts:
                    candidate_alt = _clean_alt_text(f"{candidate_alt[:115]} — image {idx}")
                used_alts.add(candidate_alt.casefold())
                alt_updates.append({
                    "media_id": item["media_id"],
                    "image_url": item["url"],
                    "before_alt": existing_alt,
                    "after_alt": candidate_alt,
                })

            if not alt_updates:
                if fields_to_change == {"image_alt_text"}:
                    raise ValueError(
                        f"All images on '{title_clean}' already have suitable descriptive alt text."
                    )
            else:
                proposed_updates["image_alt_text"] = alt_updates
                field_reasons["image_alt_text"] = (
                    f"Generated descriptive, product-specific alt text for {len(alt_updates)} image(s) missing alt text."
                )

    is_image_only = effective_improvement == "image" or fields_to_change == {"media"}
    has_variant_quality_request = bool(
        fields_to_change.intersection({"sku", "weight"})
    )
    if not proposed_updates and not is_image_only and not has_variant_quality_request:
        raise ValueError(
            "No safe field changes can be prepared from the available verified information. "
            "Provide the missing product facts or approve external research."
        )

    # Before-and-after comparison summary
    before_and_after = {}
    if is_image_only:
        gen_prompt_str = image_result.get("generation_prompt", "") if "image_result" in locals() else ""
        before_and_after["media"] = {
            "before": current_values.get("media", {}),
            "prompt": gen_prompt_str,
        }
    for f_name, proposed_val in proposed_updates.items():
        if f_name == "seo":
            before_and_after["seo_title"] = {
                "before": current_values.get("seo_title", ""),
                "after": proposed_val.get("title", current_values.get("seo_title", "")),
            }
            before_and_after["seo_description"] = {
                "before": current_values.get("seo_description", ""),
                "after": proposed_val.get("description", current_values.get("seo_description", "")),
            }
        elif f_name == "media":
            before_and_after["media"] = {
                "before": current_values.get("media", {}),
                "after": proposed_val,
            }
        else:
            before_and_after[f_name] = {
                "before": current_values.get(f_name, ""),
                "after": proposed_val,
            }

    ret_prompt = image_result.get("generation_prompt", "") if "image_result" in locals() else ""
    field_assessments = _build_core_field_assessments(
        current_values,
        proposed_updates,
        field_reasons,
        evaluated_fields=requested_fields_snapshot,
        title_eval=title_eval,
        desc_eval=desc_eval,
        seo_eval=seo_eval,
        include_all_core=is_full_optimization,
    )
    return {
        "product_id": product["id"],
        "product_title": product.get("title"),
        "improvement_type": effective_improvement or "general",
        "target_fields": (
            ["media"] if is_image_only else sorted(requested_fields_snapshot)
        ),
        "current_values": current_values,
        "proposed_updates": proposed_updates,
        "before_and_after": before_and_after,
        "field_assessments": field_assessments,
        "generation_prompt": ret_prompt,
        "prompt": ret_prompt,
        "is_read_only": is_image_only,
        "prompt_status": "Prompt Generated" if is_image_only else None,
        "missing_information": suggestions.get(
            "missing_information",
            [],
        ),
        "explanations": already_good_explanations + suggestions.get(
            "explanations",
            [],
        ),
        "field_reasons": field_reasons,
        "tag_details": tag_analysis.get("tag_details", []) if tag_analysis else [],
        "research_timestamp": (
            tag_analysis.get("research_timestamp")
            if tag_analysis
            else (research or {}).get("research_timestamp")
        ),
        "research_sources": (
            tag_analysis.get("research_sources", [])
            if tag_analysis
            else [
                {"title": source.get("title"), "url": source.get("url")}
                for source in (research or {}).get("sources") or []
                if isinstance(source, dict) and source.get("fetch_status") == "inspected"
            ]
        ),
        "evidence": {
            "validation_status": evidence.get(
                "validation_status",
                "not_provided",
            ),
            "product_identity_match": evidence.get(
                "product_identity_match",
                False,
            ),
            "verified_facts": [
                *(
                    evidence.get("verified_facts")
                    if isinstance(evidence.get("verified_facts"), list)
                    else []
                ),
                *verified_shopify_facts,
            ],
            "uncertain_facts": evidence.get(
                "uncertain_facts",
                [],
            ),
            "missing_information": evidence.get(
                "missing_information",
                [],
            ),
            "conflicts": evidence.get(
                "conflicts",
                [],
            ),
        },
        "quality_guidance": _evaluate_quality_guidance(product, evidence),
        "seo_metadata": seo_metadata or {},
        "approval_status": "prompt_generated" if is_image_only else "pending",
        "lifecycle_status": "prompt_generated" if is_image_only else "pending",
    }
