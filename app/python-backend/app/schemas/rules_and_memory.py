"""
Pydantic schemas for merchant guidelines and store-specific memory management.
Strictly scoped by (application_id, shop_domain).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Merchant Guidelines / Rules Schemas
# ---------------------------------------------------------------------------

class MerchantRuleCreate(BaseModel):
    """Payload to create a new merchant guideline/rule."""
    rule_text: str = Field(
        ...,
        min_length=3,
        max_length=1000,
        description="Natural-language instruction, guideline, or brand policy.",
    )
    category: str = Field(
        default="general",
        max_length=100,
        description="Optional organizational tag (e.g., 'tone', 'formatting', 'policy', 'safety').",
    )
    is_active: bool = Field(
        default=True,
        description="Whether this rule is actively enforced in agent workflows.",
    )


class MerchantRuleUpdate(BaseModel):
    """Payload to update an existing merchant guideline/rule."""
    rule_text: str | None = Field(
        default=None,
        min_length=3,
        max_length=1000,
        description="Updated natural-language instruction.",
    )
    category: str | None = Field(
        default=None,
        max_length=100,
        description="Updated category tag.",
    )
    is_active: bool | None = Field(
        default=None,
        description="Updated active state.",
    )


class MerchantRuleToggle(BaseModel):
    """Payload to enable or disable a merchant guideline."""
    is_active: bool = Field(
        ...,
        description="Set to true to activate or false to disable.",
    )


class MerchantRuleResponse(BaseModel):
    """Response representation of a merchant rule."""
    rule_id: str
    application_id: str
    shop_domain: str
    rule_text: str
    category: str
    is_active: bool
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# Store-Specific Memory Schemas
# ---------------------------------------------------------------------------

MemoryType = Literal[
    "brand_preference",
    "approved_decision",
    "feedback_correction",
    "business_context",
    "improvement_priority",
]


class StoreMemoryCreate(BaseModel):
    """Payload to explicitly create or record a store-specific memory."""
    memory_type: MemoryType = Field(
        default="brand_preference",
        description="Category of the persistent memory.",
    )
    title: str = Field(
        ...,
        min_length=2,
        max_length=200,
        description="Short summary of the preference or context.",
    )
    content: str = Field(
        ...,
        min_length=3,
        max_length=2000,
        description="Full details of the learned or stated preference.",
    )
    tags: list[str] = Field(
        default_factory=list,
        description="Optional product tags or keyword associations for relevant retrieval.",
    )
    source: str = Field(
        default="merchant_instruction",
        description="Origin of the memory (e.g. 'merchant_instruction', 'proposal_approval', 'rejection_feedback').",
    )


class StoreMemoryUpdate(BaseModel):
    """Payload to correct or edit a store-specific memory."""
    title: str | None = Field(
        default=None,
        min_length=2,
        max_length=200,
    )
    content: str | None = Field(
        default=None,
        min_length=3,
        max_length=2000,
    )
    tags: list[str] | None = None
    status: Literal["active", "archived"] | None = None


class StoreMemoryResponse(BaseModel):
    """Response representation of a store-specific memory."""
    memory_id: str
    application_id: str
    shop_domain: str
    memory_type: str
    title: str
    content: str
    tags: list[str]
    source: str
    status: str
    created_at: datetime
    updated_at: datetime
