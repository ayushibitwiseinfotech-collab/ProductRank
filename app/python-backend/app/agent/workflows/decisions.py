"""Deterministic parsing of merchant workflow decisions."""

import re


def normalize_message(message: str) -> str:
    value = re.sub(r"\s+", " ", (message or "").strip().lower())
    return re.sub(r"[.!?]+$", "", value).strip()


def is_yes(message: str) -> bool:
    """Recognize research permission without conflating it with write approval."""
    value = normalize_message(message)
    exact = {
        "yes", "yes please", "yeah", "yep", "sure", "ok", "okay",
        "ok improve it", "okay improve it", "go ahead",
        "proceed", "start", "research", "approve research",
        "approved research", "please research", "continue research",
    }
    if value in exact:
        return True

    if re.search(r"\b(no|not|never|don't|dont|do not|stop|cancel|later)\b", value):
        return False

    affirmative_start = bool(re.match(
        r"^(?:yes|yeah|yep|sure|certainly|please|go ahead|proceed)\b",
        value,
    ))
    research_action = bool(re.search(
        r"\b(research|investigate|prepare|improve|continue|start|proceed|selected products?|these products?|those products?)\b",
        value,
    ))
    affirmative_start = affirmative_start or bool(re.match(r"^(?:ok|okay)\b", value))
    return affirmative_start and research_action


def is_no(message: str) -> bool:
    value = normalize_message(message)
    if value in {
        "no", "no thanks", "no thank you", "cancel", "don't", "do not",
        "stop", "decline",
    }:
        return True
    return bool(re.match(r"^(?:no|nope|not now|cancel|stop|decline)\b", value))


def is_approve(message: str) -> bool:
    value = normalize_message(message)
    if value in {
        "approve", "approved", "approve it", "yes", "yes approve",
        "accept", "accept proposal", "apply changes", "apply",
        "do it", "do this", "make it happen", "update it",
        "change it", "save it",
    }:
        return True
    if re.search(r"\b(no|not|don't|dont|do not|reject|decline|cancel)\b", value):
        return False
    return bool(
        re.match(r"^(?:yes|approve|approved|accept|please)\b", value)
        and re.search(
            r"\b(approve|accept|apply|publish|save|make the changes|update it)\b",
            value,
        )
    ) or bool(re.search(
        r"\b(?:do it|do this|make it happen|apply it|update it|"
        r"change it|save it)\b",
        value,
    ))


def is_retry_research(message: str) -> bool:
    return normalize_message(message) in {
        "retry research",
        "retry research for this product",
        "try research again",
        "try again",
        "retry",
    }


def is_reject(message: str) -> bool:
    value = normalize_message(message)
    if value in {
        "reject", "rejected", "reject it", "no", "no thanks",
        "don't apply", "do not apply", "decline proposal",
    }:
        return True
    return bool(re.match(r"^(?:reject|decline|no thanks|nope)\b", value))


def update_proposal_decision(
    task_result: dict,
    proposal_id: str,
    approval_status: str,
) -> dict:
    """Keep the per-product proposal history in sync with its decision."""
    updated_result = dict(task_result)
    updated_proposals = []
    lifecycle_status = {
        "approved": "verified",
        "update_started": "mutation_in_progress",
    }.get(approval_status, approval_status)
    for proposal in task_result.get("proposals") or []:
        proposal = dict(proposal)
        if proposal.get("proposal_id") == proposal_id:
            proposal["approval_status"] = approval_status
            proposal["lifecycle_status"] = lifecycle_status
        updated_proposals.append(proposal)
    updated_result["proposals"] = updated_proposals
    updated_result["approval_required"] = lifecycle_status == "pending"
    updated_result["lifecycle_status"] = lifecycle_status
    return updated_result
