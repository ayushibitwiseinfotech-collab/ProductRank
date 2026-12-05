
import json
import re
from urllib.parse import urlparse

from app.agent.gemini_client import generate_gemini_text


def extract_json(text):
    text = (text or "").strip()

    text = re.sub(
        r"^```(?:json)?\s*|\s*```$",
        "",
        text,
        flags=re.IGNORECASE,
    )

    start = text.find("{")
    end = text.rfind("}")

    if start == -1 or end == -1:
        raise ValueError("Gemini did not return valid JSON.")

    return json.loads(text[start:end + 1])


def _valid_source_urls(sources):
    """
    Accept only successfully inspected sources
    with valid HTTP/HTTPS URLs and actual page content.
    """
    allowed_urls = set()

    if not isinstance(sources, list):
        return allowed_urls

    for source in sources:
        if not isinstance(source, dict):
            continue

        if source.get("fetch_status") != "inspected":
            continue

        page_content = source.get("page_content")

        if not isinstance(page_content, str) or not page_content.strip():
            continue

        url = source.get("url")

        if not isinstance(url, str):
            continue

        url = url.strip()

        try:
            parsed = urlparse(url)

            if (
                parsed.scheme in ("http", "https")
                and parsed.netloc
            ):
                allowed_urls.add(url)

        except ValueError:
            continue

    return allowed_urls


def _safe_string_list(items):
    """Accept only non-empty strings."""

    if not isinstance(items, list):
        return []

    return [
        item.strip()
        for item in items
        if isinstance(item, str) and item.strip()
    ]


def _insufficient_evidence_result(reason):
    return {
        "validation_status": "insufficient_evidence",
        "product_identity_match": False,
        "verified_facts": [],
        "uncertain_facts": [],
        "missing_information": [reason],
        "conflicts": [],
        "overall_assessment": (
            "The available evidence is insufficient to verify "
            "product-specific claims."
        ),
        "approval_required": True,
    }


async def validate_research_evidence(
    product_facts,
    research,
):
    """
    Validate research claims using inspected webpage content.

    URLs without successfully inspected page content
    cannot support verified product facts.
    """

    if not isinstance(research, dict):
        return _insufficient_evidence_result(
            "The research response is missing or invalid."
        )

    sources = research.get("sources", [])

    if not isinstance(sources, list) or not sources:
        return _insufficient_evidence_result(
            "No research sources were returned."
        )

    allowed_urls = _valid_source_urls(sources)

    if not allowed_urls:
        return _insufficient_evidence_result(
            "No successfully inspected research webpages were available."
        )

    research_summary = research.get("research_summary", "")

    if (
        not isinstance(research_summary, str)
        or not research_summary.strip()
    ):
        return _insufficient_evidence_result(
            "The research report is empty."
        )

    # Include only inspected pages with valid source URLs.
    # Limit total webpage text to control prompt size.
    inspected_page_content = []
    remaining_chars = 30000

    for source in sources:

        if source.get("url") not in allowed_urls:
            continue

        page_content = source.get("page_content", "")

        if not isinstance(page_content, str):
            continue

        page_content = page_content.strip()

        if not page_content or remaining_chars <= 0:
            continue

        page_content = page_content[:remaining_chars]
        remaining_chars -= len(page_content)

        inspected_page_content.append({
            "title": str(source.get("title", "Untitled source")),
            "url": source["url"],
            "page_content": page_content,
        })

    if not inspected_page_content:
        return _insufficient_evidence_result(
            "No readable webpage content was available for validation."
        )

    from app.agent.system_instructions import build_evidence_validator_instructions

    prompt = build_evidence_validator_instructions(
        product_facts=product_facts,
        research_summary=research_summary,
        inspected_page_content=inspected_page_content,
        allowed_urls=allowed_urls,
    )

    try:
        raw_response = await generate_gemini_text(prompt)
        result = extract_json(raw_response)

    except Exception:
        return _insufficient_evidence_result(
            "Evidence validation could not be completed successfully."
        )

    if not isinstance(result, dict):
        return _insufficient_evidence_result(
            "The evidence validator returned an invalid response."
        )

    identity_match = (
        result.get("product_identity_match") is True
    )

    safe_verified_facts = []

    verified_facts = result.get("verified_facts", [])

    if not isinstance(verified_facts, list):
        verified_facts = []

    for item in verified_facts:

        if not isinstance(item, dict):
            continue

        fact = item.get("fact")
        reason = item.get("reason")
        source_urls = item.get("source_urls", [])

        if not isinstance(fact, str) or not fact.strip():
            continue

        if not isinstance(source_urls, list):
            continue

        valid_urls = [
            url.strip()
            for url in source_urls
            if isinstance(url, str)
            and url.strip() in allowed_urls
        ]

        if identity_match and valid_urls:

            safe_verified_facts.append({
                "fact": fact.strip(),
                "source_urls": list(set(valid_urls)),
                "reason": (
                    reason.strip()
                    if isinstance(reason, str)
                    else ""
                ),
            })

    uncertain_facts = result.get("uncertain_facts", [])

    if not isinstance(uncertain_facts, list):
        uncertain_facts = []

    safe_uncertain_facts = []

    for item in uncertain_facts:

        if not isinstance(item, dict):
            continue

        fact = item.get("fact")
        reason = item.get("reason")

        if not isinstance(fact, str) or not fact.strip():
            continue

        safe_uncertain_facts.append({
            "fact": fact.strip(),
            "reason": (
                reason.strip()
                if isinstance(reason, str)
                else ""
            ),
        })

    missing_information = _safe_string_list(
        result.get("missing_information", [])
    )

    conflicts = _safe_string_list(
        result.get("conflicts", [])
    )

    overall_assessment = result.get(
        "overall_assessment", ""
    )

    if not isinstance(overall_assessment, str):
        overall_assessment = ""

    return {
        "validation_status": (
            "review_required"
            if safe_verified_facts
            else "insufficient_evidence"
        ),
        "product_identity_match": identity_match,
        "verified_facts": safe_verified_facts,
        "uncertain_facts": safe_uncertain_facts,
        "missing_information": missing_information,
        "conflicts": conflicts,
        "overall_assessment": overall_assessment,
        "approval_required": True,
    }
