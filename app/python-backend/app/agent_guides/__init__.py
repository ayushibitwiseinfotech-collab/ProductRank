"""
Shopify Agent Guidance Package.

Modular product-quality guidance system providing independent domain evaluation
and recommendation for:
- Description (missing, weak, good, unverified)
- SEO (seo.title, seo.description)
- Title (product title optimization)
- Image (photography gap analysis and shooting recommendations)
"""

from app.agent_guides.dispatcher import GuidanceDispatcher, get_guidance_dispatcher
from app.agent_guides.rules import FieldQualityStatus, ProductGuidanceRule

__all__ = [
    "GuidanceDispatcher",
    "get_guidance_dispatcher",
    "FieldQualityStatus",
    "ProductGuidanceRule",
]
