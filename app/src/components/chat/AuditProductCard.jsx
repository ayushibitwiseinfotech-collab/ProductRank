/* eslint-disable react/prop-types */
import { useState } from "react";
import {
  Box,
  BlockStack,
  InlineStack,
  InlineGrid,
  Text,
  Badge,
  Banner,
  ProgressBar,
  Divider,
  Icon,
  Tooltip,
} from "@shopify/polaris";
import {
  ViewIcon,
  AutomationIcon,
  EditIcon,
  ImageIcon,
  CheckCircleIcon,
  AlertCircleIcon,
  InfoIcon,
  SearchIcon,
  HashtagIcon,
  CashDollarIcon,
} from "@shopify/polaris-icons";
import { ActionButton } from "./ActionButton";

function resolveProductTitle(product) {
  return (
    product?.product_title ||
    product?.title ||
    product?.product_details?.title ||
    product?.product?.title ||
    ""
  );
}

/**
 * Build all supported product-card optimization actions, each invoking its
 * corresponding backend operation with the exact internal product_id.
 */
export function getProductCardActions(product) {
  const pTitle = resolveProductTitle(product) || "this product";

  return [
    {
      key: "all",
      label: "All Issues",
      tooltip: "Improve all detected issues",
      kind: "primary",
      icon: AutomationIcon,
      query: `Improve all issues for ${pTitle}`,
      targetFields: ["descriptionHtml", "seo", "tags", "title", "media", "productType"],
    },
    {
      key: "title",
      label: "Title",
      tooltip: "Improve product title",
      kind: "secondary",
      icon: EditIcon,
      query: `Improve title for ${pTitle}`,
      targetFields: ["title"],
    },
    {
      key: "description",
      label: "Description",
      tooltip: "Improve product description",
      kind: "secondary",
      icon: EditIcon,
      query: `Improve description for ${pTitle}`,
      targetFields: ["descriptionHtml"],
    },
    {
      key: "seo",
      label: "SEO",
      tooltip: "Improve SEO title and meta description",
      kind: "secondary",
      icon: SearchIcon,
      query: `Improve SEO for ${pTitle}`,
      targetFields: ["seo"],
    },
    {
      key: "seo_title",
      label: "SEO Title",
      tooltip: "Research keywords and improve SEO title",
      kind: "secondary",
      icon: SearchIcon,
      query: `Improve SEO title for ${pTitle}`,
      targetFields: ["seo_title"],
    },
    {
      key: "seo_description",
      label: "Meta Description",
      tooltip: "Improve meta description with keywords",
      kind: "secondary",
      icon: EditIcon,
      query: `Improve meta description for ${pTitle}`,
      targetFields: ["seo_description"],
    },
    {
      key: "images",
      label: "Images",
      tooltip: "Review or improve product images",
      kind: "secondary",
      icon: ImageIcon,
      query: `Improve image for ${pTitle}`,
      targetFields: ["media"],
    },
    {
      key: "tags",
      label: "Tags",
      tooltip: "Improve product tags",
      kind: "secondary",
      icon: HashtagIcon,
      query: `Improve tags for ${pTitle}`,
      targetFields: ["tags"],
    },
    {
      key: "price",
      label: "Price",
      tooltip: "Inspect product pricing (read-only)",
      kind: "secondary",
      icon: CashDollarIcon,
      query: `Inspect price for ${pTitle}`,
      targetFields: ["price"],
    },
    {
      key: "inspect",
      label: "Inspect",
      tooltip: "Run detailed product inspection",
      kind: "secondary",
      icon: SearchIcon,
      query: `Inspect ${pTitle}`,
      targetFields: [],
    },
  ];
}

function getFieldStatus(product, fieldNames) {
  const fields = Array.isArray(product.fields) ? product.fields : [];
  for (const name of fieldNames) {
    const match = fields.find(
      (f) => String(f?.field || "").toLowerCase() === name.toLowerCase()
    );
    if (match) {
      return match.status === "ok";
    }
  }
  const issues = Array.isArray(product.issues) ? product.issues : [];
  return !issues.some((i) =>
    fieldNames.includes(String(i?.field || "").toLowerCase())
  );
}

