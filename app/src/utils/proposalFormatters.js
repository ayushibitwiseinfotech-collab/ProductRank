/**
 * Utilities for normalizing, formatting, and safely sanitizing proposal fields.
 * Prevents [object Object] rendering and safely handles HTML product descriptions.
 */

const ALLOWED_HTML_TAGS = new Set([
  "p",
  "br",
  "strong",
  "b",
  "em",
  "i",
  "u",
  "s",
  "ul",
  "ol",
  "li",
  "h1",
  "h2",
  "h3",
  "h4",
  "h5",
  "h6",
  "blockquote",
  "span",
  "div",
  "a",
]);

/**
 * Decode common HTML entities when HTML tags are escaped (e.g. &lt;p&gt;).
 */
export function decodeHtmlEntities(input) {
  if (typeof input !== "string") return "";
  return input
    .replace(/\\</g, "<")
    .replace(/\\>/g, ">")
    .replace(/&lt;/gi, "<")
    .replace(/&gt;/gi, ">")
    .replace(/&quot;/gi, '"')
    .replace(/&#39;|&apos;/gi, "'")
    .replace(/&nbsp;/gi, " ")
    .replace(/&amp;/gi, "&");
}

/**
 * Detect whether a string contains HTML markup.
 */
export function containsHtml(input) {
  if (typeof input !== "string" || !input.trim()) return false;
  return /<\/?[a-z][a-z0-9]*(?:\s[^>]*)?>/i.test(input);
}

/**
 * Sanitize HTML string to prevent XSS while preserving safe formatting tags.
 * Works in both browser and SSR/Node environments.
 */
export function sanitizeHtml(rawHtml) {
  if (typeof rawHtml !== "string" || !rawHtml.trim()) return "";

  const decoded = decodeHtmlEntities(rawHtml);

  // Remove dangerous elements and their entire contents
  let cleaned = decoded
    .replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, "")
    .replace(/<style\b[^>]*>[\s\S]*?<\/style>/gi, "")
    .replace(/<iframe\b[^>]*>[\s\S]*?<\/iframe>/gi, "")
    .replace(/<object\b[^>]*>[\s\S]*?<\/object>/gi, "")
    .replace(/<embed\b[^>]*>[\s\S]*?<\/embed>/gi, "")
    .replace(/<svg\b[^>]*>[\s\S]*?<\/svg>/gi, "")
    .replace(/<math\b[^>]*>[\s\S]*?<\/math>/gi, "");

  // Filter tags: allow only safe formatting tags, strip unsafe attributes
  cleaned = cleaned.replace(
    /<(\/?)([a-z][a-z0-9]*)([^>]*)>/gi,
    (match, slash, tagName, attrs) => {
      const tag = tagName.toLowerCase();
      if (!ALLOWED_HTML_TAGS.has(tag)) {
        return "";
      }
      if (slash) {
        return `</${tag}>`;
      }
      if (tag === "a") {
        const hrefMatch = attrs.match(
          /\bhref\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/i
        );
        const href = hrefMatch ? hrefMatch[1] || hrefMatch[2] || hrefMatch[3] || "" : "";
        const safeHref = /^(https?:\/\/|mailto:|\/)/i.test(href.trim())
          ? href.trim().replace(/"/g, "&quot;")
          : "";
        return safeHref
          ? `<a href="${safeHref}" target="_blank" rel="noopener noreferrer">`
          : "<a>";
      }
      if (tag === "br") {
        return "<br />";
      }
      return `<${tag}>`;
    }
  );

  return cleaned.trim();
}

/**
 * Safely convert any proposal field value (string, array, nested object) into displayable text.
 * Guarantees "[object Object]" is never returned.
 */
export function formatProposalValue(value) {
  if (value === null || value === undefined) return "";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  if (Array.isArray(value)) {
    return value
      .map((item) => formatProposalValue(item))
      .filter((item) => item.trim().length > 0)
      .join(", ");
  }
  if (typeof value === "object") {
    const entries = Object.entries(value)
      .map(([k, v]) => {
        const formatted = formatProposalValue(v);
        if (!formatted.trim()) return null;
        const label = k
          .replace(/([A-Z])/g, " $1")
          .replace(/_/g, " ")
          .replace(/\b\w/g, (c) => c.toUpperCase());
        return `${label}: ${formatted}`;
      })
      .filter(Boolean);
    return entries.join("\n");
  }
  return "";
}

/**
 * Human-readable label for a proposal field key.
 */
export function getProposalFieldLabel(field) {
  if (field === "descriptionHtml" || field === "description") {
    return "Product Description";
  }
  if (field === "seo_title") return "SEO Title";
  if (field === "seo_description" || field === "meta_description") {
    return "Meta Description";
  }
  if (field === "title") return "Product Title";
  if (field === "seo") return "SEO";
  if (field === "price") return "Product Price";
  if (field === "image_alt_text") return "Product Image Alt Text";
  return String(field)
    .replace(/([A-Z])/g, " $1")
    .replace(/_/g, " ")
    .replace(/\b\w/g, (c) => c.toUpperCase())
    .trim();
}

/**
 * Normalize proposal fields into a deduplicated, display-ready array.
 * Expands nested `seo` objects into `seo_title` and `seo_description` so
 * `[object Object]` never appears and every SEO field is shown cleanly.
 */
export function normalizeProposalFields(proposal) {
  if (!proposal || typeof proposal !== "object") return [];

  const proposedUpdates = proposal.proposed_updates || proposal.changes || {};
  const currentValues = proposal.current_values || {};
  const beforeAndAfter = proposal.before_and_after || {};
  const explanations = Array.isArray(proposal.explanations)
    ? proposal.explanations
    : [];
  const fieldReasons = proposal.field_reasons || {};

  const defaultReason =
    explanations[0] ||
    proposal.explanation ||
    "Optimized for commercial clarity, search ranking, and customer conversion.";

  // Build normalized field map preserving insertion order
  const fieldMap = new Map();

  const addField = (key, rawBefore, rawAfter, reasonOverride = null) => {
    const beforeDecoded =
      typeof rawBefore === "string"
        ? decodeHtmlEntities(rawBefore)
        : formatProposalValue(rawBefore);
    const afterDecoded =
      typeof rawAfter === "string"
        ? decodeHtmlEntities(rawAfter)
        : formatProposalValue(rawAfter);

    const isBeforeEmpty = !beforeDecoded || !beforeDecoded.trim();
    const isAfterEmpty = !afterDecoded || !afterDecoded.trim();

    if (isBeforeEmpty && isAfterEmpty) return;

    const isDescriptionField =
      key === "descriptionHtml" || key === "description";
    const beforeIsHtml = isDescriptionField && containsHtml(beforeDecoded);
    const afterIsHtml = isDescriptionField && containsHtml(afterDecoded);

    const reason =
      reasonOverride ||
      fieldReasons[key] ||
      ((key === "seo_title" || key === "seo_description") &&
        fieldReasons.seo) ||
      defaultReason;

    fieldMap.set(key, {
      key,
      label: getProposalFieldLabel(key),
      before: beforeDecoded,
      after: afterDecoded,
      beforeHtml: beforeIsHtml ? sanitizeHtml(beforeDecoded) : null,
      afterHtml: afterIsHtml ? sanitizeHtml(afterDecoded) : null,
      isBeforeEmpty,
      isAfterEmpty,
      reason,
    });
  };

  // 1. Process explicit before_and_after entries first (most authoritative)
  for (const [key, entry] of Object.entries(beforeAndAfter)) {
    if (!key || key === "media") continue;

    if (key === "tags") {
      const tagEntry =
        entry && typeof entry === "object" && !Array.isArray(entry)
          ? entry
          : null;
      addField(
        "tags",
        tagEntry?.before ?? currentValues.tags ?? "",
        tagEntry?.after ?? proposedUpdates.tags ?? (tagEntry ? "" : entry)
      );
      continue;
    }

    if (key === "seo" && entry && typeof entry === "object" && !("before" in entry)) {
      if (entry.title !== undefined) {
        addField("seo_title", currentValues.seo_title ?? currentValues.seo?.title ?? "", entry.title);
      }
      if (entry.description !== undefined) {
        addField("seo_description", currentValues.seo_description ?? currentValues.seo?.description ?? "", entry.description);
      }
      continue;
    }
    if (key === "seo" && entry && typeof entry === "object") {
      const bObj = typeof entry.before === "object" && entry.before ? entry.before : null;
      const aObj = typeof entry.after === "object" && entry.after ? entry.after : null;
      if (bObj || aObj) {
        if ((bObj && "title" in bObj) || (aObj && "title" in aObj)) {
          addField("seo_title", bObj?.title ?? currentValues.seo_title ?? "", aObj?.title ?? "");
        }
        if ((bObj && "description" in bObj) || (aObj && "description" in aObj)) {
          addField("seo_description", bObj?.description ?? currentValues.seo_description ?? "", aObj?.description ?? "");
        }
        continue;
      }
    }
    if (entry && typeof entry === "object") {
      addField(
        key,
        entry.before ?? currentValues[key] ?? "",
        entry.after ?? proposedUpdates[key] ?? ""
      );
    }
  }

  // 2. Process proposed_updates / target_fields for any remaining fields
  const rawKeys = new Set([
    ...Object.keys(proposedUpdates),
    ...(Array.isArray(proposal.target_fields) ? proposal.target_fields : []),
  ]);

  for (const key of rawKeys) {
    if (!key || key === "media") continue;

    if (key === "seo") {
      const seoUpdate = proposedUpdates.seo;
      const seoCurrent =
        typeof currentValues.seo === "object" && currentValues.seo
          ? currentValues.seo
          : {};
      if (seoUpdate && typeof seoUpdate === "object") {
        if (seoUpdate.title !== undefined && !fieldMap.has("seo_title")) {
          addField(
            "seo_title",
            currentValues.seo_title ?? seoCurrent.title ?? "",
            seoUpdate.title,
            fieldReasons.seo_title || fieldReasons.seo
          );
        }
        if (
          seoUpdate.description !== undefined &&
          !fieldMap.has("seo_description")
        ) {
          addField(
            "seo_description",
            currentValues.seo_description ?? seoCurrent.description ?? "",
            seoUpdate.description,
            fieldReasons.seo_description || fieldReasons.seo
          );
        }
        // Handle any other nested keys in seo object
        for (const [subKey, subVal] of Object.entries(seoUpdate)) {
          if (subKey !== "title" && subKey !== "description") {
            const compositeKey = `seo_${subKey}`;
            if (!fieldMap.has(compositeKey)) {
              addField(
                compositeKey,
                currentValues[compositeKey] ?? seoCurrent[subKey] ?? "",
                subVal,
                fieldReasons.seo
              );
            }
          }
        }
      } else if (
        typeof seoUpdate === "string" &&
        !fieldMap.has("seo") &&
        !fieldMap.has("seo_title") &&
        !fieldMap.has("seo_description")
      ) {
        addField("seo", currentValues.seo ?? "", seoUpdate);
      }
      continue;
    }

    if (key === "image_alt_text") {
      const altList = Array.isArray(proposedUpdates.image_alt_text)
        ? proposedUpdates.image_alt_text
        : Array.isArray(currentValues.image_alt_text)
          ? currentValues.image_alt_text
          : [];
      if (altList.length > 0 && !fieldMap.has("image_alt_text")) {
        const beforeStr = altList
          .map((item) => item?.before_alt || "No existing value in Shopify")
          .join(" | ");
        const afterStr = altList
          .map((item) => item?.after_alt || item?.before_alt || "")
          .join(" | ");
        addField(
          "image_alt_text",
          beforeStr,
          afterStr,
          fieldReasons.image_alt_text
        );
        const existing = fieldMap.get("image_alt_text");
        if (existing) {
          existing.imageItems = altList;
        }
        continue;
      }
    }

    if (key === "price" && !fieldMap.has("price")) {
      const currPrice = currentValues.price || "";
      const propPrice = proposedUpdates.price;
      let afterPrice = currPrice;
      if (propPrice !== undefined && propPrice !== null) {
        if (typeof propPrice === "object" && !Array.isArray(propPrice)) {
          afterPrice = propPrice.display || formatProposalValue(propPrice.variants || propPrice);
        } else if (Array.isArray(propPrice)) {
          afterPrice = propPrice
            .map((v) =>
              v?.title && String(v.title).toLowerCase() !== "default title" && propPrice.length > 1
                ? `${v.title}: ${v.after_price ?? v.price ?? ""}`
                : `${v?.after_price ?? v?.price ?? ""}`
            )
            .join(" | ");
        } else {
          afterPrice = formatProposalValue(propPrice);
        }
      }
      addField("price", currPrice, afterPrice, fieldReasons.price);
      continue;
    }

    if (!fieldMap.has(key)) {
      addField(key, currentValues[key] ?? "", proposedUpdates[key] ?? "");
    }
  }

  return Array.from(fieldMap.values());
}

const FIELD_STATUS_META = {
  needs_improvement: { label: "Suggested update", tone: "warning" },
  recommended: { label: "Recommended", tone: "info" },
  no_change_required: { label: "No change required", tone: "success" },
  unsupported: { label: "Unsupported", tone: "subdued" },
  requires_additional_information: {
    label: "Requires additional information",
    tone: "attention",
  },
};

/**
 * Normalize full field assessments (all 8 product sections + read-only inventory)
 * for ProposalCard. Falls back gracefully to normalizeProposalFields when
 * field_assessments is absent on older persisted proposals.
 */
export function normalizeProposalSections(proposal) {
  if (!proposal || typeof proposal !== "object") return [];

  const rawAssessments = Array.isArray(proposal.field_assessments)
    ? proposal.field_assessments
    : null;

  const currentTitle =
    proposal.current_values?.title ||
    proposal.product_title ||
    proposal.product?.title ||
    "";

  // Actual proposed changes define the display scope. For already-good
  // proposals without changes, fall back to the explicitly requested fields.
  const scopeUpdates = proposal.proposed_updates || proposal.changes || {};
  const requestedScopeKeys =
    Object.keys(scopeUpdates).length > 0
      ? Object.keys(scopeUpdates)
      : Array.isArray(proposal.target_fields)
        ? proposal.target_fields
        : [];

  const hasExplicitScope = requestedScopeKeys.length > 0;

  const isInProposalScope = (key) =>
    !hasExplicitScope ||
    key === "price" ||
    key === "image_alt_text" ||
    requestedScopeKeys.some((scopeKey) => {
      if (scopeKey === key) return true;

      const descriptions = new Set(["description", "descriptionHtml"]);
      if (descriptions.has(scopeKey) && descriptions.has(key)) return true;

      if (scopeKey === "seo" && key.startsWith("seo_")) return true;
      if (key === "seo" && scopeKey.startsWith("seo_")) return true;

      return false;
    });

  const ensureTitleSection = (list, allowTitle = isInProposalScope("title")) => {
    if (!allowTitle) return list;

    const hasTitle = list.some((s) => s.key === "title");
    if (hasTitle || !currentTitle) return list;
    const proposedTitle = proposal.proposed_updates?.title;
    const hasChange = Boolean(proposedTitle && proposedTitle !== currentTitle);
    const titleSection = {
      key: "title",
      label: "Product Title",
      category: "editable",
      isEditable: true,
      fieldStatus: hasChange ? "needs_improvement" : "no_change_required",
      statusBadge: hasChange
        ? FIELD_STATUS_META.needs_improvement
        : FIELD_STATUS_META.no_change_required,
      before: currentTitle,
      after: hasChange ? proposedTitle : "",
      beforeHtml: null,
      afterHtml: null,
      isBeforeEmpty: !currentTitle.trim(),
      isAfterEmpty: !hasChange,
      reason:
        proposal.field_reasons?.title ||
        (hasChange
          ? "Improves product title clarity and catalog searchability."
          : "Existing product title meets retail quality standards. No change required."),
    };
    return [titleSection, ...list];
  };

  if (rawAssessments && rawAssessments.length > 0) {
    const scopedAssessments = rawAssessments.filter((entry) =>
      isInProposalScope(entry.key || "field")
    );

    if (scopedAssessments.length > 0) {
      return ensureTitleSection(
      scopedAssessments.map((entry) => {
        const key = entry.key || "field";
        const isDesc = key === "descriptionHtml" || key === "description";
        const rawBeforeStr = formatProposalValue(entry.before);
        const rawAfterStr = formatProposalValue(entry.after);
        const beforeStr = isDesc ? decodeHtmlEntities(rawBeforeStr) : rawBeforeStr;
        const afterStr = isDesc ? decodeHtmlEntities(rawAfterStr) : rawAfterStr;
        const statusKey = entry.field_status || "no_change_required";
        return {
          key,
          label: entry.label || getProposalFieldLabel(key),
          category: entry.category || (entry.is_editable ? "editable" : "recommendation"),
          isEditable: Boolean(entry.is_editable),
          fieldStatus: statusKey,
          statusBadge: FIELD_STATUS_META[statusKey] || FIELD_STATUS_META.recommended,
          before: beforeStr,
          after: afterStr,
          beforeHtml: isDesc && containsHtml(beforeStr) ? sanitizeHtml(beforeStr) : null,
          afterHtml: isDesc && containsHtml(afterStr) ? sanitizeHtml(afterStr) : null,
          imageItems: Array.isArray(entry.image_items) ? entry.image_items : [],
          isBeforeEmpty: !beforeStr || !beforeStr.trim(),
          isAfterEmpty: !afterStr || !afterStr.trim(),
          reason: entry.reason || "",
        };
      }),
      !hasExplicitScope || isInProposalScope("title")
      );
    }
  }

  return ensureTitleSection(
    normalizeProposalFields(proposal).map((f) => ({
      ...f,
      category: "editable",
      isEditable: true,
      fieldStatus:
        !f.isAfterEmpty && f.before !== f.after
          ? "needs_improvement"
          : "no_change_required",
      statusBadge:
        !f.isAfterEmpty && f.before !== f.after
          ? FIELD_STATUS_META.needs_improvement
          : FIELD_STATUS_META.no_change_required,
    })),
    !hasExplicitScope || isInProposalScope("title")
  );
}

/**
 * Parse sanitized HTML into structured Polaris-renderable blocks
 * (headings, paragraphs, bulleted/numbered lists) with all raw tags stripped.
 */
export function parseFormattedHtmlBlocks(rawHtml) {
  const sanitized = sanitizeHtml(rawHtml);
  if (!sanitized) return [];

  const stripTags = (str) =>
    decodeHtmlEntities(
      String(str || "")
        .replace(/<br\s*\/?>/gi, "\n")
        .replace(/<[^>]+>/g, " ")
    )
      .replace(/[ \t]+/g, " ")
      .replace(/\n\s+/g, "\n")
      .trim();

  const blocks = [];
  const blockRegex = /<(p|h[1-6]|ul|ol|blockquote|div)\b[^>]*>([\s\S]*?)<\/\1>/gi;
  let lastIndex = 0;
  let match;

  while ((match = blockRegex.exec(sanitized)) !== null) {
    if (match.index > lastIndex) {
      const loose = stripTags(sanitized.slice(lastIndex, match.index));
      if (loose) blocks.push({ type: "paragraph", text: loose });
    }
    const tag = match[1].toLowerCase();
    const inner = match[2];

    if (tag === "ul" || tag === "ol") {
      const items = [];
      const liRegex = /<li\b[^>]*>([\s\S]*?)<\/li>/gi;
      let liMatch;
      while ((liMatch = liRegex.exec(inner)) !== null) {
        const itemText = stripTags(liMatch[1]);
        if (itemText) items.push(itemText);
      }
      if (items.length > 0) {
        blocks.push({ type: "list", ordered: tag === "ol", items });
      }
    } else if (tag.startsWith("h")) {
      const headingText = stripTags(inner);
      if (headingText) blocks.push({ type: "heading", text: headingText });
    } else {
      const pText = stripTags(inner);
      if (pText) blocks.push({ type: "paragraph", text: pText });
    }
    lastIndex = blockRegex.lastIndex;
  }

  if (lastIndex < sanitized.length) {
    const tail = stripTags(sanitized.slice(lastIndex));
    if (tail) blocks.push({ type: "paragraph", text: tail });
  }

  if (blocks.length === 0) {
    const plain = stripTags(sanitized);
    if (plain) blocks.push({ type: "paragraph", text: plain });
  }

  return blocks;
}

/**
 * Extract structured proposal footer metadata (IDs, counts, registered scopes, statuses).
 */
export function getProposalMetadata(proposal) {
  if (!proposal || typeof proposal !== "object") {
    return {
      proposalId: "",
      productId: "",
      modificationsCount: 0,
      affectedFieldsCount: 0,
      requiredScopes: ["write_products"],
      approvalStatus: "Pending",
      executionStatus: "Not executed",
      verificationStatus: "Not applied",
    };
  }

  const proposalId = String(proposal.proposal_id || proposal.id || proposal._id || "");
  const rawProdId = String(proposal.product_id || "");
  const productId = rawProdId.includes("/") ? rawProdId.split("/").pop() : rawProdId;
  const proposedFields = normalizeProposalFields(proposal).filter(
    (f) => !f.isAfterEmpty && f.before !== f.after
  );
  const sections = normalizeProposalSections(proposal);
  const affectedCount = sections.filter(
    (s) => s.fieldStatus !== "no_change_required" && !s.isAfterEmpty && s.before !== s.after
  ).length;
  const scopes =
    Array.isArray(proposal.required_scopes) && proposal.required_scopes.length > 0
      ? proposal.required_scopes
      : ["write_products"];

  const statusMeta = getProposalStatusMeta(proposal);
  const lifecycle = String(proposal.lifecycle_status || "").toLowerCase();
  const isAlreadyGood =
    String(proposal.status || "").toLowerCase() === "already_good" ||
    String(proposal.approval_status || "").toLowerCase() === "already_good" ||
    lifecycle === "no_change_required";

  let executionStatus = "Not executed";
  let verificationStatus = "Not applied";

  if (isAlreadyGood) {
    executionStatus = "Not required";
    verificationStatus = "Not applied";
  } else if (lifecycle === "verified" || proposal.verified === true) {
    executionStatus = "Completed";
    verificationStatus = "Verified";
  } else if (lifecycle === "verification_failed" || lifecycle === "failed" || lifecycle === "execution_failed") {
    executionStatus = "Failed";
    verificationStatus = "Failed";
  } else if (lifecycle === "verification_required" || proposal.shopify_updated === true) {
    executionStatus = "Completed";
    verificationStatus = "Verification required";
  } else if (lifecycle === "executing") {
    executionStatus = "Executing";
    verificationStatus = "Not applied";
  } else if (statusMeta.isApproved) {
    executionStatus = "Pending";
    verificationStatus = "Not applied";
  }

  return {
    proposalId,
    productId,
    modificationsCount: proposedFields.length,
    affectedFieldsCount: Math.max(affectedCount, proposedFields.length),
    requiredScopes: scopes,
    approvalStatus: statusMeta.approvalLabel,
    executionStatus,
    verificationStatus,
  };
}

/**
 * Normalize proposal status into a human-readable badge descriptor.
 */
export function getProposalStatusMeta(proposal) {
  const approvalRaw = String(proposal?.approval_status || "").toLowerCase();
  const lifecycleRaw = String(proposal?.lifecycle_status || "").toLowerCase();
  const topRaw = String(proposal?.status || "").toLowerCase();
  const normalized = approvalRaw || topRaw || lifecycleRaw || "pending";

  if (
    normalized === "already_good" ||
    topRaw === "already_good" ||
    lifecycleRaw === "no_change_required"
  ) {
    return {
      isPending: false,
      isApproved: false,
      isRejected: false,
      tone: "success",
      label: "NO CHANGES REQUIRED",
      approvalLabel: "No change required",
    };
  }

  if (proposal?.restoration_status === "restored_and_verified") {
    return {
      isPending: false,
      isApproved: true,
      isRejected: false,
      isUndone: true,
      tone: "info",
      label: "UNDONE",
      approvalLabel: "Undone",
      progress: "complete",
    };
  }

  if (lifecycleRaw === "verified" || proposal?.verified === true) {
    return {
      isPending: false,
      isApproved: true,
      isRejected: false,
      tone: "success",
      label: "VERIFIED IN SHOPIFY",
      approvalLabel: "Approved",
      progress: "complete",
    };
  }

  if (
    lifecycleRaw === "failed" ||
    lifecycleRaw === "execution_failed" ||
    lifecycleRaw === "verification_failed"
  ) {
    return {
      isPending: false,
      isApproved: true,
      isRejected: false,
      tone: "critical",
      label: "EXECUTION FAILED",
      approvalLabel: "Approved",
    };
  }

  const isPending =
    normalized === "pending" ||
    normalized === "awaiting_proposal_approval" ||
    normalized === "pending_review" ||
    lifecycleRaw === "pending";
  const isApproved = normalized === "approved";
  const isRejected = normalized === "declined" || normalized === "rejected";

  if (isApproved) {
    return {
      isPending: false,
      isApproved: true,
      isRejected: false,
      tone: "info",
      label: "APPROVED",
      approvalLabel: "Approved",
    };
  }
  if (isRejected) {
    return {
      isPending: false,
      isApproved: false,
      isRejected: true,
      tone: "critical",
      label: "REJECTED",
      approvalLabel: "Rejected",
    };
  }
  if (isPending) {
    return {
      isPending: true,
      isApproved: false,
      isRejected: false,
      tone: "attention",
      label: "AWAITING APPROVAL",
      approvalLabel: "Pending",
    };
  }
  return {
    isPending: false,
    isApproved: false,
    isRejected: false,
    tone: "info",
    label: normalized.replace(/_/g, " ").toUpperCase(),
    approvalLabel: normalized.replace(/_/g, " "),
  };
}
