"""
Conversational intents workflow module.

Responsibilities:
- Catalog condition-filtered audit plan detection (_needs_filtered_audit_plan).
- Historical proposal context matching from task history (_proposal_context_from_history, _proposal_contexts_from_history).
- Formatting saved proposal records for conversational presentation (_format_saved_proposal_details).
"""

from __future__ import annotations

import json
import re
from typing import Any


def _needs_filtered_audit_plan(message: str) -> bool:
    """Determine whether the merchant is asking for an audit filtered by field condition."""
    value = (message or "").casefold()
    asks_for_condition = re.search(
        r"\b(without|missing|incomplete|weak|poor|good|complete|has|have)\b",
        value,
    )
    mentions_audit_field = re.search(
        r"\b(images?|photos?|descriptions?|seo|titles?|tags|skus?|"
        r"barcodes?|prices?|inventory|weight|metafields?|vendor|category)\b",
        value,
    )
    return bool(asks_for_condition and mentions_audit_field)


def _proposal_context_from_history(
    message: str,
    tasks: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, str | None]:
    """Resolve a single matching proposal from conversation history."""
    normalized_message = re.sub(
        r"[^a-z0-9]+",
        " ",
        (message or "").casefold(),
    ).strip()
    candidates = []
    seen = set()

    for task in tasks:
        result = task.get("result") or {}
        proposals = list(result.get("proposals") or [])
        current_proposal_id = result.get("current_proposal_id")
        if current_proposal_id and not any(
            item.get("proposal_id") == current_proposal_id
            for item in proposals
            if isinstance(item, dict)
        ):
            proposals.append({
                "proposal_id": current_proposal_id,
                "product_id": result.get("current_product_id"),
                "product_title": result.get("current_product_title"),
            })

        for proposal in reversed(proposals):
            if not isinstance(proposal, dict):
                continue
            proposal_id = proposal.get("proposal_id")
            if not proposal_id or str(proposal_id) in seen:
                continue
            seen.add(str(proposal_id))
            title = (
                proposal.get("product_title")
                or result.get("current_product_title")
                or ""
            )
            normalized_title = re.sub(
                r"[^a-z0-9]+",
                " ",
                str(title).casefold(),
            ).strip()
            candidates.append({
                **proposal,
                "proposal_id": str(proposal_id),
                "product_title": title,
                "task_id": str(task.get("_id")),
                "normalized_title": normalized_title,
            })

    matching = [
        item for item in candidates
        if item["normalized_title"]
        and item["normalized_title"] in normalized_message
    ]
    if matching:
        return matching[0], None
    if len(candidates) == 1:
        return candidates[0], None
    if not candidates:
        return None, (
            "I could not find a saved proposal in this conversation. "
            "I have not created a new proposal or changed Shopify."
        )
    return None, (
        "I found multiple saved proposals in this conversation. "
        "Please include the product title so I can check the correct proposal."
    )


def _proposal_contexts_from_history(
    message: str,
    tasks: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], str | None]:
    """Resolve matching proposals from conversation history, handling explicit product IDs."""
    normalized_message = re.sub(
        r"[^a-z0-9]+",
        " ",
        (message or "").casefold(),
    ).strip()
    explicit_product_id = re.search(
        r"\b(?:shopify\s+)?product\s*id\s*[:#]?\s*(?:gid://shopify/product/)?(\d{6,})\b",
        message or "",
        re.IGNORECASE,
    )
    requested_product_id = (
        explicit_product_id.group(1) if explicit_product_id else None
    )
    candidates = []
    seen = set()

    for task in tasks:
        result = task.get("result") or {}
        proposals = list(result.get("proposals") or [])
        current_proposal_id = result.get("current_proposal_id")
        if current_proposal_id and not any(
            isinstance(item, dict)
            and item.get("proposal_id") == current_proposal_id
            for item in proposals
        ):
            proposals.append({
                "proposal_id": current_proposal_id,
                "product_id": result.get("current_product_id"),
                "product_title": result.get("current_product_title"),
                "approval_status": result.get("approval_status"),
            })

        for item in reversed(proposals):
            if not isinstance(item, dict):
                continue
            proposal_id = item.get("proposal_id")
            if not proposal_id or str(proposal_id) in seen:
                continue
            seen.add(str(proposal_id))
            title = (
                item.get("product_title")
                or result.get("current_product_title")
                or ""
            )
            normalized_title = re.sub(
                r"[^a-z0-9]+",
                " ",
                str(title).casefold(),
            ).strip()
            candidates.append({
                **item,
                "proposal_id": str(proposal_id),
                "product_id": (
                    item.get("product_id")
                    or result.get("current_product_id")
                ),
                "product_title": title,
                "task_id": str(task.get("_id")),
                "normalized_title": normalized_title,
            })

    if requested_product_id:
        candidates = [
            item for item in candidates
            if str(item.get("product_id", "")).rstrip("/").split("/")[-1]
            == requested_product_id
        ]

    title_matches = [
        item for item in candidates
        if item["normalized_title"]
        and item["normalized_title"] in normalized_message
    ]
    if title_matches:
        product_ids = {item.get("product_id") for item in title_matches}
        if len(product_ids) == 1:
            return title_matches, None
        return [], (
            "I found proposals for multiple products with that title. "
            "Please identify the product by its Shopify product ID."
        )

    product_ids = {item.get("product_id") for item in candidates}
    if len(product_ids) == 1 and candidates:
        return candidates, None
    if not candidates:
        return [], (
            "I could not find a saved proposal in this conversation. "
            "I will not create a new proposal."
        )
    return [], (
        "I found proposals for multiple products in this conversation. "
        "Please include the product title so I can show the correct proposal."
    )


def _format_saved_proposal_details(proposal: dict[str, Any]) -> str:
    """Format proposal details into structured, readable response lines."""
    title = proposal.get("product_title") or "the selected product"
    lines = [
        f"Saved proposal details for {title}:",
        f"Status: {proposal.get('approval_status', 'unknown')}.",
        f"Proposal ID: {proposal.get('proposal_id')}.",
        "Current values:\n" + json.dumps(
            proposal.get("current_values") or {},
            ensure_ascii=False,
            indent=2,
            default=str,
        ),
        "Proposed values:\n" + json.dumps(
            proposal.get("proposed_updates") or {},
            ensure_ascii=False,
            indent=2,
            default=str,
        ),
    ]
    reasons = proposal.get("field_reasons") or {}
    if reasons:
        lines.append(
            "Reasons:\n" + json.dumps(
                reasons,
                ensure_ascii=False,
                indent=2,
                default=str,
            )
        )
    explanations = proposal.get("explanations") or []
    if explanations:
        lines.append(
            "Explanations:\n" + "\n".join(f"- {item}" for item in explanations)
        )
    return "\n".join(lines)


# Public aliases
needs_filtered_audit_plan = _needs_filtered_audit_plan
proposal_context_from_history = _proposal_context_from_history
proposal_contexts_from_history = _proposal_contexts_from_history
format_saved_proposal_details = _format_saved_proposal_details

__all__ = [
    "_needs_filtered_audit_plan",
    "_proposal_context_from_history",
    "_proposal_contexts_from_history",
    "_format_saved_proposal_details",
    "needs_filtered_audit_plan",
    "proposal_context_from_history",
    "proposal_contexts_from_history",
    "format_saved_proposal_details",
]
