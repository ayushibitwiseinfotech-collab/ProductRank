"""
Product title evaluator.

Classifies Shopify product titles as:
- MISSING: completely empty or whitespace
- WEAK: all-caps, all-lowercase, too short (<5 chars), contains internal SKU
  artifacts, excessive length, unnecessary repetition, or meaningless/random text
- GOOD: clear, properly capitalized, meaningful retail-ready title
"""

from __future__ import annotations

import re
from typing import Any

from app.agent_guides.rules import FieldQualityStatus, ProductGuidanceRule

_VOWELS = set("aeiouy")


def _is_meaningless_token(token: str) -> bool:
    """Detect keyboard-mash / random consonant-heavy character sequences."""
    letters = re.sub(r"[^a-zA-Z]", "", token).lower()
    if len(letters) < 5:
        return False
    # 5 or more consecutive consonants is a strong signal of random text (e.g. djfhdfjcdnfdskrjg)
    if re.search(r"[^aeiouy]{5,}", letters):
        return True
    vowel_count = sum(1 for ch in letters if ch in _VOWELS)
    vowel_ratio = vowel_count / len(letters)
    if len(letters) >= 6 and vowel_ratio < 0.18:
        return True
    return False


def is_meaningless_title(title: str) -> bool:
    """Return True if the title appears to be random/meaningless characters."""
    tokens = [t for t in re.split(r"\s+", (title or "").strip()) if t]
    if not tokens:
        return True
    alpha_tokens = [t for t in tokens if re.search(r"[a-zA-Z]{3,}", t)]
    if not alpha_tokens:
        return True
    meaningless_count = sum(1 for t in alpha_tokens if _is_meaningless_token(t))
    return meaningless_count > 0 and meaningless_count >= len(alpha_tokens) / 2


def has_unnecessary_repetition(title: str) -> bool:
    """Return True if the title repeats the same word consecutively or excessively."""
    words = [w.lower() for w in re.findall(r"[a-zA-Z0-9]+", title or "") if len(w) >= 3]
    if len(words) < 2:
        return False
    for i in range(len(words) - 1):
        if words[i] == words[i + 1]:
            return True
    return False


class TitleEvaluator:
    """Evaluates the quality, readability, and formatting of product titles."""

    @classmethod
    def evaluate(cls, product: dict[str, Any]) -> dict[str, Any]:
        title = (product.get("title") or "").strip()
        length = len(title)

        if not title:
            return {
                "status": FieldQualityStatus.MISSING.value,
                "current_value": "",
                "issues": ["Product title is missing."],
                "strengths": [],
                "is_meaningless": True,
                "needs_improvement": True,
            }

        issues = []
        strengths = []
        meaningless = is_meaningless_title(title)

        if meaningless:
            issues.append(
                "Current title does not meaningfully identify the product and appears to contain random or unclear characters."
            )

        if has_unnecessary_repetition(title):
            issues.append("Title contains unnecessary word repetition.")

        # Check extreme length
        if length < ProductGuidanceRule.MIN_TITLE_LENGTH:
            issues.append(f"Title is too short ({length} characters).")
        elif length > ProductGuidanceRule.MAX_TITLE_LENGTH:
            issues.append(f"Title is excessively long ({length} characters; recommended max 80-100 characters).")

        # Check casing anomalies
        alpha_chars = [c for c in title if c.isalpha()]
        if len(alpha_chars) >= 4 and not meaningless:
            if title.isupper():
                issues.append("Title is in ALL CAPS. Title Case is recommended for retail listings.")
            elif title.islower():
                issues.append("Title is in all lowercase. Title Case is recommended.")

        # Check SKU or internal code leakage
        if re.search(r"\b(?:sku|item|prod|id)\s*[-_:#]?\s*\d{3,}\b", title, re.IGNORECASE):
            issues.append("Title contains internal inventory/SKU codes.")

        if issues:
            return {
                "status": FieldQualityStatus.WEAK.value,
                "current_value": title,
                "length": length,
                "issues": issues,
                "strengths": strengths,
                "is_meaningless": meaningless,
                "needs_improvement": True,
            }

        strengths.append(f"Clean, well-formatted title ({length} characters).")
        return {
            "status": FieldQualityStatus.GOOD.value,
            "current_value": title,
            "length": length,
            "issues": [],
            "strengths": strengths,
            "is_meaningless": False,
            "needs_improvement": False,
        }
