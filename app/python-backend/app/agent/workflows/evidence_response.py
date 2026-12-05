"""Formatting of evidence already saved in a merchant task."""

import json


def format_stored_evidence_response(
    task_result: dict,
    *,
    include_proposal: bool = False,
) -> str:
    proposals = task_result.get("proposals") or []
    current_proposal_id = task_result.get("current_proposal_id")
    current = next(
        (
            item for item in proposals
            if isinstance(item, dict)
            and item.get("proposal_id") == current_proposal_id
        ),
        {},
    )
    if not current and len(proposals) == 1 and isinstance(proposals[0], dict):
        current = proposals[0]
    product_title = (
        current.get("product_title")
        or task_result.get("current_product_title")
        or (
            (task_result.get("failures") or [{}])[0].get("product_title")
            if task_result.get("failures")
            else None
        )
        or "the selected product"
    )
    current_values = current.get("current_values") or task_result.get("current_values") or {}
    current_desc = (
        current_values.get("description")
        or current_values.get("descriptionHtml")
        or current.get("current_description")
    )
    proposed_updates = current.get("proposed_updates") or {}
    proposed_desc = (
        (proposed_updates.get("description") or proposed_updates.get("descriptionHtml"))
        if isinstance(proposed_updates, dict)
        else None
    ) or current.get("proposed_description")

    proposal_text = (
        proposed_desc
        or (
            json.dumps(proposed_updates, indent=2)
            if isinstance(proposed_updates, dict) and proposed_updates
            else None
        )
    ) if include_proposal else None
    evidence = current.get("evidence") or task_result.get("evidence") or {}
    research = current.get("research") or task_result.get("research") or {}
    failures = task_result.get("failures") or []
    details = []

    if include_proposal:
        if current_desc:
            details.append(f"Current Shopify description:\n{current_desc.strip()}")
        elif current_values:
            details.append(f"Current Shopify content:\n{current_values}")
        if proposed_desc:
            details.append(f"Proposed description:\n{proposed_desc.strip()}")
        elif proposal_text:
            details.append(f"Proposed updates:\n{proposal_text}")
        details.append("Status: PENDING approval. No changes have been applied to Shopify.")

    verified_facts = (
        evidence.get("verified_facts")
        if isinstance(evidence, dict)
        else []
    )
    if isinstance(verified_facts, list) and verified_facts:
        fact_lines = []
        for fact in verified_facts:
            if isinstance(fact, dict):
                fact_text = fact.get("fact") or fact.get("claim") or str(fact)
                urls = fact.get("source_urls") or []
                source_suffix = f" (sources: {', '.join(urls)})" if urls else ""
                fact_lines.append(f"- {fact_text}{source_suffix}")
            else:
                fact_lines.append(f"- {fact}")
        details.append("Verified evidence:\n" + "\n".join(fact_lines))
    else:
        details.append(
            "Verified evidence: No product-specific facts passed evidence validation."
        )

    validation_status = (
        evidence.get("validation_status")
        if isinstance(evidence, dict)
        else None
    )
    details.append(
        "Evidence validation status: "
        f"{str(validation_status or 'not available').replace('_', ' ')}."
    )

    uncertain_facts = (
        evidence.get("uncertain_facts")
        if isinstance(evidence, dict)
        else []
    )
    if isinstance(uncertain_facts, list) and uncertain_facts:
        details.append(
            "Unsupported or uncertain claims:\n"
            + "\n".join(
                (
                    f"- {(item.get('fact') or str(item))}: "
                    f"{item.get('reason', '')}"
                    if isinstance(item, dict)
                    else f"- {item}"
                )
                for item in uncertain_facts
            )
        )
    else:
        details.append("Unsupported or uncertain claims: None recorded.")

    missing = (
        evidence.get("missing_information")
        if isinstance(evidence, dict)
        else None
    ) or current.get("missing_information") or task_result.get(
        "missing_information"
    ) or []
    if missing:
        details.append(
            "Missing information / merchant confirmation needed:\n"
            + "\n".join(f"- {item}" for item in missing)
        )
    elif not verified_facts:
        details.append(
            "Missing information: This task has no saved validated product facts. "
            "The research attempt either failed before evidence validation or did "
            "not return inspectable, product-matched sources. Research will not "
            "be rerun automatically."
        )
    else:
        details.append(
            "Missing information / merchant confirmation needed: None recorded."
        )

    sources = (
        evidence.get("verified_sources")
        if isinstance(evidence, dict)
        else None
    )
    if not sources and isinstance(research, dict):
        sources = research.get("sources") or []
    if sources:
        source_lines = []
        for source in sources:
            if isinstance(source, dict):
                title = source.get("title") or source.get("name") or "Research source"
                url = source.get("url") or source.get("link") or "URL unavailable"
                inspected = source.get("fetch_status") == "inspected"
                inspection_note = (
                    "page inspected"
                    if inspected
                    else "not confirmed as inspected"
                )
                source_lines.append(f"- {title}: {url} ({inspection_note})")
            else:
                source_lines.append(f"- {source}")
        details.append(
            "Research sources (a source is not treated as verified unless its "
            "facts passed validation):\n" + "\n".join(source_lines)
        )
    else:
        fact_source_urls = list(dict.fromkeys(
            url
            for fact in verified_facts
            if isinstance(fact, dict)
            for url in fact.get("source_urls", [])
            if isinstance(url, str) and url.strip()
        ))
        if fact_source_urls:
            details.append(
                "Source URLs:\n"
                + "\n".join(f"- {url}" for url in fact_source_urls)
            )
        else:
            details.append("Source URLs: No sources were saved with this research result.")

    if failures:
        failure = failures[-1] if isinstance(failures[-1], dict) else {}
        reason = failure.get("message") or task_result.get("message")
        if reason:
            details.append(f"Research / proposal result: {reason}")
    elif not proposal_text and not evidence:
        details.append(
            task_result.get("message")
            or "No research evidence is stored for this task yet."
        )

    details.append(
        "No Shopify fields are changed by viewing evidence. A separate approval "
        "is required before any proposal can be applied."
    )
    return f"Evidence review for {product_title}:\n" + "\n".join(details)
