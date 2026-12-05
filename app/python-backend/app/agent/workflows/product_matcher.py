"""
Product matcher workflow module.

Responsibilities:
- Product reference normalization and search text cleaning.
- Product title matching against merchant message tokens.
- Explicit product target identification (e.g. 'for <product>' vs generic targets).
- Bare product-reference detection without conversational framing.
- Read-only product details lookup classification.
- Task history inspection for product context, IDs, and stored evidence.
"""

from __future__ import annotations

import re
from typing import Any


def _normalize_product_reference(value: str) -> str:
    """Normalize a product reference string to lowercase alphanumeric tokens."""
    return re.sub(r"[^a-z0-9]+", " ", (value or "").casefold()).strip()


def _product_search_text(message: str) -> str:
    """Remove request wording and instruction clauses while preserving the product title."""
    value = (message or "").casefold()

    # Strip trailing instruction clauses
    value = re.sub(
        r"\b(?:using|with|as|based on)\s+(?:its\s+|the\s+)?(?:existing\s+)?(?:shopify\s+)?(?:product\s+)?(?:images?|photos?|reference).*$",
        " ",
        value,
    )
    value = re.sub(
        r"\b(?:show me|review|do not|don'?t|without)\s+.*$",
        " ",
        value,
    )

    value = re.sub(
        r"\b(give me|show me|find|search for|look up|"
        r"suggestions?|suggetions?|suggetion|recommendations?|ideas|"
        r"please|products?|items?|of|for|about|with|in|my|the|a|an|and|or|to|on|from|"
        r"generate|generating|generated|prompt|prompts|"
        r"photo|photos|photograph|photographs|photography|picture|pictures|"
        r"reference|references|review|reviews|not|upload|uploads|uploading|"
        r"actual|candidate|candidates|existing|image|images|"
        r"inspect|check|audit|examine|analyze|analyse|"
        r"one|single|multiple|several|many|few|some|all|"
        r"catalog|store|continue|resume|analysis|issues?|problems?)\b",
        " ",
        value,
    )

    return re.sub(r"\s+", " ", value).strip()


def _product_title_is_mentioned(message: str, title: str) -> bool:
    """Check if a product title or significant subphrase is mentioned in the message."""
    message_words = _normalize_product_reference(message).split()
    title_words = _normalize_product_reference(title).split()
    if not message_words or not title_words:
        return False
    if " ".join(title_words) in " ".join(message_words):
        return True
    if " ".join(message_words) in " ".join(title_words):
        return True
    return any(
        " ".join(title_words[index:index + width]) in " ".join(message_words)
        for width in range(2, len(title_words))
        for index in range(len(title_words) - width + 1)
    )


def _has_explicit_product_target(message: str) -> bool:
    """Check if the message explicitly targets a specific product rather than generic catalog items."""
    value = message or ""
    # Must NOT match conditional filter clauses like 'for products with low readiness scores'
    if re.search(r"\b(?:for|on|about|of|in)\s+(?:(?:all|these|those|the|selected|\d+)\s+)*(?:affected\s+|incomplete\s+)*(?:products?|items?)?\s+(?:with|having|that|which|where|whose|low|missing|without|needing|incomplete)\b", value, re.IGNORECASE):
        return False
    generic_targets = (
        r"me|my|all|these|those|selected|this|that|same|first|second|third|"
        r"next|remaining|above|products?|items?|catalog|images?|photos?|"
        r"descriptions?|details?|seo|readiness|suggestions?|missing|"
        r"improvements?|issues?|low\b|with\b|having\b|that\b|which\b"
    )
    # Check for direct naming or naming after 'these/selected products'
    has_targeted_naming = bool(re.search(
        r"\b(?:for|about|on|of|in)\s+(?:(?:these|those|the|selected)\s+)*(?:products?|items?)?[:,\s]+(?!(?:all|my|catalog|entire catalog|whole catalog|with|having|that|which|low|missing)\b)[a-z0-9]",
        value,
        re.IGNORECASE,
    ))
    if has_targeted_naming:
        return True

    # Check for question/inspection patterns (e.g. "Check whether my orange rose description is good")
    if re.search(r"\b(?:check|review|evaluate|inspect|is|audit)\s+(?:(?:whether|if|my|the)\s+)*[a-zA-Z0-9\s\-]+?\s+(?:descriptions?|seo|title|images?|readiness|good|optimized|ready)\b", value, re.IGNORECASE):
        return True

    return bool(re.search(
        rf"\b(?:for|about|on|of|in)\s+(?:the\s+)?(?!(?:{generic_targets})\b)[a-z0-9]",
        value,
        re.IGNORECASE,
    ) or re.search(
        rf"\bproduct\s+(?!(?:{generic_targets})\b)[a-z0-9]",
        value,
        re.IGNORECASE,
    ))


