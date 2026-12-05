
"""Shared catalog summary calculations."""

import re


def summarize_catalog_results(audit_results: list[dict]) -> dict:
    rows = (
        audit_results
        if isinstance(audit_results, list)
        else []
    )

    total_products = len(rows)

    products_with_issues = 0
    total_issues = 0

    products_with_description_issues = 0
    missing_description_count = 0
    weak_description_count = 0

    products_with_image_issues = 0
    missing_images_count = 0
    image_alt_issues_count = 0

    missing_tags_count = 0
    missing_seo_count = 0
    total_readiness_score = 0.0

    for product in rows:
        if not isinstance(product, dict):
            continue

        issues = product.get("issues") or []
        if not isinstance(issues, list):
            issues = []

        fields = product.get("fields") or []
        if not isinstance(fields, list):
            fields = []

        fields_by_name = {
            str(f.get("field", "")).casefold(): f
            for f in fields
            if isinstance(f, dict)
        }

        reported_count = product.get("issue_count")
        if isinstance(reported_count, int) and reported_count >= 0:
            issue_count = max(reported_count, len(issues))
        else:
            issue_count = len(issues)

        has_issues = (
            issue_count > 0
            or bool(issues)
            or product.get("is_ready") is False
        )

        if has_issues:
            products_with_issues += 1

        total_issues += issue_count

        # Readiness score
        prod_score = product.get("readiness_score")
        if isinstance(prod_score, (int, float)):
            total_readiness_score += float(prod_score)
        else:
            total_fields = max(len(fields), 1)
            calculated_score = max(0.0, min(100.0, round((total_fields - len(issues)) * 100.0 / total_fields, 1)))
            total_readiness_score += calculated_score

        # 1. Description analysis: distinguish missing vs weak description
        has_desc = product.get("has_description")
        desc_status = product.get("description_status")

        if has_desc is False or desc_status == "missing":
            products_with_description_issues += 1
            missing_description_count += 1
        elif desc_status == "weak":
            products_with_description_issues += 1
            weak_description_count += 1
        else:
            desc_field = fields_by_name.get("description") or fields_by_name.get("descriptionhtml")
            has_desc_issue = False

            if desc_field and str(desc_field.get("status", "")).casefold() == "issue":
                has_desc_issue = True
            elif any(
                isinstance(issue, dict)
                and str(issue.get("field", "")).casefold() in {"description", "descriptionhtml"}
                for issue in issues
            ):
                has_desc_issue = True

            if has_desc_issue:
                products_with_description_issues += 1
                raw_val = desc_field.get("value") if desc_field else {}
                if isinstance(raw_val, dict):
                    text = str(raw_val.get("text", "") or "")
                else:
                    text = str(raw_val or "")
                cleaned = re.sub(r"<[^>]*>", " ", text).strip()
                if not cleaned:
                    missing_description_count += 1
                else:
                    weak_description_count += 1

        # 2. Image analysis: distinguish missing image vs missing alt text
        has_img = product.get("has_images")
        img_field = fields_by_name.get("images") or fields_by_name.get("image")

        if has_img is False or product.get("images_missing") is True:
            products_with_image_issues += 1
            missing_images_count += 1
        else:
            has_img_issue = False

            if img_field and str(img_field.get("status", "")).casefold() == "issue":
                has_img_issue = True
            elif any(
                isinstance(issue, dict)
                and str(issue.get("field", "")).casefold() in {"images", "image"}
                for issue in issues
            ):
                has_img_issue = True

            if has_img_issue:
                products_with_image_issues += 1
                raw_val = img_field.get("value") if img_field else {}
                img_count = None
                if isinstance(raw_val, dict):
                    img_count = raw_val.get("image_count")
                if img_count == 0 or (img_field and "no images" in str(img_field.get("issue", "")).lower()):
                    missing_images_count += 1
                else:
                    image_alt_issues_count += 1

        # 3. Tags analysis
        tag_field = fields_by_name.get("tags") or fields_by_name.get("tag")
        if (
            (tag_field and str(tag_field.get("status", "")).casefold() == "issue")
            or any(
                isinstance(issue, dict)
                and str(issue.get("field", "")).casefold() in {"tags", "tag"}
                for issue in issues
            )
        ):
            missing_tags_count += 1

        # 4. SEO analysis
        seo_field = (
            fields_by_name.get("seo")
            or fields_by_name.get("seo_title")
            or fields_by_name.get("seo_description")
        )
        if (
            (seo_field and str(seo_field.get("status", "")).casefold() == "issue")
            or any(
                isinstance(issue, dict)
                and "seo" in str(issue.get("field", "")).casefold()
                for issue in issues
            )
        ):
            missing_seo_count += 1

    ready_count = max(total_products - products_with_issues, 0)
    avg_score = round(total_readiness_score / max(total_products, 1), 1) if total_products > 0 else 0.0

    return {
        "total_products": total_products,
        "total_scanned": total_products,
        "total_count": total_products,
        "ready_products": ready_count,
        "ready_products_count": ready_count,
        "ready_count": ready_count,
        "products_with_issues": products_with_issues,
        "needing_attention_count": products_with_issues,
        "needs_work": products_with_issues,
        "needs_work_count": products_with_issues,
        "total_issues": total_issues,
        "average_readiness_score": avg_score,
        "readiness_score": avg_score,
        "average_score": avg_score,
        # Description metrics
        "products_with_description_issues": products_with_description_issues,
        "description_issues_count": products_with_description_issues,
        "missing_descriptions": missing_description_count,
        "missing_description_count": missing_description_count,
        "weak_description_count": weak_description_count,
        # Image metrics
        "products_with_image_issues": products_with_image_issues,
        "image_issues_count": products_with_image_issues,
        "missing_images": products_with_image_issues,
        "missing_images_count": missing_images_count,
        "image_alt_issues_count": image_alt_issues_count,
        # Secondary metadata metrics
        "missing_tags_count": missing_tags_count,
        "missing_seo_count": missing_seo_count,
        "missing_seo": missing_seo_count,
    }
