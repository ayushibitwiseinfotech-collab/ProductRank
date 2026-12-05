/**
 * Utilities for normalizing and safely rendering Agent Chat audit results,
 * issue warnings, severity levels, names-only follow-ups, and deduplication.
 */

const FIELD_LABELS = {
  title: "Title",
  description: "Description",
  descriptionHtml: "Description",
  seo_title: "SEO Title",
  seo_description: "Meta Description",
  meta_description: "Meta Description",
  images: "Images",
  image_alt_text: "Image Alt Text",
  tags: "Tags",
  weight: "Weight",
  price: "Price",
  compare_at_price: "Compare-at Price",
  inventory: "Inventory",
  shipping: "Shipping",
  metafields: "Metafields",
  product_type: "Product Type",
  productType: "Product Type",
  vendor: "Vendor",
};

/**
 * Safely convert any value (primitive, array, nested object) to a readable string.
 * Guarantees "[object Object]" is never returned.
 */
export function formatAuditValue(value) {
  if (value === null || value === undefined) return "";
  if (typeof value === "string") return value.trim();
  if (typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  if (Array.isArray(value)) {
    return value
      .map((item) => formatAuditValue(item))
      .filter((item) => item.length > 0)
      .join(", ");
  }
  if (typeof value === "object") {
    // Check common text keys first
    const directText =
      value.issue ||
      value.message ||
      value.explanation ||
      value.reason ||
      value.description ||
      value.text ||
      value.label ||
      value.title;
    if (typeof directText === "string" && directText.trim()) {
      return directText.trim();
    }
    const parts = Object.entries(value)
      .map(([k, v]) => {
        const formatted = formatAuditValue(v);
        if (!formatted) return null;
        const keyLabel = k
          .replace(/([A-Z])/g, " $1")
          .replace(/_/g, " ")
          .replace(/\b\w/g, (c) => c.toUpperCase())
          .trim();
        return `${keyLabel}: ${formatted}`;
      })
      .filter(Boolean);
    return parts.join("; ");
  }
  return "";
}

/**
 * Human-readable field label for an audit field key.
 */
export function formatAuditFieldLabel(field) {
  if (!field) return "";
  const raw = formatAuditValue(field);
  if (!raw) return "";
  if (FIELD_LABELS[raw]) return FIELD_LABELS[raw];
  return raw
    .replace(/([A-Z])/g, " $1")
    .replace(/_/g, " ")
    .replace(/\b\w/g, (c) => c.toUpperCase())
    .trim();
}

/**
 * Map a severity string to a Polaris Badge tone.
 */
export function severityToPolarisTone(severity) {
  const norm = String(severity || "").toLowerCase();
  if (norm === "critical" || norm === "high" || norm === "error") {
    return "critical";
  }
  if (norm === "warning" || norm === "medium" || norm === "attention") {
    return "warning";
  }
  if (norm === "info" || norm === "low") {
    return "info";
  }
  return "warning";
}

/**
 * Normalize a single audit issue (string or object) into a structured display object.
 * Never returns "[object Object]".
 */
export function normalizeAuditIssue(issue, index = 0) {
  if (issue === null || issue === undefined) {
    return {
      key: `issue-${index}`,
      field: "",
      fieldLabel: "",
      title: `Issue #${index + 1}`,
      explanation: "Issue detected during catalog audit.",
      action: "",
      severity: "warning",
      tone: "warning",
    };
  }

  if (typeof issue === "string") {
    const cleaned = issue.replace(/_/g, " ").trim();
    const isCritical = /\b(missing|empty|invalid|error|no)\b/i.test(cleaned);
    const severity = isCritical ? "critical" : "warning";
    return {
      key: `issue-${index}`,
      field: "",
      fieldLabel: "",
      title: cleaned || `Issue #${index + 1}`,
      explanation: cleaned || "Issue detected during catalog audit.",
      action: "",
      severity,
      tone: severityToPolarisTone(severity),
    };
  }

  if (typeof issue === "object") {
    const rawField = formatAuditValue(issue.field);
    const fieldLabel = formatAuditFieldLabel(rawField);

    const rawTitle = formatAuditValue(issue.title || issue.code);
    const rawExplanation = formatAuditValue(
      issue.issue ??
        issue.message ??
        issue.explanation ??
        issue.reason ??
        issue.description
    );
    const rawAction = formatAuditValue(issue.action || issue.recommendation);

    const title =
      rawTitle ||
      (fieldLabel ? `${fieldLabel} Issue` : `Issue #${index + 1}`);

    const explanation =
      rawExplanation ||
      (fieldLabel
        ? `${fieldLabel} requires attention.`
        : "Issue detected during catalog audit.");

    let severity = formatAuditValue(issue.severity).toLowerCase();
    if (!severity) {
      const combined = `${title} ${explanation}`.toLowerCase();
      severity = /\b(missing|empty|invalid|broken|unavailable)\b/.test(combined)
        ? "critical"
        : "warning";
    }

    return {
      key: `${rawField || "issue"}-${index}`,
      field: rawField,
      fieldLabel,
      title,
      explanation,
      action: rawAction,
      severity,
      tone: severityToPolarisTone(severity),
    };
  }

  const fallbackText = formatAuditValue(issue) || `Issue #${index + 1}`;
  return {
    key: `issue-${index}`,
    field: "",
    fieldLabel: "",
    title: fallbackText,
    explanation: fallbackText,
    action: "",
    severity: "warning",
    tone: "warning",
  };
}

/**
 * Determine overall severity for a product in audit results.
 */
export function getProductOverallSeverity(product) {
  if (!product || typeof product !== "object") {
    return { label: "Warning", tone: "warning" };
  }
  const explicit = formatAuditValue(
    product.overall_severity || product.severity
  ).toLowerCase();
  if (explicit) {
    const label = explicit.charAt(0).toUpperCase() + explicit.slice(1);
    return { label, tone: severityToPolarisTone(explicit) };
  }
  const score = Number(product.readiness_score);
  if (!Number.isNaN(score)) {
    if (score < 50) return { label: "Critical", tone: "critical" };
    if (score < 80) return { label: "Warning", tone: "warning" };
    return { label: "Info", tone: "info" };
  }
  return { label: "Warning", tone: "warning" };
}

/**
 * Detect whether a user message asks to show ONLY product names/titles without details.
 */
export function isNamesOnlyInstruction(text) {
  if (typeof text !== "string" || !text.trim()) return false;
  return /\b(?:show\s+only\s+(?:product\s+)?(?:names?|titles?)|display\s+(?:product\s+)?(?:titles?|names?)\s+only|list\s+(?:only\s+)?(?:product\s+)?(?:names?|titles?)|hide\s+(?:all\s+)?details|only\s+show\s+(?:product\s+)?(?:titles?|names?)|show\s+product\s+(?:titles?|names?))\b/i.test(
    text.trim()
  );
}

/**
 * Determine per-message rendering flags to prevent duplicate audit results
 * and detect names-only follow-up context.
 */
export function annotateAuditMessages(messages) {
  if (!Array.isArray(messages)) return [];

  const seenAuditTaskIds = new Set();
  let lastMerchantText = "";

  return messages.map((msg) => {
    const role = msg?.role || "agent";
    const isMerchant = role === "merchant";

    if (isMerchant) {
      lastMerchantText = msg?.content || "";
      return {
        message: msg,
        suppressAuditResults: true,
        namesOnly: false,
      };
    }

    const auditResults = Array.isArray(msg?.result?.audit_results)
      ? msg.result.audit_results
      : Array.isArray(msg?.result?.candidates)
      ? msg.result.candidates
      : null;

    let suppressAuditResults = false;
    if (auditResults && msg?.task_id) {
      const tid = String(msg.task_id);
      if (seenAuditTaskIds.has(tid)) {
        suppressAuditResults = true;
      } else {
        seenAuditTaskIds.add(tid);
      }
    }

    const namesOnly =
      msg?.result?.display_mode === "names_only" ||
      isNamesOnlyInstruction(lastMerchantText);

    return {
      message: msg,
      suppressAuditResults,
      namesOnly,
    };
  });
}
