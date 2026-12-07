"""ProductRank AI FinOps Intelligence Engine.

Computes read-only, evidence-based billing intelligence from authoritative
backend credit, subscription, and AI usage records:
- AI Credit Efficiency Score
- AI Credit Forecast
- Credit Waste Detector
- Billing Health Monitor
- AI Plan Fit Advisor
- Credit Consumption Simulator
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any


DOCUMENTED_OPERATION_ESTIMATES: dict[str, dict[str, Any]] = {
    "optimize_products": {
        "label": "Optimize Products",
        "unit": "product",
        "credits_per_unit": 12,
        "feature_key": "Product Optimization",
    },
    "generate_images": {
        "label": "Generate Product Images",
        "unit": "image",
        "credits_per_unit": 25,
        "feature_key": "Image Generation",
    },
    "optimize_collections": {
        "label": "Optimize Collections",
        "unit": "collection",
        "credits_per_unit": 15,
        "feature_key": "Collection Optimization",
    },
    "catalog_audit": {
        "label": "Full Catalog Audit",
        "unit": "audit",
        "credits_per_unit": 40,
        "feature_key": "Catalog Audit",
    },
}


def _parse_iso_dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def compute_finops_intelligence(
    *,
    summary: dict[str, Any],
    records: list[dict[str, Any]],
    by_feature: list[dict[str, Any]],
    total_requests: int,
    successful_requests: int,
    failed_requests: int,
    usage_unavailable_count: int,
    successful_without_usage_count: int = 0,
    failed_without_usage_count: int = 0,
    failed_credits_charged: int = 0,
) -> dict[str, Any]:
    """Compute FinOps intelligence from real backend billing and usage data."""
    plan = summary.get("plan") or {}
    credits = summary.get("credits") or {}
    byok = summary.get("byok") or {}

    allowance = int(credits.get("allowance") or credits.get("monthly_allowance") or 0)
    remaining = int(credits.get("remaining") if credits.get("remaining") is not None else (credits.get("credits_remaining") or 0))
    used = int(credits.get("consumed") if credits.get("consumed") is not None else (credits.get("credits_used") or 0))
    utilization_pct = int(credits.get("usage_percent") or 0)

    # 1. AI Credit Efficiency Score
    if total_requests == 0:
        efficiency = {
            "score": None,
            "grade": "Unavailable",
            "insufficient_data": True,
            "explanation": "No AI requests recorded in this period yet.",
            "factors": [],
        }
    else:
        success_rate = successful_requests / total_requests
        score = round(success_rate * 100)
        grade = (
            "Excellent"
            if score >= 90
            else "Good"
            if score >= 75
            else "Needs Attention"
            if score >= 50
            else "Poor"
        )
        efficiency = {
            "score": score,
            "grade": grade,
            "insufficient_data": False,
            "explanation": (
                f"{successful_requests} of {total_requests} requests succeeded "
                f"({round(success_rate * 100, 1)}% success rate)."
            ),
            "factors": [
                {
                    "label": "Request Success Rate",
                    "value": f"{round(success_rate * 100, 1)}%",
                    "impact": "positive" if success_rate >= 0.8 else "negative",
                },
                {
                    "label": "Failed Requests",
                    "value": str(failed_requests),
                    "impact": "negative" if failed_requests > 0 else "positive",
                },
            ],
        }

    # 2. AI Credit Forecast
    now = datetime.now(timezone.utc)
    period_start = _parse_iso_dt(credits.get("billing_period_start"))
    next_reset = _parse_iso_dt(credits.get("next_reset_at"))
    days_elapsed = max(0.0, (now - period_start).total_seconds() / 86400.0) if period_start else 0.0
    days_remaining = max(0.0, (next_reset - now).total_seconds() / 86400.0) if next_reset else 30.0

    if total_requests == 0 or days_elapsed < 0.25:
        forecast = {
            "insufficient_data": True,
            "avg_daily_usage": None,
            "predicted_end_of_cycle_usage": None,
            "predicted_remaining_credits": remaining,
            "exhaustion_date": None,
            "trend": "insufficient_data",
            "methodology": "Requires at least 6 hours of billing period activity and recorded requests.",
        }
    else:
        effective_days = max(1.0, days_elapsed)
        avg_daily = round(used / effective_days, 2)
        predicted_additional = round(avg_daily * days_remaining)
        predicted_total = used + predicted_additional
        predicted_rem = max(0, allowance - predicted_total)
        exhaustion_date = None
        if avg_daily > 0 and remaining > 0 and predicted_total > allowance:
            days_to_exhaust = remaining / avg_daily
            exhaustion_date = (now + timedelta(days=days_to_exhaust)).isoformat()

        forecast = {
            "insufficient_data": False,
            "avg_daily_usage": avg_daily,
            "predicted_end_of_cycle_usage": predicted_total,
            "predicted_remaining_credits": predicted_rem,
            "exhaustion_date": exhaustion_date,
            "trend": "increasing" if predicted_total > allowance else "stable",
            "methodology": (
                f"Based on {used:,} credits used over {round(effective_days, 1)} days "
                f"({avg_daily} credits/day) projected across {round(days_remaining, 1)} remaining days."
            ),
        }

    # 3. Credit Waste Detector
    waste_alerts: list[dict[str, Any]] = []
    if failed_requests >= 3:
        failure_ratio = round((failed_requests / max(1, total_requests)) * 100, 1)
        waste_alerts.append({
            "id": "high_failure_rate",
            "severity": "warning" if failure_ratio < 40 else "critical",
            "title": f"{failed_requests} failed AI requests ({failure_ratio}%)",
            "description": (
                "Repeated failed requests indicate provider rate limits, invalid inputs, "
                "or configuration issues. Failed requests do not consume credits unless "
                "explicitly documented."
            ),
            "suggestion": (
                "Review the existing backend AI request logs and provider error details to identify the failure causes. "
                "Failed requests must not consume credits unless a documented charge occurred."
            ),
        })

    for feat in by_feature:
        if feat.get("failed_requests", 0) >= 3:
            waste_alerts.append({
                "id": f"feature_failures_{feat.get('feature')}",
                "severity": "warning",
                "title": f"Repeated failures in {feat.get('feature')}",
                "description": f"{feat.get('failed_requests')} of {feat.get('requests')} requests failed.",
                "suggestion": "Review inputs or provider health before retrying.",
            })

    # 4. Billing Health Monitor
    health_checks: list[dict[str, Any]] = []
    balance_ok = remaining >= 0 and (used + remaining == allowance or allowance == 0) and failed_credits_charged == 0
    health_checks.append({
        "id": "credit_balance_integrity",
        "status": "healthy" if balance_ok else "needs_attention",
        "label": "Credit Balance Integrity",
        "detail": (
            f"Ledger reconciles: {allowance:,} - {used:,} = {remaining:,} credits remaining. Failed requests charged {failed_credits_charged} credits."
            if balance_ok
            else f"Credit balance check: {allowance:,} - {used:,} = {remaining:,} (failed requests charged: {failed_credits_charged})."
        ),
    })

    if successful_without_usage_count > 0:
        health_checks.append({
            "id": "provider_metadata",
            "status": "needs_attention",
            "label": "Provider Token Metadata",
            "detail": (
                f"{successful_without_usage_count} successful request(s) did not return provider token metadata"
                + (f" ({failed_without_usage_count} failed request(s) also had no token metadata)." if failed_without_usage_count > 0 else ".")
            ),
        })
    elif failed_without_usage_count > 0:
        health_checks.append({
            "id": "provider_metadata",
            "status": "healthy",
            "label": "Provider Token Metadata",
            "detail": (
                f"All {successful_requests} successful request(s) returned provider token metadata. "
                f"{failed_without_usage_count} failed request(s) did not generate token metadata."
            ),
        })
    else:
        health_checks.append({
            "id": "provider_metadata",
            "status": "healthy",
            "label": "Provider Token Metadata",
            "detail": "All recorded requests include provider token metadata.",
        })

    if total_requests >= 5 and failed_requests > successful_requests:
        health_checks.append({
            "id": "failure_spike",
            "status": "action_required",
            "label": "Request Failure Spike",
            "detail": f"{failed_requests} failed vs {successful_requests} successful requests.",
        })

    overall_health = "healthy"
    if any(c["status"] == "action_required" for c in health_checks):
        overall_health = "action_required"
    elif any(c["status"] == "needs_attention" for c in health_checks):
        overall_health = "needs_attention"

    health_monitor = {
        "status": overall_health,
        "checks": health_checks,
    }

    # 5. AI Plan Fit Advisor
    current_plan_id = str(plan.get("id") or "free").lower()
    predicted_usage = forecast.get("predicted_end_of_cycle_usage")
    estimated_need = predicted_usage if isinstance(predicted_usage, int) else used

    if estimated_need <= 200 and not byok.get("configured"):
        recommended_plan = "free"
        reason = "Your current and projected usage fits within the Free plan (200 credits/month)."
    elif estimated_need <= 10000 and not byok.get("configured"):
        recommended_plan = "starter"
        reason = "Starter (10,000 credits/month) covers your projected monthly usage."
    elif estimated_need <= 18000 and not byok.get("configured"):
        recommended_plan = "growth"
        reason = "Growth (18,000 credits/month) provides comfortable headroom for your catalog volume."
    else:
        recommended_plan = "pro"
        reason = "Pro (30,000 credits/month + Gemini BYOK) is recommended for high-volume or BYOK workflows."

    plan_advisor = {
        "current_plan_id": current_plan_id,
        "recommended_plan_id": recommended_plan,
        "is_current_optimal": current_plan_id == recommended_plan,
        "estimated_monthly_credit_need": estimated_need,
        "current_utilization_percent": utilization_pct,
        "reason": reason,
        "is_estimate": True,
    }

    return {
        "efficiency": efficiency,
        "forecast": forecast,
        "waste_alerts": waste_alerts,
        "health_monitor": health_monitor,
        "plan_advisor": plan_advisor,
        "simulator_defaults": DOCUMENTED_OPERATION_ESTIMATES,
    }
