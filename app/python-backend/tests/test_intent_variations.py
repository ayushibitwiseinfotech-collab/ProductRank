import pytest
from app.agent.intent_router import classify_message, normalize_message

def test_description_natural_language_variations():
    # Weak description variations
    weak_variations = [
        "Find products with weak descriptions.",
        "Show me products that have weak descriptions.",
        "Which products have weak descriptions?",
        "Find products where the description is weak.",
        "List products with poor descriptions.",
        "Show products with low-quality descriptions.",
        "weak descripton",
    ]
    for msg in weak_variations:
        intent = classify_message(msg)
        assert intent in {"catalog_issue_filter", "catalog_issue_list"}, f"Failed on: {msg} -> got {intent}"

    # Missing description variations
    missing_variations = [
        "Find products with missing descriptions.",
        "Show products without descriptions.",
        "Which products have empty descriptions?",
        "Find products where the description is missing.",
        "List products with no description.",
        "Find products where the description is miss",
        "miss description",
        "missing descrption",
    ]
    for msg in missing_variations:
        intent = classify_message(msg)
        assert intent in {"catalog_issue_filter", "catalog_issue_list"}, f"Failed on: {msg} -> got {intent}"

    # Other typo variations
    typo_variations = [
        ("weak seo", "catalog_issue_filter"),
        ("missing tage", "catalog_issue_filter"),
        ("Find products where the SEO is weak.", "catalog_issue_filter"),
        ("Find products with missing tags.", "catalog_issue_filter"),
        ("Find products with missing images.", "catalog_issue_filter"),
    ]
    for msg, expected in typo_variations:
        intent = classify_message(msg)
        assert intent in {expected, "catalog_issue_list"}, f"Failed on: {msg} -> got {intent}"
