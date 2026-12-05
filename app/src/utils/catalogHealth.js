/**
 * Pure helpers for reading backend-calculated catalog health metrics
 * and filtering backend-classified products without frontend math.
 */

export function getCatalogHealthMetrics(catalogSummary) {
  if (!catalogSummary || typeof catalogSummary !== "object") {
    return {
      totalAudited: null,
      criticalCount: null,
      warningCount: null,
      healthyCount: null,
      unevaluatedCount: 0,
      healthScore: null,
      catalogStatus: null,
      recommendedAction: "Run an audit to evaluate your Shopify catalog health.",
    };
  }

  const healthCounts = catalogSummary.health_counts || {};
  const totalAudited =
    typeof catalogSummary.total_audited === "number"
      ? catalogSummary.total_audited
      : typeof catalogSummary.total_products === "number"
      ? catalogSummary.total_products
      : null;

  const criticalCount =
    typeof catalogSummary.critical_products === "number"
      ? catalogSummary.critical_products
      : typeof healthCounts.critical === "number"
      ? healthCounts.critical
      : null;

  const warningCount =
    typeof catalogSummary.warning_products === "number"
      ? catalogSummary.warning_products
      : typeof healthCounts.warning === "number"
      ? healthCounts.warning
      : null;

  const healthyCount =
    typeof catalogSummary.healthy_products === "number"
      ? catalogSummary.healthy_products
      : typeof healthCounts.healthy === "number"
      ? healthCounts.healthy
      : null;

  const unevaluatedCount =
    typeof catalogSummary.unevaluated_products === "number"
      ? catalogSummary.unevaluated_products
      : typeof healthCounts.unevaluated === "number"
      ? healthCounts.unevaluated
      : 0;

  const healthScore =
    typeof catalogSummary.average_health_score === "number"
      ? catalogSummary.average_health_score
      : null;

  return {
    totalAudited,
    criticalCount,
    warningCount,
    healthyCount,
    unevaluatedCount,
    healthScore,
    catalogStatus: catalogSummary.catalog_status || null,
    recommendedAction:
      catalogSummary.recommended_action ||
      "Run an audit to evaluate your Shopify catalog health.",
  };
}

export function filterCatalogProductsByCategory(products, category) {
  if (!Array.isArray(products) || !category) return [];
  const normalized = String(category).toLowerCase();
  return products.filter(
    (product) =>
      product &&
      typeof product === "object" &&
      String(product.health_category || "").toLowerCase() === normalized
  );
}
