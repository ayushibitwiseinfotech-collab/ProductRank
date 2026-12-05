/**
 * Merchant-facing Rule Metadata & Sanitization Utilities
 *
 * Ensures internal technical identifiers (Shopify GIDs, raw product/rule/proposal IDs,
 * and raw epoch timestamps such as "Test rule created at 1795774515840") are never
 * exposed in the UI, while providing accurate explanations grounded in the backend's
 * actual rule storage and execution behavior.
 */

const CATEGORY_METADATA = {
  title: {
    ruleName: "Product Title Quality Rule",
    appliesTo: ["Product title"],
    whenItRuns:
      "When the merchant requests a title improvement or full product optimization (applied only after merchant approval).",
    implementationArea: "Proposal Generation & AI Recommender",
    summaryPrefix: "Guides how product titles are structured and rewritten:",
  },
  description: {
    ruleName: "Product Description Quality Rule",
    appliesTo: ["Product description"],
    whenItRuns:
      "When the merchant requests a description rewrite or full product optimization (applied only after merchant approval).",
    implementationArea: "Proposal Generation & AI Recommender",
    summaryPrefix: "Guides how product descriptions are written and formatted:",
  },
  seo: {
    ruleName: "Product SEO Quality Rule",
    appliesTo: ["SEO title", "Meta description"],
    whenItRuns:
      "When the merchant requests SEO improvements or full product optimization (applied only after merchant approval).",
    implementationArea: "Proposal Generation & AI Recommender",
    summaryPrefix: "Guides how SEO titles and meta descriptions are generated:",
  },
  brand_voice: {
    ruleName: "Brand Voice & Tone Guideline",
    appliesTo: [
      "Product title",
      "Product description",
      "SEO title",
      "Meta description",
    ],
    whenItRuns:
      "When the merchant requests content generation or product optimization (applied only after merchant approval).",
    implementationArea: "Proposal Generation & AI Recommender",
    summaryPrefix: "Defines the tone and vocabulary used across generated copy:",
  },
  image: {
    ruleName: "Product Image & Alt Text Guideline",
    appliesTo: ["Product images", "Image alt text"],
    whenItRuns:
      "When the merchant requests image review or alt-text/media recommendations (applied only after merchant approval).",
    implementationArea: "Proposal Generation & Image Workflow",
    summaryPrefix: "Guides product image and alt-text recommendations:",
  },
  general: {
    ruleName: "General Store Guideline",
    appliesTo: [
      "Product title",
      "Product description",
      "SEO title",
      "Meta description",
    ],
    whenItRuns:
      "When the merchant requests product optimization or proposal generation (applied only after merchant approval).",
    implementationArea: "Proposal Generation & AI Recommender",
    summaryPrefix: "Store-wide guideline applied to generated product updates:",
  },
};

/**
 * Strip Shopify GIDs, raw database IDs, and raw epoch timestamps from merchant-visible text.
 */
export function sanitizeRuleText(rawText) {
  let text = String(rawText || "").trim();
  if (!text) return "";

  // Replace raw test timestamps such as "Test rule created at 1795774515840"
  if (/^test\s+rule\s+created\s+at\s+\d{10,16}$/i.test(text)) {
    return "Custom store quality guideline configured for this Shopify store.";
  }

  // Strip Shopify GIDs
  text = text.replace(/gid:\/\/shopify\/[A-Za-z0-9_]+\/\d+/gi, "[product]");
  // Strip explicit raw numeric/hex ID labels
  text = text.replace(/\b(?:product_id|rule_id|proposal_id|variant_id)\s*[:=]\s*[A-Za-z0-9_-]+/gi, "");
  // Strip standalone 24-char MongoDB ObjectIds
  text = text.replace(/\b[a-f0-9]{24}\b/gi, "");
  // Strip standalone 10-16 digit epoch timestamps
  text = text.replace(/\bcreated\s+at\s+\d{10,16}\b/gi, "");
  text = text.replace(/\b\d{12,16}\b/g, "");

  return text.replace(/\s{2,}/g, " ").trim();
}

/**
 * Format an ISO/Date timestamp into a human-readable date string such as "Created November 28, 2026".
 * Returns null if no valid date is stored.
 */
export function formatRuleCreatedDate(createdAt) {
  if (!createdAt) return null;
  const date = new Date(createdAt);
  if (Number.isNaN(date.getTime())) return null;
  const formatted = date.toLocaleDateString("en-US", {
    year: "numeric",
    month: "long",
    day: "numeric",
  });
  return `Created ${formatted}`;
}

/**
 * Compute status label and Polaris Badge tone from the actual stored rule state.
 */
export function getRuleStatusInfo(rule) {
  const rawText = String(rule?.rule_text || rule?.text || "").trim();
  const explicitStatus = String(rule?.status || "").toLowerCase();

  if (explicitStatus === "error") {
    return { label: "Error", tone: "critical", isActive: false };
  }
  if (!rawText) {
    return { label: "Needs configuration", tone: "warning", isActive: false };
  }
  if (explicitStatus === "draft") {
    return { label: "Draft", tone: "info", isActive: false };
  }
  if (rule?.is_active === false || rule?.active === false) {
    return { label: "Inactive", tone: "subdued", isActive: false };
  }
  return { label: "Active", tone: "success", isActive: true };
}

/**
 * Build complete merchant-friendly rule presentation metadata from a stored rule document.
 */
export function buildMerchantRuleViewModel(rule) {
  const category = String(rule?.category || "general").trim().toLowerCase();
  const meta = CATEGORY_METADATA[category] || CATEGORY_METADATA.general;
  const ruleId = rule?.rule_id || rule?.id || rule?._id || null;
  const rawText = String(rule?.rule_text || rule?.text || "").trim();
  const sanitizedText = sanitizeRuleText(rawText);
  const createdLabel = formatRuleCreatedDate(rule?.created_at);
  const statusInfo = getRuleStatusInfo(rule);

  const isTestRule = /^test\s+rule\s+created\s+at\s+\d{10,16}$/i.test(rawText);
  const displayName =
    sanitizeRuleText(rule?.name || rule?.title) ||
    (isTestRule ? `${meta.ruleName} (Custom)` : meta.ruleName);

  const description = sanitizedText
    ? `${meta.summaryPrefix} ${sanitizedText}`
    : "No instruction text configured yet. Edit this rule to add store guidelines.";

  return {
    ruleId: ruleId ? String(ruleId) : null,
    isConfigurable: Boolean(ruleId),
    category,
    displayName,
    description,
    sanitizedText,
    appliesTo: meta.appliesTo,
    whenItRuns: meta.whenItRuns,
    implementationArea: meta.implementationArea,
    createdLabel,
    status: statusInfo,
  };
}
