"""Execute a planned task and persist its result."""

import re

from app.agent.audit_summary import summarize_catalog_results
from app.agent.prioritizer import prioritize_products_for_target_fields


def _apply_audit_filters(audit_results: list, field_filters: dict) -> list:
    if not field_filters:
        return audit_results

    matching = []
    for product in audit_results:
        if not isinstance(product, dict):
            continue
        fields = product.get("fields") or []
        fields_by_name = {
            str(item.get("field", "")).casefold(): item
            for item in fields
            if isinstance(item, dict)
        }
        statuses = {
            k: str(v.get("status", "")).casefold()
            for k, v in fields_by_name.items()
        }

        matches_all = True
        for field, target_status in field_filters.items():
            normalized_field = str(field or "").casefold()
            target = str(target_status or "").casefold()
            field_obj = fields_by_name.get(normalized_field)
            if not field_obj:
                matches_all = False
                break
            status = statuses.get(normalized_field)
            if target in {"issue", "ok"}:
                if status != target:
                    matches_all = False
                    break
            elif target == "missing":
                if normalized_field in {"description", "descriptionhtml"}:
                    if product.get("has_description") is True:
                        matches_all = False
                        break
                    val = field_obj.get("value")
                    text = val.get("text", "") if isinstance(val, dict) else str(val or "")
                    if re.sub(r"<[^>]*>", " ", text).strip():
                        matches_all = False
                        break
                elif normalized_field in {"images", "image"}:
                    if product.get("has_images") is True and product.get("images_count", 0) > 0:
                        matches_all = False
                        break
                    val = field_obj.get("value")
                    count = val.get("image_count", 0) if isinstance(val, dict) else 0
                    if count > 0:
                        matches_all = False
                        break
                elif status != "issue":
                    matches_all = False
                    break
            elif target == "weak":
                if normalized_field in {"description", "descriptionhtml"}:
                    if product.get("description_status") != "weak":
                        matches_all = False
                        break
                elif status != "issue":
                    matches_all = False
                    break
        if matches_all:
            matching.append(product)
    return matching


def _format_product_inspection_message(product_details: dict, readiness: dict) -> tuple[str, list[str], list[str], list[str]]:
    title = product_details.get("title") or readiness.get("title") or "Product"
    prod_id = product_details.get("id") or readiness.get("product_id") or ""
    numeric_id = str(prod_id).rstrip("/").split("/")[-1]
    score = readiness.get("readiness_score", 0)

    missing_items: list[str] = []
    weak_items: list[str] = []
    recommendations: list[str] = []

    # 1. Description assessment
    has_desc = readiness.get("has_description", False)
    desc_status = readiness.get("description_status")
    word_count = readiness.get("description_word_count", 0)
    if not has_desc or desc_status == "missing":
        missing_items.append("Product description is completely missing.")
        recommendations.append("Generate a rich, species-accurate product description based on verified facts.")
    elif desc_status == "weak" or word_count < 35:
        weak_items.append(f"Product description is brief or weak ({word_count} words; minimum 35 recommended).")
        recommendations.append("Expand the description with verified care instructions, dimensions, and botanical features.")

    # 2. Images and alt text assessment
    has_images = readiness.get("has_images", False)
    img_count = readiness.get("images_count", 0)
    images_nodes = (product_details.get("images") or {}).get("nodes", [])
    if not has_images or img_count == 0 or not images_nodes:
        missing_items.append("No product images found in Shopify.")
        recommendations.append("Add a high-resolution, species-authentic product image with descriptive accessibility alt text.")
    else:
        missing_alts = sum(1 for img in images_nodes if not (img.get("altText") or "").strip())
        if missing_alts > 0:
            weak_items.append(f"{missing_alts} of {len(images_nodes)} image(s) lack accessibility alt text.")
            recommendations.append("Add descriptive alt text to all product images for accessibility and image search optimization.")

    # 3. SEO assessment
    seo = product_details.get("seo") or {}
    seo_title = (seo.get("title") or "").strip()
    seo_desc = (seo.get("description") or "").strip()
    if not seo_title:
        missing_items.append("SEO title is missing.")
        recommendations.append("Add a search-engine-optimized SEO title (under 70 characters).")
    if not seo_desc:
        missing_items.append("SEO meta description is missing.")
        recommendations.append("Add an SEO meta description highlighting key benefits and search keywords.")

    # 4. Tags and Product Type assessment
    tags = product_details.get("tags") or []
    ptype = (product_details.get("productType") or "").strip()
    if not ptype:
        missing_items.append("Product type/category is missing.")
        recommendations.append("Assign a standardized product type.")
    if not tags:
        weak_items.append("Product has no organizational tags.")
        recommendations.append("Add relevant category and search tags.")

    lines = [
        f"### Product Readiness Inspection: **{title}**",
        f"**Readiness Score**: **{score}%**\n",
    ]

    if missing_items:
        lines.append("**Missing Information:**")
        for item in missing_items:
            lines.append(f"- ❌ {item}")
        lines.append("")

    if weak_items:
        lines.append("**Weak Content:**")
        for item in weak_items:
            lines.append(f"- ⚠️ {item}")
        lines.append("")

    if recommendations:
        lines.append("**Improvement Recommendations:**")
        for rec in recommendations:
            lines.append(f"- 💡 {rec}")
        lines.append("")

    if not missing_items and not weak_items:
        lines.append("✨ All primary content fields (description, images, alt text, SEO, and tags) meet readiness standards!\n")

    lines.append(
        "**Which issues would you like me to improve?**\n"
        "You can tell me:\n"
        "- *'Improve image and description'*\n"
        "- *'Improve description'*\n"
        "- *'Suggest a better image'*\n"
        "- *'Improve SEO'*\n"
        "- *'Fix all issues'*"
    )

    return "\n".join(lines), missing_items, weak_items, recommendations


