/**
 * Pure helpers for SKU and Weight Management formatting, product grouping,
 * filtering, pagination, and header select-all state.
 */

export const SKU_PAGE_SIZE = 25;

export function formatProductDisplayLabel(productTitle, variantTitle) {
  const p = String(productTitle || "Product")
    .replace(/\s*\(\s*default title\s*\)\s*/gi, " ")
    .trim();
  const v = String(variantTitle || "")
    .replace(/\s*\(\s*default title\s*\)\s*/gi, "")
    .trim();
  if (!v || v.toLowerCase() === "default title") {
    return p || "Product";
  }
  return `${p} — ${v}`;
}

export function isSkuItemEligible(item) {
  if (!item || !item.variant_id) return false;
  if (
    item.verification_status === "verified" ||
    item.verification_status === "verification_pending" ||
    item.verification_status === "valid_unmodified" ||
    item.approval_status === "rejected"
  ) {
    return false;
  }
  return item.approval_status === "pending";
}

export function buildSkuProductGroups(job) {
  if (!job) return [];
  if (Array.isArray(job.product_groups) && job.product_groups.length > 0) {
    return job.product_groups;
  }
  const source =
    Array.isArray(job.all_variants) && job.all_variants.length > 0
      ? job.all_variants
      : job.items || [];
  const byPid = new Map();
  for (const v of source) {
    const pid = String(v.product_id || "");
    if (!byPid.has(pid)) {
      byPid.set(pid, {
        product_id: pid,
        product_title: String(v.product_title || "Product"),
        variants: [],
        variant_count: 0,
        issue_count: 0,
        total_inventory: 0,
        has_inventory: false,
        sku_status: "valid",
      });
    }
    const g = byPid.get(pid);
    g.variants.push(v);
    g.variant_count += 1;
    if (typeof v.inventory_quantity === "number") {
      g.total_inventory += v.inventory_quantity;
      g.has_inventory = true;
    }
    if (v.issue_type && v.verification_status !== "verified") {
      g.issue_count += 1;
    }
  }
  for (const g of byPid.values()) {
    const vs = g.variants;
    if (vs.some((v) => v.verification_status === "verification_pending")) {
      g.sku_status = "verification_pending";
    } else if (vs.some((v) => v.verification_status === "failed" || v.verification_status === "verification_required")) {
      g.sku_status = "failed";
    } else if (vs.some((v) => v.issue_type === "invalid" && v.verification_status !== "verified")) {
      g.sku_status = "invalid";
    } else if (vs.some((v) => (v.issue_type === "duplicate" || v.duplicate_group) && v.verification_status !== "verified")) {
      g.sku_status = "duplicate";
    } else if (vs.some((v) => v.issue_type === "missing" && v.verification_status !== "verified")) {
      g.sku_status = "missing";
    } else if (vs.some((v) => v.verification_status === "verified")) {
      g.sku_status = "verified";
    } else {
      g.sku_status = "valid";
    }
  }
  return Array.from(byPid.values());
}

export function filterSkuProductGroups(groups, { filter = "all_products", query = "" } = {}) {
  const list = Array.isArray(groups) ? groups : [];
  const q = String(query || "").trim().toLowerCase();

  return list.filter((g) => {
    const vs = g.variants || [];
    if (filter === "missing") {
      if (!vs.some((v) => v.issue_type === "missing" && v.verification_status !== "verified")) return false;
    } else if (filter === "duplicate") {
      if (!vs.some((v) => (v.issue_type === "duplicate" || v.duplicate_group) && v.verification_status !== "verified")) return false;
    } else if (filter === "invalid") {
      if (!vs.some((v) => v.issue_type === "invalid" && v.verification_status !== "verified")) return false;
    } else if (filter === "valid") {
      if (!vs.every((v) => !v.issue_type && v.verification_status === "valid_unmodified")) return false;
    } else if (filter === "verified") {
      if (!vs.some((v) => v.verification_status === "verified")) return false;
    } else if (filter === "verification_pending") {
      if (!vs.some((v) => v.verification_status === "verification_pending")) return false;
    } else if (filter === "failed") {
      if (!vs.some((v) => v.verification_status === "failed" || v.verification_status === "verification_required")) return false;
    }

    if (!q) return true;
    const haystack = [
      g.product_title,
      ...vs.map((v) => `${v.variant_title || ""} ${v.before_sku || ""} ${v.after_sku || ""} ${v.barcode || ""}`),
    ]
      .filter(Boolean)
      .join(" ")
      .toLowerCase();
    return haystack.includes(q);
  });
}

