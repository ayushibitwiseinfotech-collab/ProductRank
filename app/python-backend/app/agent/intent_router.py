
"""Deterministic routing for common merchant chat intents."""

from __future__ import annotations

import re


def normalize_message(message: str) -> str:
    val = re.sub(
        r"\s+",
        " ",
        (message or "").strip().casefold()
    )
    if not val:
        return ""

    # Contextual typo normalization for recognizable merchant issue patterns
    # 1. "miss description" / "description is miss" -> missing description
    val = re.sub(r"\bmiss\s+descriptions?\b", "missing description", val)
    val = re.sub(r"\bdescriptions?\s+(?:is|are)\s+miss\b", "description is missing", val)
    val = re.sub(r"\bdescriptions?\s+miss\b", "description missing", val)

    # 2. "weak descripton" / "missing descrption" -> weak/missing description
    val = re.sub(r"\bdescripton(s?)\b", r"description\1", val)
    val = re.sub(r"\bdescrption(s?)\b", r"description\1", val)

    # 3. "missing tage" / "miss tags" -> missing tags
    val = re.sub(r"\bmissing\s+tage\b", "missing tags", val)
    val = re.sub(r"\bmiss\s+tags?\b", "missing tags", val)
    val = re.sub(r"\btags?\s+(?:is|are)\s+miss\b", "tags are missing", val)

    # 4. Images / titles typo patterns
    val = re.sub(r"\bmiss\s+images?\b", "missing images", val)
    val = re.sub(r"\bimages?\s+(?:is|are)\s+miss\b", "images are missing", val)
    val = re.sub(r"\bmiss\s+titles?\b", "missing title", val)
    val = re.sub(r"\btitles?\s+(?:is|are)\s+miss\b", "title is missing", val)

    return val



def extract_product_limit(message: str, default: int = 5, maximum: int = 20) -> int:
    """Extract an explicit small product limit from merchant wording.

    Product IDs are deliberately excluded: only one- or two-digit counts
    followed by a product/item noun are accepted.
    """
    value = normalize_message(message)
    match = re.search(r"\b(\d{1,2})\s+(?:products?|items?)\b", value)
    if not match:
        return default
    try:
        requested = int(match.group(1))
    except (TypeError, ValueError):
        return default
    return max(1, min(requested, maximum))