def extract_explicit_product_names(message: str) -> list[str]:
    """
    Extract product names when the merchant lists multiple products explicitly,
    such as 'Improve descriptions for these selected products: black pots, silver pots, pots 2test.'
    or 'Improve descriptions for black pots, silver pots, pots 2test'
    or 'Check whether my orange rose description is good'
    """
    text = (message or "").strip().rstrip(".!?")
    # Must NOT match conditional filter clauses like 'for products with low readiness scores'
    if re.search(r"\b(?:for|on|about|of|in)\s+(?:(?:all|these|those|the|selected|\d+)\s+)*(?:affected\s+|incomplete\s+)*(?:products?|items?)?\s+(?:with|having|that|which|where|whose|low|missing|without|needing|incomplete)\b", text, re.IGNORECASE):
        return []

    # Check inspection/question patterns (e.g. "Check whether my orange rose description is good")
    check_match = re.search(
        r"\b(?:check|review|evaluate|inspect|is|audit)\s+(?:(?:whether|if|my|the)\s+)*([a-zA-Z0-9\s\-]+?)\s+(?:descriptions?|seo|title|images?|readiness|good|optimized|ready)\b",
        text,
        re.IGNORECASE,
    )
    if check_match:
        extracted = check_match.group(1).strip()
        extracted = re.sub(r"^(?:whether|if|my|the|this)\s+", "", extracted, flags=re.IGNORECASE).strip()
        extracted = re.sub(r"\s+\b(?:is|are|has|was|the|my)\b$", "", extracted, flags=re.IGNORECASE).strip()
        if extracted and extracted.lower() not in {"all", "my", "catalog", "products", "items"}:
            return [extracted]

    remainder = None
    match = re.search(
        r"\b(?:for|on|about|of|in)\s+(?:(?:these|those|the|selected)\s+)*(?:products?|items?)?[:,\s]*(.+)$",
        text,
        re.IGNORECASE,
    )
    if match:
        remainder = match.group(1).strip()
    elif re.search(r"^(?:(?:these|those|the|selected)\s+)?products?[:\s]+(.+)$", text, re.IGNORECASE):
        m2 = re.search(r"^(?:(?:these|those|the|selected)\s+)?products?[:\s]+(.+)$", text, re.IGNORECASE)
        remainder = m2.group(1).strip()
    elif "," in text and not re.search(r"\b(?:audit|scan|how many|what is)\b", text, re.IGNORECASE):
        # Direct list of comma-separated products
        remainder = text

    if not remainder or re.fullmatch(
        r"(?:all|my|the|catalog|entire catalog|whole catalog|everything|all products|my products|all items|all affected products|all affected|all incomplete products|all incomplete|all\s+\d+\s+products?|all\s+\d+\s+affected\s+products?|\d+\s+products?)",
        remainder,
        re.IGNORECASE,
    ):
        return []
    if re.search(r"\b(?:with|having|that|which|where|whose|low|missing|without|needing|incomplete|affected)\b", remainder, re.IGNORECASE):
        return []

    # Strip subsequent sentences
    remainder = re.split(r"[.!?;\n]", remainder)[0].strip()

    # Strip trailing instruction clauses
    remainder = re.sub(
        r"\b(?:using|with|as|based on|where|which|from|show|review|upload|without|do not|don'?t|and do not)\b.*$",
        "",
        remainder,
        flags=re.IGNORECASE,
    ).strip()

    raw_parts = re.split(r",\s*|\s+and\s+", remainder)
    candidates = []
    stopwords = {"all", "products", "items", "catalog", "the", "my", "these", "those", "selected", "product", "item"}
    for p in raw_parts:
        c = p.strip().rstrip(".:;,")
        # Strip leading/trailing instruction words
        c = re.sub(r"^(?:these|those|the|my|selected|a|an)\s+", "", c, flags=re.IGNORECASE).strip()
        c = re.sub(r"\s+\b(?:product|item|products|items)\b$", "", c, flags=re.IGNORECASE).strip()
        if c and c.lower() not in stopwords:
            candidates.append(c)
    return candidates