export function filterSkuItems(jobOrItems, { filter = "all_variants", query = "" } = {}) {
  const sourceList = Array.isArray(jobOrItems)
    ? jobOrItems
    : Array.isArray(jobOrItems?.all_variants) && jobOrItems.all_variants.length > 0
      ? jobOrItems.all_variants
      : jobOrItems?.items || [];

  const q = String(query || "").trim().toLowerCase();

  return sourceList.filter((it) => {
    const isVerified = it.verification_status === "verified";
    if (filter === "all_variants") {
      // keep all
    } else if (filter === "verified") {
      if (!isVerified) return false;
    } else if (filter === "valid") {
      if (it.verification_status !== "valid_unmodified" || it.issue_type) return false;
    } else if (filter === "all" || filter === "all_issues") {
      if (isVerified || !it.issue_type) return false;
    } else if (filter === "duplicate") {
      if (isVerified || (it.issue_type !== "duplicate" && !it.duplicate_group)) return false;
    } else if (filter === "verification_pending" || filter === "failed") {
      if (it.verification_status !== filter) return false;
    } else {
      if (isVerified || it.issue_type !== filter) return false;
    }

    if (!q) return true;
    const haystack = [
      it.product_title,
      it.variant_title,
      it.before_sku,
      it.after_sku,
      it.barcode,
      it.issue_type,
    ]
      .filter(Boolean)
      .join(" ")
      .toLowerCase();
    return haystack.includes(q);
  });
}

export function filterWeightItems(jobOrItems, { filter = "all_variants", query = "" } = {}) {
  const sourceList = Array.isArray(jobOrItems)
    ? jobOrItems
    : Array.isArray(jobOrItems?.all_variants) && jobOrItems.all_variants.length > 0
      ? jobOrItems.all_variants
      : jobOrItems?.items || [];

  const q = String(query || "").trim().toLowerCase();

  return sourceList.filter((it) => {
    const isVerified = it.verification_status === "verified";
    if (filter === "all_variants") {
      // Display all scanned variants
    } else if (filter === "verified") {
      if (!isVerified) return false;
    } else if (filter === "remaining") {
      if (isVerified || it.issue_type === "zero") return false;
    } else {
      if (isVerified) return false;
      if (it.issue_type !== filter) return false;
    }

    if (!q) return true;
    const haystack = [
      it.product_title,
      it.variant_title,
      it.sku,
      it.issue_type,
    ]
      .filter(Boolean)
      .join(" ")
      .toLowerCase();
    return haystack.includes(q);
  });
}