async def execute_planned_task(
    message: str,
    conversation_id: str,
    plan: dict,
    task_id: str,
    *,
    update_task_fn,
    audit_catalog_tool_fn,
    prioritize_description_products_fn,
    extract_product_limit_fn,
    inspect_product_tool_fn,
    get_suggestions_tool_fn,
    save_message_fn,
    create_shopify_facts_proposal_fn=None,
):
    try:

        task_type = plan["task_type"]

        # ----------------------------------------------
        # 5. Catalog audit and improvement workflow
        # ----------------------------------------------

        if task_type in {"audit_catalog", "improve_catalog"}:

            if (
                task_type == "improve_catalog"
                and isinstance(plan.get("resolved_products"), list)
                and plan["resolved_products"]
            ):
                candidates = [
                    {
                        "product_id": str(item["product_id"]),
                        "product_title": item.get("product_title") or "Selected product",
                        "priority": "merchant_selected",
                        "reason": "Resolved from the merchant's exact Shopify product name.",
                        "product": item.get("product"),
                    }
                    for item in plan["resolved_products"]
                    if isinstance(item, dict) and item.get("product_id")
                ]
                audit_results = []
                audit_summary = None
            elif (
                task_type == "improve_catalog"
                and plan.get("scope") == "specific_product"
                and plan.get("product_id")
            ):
                candidates = [{
                    "product_id": str(plan["product_id"]),
                    "product_title": plan.get("context_product_title") or "Selected product",
                    "priority": "selected",
                    "reason": "Selected from the current conversation context.",
                }]
                audit_results = []
                audit_summary = None
            elif (
                task_type == "audit_catalog"
                and plan.get("scope") == "specific_product"
                and plan.get("product_id")
            ):
                update_task_fn(task_id, "auditing")
                inspection = await inspect_product_tool_fn(
                    str(plan["product_id"])
                )
                readiness = (
                    inspection.get("readiness")
                    if isinstance(inspection, dict)
                    else inspection
                )
                audit_results = [readiness]
                candidates = []
                audit_summary = None
            else:
                reused_report = None
                if task_type == "improve_catalog" and conversation_id and not re.search(r"\b(re-?audit|fresh\s+audit|re-?scan)\b", message or "", re.IGNORECASE):
                    try:
                        from datetime import datetime, timedelta, timezone
                        from app.repositories.workflow_state import task_collection
                        cutoff = datetime.now(timezone.utc) - timedelta(minutes=30)
                        recent_audit = task_collection.find_one(
                            {
                                "conversation_id": str(conversation_id),
                                "result.task_type": "audit_catalog",
                                "status": "completed",
                            },
                            sort=[("updated_at", -1), ("_id", -1)],
                        )
                        if recent_audit:
                            ts = recent_audit.get("updated_at") or recent_audit.get("created_at")
                            if isinstance(ts, datetime):
                                cmp_ts = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
                                if cmp_ts >= cutoff:
                                    cached_results = (recent_audit.get("result") or {}).get("audit_results")
                                    if isinstance(cached_results, list) and cached_results:
                                        reused_report = {"results": cached_results}
                    except Exception:
                        reused_report = None

                if reused_report is not None:
                    report = reused_report
                else:
                    update_task_fn(task_id, "auditing")
                    report = await audit_catalog_tool_fn()
                audit_results = report.get("results", [])
                if task_type == "improve_catalog":
                    target_fields = plan.get("target_fields") or []
                    # Check if merchant message specifies an exact issue filter (e.g. missing descriptions vs weak descriptions)
                    from app.agent.catalog.issue_report import issue_filter_from_message
                    from app.agent.catalog.issue_analyzer import matches_issue_filter
                    explicit_issue_filter = issue_filter_from_message(message)

                    if explicit_issue_filter and explicit_issue_filter in {"missing_description", "weak_description", "description", "seo", "image", "images", "tags", "title"}:
                        filtered_audit = [p for p in audit_results if matches_issue_filter(p, explicit_issue_filter)]
                        if target_fields:
                            candidates = prioritize_products_for_target_fields(filtered_audit, target_fields)
                        else:
                            candidates = prioritize_description_products_fn(filtered_audit)
                    elif target_fields:
                        candidates = prioritize_products_for_target_fields(audit_results, target_fields)
                    else:
                        candidates = prioritize_description_products_fn(audit_results)
                else:
                    candidates = []

                has_explicit_limit = bool(re.search(r"\b(\d+)\s+products?\b", message, re.IGNORECASE))
                max_allowed = len(candidates) if (plan.get("scope") == "all_products" and not has_explicit_limit) else 50
                requested_limit = extract_product_limit_fn(
                    message,
                    default=len(candidates),
                    maximum=max(max_allowed, 1) if candidates else 50,
                )
                if task_type == "improve_catalog" and plan.get("scope") != "specific_product":
                    candidates = candidates[:requested_limit]
                    plan["product_limit"] = requested_limit
                full_catalog_summary = summarize_catalog_results(audit_results)
                audit_summary = {
                    **full_catalog_summary,
                    "target_fields": plan.get("target_fields") or [],
                    "matching_candidates_count": len(candidates),
                    "affected_products_count": len(candidates),
                }

            if task_type == "improve_catalog":

                if candidates and create_shopify_facts_proposal_fn:
                    imp_type = plan.get("improvement_type")
                    tgt_fields = plan.get("target_fields") or ["descriptionHtml"]

                    if (imp_type == "missing_information" or tgt_fields == ["missing_information"]) and candidates:
                        target_candidates = [candidates[0]] if plan.get("scope") == "specific_product" else candidates
                        missing_reports = []
                        from app.agent_guides.missing_info import classify_product_field_completeness
                        status_icons = {
                            "present": "✅ Present",
                            "missing": "❌ Missing",
                            "incomplete": "⚠️ Incomplete",
                            "conflicting": "🛑 Conflicting",
                        }
                        for candidate in target_candidates:
                            prod_id = candidate["product_id"]
                            inspection = await inspect_product_tool_fn(prod_id)
                            prod_details = inspection.get("product") if isinstance(inspection, dict) else (inspection or {})
                            if not prod_details or not isinstance(prod_details, dict):
                                prod_details = {"id": prod_id, "title": candidate.get("product_title")}
                            comp = classify_product_field_completeness(prod_details)
                            report_lines = [
                                f"### Missing Information Report: **{comp.get('product_title') or candidate.get('product_title')}**",
                                "",
                                "**Field Completeness Assessment:**",
                            ]
                            for field_name, f_data in comp.get("field_classifications", {}).items():
                                label = field_name.replace("_", " ").title()
                                st = f_data.get("status", "unknown")
                                st_display = status_icons.get(st, st)
                                val = f_data.get("value")
                                detail = f" — *{val[:60]}...*" if (val and len(str(val)) > 60) else (f" — *{val}*" if val else "")
                                if "count" in f_data:
                                    detail = f" ({f_data['count']} items)"
                                report_lines.append(f"- **{label}:** {st_display}{detail}")

                            if comp.get("unverified_facts_missing"):
                                report_lines.append("\n**Unverified Specification Gaps:**")
                                for gap in comp.get("unverified_facts_missing", []):
                                    report_lines.append(f"- ℹ️ {gap}")

                            if comp.get("conflict", {}).get("conflict"):
                                report_lines.append(f"\n**Critical Conflict:** 🛑 {comp['conflict']['reason']}")

                            report_lines.append(f"\n**Readiness Decision:** {comp.get('summary_reason')}")
                            missing_reports.append("\n".join(report_lines))

                        combined_report = "\n\n---\n\n".join(missing_reports)
                        task_msg = combined_report
                        task_status = "completed"
                        result = {
                            "task_type": "improve_catalog",
                            "improvement_type": "missing_information",
                            "target_fields": ["missing_information"],
                            "message": task_msg,
                            "description_candidates": candidates,
                            "current_candidate_index": 0,
                            "current_product_id": candidates[0]["product_id"] if candidates else None,
                            "current_product_title": candidates[0].get("product_title") if candidates else None,
                            "proposals": [],
                            "total_products_found": len(audit_results) if audit_results else len(candidates),
                            "total_selected": len(candidates),
                            "products_inspected": len(target_candidates),
                            "products_needing_improvement": len(candidates),
                            "proposals_prepared": 0,
                            "next_action": "none",
                            "shopify_updated": False,
                            "approval_required": False,
                            **({"audit_summary": audit_summary} if audit_summary else {}),
                        }
                        update_task_fn(task_id, task_status, result)
                        save_message_fn(task_id, "agent", task_msg, conversation_id=conversation_id, data=result)
                        return {
                            "task_id": task_id,
                            "conversation_id": conversation_id,
                            "status": task_status,
                            "plan": plan,
                            "result": result,
                        }

                    target_candidates = [candidates[0]] if plan.get("scope") == "specific_product" else candidates

                    # If this is a bulk catalog improvement task (multi-product), delegate batch processing through BulkJobService
                    if plan.get("scope") != "specific_product" and len(candidates) > 1:
                        from app.services.bulk_job_service import BulkJobService
                        from app.agent.task_manager import get_task
                        task_record = get_task(task_id) or {}
                        app_id = task_record.get("application_id")
                        store_domain = task_record.get("store")
                        if not app_id or not store_domain:
                            try:
                                from app.core.config import settings
                                from app.db.mongodb import database
                                app_collection = database["connected_applications"]
                                app_doc = app_collection.find_one({}) or {}
                                app_id = app_id or app_doc.get("application_id") or str(app_doc.get("_id", ""))
                                store_domain = store_domain or app_doc.get("shop_domain") or settings.SHOPIFY_STORE_DOMAIN
                            except Exception:
                                app_id = app_id or None
                                store_domain = store_domain or None

                        job = BulkJobService.create_or_resume_bulk_job(
                            task_id=task_id,
                            conversation_id=conversation_id,
                            store=store_domain,
                            application_id=app_id,
                            improvement_type=imp_type,
                            target_fields=tgt_fields,
                            candidates=candidates,
                            batch_size=10,
                        )

                        batch_res = await BulkJobService.process_next_batch(
                            job["job_id"],
                            create_proposal_fn=create_shopify_facts_proposal_fn,
                            message=message,
                        )

                        job = batch_res.get("job") or job
                        proposals_list = batch_res.get("batch_proposals", [])
                        inspected_count = job.get("current_index", len(proposals_list))
                        already_good_count = len(job.get("skipped_product_ids", []))
                        needing_info_count = len(job.get("needing_info_product_ids", []))
                        failed_count = len(job.get("failed_product_ids", []))
                        prepared_count = len(job.get("completed_product_ids", []))
                    else:
                        proposals_list = []
                        inspected_count = 0
                        already_good_count = 0
                        needing_info_count = 0
                        failed_count = 0

                        for candidate in target_candidates:
                            inspected_count += 1
                            try:
                                proposal_kwargs = {
                                    "task_id": task_id,
                                    "conversation_id": conversation_id,
                                    "improvement_type": imp_type,
                                    "target_fields": tgt_fields,
                                    "message": message,
                                }
                                if candidate.get("product"):
                                    proposal_kwargs["product_data"] = candidate["product"]
                                try:
                                    proposal = await create_shopify_facts_proposal_fn(
                                        candidate["product_id"],
                                        **proposal_kwargs,
                                    )
                                except TypeError:
                                    proposal_kwargs.pop("product_data", None)
                                    proposal = await create_shopify_facts_proposal_fn(
                                        candidate["product_id"],
                                        **proposal_kwargs,
                                    )
                                proposal_summary = {
                                    "proposal_id": proposal.get("proposal_id"),
                                    "product_id": proposal.get("product_id"),
                                    "product_handle": proposal.get("product_handle"),
                                    "product_title": proposal.get("product_title") or candidate.get("product_title"),
                                    "improvement_type": proposal.get("improvement_type") or imp_type,
                                    "target_fields": proposal.get("target_fields") or tgt_fields,
                                    "approval_status": proposal.get("approval_status"),
                                    "lifecycle_status": proposal.get(
                                        "lifecycle_status",
                                        proposal.get("approval_status"),
                                    ),
                                    "verification_status": proposal.get("verification_status", "pending"),
                                    "proposal_version": proposal.get("proposal_version", 1),
                                    "research_status": proposal.get("research_status", "not_requested"),
                                    "evidence_status": proposal.get("evidence_status", "shopify_data_only"),
                                    "current_values": proposal.get("current_values", {}),
                                    "proposed_updates": proposal.get("proposed_updates", {}),
                                    "before_and_after": proposal.get("before_and_after", {}),
                                    "field_assessments": proposal.get("field_assessments", []),
                                    "evidence": proposal.get("evidence", {}),
                                    "research": proposal.get("research", {}),
                                    "missing_information": proposal.get("missing_information", []),
                                    "explanations": proposal.get("explanations", []),
                                    "field_reasons": proposal.get("field_reasons", {}),
                                    "tag_details": proposal.get("tag_details", []),
                                    "research_timestamp": proposal.get("research_timestamp"),
                                    "research_sources": proposal.get("research_sources", []),
                                    "research_source_indicator": proposal.get("research_source_indicator"),
                                    "audit": proposal.get("audit", {}),
                                    "generation_prompt": proposal.get("generation_prompt") or proposal.get("prompt"),
                                    "prompt": proposal.get("prompt") or proposal.get("generation_prompt"),
                                    "negative_prompt": proposal.get("negative_prompt"),
                                    "alt_text": proposal.get("alt_text"),
                                    "image_status": proposal.get("image_status"),
                                    "prompt_status": proposal.get("prompt_status", "Prompt Generated"),
                                    "is_read_only": proposal.get("is_read_only", False),
                                    "shopify_admin_url": proposal.get("shopify_admin_url"),
                                    "image_analysis": proposal.get("image_analysis"),
                                }
                                if proposal.get("approval_status") == "pending" and proposal.get("proposed_updates"):
                                    proposals_list.append(proposal_summary)
                                elif proposal.get("improvement_type") == "image" or proposal.get("target_fields") == ["media"]:
                                    proposals_list.append(proposal_summary)
                                elif proposal.get("approval_status") == "needs_information":
                                    needing_info_count += 1
                                    proposals_list.append(proposal_summary)
                                elif proposal.get("approval_status") == "already_good" or proposal.get("is_already_good"):
                                    already_good_count += 1
                                    proposals_list.append(proposal_summary)
                                else:
                                    already_good_count += 1
                            except Exception:
                                failed_count += 1

                        is_image_bulk = imp_type == "image" or tgt_fields == ["media"]
                        if is_image_bulk:
                            prepared_count = sum(1 for p in proposals_list if p.get("generation_prompt") or p.get("prompt"))
                        else:
                            prepared_count = sum(1 for p in proposals_list if p.get("proposed_updates") and p.get("approval_status") == "pending")

                    if plan.get("scope") == "specific_product":
                        prod_title = (proposals_list[0].get('product_title') if proposals_list else candidates[0]['product_title'])
                        is_image_workflow = (imp_type in {"image", "image_and_description"} or tgt_fields == ["media"]) and any(
                            p.get("improvement_type") == "image" or p.get("target_fields") == ["media"] for p in proposals_list
                        )
                        if is_image_workflow:
                            task_msg = (
                                f"I generated an AI e-commerce image generation prompt for **{prod_title}** based on its verified Shopify details. "
                                "You can copy the prompt below to generate product photography using your preferred external AI image tool."
                            )
                            task_status = "completed"
                        elif prepared_count > 0:
                            task_msg = (
                                f"I reviewed {prod_title} and prepared a product improvement proposal. "
                                "Review the suggested changes below. "
                                "No Shopify changes have been made yet."
                            )
                            task_status = "awaiting_proposal_approval"
                        elif already_good_count > 0:
                            eval_note = ""
                            if proposals_list:
                                expl = proposals_list[0].get("explanations") or []
                                if expl:
                                    eval_note = f" {expl[0]}"
                            if imp_type == "tags":
                                tag_proposal = proposals_list[0] if proposals_list else {}
                                current_tags = (
                                    tag_proposal.get("current_values", {}).get("tags")
                                    or []
                                )
                                tag_details = tag_proposal.get("tag_details") or []
                                suggested_tags = [
                                    f"- **{item.get('tag')}** — {item.get('reason')}"
                                    for item in tag_details
                                    if isinstance(item, dict) and item.get("tag")
                                ]
                                research_sources = tag_proposal.get("research_sources") or []
                                source_urls = [
                                    source.get("url")
                                    for source in research_sources
                                    if isinstance(source, dict) and source.get("url")
                                ]
                                task_msg = (
                                    f"### Tag Analysis: **{prod_title}**\n\n"
                                    f"**Current Tags:** {', '.join(current_tags) if current_tags else 'None'}\n\n"
                                    "**Suggested Tags:**\n"
                                    + ("\n".join(suggested_tags) if suggested_tags else "- No additional high-relevance tags found.")
                                    + f"\n\n**Research source:** {', '.join(source_urls) if source_urls else 'No validated external source available.'}"
                                    + f"\n**Research timestamp:** {tag_proposal.get('research_timestamp') or 'unavailable'}\n\n"
                                    + eval_note.strip()
                                )
                            else:
                                task_msg = f"{prod_title} already meets quality standards.{eval_note}"
                            task_status = "completed"
                        else:
                            task_msg = (
                                f"I could not safely prepare a Shopify-data-only proposal for {prod_title}. "
                                + " ".join(proposals_list[0].get("missing_information", []) if proposals_list else [])
                            )
                            task_status = "awaiting_information"
                    else:
                        fields_desc = " and ".join(
                            "Description" if f in {"descriptionHtml", "description"} else "SEO" if f == "seo" else "Title" if f == "title" else "Tags" if f == "tags" else "Image" if f in {"media", "image"} else f
                            for f in tgt_fields
                        )
                        is_image_bulk = imp_type == "image" or tgt_fields == ["media"]
                        if is_image_bulk:
                            if failed_count == 0:
                                task_msg = (
                                    f"I inspected all {inspected_count} products with missing images and generated "
                                    f"{prepared_count} tailored e-commerce image prompts using verified Shopify details.\n\n"
                                    "Review and copy each prompt below to generate product photography using your preferred external tool."
                                )
                            else:
                                task_msg = (
                                    f"I inspected {inspected_count} products with missing images and generated "
                                    f"{prepared_count} image prompts. {failed_count} product(s) could not be processed.\n\n"
                                    "Review and copy the generated prompts below."
                                )
                            task_status = "completed"
                        else:
                            task_msg = (
                                f"I inspected {inspected_count} products for {fields_desc}. "
                                f"Prepared {prepared_count} improvement proposals using verified Shopify facts. "
                                f"{already_good_count} products already meet readiness standards, "
                                f"and {needing_info_count} products need additional product details.\n\n"
                            )
                            remaining_count = max(0, len(candidates) - inspected_count)
                            if prepared_count > 0:
                                if remaining_count > 0:
                                    task_msg += (
                                        f"Batch 1 prepared {prepared_count} improvement proposals ({remaining_count} remaining in job). "
                                        "Review and approve eligible proposals below, or reply 'Continue' to process the next batch. No Shopify changes have been made yet."
                                    )
                                else:
                                    task_msg += "Review and approve individual proposals below. No Shopify changes have been made yet."
                                task_status = "awaiting_proposal_approval"
                            elif needing_info_count > 0:
                                task_msg += "Please provide the missing product details so I can prepare accurate proposals."
                                task_status = "awaiting_information"
                            else:
                                task_msg += "All inspected products already meet high-quality commerce readiness standards."
                                task_status = "completed"

                    result = {
                        "task_type": "improve_catalog",
                        "improvement_type": imp_type,
                        "target_fields": tgt_fields,
                        "message": task_msg,
                        "job_id": job.get("job_id") if ("job" in locals() and isinstance(job, dict)) else None,
                        "description_candidates": candidates,
                        "current_candidate_index": 0,
                        "current_product_id": candidates[0]["product_id"] if candidates else None,
                        "current_product_title": candidates[0].get("product_title") if candidates else None,
                        "current_proposal_id": proposals_list[0].get("proposal_id") if (proposals_list and proposals_list[0].get("proposed_updates")) else None,
                        "proposals": proposals_list,
                        "total_products_found": len(audit_results) if audit_results else len(candidates),
                        "total_selected": len(candidates),
                        "products_inspected": inspected_count,
                        "products_with_missing_information": needing_info_count,
                        "products_needing_improvement": len(candidates),
                        "proposals_prepared": prepared_count,
                        "products_already_good": already_good_count,
                        "products_needing_information": needing_info_count,
                        "products_requiring_merchant_information": needing_info_count,
                        "products_failed": failed_count,
                        "remaining_products": max(0, len(candidates) - inspected_count),
                        "is_incomplete": inspected_count < len(candidates),
                        "next_action": "merchant_review_and_individual_proposal_approval" if prepared_count > 0 else "none",
                        "shopify_updated": False,
                        "approval_required": prepared_count > 0,
                        **({"audit_summary": audit_summary} if audit_summary else {}),
                    }
                    update_task_fn(task_id, task_status, result)
                    save_message_fn(task_id, "agent", task_msg, conversation_id=conversation_id, data=result)
                    return {
                        "task_id": task_id,
                        "conversation_id": conversation_id,
                        "status": task_status,
                        "plan": plan,
                        "result": result,
                    }

                scope = plan.get("scope")
                category_keyword = plan.get("category_keyword")
                unmatched = plan.get("unmatched_products") or []
                unmatched_notice = ""
                if unmatched:
                    unmatched_notice = f" (Note: no matching Shopify products found for {', '.join(repr(m) for m in unmatched)})."

                if not candidates:
                    msg = (
                        f"I checked your Shopify catalog{unmatched_notice} and found 0 matching products "
                        "needing that improvement. No proposals were needed and no Shopify changes were made."
                    )
                    no_cand_result = {
                        "task_type": "improve_catalog",
                        "message": msg,
                        "description_candidates": [],
                        "proposals": [],
                        "total_products_found": len(audit_results),
                        "total_selected": 0,
                        "products_needing_improvement": 0,
                        "proposals_prepared": 0,
                        "next_action": "none",
                        "approval_required": False,
                        "shopify_updated": False,
                    }
                    update_task_fn(task_id, "completed", no_cand_result)
                    save_message_fn(task_id, "agent", msg, conversation_id=conversation_id, data=no_cand_result)
                    return {
                        "task_id": task_id,
                        "conversation_id": conversation_id,
                        "status": "completed",
                        "plan": plan,
                        "result": no_cand_result,
                    }

                if scope == "specific_product":
                    msg = (
                        f"I selected {candidates[0].get('product_title') or 'the product'} "
                        "from our conversation. Would you like me to research it "
                        "and prepare one improvement proposal? No Shopify changes "
                        "will be made without separate approval."
                    )
                elif category_keyword:
                    msg = (
                        f"I found {len(candidates)} products matching '{category_keyword}' in your Shopify catalog.{unmatched_notice} "
                        "Would you like me to research these products and prepare improvement proposals? "
                        "I will handle one product at a time."
                    )
                elif scope == "selected_products":
                    msg = (
                        f"I identified {len(candidates)} selected products in your Shopify catalog.{unmatched_notice} "
                        "Would you like me to research these products and prepare improvement proposals? "
                        "I will handle one product at a time."
                    )
                else:
                    msg = (
                        f"I audited your catalog and found {len(candidates)} products "
                        f"needing improvement.{unmatched_notice} Would you like me to research "
                        "these products and prepare improvement proposals? "
                        "I will handle one product at a time."
                    )

                result = {
                    "task_type": "improve_catalog",
                    "message": msg,
                    **({"audit_summary": audit_summary} if audit_summary else {}),
                    "description_candidates": candidates,
                    "requested_limit": plan.get("product_limit", 1 if plan.get("scope") == "specific_product" else len(candidates)),
                    "next_action": "merchant_confirmation",
                    "approval_required": True,
                    "shopify_updated": False,
                }

                update_task_fn(
                    task_id,
                    "awaiting_research_permission",
                    result,
                )

            else:

                catalog_summary = summarize_catalog_results(audit_results)
                field_filters = plan.get("field_filters") or {}
                if field_filters:
                    audit_results = _apply_audit_filters(
                        audit_results,
                        field_filters,
                    )
                audit_summary = summarize_catalog_results(audit_results)
                result = {
                    "task_type": "audit_catalog",
                    "message": (
                        f"I found {len(audit_results)} of "
                        f"{catalog_summary['total_products']} products matching "
                        "the requested catalog filters."
                        if field_filters
                        else (
                            f"Product audit complete for "
                            f"{audit_results[0].get('title') or 'the selected product'}."
                            if plan.get("scope") == "specific_product"
                            and audit_results
                            else "Your Shopify catalog audit is complete."
                        )
                    ),
                    "audit_summary": audit_summary,
                    "audit_results": audit_results,
                    "catalog_summary": catalog_summary,
                    "field_filters": field_filters,
                    "shopify_updated": False,
                }

                update_task_fn(
                    task_id,
                    "completed",
                    result,
                )

        # ----------------------------------------------
        # 6. Inspect one product
        # ----------------------------------------------

        elif task_type == "inspect_product":

            product_id = plan.get("product_id")

            if not product_id:

                result = {
                    "message": (
                        "Please provide the Shopify product ID "
                        "you want me to inspect."
                    ),
                    "shopify_updated": False,
                }

                update_task_fn(
                    task_id,
                    "awaiting_information",
                    result,
                )

            else:

                update_task_fn(task_id, "inspecting")

                product_report = await inspect_product_tool_fn(
                    product_id
                )

                readiness = (
                    product_report.get("readiness")
                    if isinstance(product_report, dict)
                    else (product_report or {})
                )
                product_details = (
                    product_report.get("product")
                    if isinstance(product_report, dict)
                    else {}
                )
                prod_title = product_details.get("title") or readiness.get("title") or "Product"
                featured_img = product_details.get("featuredImage") or {}
                img_nodes = (product_details.get("images") or {}).get("nodes") or []
                first_img = img_nodes[0] if img_nodes and isinstance(img_nodes[0], dict) else {}
                media_nodes = (product_details.get("media") or {}).get("nodes") or []
                first_media_img = (
                    (media_nodes[0].get("image") or {})
                    if media_nodes and isinstance(media_nodes[0], dict)
                    else {}
                )
                image_url = (
                    featured_img.get("url")
                    or first_img.get("url")
                    or first_media_img.get("url")
                    or None
                )
                image_alt_text = (
                    featured_img.get("altText")
                    or first_img.get("altText")
                    or first_media_img.get("altText")
                    or ""
                ).strip()
                formatted_message, missing_items, weak_items, recommendations = _format_product_inspection_message(
                    product_details,
                    readiness,
                )
                is_price_inspection = (
                    plan.get("improvement_type") == "price"
                    or "price" in (plan.get("target_fields") or [])
                )
                if is_price_inspection:
                    from app.agent.recommender import build_verified_product_facts
                    from app.agent.researcher import research_product_pricing

                    facts = build_verified_product_facts(product_details or {"id": product_id, "title": prod_title})
                    pricing = await research_product_pricing(facts)
                    variants = (product_details.get("variants") or {}).get("nodes") or []
                    current_price = (variants[0].get("price") if variants and isinstance(variants[0], dict) else None) or "unavailable"
                    inspected_urls = [
                        s.get("url") for s in (pricing.get("sources") or [])
                        if isinstance(s, dict) and s.get("fetch_status") == "inspected" and s.get("url")
                    ]
                    sources_line = ", ".join(inspected_urls) if inspected_urls else "unavailable"
                    formatted_message = (
                        f"### Price Analysis: {prod_title}\n\n"
                        f"- **Current Price:** {current_price}\n"
                        f"- **Competitor Price Range:** {pricing.get('competitor_price_range', 'unavailable')}\n"
                        f"- **Suggested Price Range:** {pricing.get('suggested_price_range', 'unavailable')}\n"
                        f"- **Market Positioning:** {pricing.get('market_positioning', 'unavailable')}\n"
                        f"- **Research Sources:** {sources_line}\n"
                        f"- **Research Timestamp:** {pricing.get('research_timestamp', 'unavailable')}\n\n"
                        + (
                            "**Comparable Listings:**\n"
                            + "\n".join(
                                f"- {item.get('product') or 'Comparable product'} — {item.get('price') or 'Price unavailable'} ({item.get('url') or 'source unavailable'})"
                                for item in pricing.get("competitor_prices", [])
                                if isinstance(item, dict)
                            )
                            + "\n\n"
                            if pricing.get("competitor_prices")
                            else ""
                        )
                        + (
                            "**Pricing Opportunities:**\n"
                            + "\n".join(f"- {item}" for item in pricing.get("pricing_opportunities", []) if item)
                            + "\n\n"
                            if pricing.get("pricing_opportunities")
                            else ""
                        )
                        + f"{pricing.get('research_summary', '')}\n\n"
                        "*Note: Pricing insights are read-only; Shopify prices are never modified automatically.*"
                    )

                result = {
                    "task_type": "inspect_product",
                    "is_price_analysis": is_price_inspection,
                    "message": formatted_message,
                    "product_id": str(product_id),
                    "product_title": prod_title,
                    "current_product_id": str(product_id),
                    "current_product_title": prod_title,
                    "image_url": image_url,
                    "image_alt_text": image_alt_text,
                    "readiness_score": readiness.get("readiness_score", 0),
                    "issue_count": readiness.get("issue_count", 0),
                    "is_ready": readiness.get("is_ready", False),
                    "missing_items": missing_items,
                    "weak_items": weak_items,
                    "recommendations": recommendations,
                    "issues": readiness.get("issues", []),
                    "fields": readiness.get("fields", []),
                    "product": readiness,
                    "product_details": product_details,
                    "next_action": "merchant_select_improvements",
                    "shopify_updated": False,
                }

                update_task_fn(
                    task_id,
                    "completed",
                    result,
                )

        # ----------------------------------------------
        # 7. Product-specific read-only suggestions
        # ----------------------------------------------

        elif task_type == "product_suggestions":

            product_id = plan.get("product_id")

            if not product_id:

                result = {
                    "message": "Please provide a Shopify product ID.",
                    "shopify_updated": False,
                }

                update_task_fn(
                    task_id,
                    "awaiting_information",
                    result,
                )

            else:

                update_task_fn(task_id, "analyzing")

                suggestions_report = await get_suggestions_tool_fn(
                    str(product_id)
                )

                result = {
                    "task_type": "product_suggestions",
                    "message": (
                        "Product improvement suggestions are ready."
                    ),
                    "product": suggestions_report,
                    "shopify_updated": False,
                    "approval_required": False,
                }

                update_task_fn(
                    task_id,
                    "completed",
                    result,
                )

        elif task_type == "compare_products":
            selected_products = plan.get("resolved_products") or []
            if len(selected_products) < 2:
                result = {
                    "message": (
                        "Please name at least two Shopify products to compare. "
                        "No product was selected automatically."
                    ),
                    "shopify_updated": False,
                }
                update_task_fn(task_id, "awaiting_information", result)
            else:
                comparisons = []
                for selected in selected_products:
                    inspection = await inspect_product_tool_fn(
                        str(selected["product_id"])
                    )
                    comparisons.append({
                        "product_id": str(selected["product_id"]),
                        "product_title": selected.get("product_title"),
                        "product_details": (
                            inspection.get("product")
                            if isinstance(inspection, dict)
                            else None
                        ),
                        "readiness": (
                            inspection.get("readiness")
                            if isinstance(inspection, dict)
                            else inspection
                        ),
                    })
                result = {
                    "task_type": "compare_products",
                    "message": (
                        f"Compared {len(comparisons)} Shopify products using "
                        "their current product details and readiness assessments."
                    ),
                    "products": comparisons,
                    "shopify_updated": False,
                }
                update_task_fn(task_id, "completed", result)

        # ----------------------------------------------
        # 8. General question
        # ----------------------------------------------

        elif task_type == "general_question":

            result = {
                "message": plan.get("merchant_response")
                or (
                    "I am your Shopify Commerce Readiness Agent. "
                    "I can audit products, identify description "
                    "problems, research product information and "
                    "prepare changes for your approval."
                ),
                "shopify_updated": False,
            }

            update_task_fn(
                task_id,
                "completed",
                result,
            )

        # ----------------------------------------------
        # 9. Unsupported instruction
        # ----------------------------------------------

        else:

            result = {
                "message": (
                    "I cannot perform this task yet. Please give me "
                    "a Shopify catalog or product improvement instruction."
                ),
                "shopify_updated": False,
            }

            update_task_fn(
                task_id,
                "unsupported",
                result,
            )

        # ----------------------------------------------
        # 10. Save and return response
        # ----------------------------------------------

        save_message_fn(
            task_id,
            "agent",
            result["message"],
            conversation_id=conversation_id,
            data=result,
        )

        if task_type == "improve_catalog":
            response_status = "awaiting_research_permission"

        elif (
            task_type == "inspect_product"
            and not plan.get("product_id")
        ):
            response_status = "awaiting_information"

        elif task_type == "unsupported":
            response_status = "unsupported"

        else:
            response_status = "completed"

        return {
            "task_id": task_id,
            "conversation_id": conversation_id,
            "status": response_status,
            "plan": plan,
            "result": result,
        }

    except Exception as exc:

        update_task_fn(
            task_id,
            "failed",
            {"error": str(exc)},
        )

        raise
