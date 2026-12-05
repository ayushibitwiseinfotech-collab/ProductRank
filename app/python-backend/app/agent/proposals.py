"""
Backward-compatible facade for proposal creation, approval, rejection, and verification.

All functionality is modularized into:
- app.agent.proposals.builder (creation & preparation)
- app.agent.proposals.verifier (validation & read-back verification)
- app.agent.proposals.executor (approval & rejection execution)
- app.agent.proposals.views (query & status views)
"""

from __future__ import annotations

from app.agent.proposals.builder import (
    APPROVABLE_PRODUCT_FIELDS,
    ProposalPreparationError,
    create_description_proposal,
    create_shopify_facts_proposal,
)
from app.agent.proposals.executor import (
    approve_description_proposal,
    reject_description_proposal,
)
from app.agent.proposals.verifier import (
    _compare_approved_fields,
    _comparison_failure_message,
    _flatten_approved_fields,
    _normalize_comparable_value,
    _normalize_shopify_product_id,
    _proposal_matches_shopify_product,
    _resolve_proposal_store,
    _validate_proposal_action_context,
    proposal_lifecycle_status,
    verify_proposal_update,
)
from app.agent.proposals.views import (
    get_proposal_details,
    get_proposal_record,
    get_proposal_status,
)

__all__ = [
    "APPROVABLE_PRODUCT_FIELDS",
    "ProposalPreparationError",
    "create_description_proposal",
    "create_shopify_facts_proposal",
    "_compare_approved_fields",
    "_comparison_failure_message",
    "_flatten_approved_fields",
    "_normalize_comparable_value",
    "_normalize_shopify_product_id",
    "_proposal_matches_shopify_product",
    "_resolve_proposal_store",
    "_validate_proposal_action_context",
    "proposal_lifecycle_status",
    "verify_proposal_update",
    "approve_description_proposal",
    "reject_description_proposal",
    "get_proposal_details",
    "get_proposal_record",
    "get_proposal_status",
]