def classify_message(message: str) -> str | None:

    value = normalize_message(message)

    if not value:
        return "empty"

    # Greetings
    if re.fullmatch(
        r"(?:hi|hii+|hie|hello|helo|hey|heyy+|howdy|"
        r"good morning|good afternoon|good evening)"
        r"(?: there| agent)?[!. ]*",
        value,
    ):
        return "greeting"

    # A complete catalog audit is a deterministic catalog-level request.
    # Route it directly instead of letting an old pending task or an LLM
    # reinterpret the merchant's clear instruction.
    asks_for_catalog_audit = bool(
        re.search(r"\b(audit|scan|review|check|inspect)\b", value)
        and re.search(r"\b(catalog|all products|complete products|entire catalog|whole catalog)\b", value)
    )
    if asks_for_catalog_audit:
        return "catalog_audit"

    # Continue / resume previous audit or analysis
    if re.fullmatch(
        r"(?:continue|resume|proceed(?:\s+with)?)\s+(?:the\s+)?(?:audit|analysis|audit\s+analysis|catalog\s+audit|inspection|work)[.?! ]*",
        value,
    ) or re.search(
        r"\b(?:continue|resume)\s+(?:the\s+)?(?:previous\s+|last\s+)?(?:audit(?:\s+analysis)?|catalog\s+audit|analysis)\b",
        value,
    ):
        return "continue_audit"

    # Single-product inspection request without a specific product name/ID
    if re.fullmatch(
        r"(?:inspect|check|audit|review|examine|analyze|analyse)\s+(?:one|a|an|1|single)\s+(?:product|item)[.?! ]*",
        value,
    ):
        return "inspect_single_product_prompt"

    # Suggestions for a limited set of catalog products.
    # Product-ID-specific requests are left to the planner.
    # Exclude explicit creation/improvement instructions like "Generate image suggestions for all products"
    asks_for_suggestions = bool(
     re.search(
          r"\b(suggestions?|suggetions?|suggetion|recommendations?|ideas)\b",
          value,
      )
      and not re.search(r"\b(generate|improve|create|make|build|optimize|enhance)\b", value)
   )
    mentions_multiple_products = bool(
        re.search(r"\b(products|items|catalog)\b", value)
    )
    from app.agent.workflows.product_matcher import (
        _has_explicit_product_target,
        extract_explicit_product_names,
    )
    names_product_after_for = bool(
        _has_explicit_product_target(value)
        or bool(extract_explicit_product_names(value))
        or re.search(
            r"\bfor\s+(?!my\b|all\b|every\b|each\b|matching\b|affected\b|incomplete\b|"
            r"these\b|those\b|selected\b|this\b|that\b|same\b|first\b|second\b|third\b|next\b|"
            r"remaining\b|above\b|products?\b|items?\b|catalog\b|"
            r"the\s+(?:\d+\s+)?(?:products?|items?|catalog)\b)[a-z0-9]",
            value,
        )
    )
    names_one_product_id = bool(
        re.search(r"\bproduct\s*id\s*[:#]?\s*\d{6,}\b", value)
    )
    if (
        asks_for_suggestions
        and mentions_multiple_products
        and not names_one_product_id
        and not names_product_after_for
    ):
        return "catalog_suggestions"

    mentions_proposal = bool(re.search(r"\bproposals?\b", value))
    asks_to_create_proposal = bool(
        mentions_proposal
        and re.search(
            r"\b(create|generate|make|draft|prepare|build|write|setup|set up)\b|"
            r"\bnew\s+(?:seo\s+)?(?:title\s+)?proposal\b",
            value,
        )
        and not (
            mentions_multiple_products
            and re.search(r"\b(all|every|missing|without|affected|incomplete|low|weak|poor)\b", value)
        )
    )
    if asks_to_create_proposal:
        return "new_proposal_request"

    if (
        mentions_proposal
        and re.search(r"\b(pending|awaiting(?:\s+approval)?|waiting|unapproved|open)\b", value)
        and not re.match(r"^(?:approve|accept|apply|reject|decline)\b", value)
    ):
        return "pending_proposals_question"

    asks_about_proposal_details = bool(
        mentions_proposal
        and re.search(
            r"\b(detail|details|included|include|improvements?|fields?|"
            r"reasons?|values?|history|contents?)\b",
            value,
        )
    )
    if asks_about_proposal_details:
        return "proposal_detail_question"

    asks_to_approve_proposal = bool(
        mentions_proposal
        and re.match(r"^(?:approve|accept|apply)\b", value)
    )
    if asks_to_approve_proposal:
        return "proposal_approval"

    asks_to_reject_proposal = bool(
        mentions_proposal
        and re.match(r"^(?:reject|decline)\b", value)
    )
    if asks_to_reject_proposal:
        return "proposal_rejection"

    asks_about_proposal_status = bool(
        mentions_proposal
        and re.search(
            r"\b(status|reject(?:ed|ion)?|approv(?:ed|al)?|"
            r"chang(?:e|ed|es)?|applied|updated|shopify|happen)\b",
            value,
        )
    )
    if asks_about_proposal_status:
        return "proposal_status_question"

    asks_to_improve_catalog = bool(
        re.search(
            r"\b(improve|rewrite|optimi[sz]e|fix|enhance|generate|suggest|write|add|update|draft|prepare|create)\b",
            value,
        )
        and re.search(r"\b(products|catalog|all affected|all incomplete)\b", value)
        and not names_product_after_for
        and not names_one_product_id
    )
    if asks_to_improve_catalog:
        return "catalog_improvement"

    mentions_catalog_products = bool(
        re.search(r"\b(products|items?|catalog)\b", value)
    )
    asks_for_issue_count = bool(
        re.search(
            r"\b(how many|number of|count of|count|total)\b",
            value,
        )
    )
    mentions_issue_condition = bool(
        re.search(
            r"\b(issues?|problems?|need(?:s|ed)? attention|attention|"
            r"missing|without|weak|poor|low[- ]quality|empty|no|incomplete|not ready|invalid|ready|"
            r"optimi[sz]ed|good|excellent|acceptable|updated|recent|low readiness|poor readiness|low score|readiness|"
            r"low\s+inventory|low\s+stock|out\s+of\s+stock)\b",
            value,
        )
    )
    if (
        mentions_catalog_products
        and asks_for_issue_count
        and not mentions_issue_condition
    ):
        return "catalog_product_count"

    asks_for_issue_list = bool(
        re.search(
            r"\b(show|list|give me|find|search|display|get|identify|tell me|which|what|need|needs|worst|top|inspect|check|review)\b",
            value,
        )
    )
    if mentions_catalog_products and mentions_issue_condition and re.match(r"^(?:products?|items?)\b", value):
        asks_for_issue_list = True

    asks_direct_issue_filter = bool(
        re.search(
            r"^(?:show|find|list|get|which|what)?\s*(?:products?\s+(?:with\s+)?)?(?:missing|without|weak|poor|low[- ]quality|empty|no|low)\s+(?:descriptions?|meta\s+descriptions?|seo|seo\s+titles?|tags?|images?|titles?|readiness\s+scores?|readiness)[.?!]*$",
            value,
        )
    )
    asks_product_title_list = bool(
        re.search(
            r"^(?:show|display|list|get)\s+(?:only\s+)?(?:the\s+)?(?:product\s+)?(?:titles?|names?)(?:\s+only)?[.?!]*$|"
            r"^only\s+(?:show|display|list)\s+(?:the\s+)?(?:product\s+)?(?:titles?|names?)[.?!]*$|"
            r"^hide\s+(?:all\s+)?details[.?!]*$",
            value,
        )
    )
    if asks_product_title_list:
        return "catalog_issue_list"

    if (
        (mentions_catalog_products or asks_direct_issue_filter)
        and not mentions_proposal
        and (mentions_issue_condition or re.search(r"\bworst\b", value))
        and (asks_for_issue_count or asks_for_issue_list or asks_direct_issue_filter)
    ):
        if asks_for_issue_count:
            return "catalog_issue_count"
        specific_issue_filter = bool(
            re.search(
                r"\b(titles?|descriptions?|meta\s+descriptions?|seo|images?|photos?|alt[\s-]*text|"
                r"tags?|weights?|incomplete|ready|attention|not ready|readiness|scores?|"
                r"optimi[sz]ed|good|excellent|acceptable|updated|recent|inventory|stock)\b",
                value,
            )
        )
        return (
            "catalog_issue_filter"
            if specific_issue_filter
            else "catalog_issue_list"
        )

    if re.search(
        r"\b(what changed|what did you change|what did .* change|explain .* changes|"
        r"where can i find .* changes|where are .* changes|"
        r"where can i find (?:the )?(?:seo|title|description|tags?)|"
        r"shopify admin|updated in shopify)\b",
        value,
    ) or re.search(
        r"\bwhere\b.*\b(?:appear|see|located|find)\b.*"
        r"\b(?:approved|changes?|updates?|seo|title|description)\b",
        value,
    ) or re.search(
        r"\b(?:what|which|show|list|view|see|check|any)\b.*\b(?:changes?|updates?|edits?|proposals?)\b.*\b(?:already\s+)?(?:approved|applied|completed|saved)\b"
        r"|\b(?:already\s+)?(?:approved|applied)\s+(?:changes?|updates?|proposals?)\b",
        value,
    ):
        return "proposal_status_question"

    

    # Unsupported mutations: protected commercial fields
    if (
        re.search(
            r"\b(price|pricing|barcodes?|inventory|stock quantity|stock levels?)\b",
            value
        )
        and re.search(
            r"\b(change|update|set|edit|modify|overwrite|"
            r"increase|decrease|adjust|raise|lower|reduce)\b",
            value
        )
    ):
        return "unsupported_mutation"


    # Task status
    if re.search(
        r"\b(status|progress|what are you doing|current task|where are we)\b",
        value
    ):
        return "status"

    # Stop
    if re.search(
        r"\b(stop|cancel|pause|abort)\b",
        value
    ):
        return "stop"

    # Follow-up about existing research or proposal
    if not names_product_after_for and re.search(
        r"\b(verified facts?|facts? (?:(?:are|that are) )verified|"
        r"research sources|sources|evidence|unsupported claims?|"
        r"what did (?:you|the agent) find|what (?:facts|information) "
        r"(?:(?:that )?(?:are|is) )?(?:verified|missing)|what is missing|"
        r"original description|proposed description|"
        r"what(?:'s|\s+is)\s+the\s+proposal|show.*proposal|view.*proposals?|"
        r"review.*proposals?|proposal details|current and proposed|"
        r"proposed updates?)\b",
        value
    ):
        return "active_context_question"

    asks_product_action = bool(re.search(
        r"\b(show|find|search|audit|inspect|check|compare|improve|"
        r"optimi[sz]e|update|updated|change|changes|explain|missing|readiness|details?|suggestions?|"
        r"recommendations?|images?|photos?|description|seo|issues?|problems?)\b",
        value,
    ))
    # Product-ID-specific instructions are handled by the planner,
    # which resolves the requested product from the live Shopify store.
    if asks_product_action and not names_one_product_id:
        return "product_request"

    return None