def detect_title_description_conflict(title: str, description: str) -> dict[str, Any]:
    """
    Detect conflicting product facts between product title and existing description.
    Example: Title is 'Sun Flower Seeds' but description refers to 'marigold seeds'.
    """
    if not title or not description:
        return {"conflict": False}

    clean_title = re.sub(r"<[^>]*>", " ", str(title)).strip()
    clean_desc = re.sub(r"<[^>]*>", " ", str(description)).strip()
    if not clean_title or not clean_desc:
        return {"conflict": False}

    norm_title = clean_title.lower()
    norm_desc = clean_desc.lower()

    # Entity clusters that represent mutually exclusive subjects
    known_clusters = [
        # Botanical / floral subjects
        {"sunflower", "sun flower", "marigold", "pink flower", "rose", "bamboo", "aloe vera", "aloe",
         "tulip", "orchid", "daisy", "lavender", "jasmine", "hibiscus", "fern",
         "succulent", "cactus", "bonsai", "money plant", "snake plant", "peace lily",
         "carnation", "dahlia", "hydrangea", "peony", "zinnia", "aster", "cosmos"},
        # Precious metals
        {"gold", "silver", "platinum"},
        # Distinct jewelry pieces
        {"necklace", "bracelet", "ring", "earring", "anklet"},
        # Containers
        {"hanging pot", "pot", "planter", "vase", "tray"},
    ]

    for cluster in known_clusters:
        title_matches = {e for e in cluster if re.search(rf"\b{re.escape(e)}s?\b", norm_title)}
        desc_matches = {e for e in cluster if re.search(rf"\b{re.escape(e)}s?\b", norm_desc)}

        # If title specifies an entity in this cluster, and description specifies a different one without mentioning title's entity
        if title_matches and desc_matches and not title_matches.intersection(desc_matches):
            t_subj = next(iter(title_matches))
            d_subj = next(iter(desc_matches))
            reason = (
                f"Conflicting product information detected: product title specifies '{t_subj}' "
                f"while existing description refers to '{d_subj}'. "
                f"Mismatch must be resolved by the merchant before generating proposals."
            )
            return {
                "conflict": True,
                "title_subject": t_subj,
                "description_subject": d_subj,
                "reason": reason,
            }

    return {"conflict": False}


def _is_bare_product_reference(message: str) -> bool:
    """Detect if the message consists solely of a bare product name without conversational framing."""
    normalized = _normalize_product_reference(message)
    words = normalized.split()
    if not words or normalized.isdigit():
        return False
    conversational_phrase = re.fullmatch(
        r"(?:thank you|thanks(?: a lot)?|hello(?: there)?|hi|hey|"
        r"yes|no|ok|okay|sure|good morning|good afternoon|good evening)",
        normalized,
    )
    conversational_sentence = re.match(
        r"^(?:i|we|you|they)\s+(?:am|are|can|could|do|have|need|"
        r"want|would|will|love|like)\b|"
        r"^(?:thanks|thank|please|how|what|where|why)\b",
        normalized,
    )
    return bool(
        1 <= len(words) <= 8
        and not conversational_phrase
        and not conversational_sentence
    )


