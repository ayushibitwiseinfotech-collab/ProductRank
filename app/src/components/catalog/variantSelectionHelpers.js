/**
 * Pure helpers for Variant Management product list filtering, pagination, and Select All state.
 */

export const VARIANT_PAGE_SIZE = 25;

export function isVariantProductEligible(item) {
  if (!item || !item.product_id) return false;
  return Boolean(item.recommended_variants?.length) && item.shopify_status !== "verified";
}

export function filterVariantProducts(items, { status = "all", query = "" } = {}) {
  const list = Array.isArray(items) ? items : [];
  const q = String(query || "").trim().toLowerCase();

  return list.filter((it) => {
    const existingCount = it.existing_variant_count ?? (it.existing_variants || []).length;
    const recCount = it.opportunity_count ?? (it.recommended_variants || []).length;
    const shopStatus = it.shopify_status;

    if (status === "has_variants") {
      if (existingCount <= 0) return false;
    } else if (status === "single_variant") {
      if (existingCount !== 1) return false;
    } else if (status === "no_opportunities") {
      if (recCount > 0) return false;
    } else if (status === "needs_review") {
      if (recCount > 0 || it.eligibility_status !== "needs_review") return false;
    } else if (status === "eligible" || status === "recommendations_available") {
      if (recCount === 0) return false;
    } else if (status === "created") {
      if (shopStatus !== "applied" && shopStatus !== "verified" && shopStatus !== "verification_pending") {
        return false;
      }
    } else if (status === "verified" || status === "verification_pending" || status === "failed") {
      if (shopStatus !== status) return false;
    } else if (status !== "all") {
      if (it.recommendation_status !== status) return false;
    }

    if (!q) return true;
    const haystack = [
      it.product_title,
      it.product_type,
      ...(it.existing_variants || []).map((ev) => `${ev.title || ""} ${ev.sku || ""}`),
    ]
      .filter(Boolean)
      .join(" ")
      .toLowerCase();
    return haystack.includes(q);
  });
}

export function getVariantProductHeaderCheckboxState(visibleItems, selectedMap, { eligibleOnly = false } = {}) {
  const pool = eligibleOnly
    ? (visibleItems || []).filter(isVariantProductEligible)
    : (visibleItems || []).filter((it) => Boolean(it?.product_id));
  if (pool.length === 0) {
    return { eligibleCount: 0, selectedCount: 0, checked: false };
  }
  let selectedCount = 0;
  for (const it of pool) {
    if (selectedMap?.[it.product_id]) selectedCount += 1;
  }
  if (selectedCount === 0) {
    return { eligibleCount: pool.length, selectedCount: 0, checked: false };
  }
  if (selectedCount === pool.length) {
    return { eligibleCount: pool.length, selectedCount, checked: true };
  }
  return { eligibleCount: pool.length, selectedCount, checked: "indeterminate" };
}

export function toggleSelectAllVariantProducts(visibleItems, selectedMap, { eligibleOnly = false } = {}) {
  const pool = eligibleOnly
    ? (visibleItems || []).filter(isVariantProductEligible)
    : (visibleItems || []).filter((it) => Boolean(it?.product_id));
  const { checked } = getVariantProductHeaderCheckboxState(pool, selectedMap, { eligibleOnly });
  const next = { ...(selectedMap || {}) };
  const shouldSelect = checked !== true;
  for (const it of pool) {
    if (shouldSelect) {
      next[it.product_id] = true;
    } else {
      delete next[it.product_id];
    }
  }
  return next;
}