def classify_product_intent(message: str) -> dict:
    """
    Classify merchant product instructions into distinct operational workflows:
    - image inspection and improvement
    - description improvement
    - SEO improvement
    - tags and product type improvement
    - general readiness suggestions
    - combined full improvement
    """
    value = normalize_message(message)
    if not value:
        return {
            "improvement_type": "general",
            "target_fields": [],
            "action_type": "inspect",
            "is_image_request": False,
        }

    # Specific Image Intent: image, photo, picture, media, alt text, photography, image prompt
    mentions_alt_text = bool(re.search(r"\balt[\s-]*text\b", value))
    asks_new_image_asset = bool(re.search(
        r"\b(generate|new|replace|create|make|render)\s+(?:an?\s+)?(?:images?|photos?|pictures?|media|photography)\b",
        value,
    ))
    mentions_image = bool(re.search(
        r"\b(images?|photos?|pictures?|media|alt[\s-]*text|featured[\s-]*image|photography|photographs?|picture\s+is\s+not\s+good|suitable\s+image|image[\s-]*prompts?|photo[\s-]*prompts?|prompts?)\b",
        value,
    ))
    mentions_missing_info = bool(re.search(
        r"\b(missing\s+(?:information|fields?|data|details?)|incomplete\s+(?:information|fields?|data|details?|product)|what(?:\s+information)?\s+is\s+missing|find\s+missing|check\s+missing|fields?\s+need(?:ing)?\s+attention|needs?\s+attention)\b",
        value,
    ))
    mentions_description = bool(re.search(
        r"\b(descriptions?|copy|body text|writeup|product copy)\b",
        value,
    ) and not re.search(r"\b(?:meta|seo)[\s-]*descriptions?\b", value))
    mentions_seo = bool(re.search(
        r"\b(seo|meta[\s-]*title|meta[\s-]*description|meta[\s-]*tags?|search engine|seo title|seo description)\b",
        value,
    ))
    mentions_title = bool(re.search(
        r"\b(titles?|headline|product\s+name|product\s+title)\b",
        value,
    ) and not re.search(r"\b(?:meta|seo)\s+titles?\b", value))
    mentions_tags_only = bool(re.search(
        r"\btags?\b",
        value,
    ) and not re.search(r"\bmeta[\s-]*tags?\b", value)
      and not re.search(r"\b(product[\s-]*type|category|type)\b", value))
    mentions_tags_type = bool(re.search(
        r"\b(tags?|product[\s-]*type|category|type)\b",
        value,
    ) and not re.search(r"\bmeta[\s-]*tags?\b", value))
    mentions_price = bool(re.search(
        r"\b(price|pricing)\b",
        value,
    ))
    mentions_sku = bool(re.search(r"\bskus?\b", value))
    mentions_weight = bool(re.search(r"\bweights?\b", value))
    is_mutation = bool(re.search(
        r"\b(change|update|improve|optimize|optimi[sz]e|replace|fix|new|upload|add|modify|set|rewrite|draft|create|prepare|generate|suggest|suggest a better image|suggest better image)\b",
        value,
    ))
    is_inspection = bool(re.search(
        r"\b(inspect|check|view|show|audit|review|examine|what is|how is|look at|details?|issues?|problems?|what should i improve|what can i improve)\b",
        value,
    ))
    is_suggestion = bool(re.search(
        r"\b(suggestions?|suggetions?|recommendations?|ideas?|readiness)\b",
        value,
    ))

    quality_fields = []
    if mentions_alt_text:
        quality_fields.append("image_alt_text")
    if mentions_sku:
        quality_fields.append("sku")
    if mentions_weight:
        quality_fields.append("weight")
    if (
        quality_fields
        and (mentions_sku or mentions_weight)
        and not asks_new_image_asset
        and not mentions_description
        and not mentions_seo
        and not mentions_title
        and not mentions_tags_type
    ):
        return {
            "improvement_type": "product_quality",
            "target_fields": quality_fields,
            "action_type": "improve" if is_mutation else "inspect",
            "is_image_request": False,
        }

    # Combined / full revamp intent takes precedence when full optimization or "not only title" is requested
    has_explicit_pair = (mentions_description and mentions_seo) or (mentions_image and mentions_description)
    is_full_optimization_phrase = bool(re.search(
        r"\b(full\s+proper|fully\s+optimized|entire\s+product|ready\s+for\s+customers|"
        r"not\s+only\s+title|not\s+just\s+title|optimize\s+all(?:\s+product)?\s+content|"
        r"fix\s+everything|fix\s+all\s+issues|make\s+(?:this\s+)?product\s+(?:ready|complete)|"
        r"want\s+(?:this\s+)?product\s+.*\b(?:ready|complete))\b",
        value,
    ))
    is_combined = is_full_optimization_phrase or bool(re.search(
        r"\b(all fields|all issues|every issue|everything|complete|full revamp|total|entire|all incomplete products?|all incomplete)\b"
        + ("" if has_explicit_pair else r"|\bboth\b"),
        value,
    ) and re.search(
        r"\b(improve|update|fix|change|optimize|overhaul|revamp|resolve|make|want)\b",
        value,
    ))
    if is_combined:
        combined_fields = ["descriptionHtml", "seo", "tags", "title", "productType"]
        if mentions_image:
            combined_fields.append("media")
        if mentions_alt_text:
            combined_fields.append("image_alt_text")
        if mentions_sku:
            combined_fields.append("sku")
        if mentions_weight:
            combined_fields.append("weight")
        return {
            "improvement_type": "combined",
            "target_fields": combined_fields,
            "action_type": "improve",
            "is_image_request": bool(mentions_image),
        }

    # Explicit Image Alt Text intent (separate from prompt-only new image generation)
    if (
        mentions_alt_text
        and not asks_new_image_asset
        and not mentions_description
        and not mentions_seo
        and not mentions_title
        and not mentions_tags_type
    ):
        return {
            "improvement_type": "image_alt_text",
            "target_fields": ["image_alt_text"],
            "action_type": "improve" if is_mutation else "inspect",
            "is_image_request": False,
        }

    # Explicit single or paired field checks
    if mentions_title and not mentions_description and not mentions_seo and not mentions_image and not mentions_tags_type:
        return {
            "improvement_type": "title",
            "target_fields": ["title"],
            "action_type": "improve" if is_mutation else "inspect",
            "is_image_request": False,
        }

    if mentions_tags_only and not mentions_description and not mentions_seo and not mentions_image and not mentions_title:
        return {
            "improvement_type": "tags",
            "target_fields": ["tags"],
            "action_type": "improve" if is_mutation else "inspect",
            "is_image_request": False,
        }

    if mentions_price and not mentions_description and not mentions_seo and not mentions_image and not mentions_title and not mentions_tags_only:
        return {
            "improvement_type": "price",
            "target_fields": ["price"],
            "action_type": "inspect",
            "is_image_request": False,
        }

    if mentions_description and mentions_seo and not mentions_image and not mentions_title:
        return {
            "improvement_type": "description_and_seo",
            "target_fields": ["descriptionHtml", "seo"],
            "action_type": "improve" if is_mutation else "inspect",
            "is_image_request": False,
        }

    if mentions_description and not mentions_seo and not mentions_image and not mentions_tags_type and not mentions_title:
        return {
            "improvement_type": "description",
            "target_fields": ["descriptionHtml"],
            "action_type": "improve" if is_mutation else "inspect",
            "is_image_request": False,
        }

    if mentions_seo and not mentions_description and not mentions_image and not mentions_tags_type and not mentions_title:
        mentions_seo_title_only = bool(re.search(r"\b(seo|meta)[\s-]*titles?\b", value)) and not bool(
            re.search(r"\b(seo|meta)[\s-]*descriptions?\b", value)
        )
        mentions_seo_desc_only = bool(re.search(r"\b(seo|meta)[\s-]*descriptions?\b", value)) and not bool(
            re.search(r"\b(seo|meta)[\s-]*titles?\b", value)
        )
        if mentions_seo_title_only:
            return {
                "improvement_type": "seo_title",
                "target_fields": ["seo_title"],
                "action_type": "improve" if is_mutation else "inspect",
                "is_image_request": False,
            }
        if mentions_seo_desc_only:
            return {
                "improvement_type": "seo_description",
                "target_fields": ["seo_description"],
                "action_type": "improve" if is_mutation else "inspect",
                "is_image_request": False,
            }
        return {
            "improvement_type": "seo",
            "target_fields": ["seo"],
            "action_type": "improve" if is_mutation else "inspect",
            "is_image_request": False,
        }

    if mentions_image and not mentions_description and not mentions_seo and not mentions_tags_type and not mentions_title:
        return {
            "improvement_type": "image",
            "target_fields": ["media"],
            "action_type": "improve" if is_mutation else "inspect",
            "is_image_request": True,
        }

    if mentions_image and mentions_description and not mentions_seo and not mentions_title:
        return {
            "improvement_type": "image_and_description",
            "target_fields": ["descriptionHtml", "media"],
            "action_type": "improve" if is_mutation else "inspect",
            "is_image_request": True,
        }

    if mentions_tags_type and not mentions_image and not mentions_description and not mentions_seo and not mentions_title:
        return {
            "improvement_type": "tags_and_type",
            "target_fields": ["tags", "productType"],
            "action_type": "improve" if is_mutation else "inspect",
            "is_image_request": False,
        }

    if mentions_missing_info and not mentions_description and not mentions_seo and not mentions_image and not mentions_title:
        return {
            "improvement_type": "missing_information",
            "target_fields": ["missing_information"],
            "action_type": "inspect",
            "is_image_request": False,
        }

    # Product issues discovery / inspection intent
    is_asking_what_to_improve = bool(re.search(
        r"\b(what should i improve|what can i improve|what to improve|how can i improve|how to improve|what needs improvement)\b",
        value,
    ))
    is_issue_discovery = (bool(re.search(
        r"\b(issues?|problems?|check|inspect|review|audit|examine)\b",
        value,
    )) and not is_mutation) or is_asking_what_to_improve

    if mentions_image and mentions_description and not mentions_seo:
        return {
            "improvement_type": "image_and_description",
            "target_fields": ["descriptionHtml", "media"],
            "action_type": "improve" if is_mutation else "inspect",
            "is_image_request": True,
        }

    if mentions_image and not mentions_description and not mentions_seo:
        return {
            "improvement_type": "image",
            "target_fields": ["media"],
            "action_type": "improve" if is_mutation else "inspect",
            "is_image_request": True,
        }

    if mentions_seo and not mentions_image and not mentions_description:
        return {
            "improvement_type": "seo",
            "target_fields": ["seo"],
            "action_type": "improve" if is_mutation else "inspect",
            "is_image_request": False,
        }

    if mentions_tags_type and not mentions_image and not mentions_description and not mentions_seo:
        return {
            "improvement_type": "tags_and_type",
            "target_fields": ["tags", "productType"],
            "action_type": "improve" if is_mutation else "inspect",
            "is_image_request": False,
        }

    if mentions_missing_info and not mentions_description and not mentions_seo and not mentions_image:
        return {
            "improvement_type": "missing_information",
            "target_fields": ["missing_information"],
            "action_type": "inspect",
            "is_image_request": False,
        }

    if mentions_description and mentions_seo and not mentions_image:
        return {
            "improvement_type": "description_and_seo",
            "target_fields": ["descriptionHtml", "seo"],
            "action_type": "improve" if is_mutation else "inspect",
            "is_image_request": False,
        }

    if mentions_description and not mentions_image and not mentions_seo:
        return {
            "improvement_type": "description",
            "target_fields": ["descriptionHtml"],
            "action_type": "improve" if is_mutation else "inspect",
            "is_image_request": False,
        }

    if mentions_title and not mentions_description and not mentions_seo and not mentions_image:
        return {
            "improvement_type": "title",
            "target_fields": ["title"],
            "action_type": "improve" if is_mutation else "inspect",
            "is_image_request": False,
        }

    if mentions_tags_only and not mentions_description and not mentions_seo and not mentions_image:
        return {
            "improvement_type": "tags",
            "target_fields": ["tags"],
            "action_type": "improve" if is_mutation else "inspect",
            "is_image_request": False,
        }

    if is_issue_discovery:
        return {
            "improvement_type": "product_issues",
            "target_fields": [],
            "action_type": "inspect",
            "is_image_request": False,
        }

    if is_suggestion and not is_mutation:
        return {
            "improvement_type": "general_suggestions",
            "target_fields": [],
            "action_type": "suggest",
            "is_image_request": False,
        }

    return {
        "improvement_type": "general",
        "target_fields": (
            ["descriptionHtml", "seo", "tags", "title"]
            + (["media"] if mentions_image else [])
            if is_mutation
            else ["descriptionHtml", "seo"]
        ),
        "action_type": "improve" if is_mutation else "inspect",
        "is_image_request": False,
    }