def _is_read_only_product_details_lookup(message: str) -> bool:
    """Identify queries asking to inspect product details without requesting updates or improvements."""
    value = (message or "").casefold()
    asks_to_find_or_show = re.search(
        r"\b(find|search|show|display|list|check|inspect|audit|review|examine|what(?:'s|\s+are|\s+is)?)\b",
        value,
    )
    asks_for_product_details = re.search(
        r"\b(product\s+id|title|description|product\s+type|tags?|"
        r"images?|seo|details?|issues?|problems?|readiness)\b",
        value,
    )
    is_asking_what_to_improve = bool(re.search(
        r"\b(what should i improve|what can i improve|what to improve|what needs improvement)\b",
        value,
    ))
    non_mutating_value = re.sub(
        r"\b(?:do not|don't|never)\s+(?:change|update|edit|modify)\b",
        " ",
        value,
    )
    avoids_change_request = not re.search(
        r"\b(improve|rewrite|optimi[sz]e|update|change|edit|modify|"
        r"proposal|suggestions?)\b",
        non_mutating_value,
    ) or is_asking_what_to_improve
    asks_to_inspect_product = bool(re.search(
        r"^(?:check|inspect|audit|review|examine|look at)\b",
        value,
    )) and avoids_change_request
    return bool(
        (asks_to_find_or_show and asks_for_product_details and avoids_change_request)
        or is_asking_what_to_improve
        or asks_to_inspect_product
    )


def _task_has_product_context(task: dict[str, Any]) -> bool:
    """Check if a task dictionary contains product context."""
    result = task.get("result") or {}
    plan = task.get("plan") or {}
    product = result.get("product") or {}
    return bool(
        result.get("current_product_id")
        or result.get("product_id")
        or result.get("product_details")
        or (isinstance(product, dict) and (
            product.get("product_id") or product.get("id")
        ))
        or plan.get("product_id")
        or plan.get("resolved_products")
        or result.get("description_candidates")
        or result.get("selected_products")
    )


def _latest_product_context_task(tasks: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Find the most recent task that carries product context."""
    return next(
        (
            task for task in tasks
            if isinstance(task, dict) and _task_has_product_context(task)
        ),
        None,
    )


def _task_product_ids(task: dict[str, Any]) -> set[str]:
    """Extract all product IDs associated with a task."""
    result = task.get("result") or {}
    plan = task.get("plan") or {}
    product = result.get("product") or result.get("product_details") or {}
    values = [
        result.get("current_product_id"),
        result.get("product_id"),
        product.get("product_id") if isinstance(product, dict) else None,
        product.get("id") if isinstance(product, dict) else None,
        plan.get("product_id"),
        *(
            item.get("product_id")
            for item in (result.get("proposals") or [])
            if isinstance(item, dict)
        ),
        *(
            item.get("product_id")
            for item in (result.get("description_candidates") or [])
            if isinstance(item, dict)
        ),
        *(plan.get("selected_product_ids") or []),
    ]
    return {
        str(value).rstrip("/").split("/")[-1]
        for value in values
        if value
    }


def _task_has_stored_evidence(task: dict[str, Any]) -> bool:
    """Check if a task has verified evidence or research recorded."""
    result = task.get("result") or {}
    return bool(
        result.get("evidence")
        or result.get("research")
        or any(
            isinstance(item, dict)
            and (item.get("evidence") or item.get("research"))
            for item in (result.get("proposals") or [])
        )
    )


# Public aliases
normalize_product_reference = _normalize_product_reference
product_search_text = _product_search_text
product_title_is_mentioned = _product_title_is_mentioned
has_explicit_product_target = _has_explicit_product_target
is_bare_product_reference = _is_bare_product_reference
is_read_only_product_details_lookup = _is_read_only_product_details_lookup
task_has_product_context = _task_has_product_context
latest_product_context_task = _latest_product_context_task
task_product_ids = _task_product_ids
task_has_stored_evidence = _task_has_stored_evidence

__all__ = [
    "_normalize_product_reference",
    "_product_search_text",
    "_product_title_is_mentioned",
    "_has_explicit_product_target",
    "_is_bare_product_reference",
    "_is_read_only_product_details_lookup",
    "_task_has_product_context",
    "_latest_product_context_task",
    "_task_product_ids",
    "_task_has_stored_evidence",
    "normalize_product_reference",
    "product_search_text",
    "product_title_is_mentioned",
    "has_explicit_product_target",
    "is_bare_product_reference",
    "is_read_only_product_details_lookup",
    "task_has_product_context",
    "latest_product_context_task",
    "task_product_ids",
    "task_has_stored_evidence",
]
