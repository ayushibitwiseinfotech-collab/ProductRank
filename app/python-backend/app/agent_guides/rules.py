"""
Shared e-commerce product evaluation rules and quality criteria.

Defines quality classification standards for Shopify products:
- MISSING: Field is completely empty, null, or whitespace.
- WEAK: Field exists but is deficient (e.g. too brief, low quality, lacking details).
- GOOD: Field meets e-commerce standards and requires no changes.
- UNVERIFIED: Content contains external claims not grounded in verified Shopify facts.
"""

from __future__ import annotations

import enum
from typing import Any


class FieldQualityStatus(str, enum.Enum):
    MISSING = "missing"
    WEAK = "weak"
    ACCEPTABLE = "acceptable"
    GOOD = "good"
    EXCELLENT = "excellent"
    NEEDS_MORE_FACTS = "needs_more_facts"
    UNVERIFIED = "unverified"


VOWELS = set("aeiouyAEIOUY")

PLACEHOLDER_PHRASES = [
    "lorem ipsum",
    "dolor sit amet",
    "coming soon",
    "to be determined",
    "tbd",
    "sample description",
    "sample product",
    "add description",
    "test description",
    "placeholder",
    "n/a",
    "not applicable",
    "no description",
    "asdf",
    "qwerty",
]

KEYBOARD_ROWS = [
    "qwertyuiop",
    "asdfghjkl",
    "zxcvbnm",
]


def is_meaningless_or_gibberish(text: str) -> tuple[bool, str]:
    """
    Detect whether text is meaningless, keyboard mash, placeholder text, or gibberish.
    Returns (is_gibberish, reason).
    """
    if not text or not text.strip():
        return False, ""

    import re
    import unicodedata

    clean = re.sub(r"<[^>]*>", " ", text)
    clean = unicodedata.normalize("NFKD", clean)
    clean_lower = clean.lower().strip()

    # 1. Known placeholder phrases
    for phrase in PLACEHOLDER_PHRASES:
        if phrase in clean_lower:
            return True, f"Contains placeholder text ('{phrase}')"

    # 2. Extract words
    words = re.findall(r"\b[a-zA-Z0-9_\-]+\b", clean)
    if not words:
        return True, "Contains no alphanumeric words"

    alpha_words = [w for w in words if any(c.isalpha() for c in w)]
    if not alpha_words:
        return True, "Contains no alphabetic words"

    # Check for excessive word repetition (e.g. "test test test test")
    if len(alpha_words) >= 3:
        unique_words = set(w.lower() for w in alpha_words)
        if len(unique_words) == 1:
            return True, f"Repetitive single word: '{alpha_words[0]}'"

    # 3. Check individual words for gibberish
    gibberish_words = []
    for word in alpha_words:
        w_lower = word.lower()
        letters_only = [c for c in w_lower if c.isalpha()]
        if not letters_only:
            continue

        # Check repeated character sequences (e.g. "aaaaa", "hahahaha")
        if re.search(r"(.)\1{3,}", w_lower):
            gibberish_words.append(word)
            continue

        # Check keyboard row sliding (e.g. "asdfgh", "sdfghjk")
        is_row_mash = False
        for row in KEYBOARD_ROWS:
            for i in range(len(row) - 3):
                seq = row[i:i + 4]
                if seq in w_lower or seq[::-1] in w_lower:
                    if len(w_lower) >= 4 and len(letters_only) >= 4:
                        if len(seq) / len(letters_only) >= 0.5:
                            is_row_mash = True
                            break
            if is_row_mash:
                break
        if is_row_mash:
            gibberish_words.append(word)
            continue

        # Check vowel ratio for words >= 5 characters
        if len(letters_only) >= 5:
            vowel_count = sum(1 for c in letters_only if c in VOWELS)
            if vowel_count == 0:
                gibberish_words.append(word)
                continue
            # More than 5 consecutive consonants
            if re.search(r"[bcdfghjklmnpqrstvwxz]{5,}", w_lower):
                gibberish_words.append(word)
                continue

    if gibberish_words:
        if len(alpha_words) == 1 or len(gibberish_words) / len(alpha_words) >= 0.3:
            return True, f"Detected gibberish/meaningless text: {', '.join(gibberish_words[:3])}"

    return False, ""


class ProductGuidanceRule:
    """Standard rule thresholds and helpers for Shopify catalog readiness."""

    # Description rules
    MIN_DESCRIPTION_WORDS = 35
    IDEAL_DESCRIPTION_WORDS = 60

    # Title rules
    MIN_TITLE_LENGTH = 5
    MAX_TITLE_LENGTH = 100

    # SEO rules
    MIN_SEO_TITLE_LENGTH = 20
    MAX_SEO_TITLE_LENGTH = 70
    MIN_SEO_DESCRIPTION_LENGTH = 70
    MAX_SEO_DESCRIPTION_LENGTH = 160

    # Image rules
    MIN_RECOMMENDED_IMAGES = 3

    @staticmethod
    def is_empty(value: Any) -> bool:
        if value is None:
            return True
        if isinstance(value, str):
            return not value.strip()
        if isinstance(value, (list, dict, set, tuple)):
            return len(value) == 0
        return False
