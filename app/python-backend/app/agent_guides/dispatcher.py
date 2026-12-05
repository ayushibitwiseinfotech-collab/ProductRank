"""
Central guidance dispatcher.

Coordinates domain-specific guidance modules (description, seo, title, image)
and provides unified evaluation and proposal generation without duplicating pipelines.
"""

from __future__ import annotations

import logging
from typing import Any

from app.agent_guides.description.evaluator import DescriptionEvaluator
from app.agent_guides.description.generator import DescriptionGenerator
from app.agent_guides.image.evaluator import ImageEvaluator
from app.agent_guides.image.recommender import ImageRecommender
from app.agent_guides.rules import FieldQualityStatus
from app.agent_guides.seo.evaluator import SeoEvaluator
from app.agent_guides.seo.generator import SeoGenerator
from app.agent_guides.title.evaluator import TitleEvaluator
from app.agent_guides.title.suggester import TitleSuggester

logger = logging.getLogger(__name__)


class GuidanceDispatcher:
    """Coordinates product evaluation and suggestion generation across all four guidance domains."""

    def __init__(self) -> None:
        self.description_evaluator = DescriptionEvaluator
        self.description_generator = DescriptionGenerator
        self.seo_evaluator = SeoEvaluator
        self.seo_generator = SeoGenerator
        self.title_evaluator = TitleEvaluator
        self.title_suggester = TitleSuggester
        self.image_evaluator = ImageEvaluator
        self.image_recommender = ImageRecommender

    def evaluate_product(
        self,
        product: dict[str, Any],
        *,
        evidence: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Perform a multi-field quality audit across description, SEO, title, and media."""
        desc_eval = self.description_evaluator.evaluate(product, evidence=evidence)
        seo_eval = self.seo_evaluator.evaluate(product)
        title_eval = self.title_evaluator.evaluate(product)
        image_eval = self.image_evaluator.evaluate(product)

        fields_needing_improvement = []
        if desc_eval.get("needs_improvement"):
            fields_needing_improvement.append("descriptionHtml")
        if seo_eval.get("needs_improvement"):
            fields_needing_improvement.append("seo")
        if title_eval.get("needs_improvement"):
            fields_needing_improvement.append("title")
        if image_eval.get("needs_improvement"):
            fields_needing_improvement.append("media")

        overall_status = "good" if not fields_needing_improvement else "needs_attention"

        from app.agent_guides.missing_info import classify_product_field_completeness
        completeness = classify_product_field_completeness(product)

        return {
            "product_id": product.get("id"),
            "product_title": product.get("title"),
            "overall_status": overall_status,
            "fields_needing_improvement": fields_needing_improvement,
            "evaluations": {
                "description": desc_eval,
                "seo": seo_eval,
                "title": title_eval,
                "image": image_eval,
            },
            "missing_information_report": completeness,
            "proposal_decision": completeness.get("proposal_decision"),
            "unverified_facts_missing": completeness.get("unverified_facts_missing", []),
        }

    async def generate_proposals(
        self,
        product: dict[str, Any],
        *,
        target_fields: list[str] | set[str] | None = None,
        improvement_type: str | None = None,
        evidence: dict[str, Any] | None = None,
        store_profile: dict[str, Any] | None = None,
        active_rules: list[str] | None = None,
        message: str | None = None,
    ) -> dict[str, Any]:
        """
        Generate safe proposals targeted strictly to the requested fields.
        Respects field separation rules (e.g. description requests never touch SEO).
        """
        targets = set(target_fields or [])
        eff_type = (improvement_type or "").strip().lower()

        if eff_type == "description" and not targets:
            targets = {"descriptionHtml"}
        elif eff_type == "seo" and not targets:
            targets = {"seo"}
        elif eff_type == "title" and not targets:
            targets = {"title"}
        elif eff_type == "image" and not targets:
            targets = {"media"}
        elif eff_type in {"all", "combined"}:
            targets = {"descriptionHtml", "seo", "title", "media"}
        elif not targets:
            targets = {"descriptionHtml"}

        proposed_updates: dict[str, Any] = {}
        field_reasons: dict[str, str] = {}
        missing_info: list[str] = []
        image_recommendations: list[dict[str, Any]] = []

        # 1. Description Dispatch
        if "descriptionHtml" in targets:
            desc_res = await self.description_generator.generate_proposal(
                product,
                evidence=evidence,
                store_profile=store_profile,
                active_rules=active_rules,
                message=message,
            )
            if desc_res.get("is_updated") and desc_res.get("proposed_value"):
                proposed_updates["descriptionHtml"] = desc_res["proposed_value"]
                field_reasons["descriptionHtml"] = desc_res["reason"]
            for m in desc_res.get("missing_information", []):
                if m not in missing_info:
                    missing_info.append(m)

        # 2. SEO Dispatch
        if "seo" in targets:
            seo_res = await self.seo_generator.generate_proposal(
                product,
                evidence=evidence,
                store_profile=store_profile,
                active_rules=active_rules,
                message=message,
            )
            if seo_res.get("is_updated"):
                proposed_updates.update(seo_res.get("proposed_updates", {}))
                field_reasons.update(seo_res.get("field_reasons", {}))

        # 3. Title Dispatch
        if "title" in targets:
            title_res = await self.title_suggester.suggest_proposal(
                product,
                evidence=evidence,
                store_profile=store_profile,
                active_rules=active_rules,
            )
            if title_res.get("is_updated") and title_res.get("proposed_value"):
                proposed_updates["title"] = title_res["proposed_value"]
                field_reasons["title"] = title_res["reason"]

        # 4. Image Dispatch (Merchandising photography recommendations, no image generation/upload)
        if "media" in targets:
            img_res = self.image_recommender.recommend(product)
            if img_res.get("needs_improvement"):
                image_recommendations.extend(img_res.get("recommendations", []))
                field_reasons["media_guidance"] = img_res["summary"]

        return {
            "product_id": product.get("id"),
            "product_title": product.get("title"),
            "targeted_fields": list(targets),
            "proposed_updates": proposed_updates,
            "field_reasons": field_reasons,
            "missing_information": missing_info,
            "image_recommendations": image_recommendations,
            "has_changes": len(proposed_updates) > 0 or len(image_recommendations) > 0,
        }


_shared_dispatcher: GuidanceDispatcher | None = None


def get_guidance_dispatcher() -> GuidanceDispatcher:
    global _shared_dispatcher
    if _shared_dispatcher is None:
        _shared_dispatcher = GuidanceDispatcher()
    return _shared_dispatcher