export function AuditProductCard({
  product,
  onProductAction,
  onViewDetails,
  disabled,
}) {
  const [activeActionKey, setActiveActionKey] = useState(null);
  const [actionFeedback, setActionFeedback] = useState(null);

  const pTitle = resolveProductTitle(product) || "Product title unavailable";
  const rawId = String(product.product_id || "");
  const numericId = rawId.includes("/") ? rawId.split("/").pop() : rawId;
  const healthScore = product.health_score ?? product.readiness_score ?? 0;

  const actions = getProductCardActions(product);

  const featuredImg = product.featuredImage || {};
  const firstImg = Array.isArray(product.images?.nodes) ? product.images.nodes[0] : {};
  const imageUrl = product.image_url || featuredImg.url || firstImg?.url || null;
  const imageAlt = product.image_alt_text || featuredImg.altText || firstImg?.altText || pTitle;

  const descOk = getFieldStatus(product, ["description", "descriptionHtml"]);
  const seoTitleOk = getFieldStatus(product, ["seo_title"]);
  const seoDescOk = getFieldStatus(product, ["seo_description"]);

  const priceDisplay = product.price ?? null;
  const inventoryDisplay =
    typeof product.inventory === "number" ? product.inventory : null;

  const handleTriggerAction = async (action) => {
    if (!onProductAction || activeActionKey || disabled) return;

    if (!numericId) {
      setActionFeedback({
        tone: "critical",
        text: "Product ID is unavailable. This action has been blocked to prevent affecting the wrong products.",
      });
      return;
    }

    setActiveActionKey(action.key);
    setActionFeedback(null);
    try {
      const ok = await onProductAction(action.query, {
        scope: "specific_product",
        product_ids: [numericId],
        target_fields: action.targetFields,
      });
      if (ok !== false) {
        setActionFeedback({
          tone: "success",
          text: `${action.label} started for ${pTitle}.`,
        });
      } else {
        setActionFeedback({
          tone: "critical",
          text: `Failed to run ${action.label}. Please try again.`,
        });
      }
    } catch (err) {
      setActionFeedback({
        tone: "critical",
        text: err?.message || `Failed to run ${action.label}.`,
      });
    } finally {
      setActiveActionKey(null);
    }
  };

  return (
    <Box
      padding="300"
      background="bg-surface"
      borderRadius="200"
      borderWidth="025"
      borderColor="border"
    >
      <BlockStack gap="300">
        {/* Top Row: Thumbnail + Title + Handle + Status + Price/Inventory */}
        <InlineStack gap="250" blockAlign="start" wrap={false}>
          <div
            style={{
              width: 84,
              height: 84,
              minWidth: 84,
              flexShrink: 0,
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              overflow: "hidden",
              border: "1px solid var(--p-color-border)",
              borderRadius: "8px",
              background: "var(--p-color-bg-surface-secondary)",
              padding: "5px",
              boxSizing: "border-box",
            }}
          >
            {imageUrl ? (
              <img
                src={imageUrl}
                alt={imageAlt}
                loading="lazy"
                style={{
                  width: "100%",
                  height: "100%",
                  objectFit: "contain",
                  display: "block",
                }}
              />
            ) : (
              <Icon source={ImageIcon} tone="subdued" />
            )}
          </div>

          <div style={{ minWidth: 0, flex: 1 }}>
            <BlockStack gap="100">
            <Text variant="bodyMd" fontWeight="bold" as="h4">
              {pTitle}
            </Text>
            {product.handle && (
              <Text variant="bodyXs" tone="subdued">
                /{product.handle}
              </Text>
            )}
            <InlineStack gap="100" blockAlign="center" wrap>
              {product.status && (
                <Badge
                  size="small"
                  tone={
                    String(product.status).toUpperCase() === "ACTIVE"
                      ? "success"
                      : "info"
                  }
                >
                  {String(product.status).toUpperCase()}
                </Badge>
              )}
            </InlineStack>
            {(priceDisplay !== null || inventoryDisplay !== null) && (
              <Text variant="bodyXs" tone="subdued">
                {priceDisplay !== null ? <strong>${priceDisplay}</strong> : ""}
                {priceDisplay !== null && inventoryDisplay !== null ? " • " : ""}
                {inventoryDisplay !== null ? `In Stock: ${inventoryDisplay}` : ""}
              </Text>
            )}
            </BlockStack>
          </div>
        </InlineStack>

        <Divider />

        {/* Structured Product Checks Pattern */}
        <Box
          padding="250"
          background="bg-surface-secondary"
          borderRadius="200"
          borderWidth="025"
          borderColor="border"
        >
          <BlockStack gap="200">
            <InlineStack align="space-between" blockAlign="center">
              <Text variant="bodyXs" fontWeight="semibold">
                Product Checks
              </Text>
              <Text variant="bodyXs" tone="subdued">
                {pTitle}
              </Text>
            </InlineStack>

            <Divider />

            <BlockStack gap="150">
              <InlineStack align="space-between" blockAlign="center" gap="200">
                <InlineStack gap="150" blockAlign="center">
                  <Icon
                    source={descOk ? CheckCircleIcon : AlertCircleIcon}
                    tone={descOk ? "success" : "critical"}
                  />
                  <Text variant="bodyXs" fontWeight="medium">
                    Description
                  </Text>
                </InlineStack>
                <Badge size="small" tone={descOk ? "success" : "critical"}>
                  {descOk ? "Passed" : "Review"}
                </Badge>
              </InlineStack>

              <InlineStack align="space-between" blockAlign="center" gap="200">
                <InlineStack gap="150" blockAlign="center">
                  <Icon
                    source={seoTitleOk ? CheckCircleIcon : AlertCircleIcon}
                    tone={seoTitleOk ? "success" : "critical"}
                  />
                  <Text variant="bodyXs" fontWeight="medium">
                    SEO Title
                  </Text>
                </InlineStack>
                <Badge size="small" tone={seoTitleOk ? "success" : "critical"}>
                  {seoTitleOk ? "Passed" : "Review"}
                </Badge>
              </InlineStack>

              <InlineStack align="space-between" blockAlign="center" gap="200">
                <InlineStack gap="150" blockAlign="center">
                  <Icon
                    source={seoDescOk ? CheckCircleIcon : AlertCircleIcon}
                    tone={seoDescOk ? "success" : "critical"}
                  />
                  <Text variant="bodyXs" fontWeight="medium">
                    Meta Description
                  </Text>
                </InlineStack>
                <Badge size="small" tone={seoDescOk ? "success" : "critical"}>
                  {seoDescOk ? "Passed" : "Review"}
                </Badge>
              </InlineStack>

              <InlineStack align="space-between" blockAlign="center" gap="200">
                <InlineStack gap="150" blockAlign="center">
                  <Icon source={InfoIcon} tone="info" />
                  <Text variant="bodyXs" tone="subdued">
                    Price & Media
                  </Text>
                </InlineStack>
              </InlineStack>
            </BlockStack>
          </BlockStack>
        </Box>

        {/* Health Score ProgressBar */}
        <BlockStack gap="100">
          <InlineStack align="space-between" blockAlign="center">
            <Text variant="bodyXs" fontWeight="semibold">
              Health Score
            </Text>
            <Text variant="bodyXs" fontWeight="bold">
              {healthScore}%
            </Text>
          </InlineStack>
          <ProgressBar
            progress={healthScore}
            size="small"
            tone={healthScore >= 80 ? "success" : "primary"}
          />
        </BlockStack>

        {/* Product Variants above action buttons (no internal variant IDs) */}
        {Array.isArray(product.variants) && product.variants.length > 0 && (
          <Box padding="200" background="bg-surface-secondary" borderRadius="150">
            <BlockStack gap="100">
              <Text variant="bodyXs" fontWeight="semibold" tone="subdued">
                Variants ({product.variants.length})
              </Text>
              {product.variants.slice(0, 3).map((v, vIdx) => {
                const optLabel =
                  Array.isArray(v.options) && v.options.length > 0
                    ? v.options.map((o) => o.value).filter(Boolean).join(" / ")
                    : v.title || "Default";
                const vPrice =
                  v.price !== null && v.price !== undefined ? `$${v.price}` : null;
                const vStock =
                  typeof v.inventory_quantity === "number"
                    ? `${v.inventory_quantity} in stock`
                    : v.available_for_sale === false
                    ? "Out of stock"
                    : null;
                const details = [vPrice, vStock].filter(Boolean).join(" • ");
                return (
                  <Text key={vIdx} variant="bodyXs" tone="subdued">
                    • {optLabel}
                    {details ? ` — ${details}` : ""}
                  </Text>
                );
              })}
              {product.variants.length > 3 && (
                <Text variant="bodyXs" tone="subdued">
                  +{product.variants.length - 3} more variant(s)
                </Text>
              )}
            </BlockStack>
          </Box>
        )}

        {actionFeedback && (
          <Banner tone={actionFeedback.tone} onDismiss={() => setActionFeedback(null)}>
            {actionFeedback.text}
          </Banner>
        )}

        {/* 3-Column Action Grid with Polaris spacing */}
        <InlineGrid columns={{ xs: 1, sm: 3 }} gap="200">
          {actions.map((action) => (
            <Tooltip key={action.key} content={action.tooltip} dismissOnMouseOut>
              <ActionButton
                size="slim"
                kind={action.kind}
                fullWidth
                icon={action.icon}
                accessibilityLabel={`${action.tooltip} for ${pTitle}`}
                loading={activeActionKey === action.key}
                disabled={disabled || Boolean(activeActionKey)}
                onClick={() => handleTriggerAction(action)}
              >
                {action.label}
              </ActionButton>
            </Tooltip>
          ))}

          {onViewDetails && (
            <Tooltip content="View full product details" dismissOnMouseOut>
              <ActionButton
                size="slim"
                kind="secondary"
                fullWidth
                icon={ViewIcon}
                accessibilityLabel={`View details for ${pTitle}`}
                disabled={disabled}
                onClick={() => onViewDetails(numericId || rawId, product)}
              >
                Details
              </ActionButton>
            </Tooltip>
          )}
        </InlineGrid>
      </BlockStack>
    </Box>
  );
}
