"""Shared validation helpers for ordered product workflow candidates."""


def get_candidates(task: dict) -> list:
    """Return saved product candidates with a usable Shopify product ID."""
    candidates = (task.get("result") or {}).get(
        "description_candidates",
        [],
    )
    if not isinstance(candidates, list):
        return []
    valid = []
    for candidate in candidates:
        if isinstance(candidate, dict):
            pid = candidate.get("product_id") or candidate.get("product_gid") or candidate.get("numeric_product_id")
            if pid:
                cand = dict(candidate)
                cand["product_id"] = str(pid)
                valid.append(cand)
    return valid