export function buildWeightProductGroups(jobOrItems) {
  if (!jobOrItems) return [];
  if (!Array.isArray(jobOrItems) && Array.isArray(jobOrItems.product_groups) && jobOrItems.product_groups.length > 0) {
    const seen = new Set();
    const out = [];
    for (const g of jobOrItems.product_groups) {
      const pid = String(g?.product_id || "");
      if (!pid || seen.has(pid)) continue;
      seen.add(pid);
      out.push(g);
    }
    return out;
  }
  const sourceList = Array.isArray(jobOrItems)
    ? jobOrItems
    : (jobOrItems.all_variants && jobOrItems.all_variants.length > 0 ? jobOrItems.all_variants : jobOrItems.items || []);

  const grouped = new Map();
  for (const it of sourceList) {
    const pid = String(it?.product_id || it?.item_id || "");
    if (!pid) continue;
    if (!grouped.has(pid)) {
      grouped.set(pid, {
        product_id: pid,
        product_title: formatProductDisplayLabel(it.product_title),
        product_image_url: it.product_image_url || "",
        variants: [],
        variant_ids: [],
        issue_variant_ids: [],
      });
    }
    const g = grouped.get(pid);
    if (!g.product_image_url && it.product_image_url) {
      g.product_image_url = it.product_image_url;
    }
    g.variants.push(it);
    if (it.variant_id) {
      g.variant_ids.push(it.variant_id);
      if (it.issue_type && it.issue_type !== "valid" && it.verification_status !== "verified") {
        g.issue_variant_ids.push(it.variant_id);
      }
    }
  }

  const out = [];
  for (const g of grouped.values()) {
    const vs = g.variants;
    if (vs.some((v) => v.issue_type === "zero" && v.verification_status !== "verified")) {
      g.weight_status = "zero";
    } else if (vs.some((v) => v.issue_type === "negative" && v.verification_status !== "verified")) {
      g.weight_status = "negative";
    } else if (vs.some((v) => v.issue_type === "invalid" && v.verification_status !== "verified")) {
      g.weight_status = "invalid";
    } else if (vs.some((v) => v.issue_type === "missing" && v.verification_status !== "verified")) {
      g.weight_status = "missing";
    } else if (vs.some((v) => v.verification_status === "verified")) {
      g.weight_status = "verified";
    } else {
      g.weight_status = "valid";
    }
    const rep = vs.find((v) => v.issue_type === g.weight_status && v.verification_status !== "verified") || vs[0] || {};
    g.before_weight = rep.before_weight || null;
    g.after_weight = rep.after_weight || null;
    g.approval_status = vs.some((v) => v.approval_status === "pending") ? "pending" : (rep.approval_status || "not_needed");
    g.verification_status = g.weight_status === "verified" ? "verified" : (rep.verification_status || "not_applicable");
    g.error = vs.find((v) => v.error)?.error || null;
    out.push(g);
  }
  return out;
}

export function filterWeightProducts(jobOrItems, { filter = "all_products", query = "" } = {}) {
  const groups = buildWeightProductGroups(jobOrItems);
  const q = String(query || "").trim().toLowerCase();
  return groups.filter((g) => {
    const ws = g.weight_status || "valid";
    if (filter === "all_products") {
      // keep all unique products
    } else if (filter === "invalid") {
      if (ws !== "invalid" && ws !== "negative") return false;
    } else if (ws !== filter) {
      return false;
    }
    if (!q) return true;
    const haystack = [formatProductDisplayLabel(g.product_title), ws]
      .filter(Boolean)
      .join(" ")
      .toLowerCase();
    return haystack.includes(q);
  });
}

export function getHeaderCheckboxState(visibleItems, selectedMap) {
  const eligible = (visibleItems || []).filter(isSkuItemEligible);
  if (eligible.length === 0) {
    return { eligibleCount: 0, selectedCount: 0, checked: false };
  }
  let selectedCount = 0;
  for (const it of eligible) {
    if (selectedMap?.[it.variant_id]) selectedCount += 1;
  }
  if (selectedCount === 0) {
    return { eligibleCount: eligible.length, selectedCount: 0, checked: false };
  }
  if (selectedCount === eligible.length) {
    return { eligibleCount: eligible.length, selectedCount, checked: true };
  }
  return { eligibleCount: eligible.length, selectedCount, checked: "indeterminate" };
}

export function toggleSelectAllEligible(visibleItems, selectedMap) {
  const eligible = (visibleItems || []).filter(isSkuItemEligible);
  const { checked } = getHeaderCheckboxState(eligible, selectedMap);
  const next = { ...(selectedMap || {}) };
  const shouldSelect = checked !== true;
  for (const it of eligible) {
    if (shouldSelect) {
      next[it.variant_id] = true;
    } else {
      delete next[it.variant_id];
    }
  }
  return next;
}

export function syncSkuSelection(items, prevSelectedMap) {
  const next = {};
  for (const it of items || []) {
    if (isSkuItemEligible(it) && prevSelectedMap?.[it.variant_id]) {
      next[it.variant_id] = true;
    }
  }
  return next;
}
