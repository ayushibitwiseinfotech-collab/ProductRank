/* eslint-disable react/prop-types */
import {
  Box,
  BlockStack,
  InlineStack,
  Text,
  Badge,
  Divider,
  Icon,
} from "@shopify/polaris";
import {
  AlertCircleIcon,
  AlertTriangleIcon,
  AutomationIcon,
  ImageIcon,
  CheckCircleIcon,
} from "@shopify/polaris-icons";
import { ActionButton } from "./ActionButton";

export function ProductInspectionCard({ result, onActionClick }) {
  if (!result || result.is_price_analysis) return null;

  const productTitle =
    result.product_title ||
    result.current_product_title ||
    result.product_details?.title ||
    result.product?.title ||
    "Product";

  const score = Number(
    result.readiness_score ?? result.product?.readiness_score ?? 0
  );
  const isReady = Boolean(result.is_ready ?? result.product?.is_ready ?? score >= 80);

  const featuredImg = result.product_details?.featuredImage || result.product?.featuredImage || {};
  const imgNodes =
    result.product_details?.images?.nodes ||
    result.product?.images?.nodes ||
    [];
  const firstImg = Array.isArray(imgNodes) && imgNodes[0] ? imgNodes[0] : {};
  const mediaNodes = result.product_details?.media?.nodes || [];
  const firstMediaImg =
    Array.isArray(mediaNodes) && mediaNodes[0]?.image
      ? mediaNodes[0].image
      : {};

  const imageUrl =
    result.image_url ||
    featuredImg.url ||
    firstImg.url ||
    firstMediaImg.url ||
    null;

  const imageAltText = (
    result.image_alt_text ||
    featuredImg.altText ||
    firstImg.altText ||
    firstMediaImg.altText ||
    ""
  ).trim();

  const rawProductId =
    result.product_id ||
    result.current_product_id ||
    result.product?.numeric_product_id ||
    result.product?.product_id ||
    result.product?.id ||
    result.product_details?.numeric_product_id ||
    result.product_details?.product_id ||
    result.product_details?.id ||
    "";

  const productId = String(rawProductId)
    .trim()
    .replace(/^gid:\/\/shopify\/Product\//i, "")
    .split("/")
    .pop();

  const triggerProductAction = (query, targetFields) => {
    if (!onActionClick || !productId) return false;

    return onActionClick(query, {
      scope: "specific_product",
      product_ids: [productId],
      target_fields: targetFields,
    });
  };

  const missingItems = Array.isArray(result.missing_items)
    ? result.missing_items
    : [];
  const weakItems = Array.isArray(result.weak_items) ? result.weak_items : [];
  const recommendations = Array.isArray(result.recommendations)
    ? result.recommendations
    : [];

  const statusTone = isReady ? "success" : score >= 50 ? "attention" : "critical";
  const statusLabel = isReady
    ? "Ready"
    : score >= 50
    ? "Needs Attention"
    : "Critical";

  return (
    <BlockStack gap="300">
      <Text variant="headingSm" as="h3">
        Product Readiness Inspection
      </Text>

      {/* TOP SECTION: Actual Product Image, Title, Readiness Score & Status */}
      <Box
        padding="300"
        background="bg-surface-secondary"
        borderRadius="200"
      >
        <InlineStack gap="300" blockAlign="center" wrap>
          <div
            style={{
              width: 104,
              height: 104,
              minWidth: 104,
              flexShrink: 0,
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              overflow: "hidden",
              border: "1px solid var(--p-color-border)",
              borderRadius: "8px",
              background: "var(--p-color-bg-surface)",
              padding: "6px",
              boxSizing: "border-box",
            }}
          >
            {imageUrl ? (
              <img
                src={imageUrl}
                alt={imageAltText || productTitle}
                loading="lazy"
                style={{
                  width: "100%",
                  height: "100%",
                  objectFit: "contain",
                  display: "block",
                }}
              />
            ) : (
              <BlockStack gap="100" inlineAlign="center">
                <Icon source={ImageIcon} tone="subdued" />
                <Text variant="bodyXs" tone="subdued">
                  No image
                </Text>
              </BlockStack>
            )}
          </div>

          <div style={{ minWidth: 0, flex: 1 }}>
            <BlockStack gap="150">
            <Text variant="headingMd" as="h4">
              {productTitle}
            </Text>
            <InlineStack gap="200" blockAlign="center" wrap>
              <Text variant="bodySm" fontWeight="semibold">
                Readiness Score: {score}%
              </Text>
              <Badge tone={statusTone} size="small">
                {statusLabel}
              </Badge>
            </InlineStack>
            </BlockStack>
          </div>
        </InlineStack>
      </Box>

      {/* MISSING INFORMATION */}
      {missingItems.length > 0 && (
        <Box
          padding="300"
          background="bg-surface-critical-subdued"
          borderRadius="200"
        >
          <BlockStack gap="150">
            <InlineStack gap="100" blockAlign="center">
              <Icon source={AlertCircleIcon} tone="critical" />
              <Text variant="bodyXs" fontWeight="bold" tone="critical">
                MISSING INFORMATION
              </Text>
            </InlineStack>
            <BlockStack gap="100">
              {missingItems.map((item, idx) => (
                <Text key={idx} variant="bodySm" as="p">
                  • {item}
                </Text>
              ))}
            </BlockStack>
          </BlockStack>
        </Box>
      )}

      {/* WEAK CONTENT */}
      {weakItems.length > 0 && (
        <Box
          padding="300"
          background="bg-surface-warning-subdued"
          borderRadius="200"
        >
          <BlockStack gap="150">
            <InlineStack gap="100" blockAlign="center">
              <Icon source={AlertTriangleIcon} tone="caution" />
              <Text variant="bodyXs" fontWeight="bold" tone="caution">
                WEAK CONTENT
              </Text>
            </InlineStack>
            <BlockStack gap="100">
              {weakItems.map((item, idx) => (
                <Text key={idx} variant="bodySm" as="p">
                  • {item}
                </Text>
              ))}
            </BlockStack>
          </BlockStack>
        </Box>
      )}

      {/* IMPROVEMENT RECOMMENDATIONS */}
      {recommendations.length > 0 && (
        <Box
          padding="300"
          background="bg-surface-secondary"
          borderRadius="200"
        >
          <BlockStack gap="150">
            <InlineStack gap="100" blockAlign="center">
              <Icon source={AutomationIcon} tone="success" />
              <Text variant="bodyXs" fontWeight="bold" tone="success">
                IMPROVEMENT RECOMMENDATIONS
              </Text>
            </InlineStack>
            <BlockStack gap="100">
              {recommendations.map((rec, idx) => (
                <Text key={idx} variant="bodySm" as="p">
                  • {rec}
                </Text>
              ))}
            </BlockStack>
          </BlockStack>
        </Box>
      )}

      {missingItems.length === 0 && weakItems.length === 0 && (
        <Box
          padding="300"
          background="bg-surface-success-subdued"
          borderRadius="200"
        >
          <InlineStack gap="150" blockAlign="center">
            <Icon source={CheckCircleIcon} tone="success" />
            <Text variant="bodySm" tone="success" fontWeight="medium">
              All primary content fields meet readiness standards.
            </Text>
          </InlineStack>
        </Box>
      )}

      {/* NEXT STEP */}
      {(missingItems.length > 0 || weakItems.length > 0 || recommendations.length > 0) && (
        <>
          <Divider />
          <BlockStack gap="200">
            <Text variant="bodyXs" fontWeight="bold" tone="subdued">
              NEXT STEP
            </Text>
            <Text variant="bodySm" fontWeight="medium">
              Which issues would you like me to improve?
            </Text>
            {onActionClick && (
              <InlineStack gap="150" wrap>
                <ActionButton
                  size="slim"
                  kind="primary"
                  disabled={!productId}
                  onClick={() =>
                    triggerProductAction(
                      `Fix all issues for ${productTitle}`,
                      ["descriptionHtml", "seo", "tags", "title", "media", "productType"]
                    )
                  }
                >
                  Fix All Issues
                </ActionButton>
                <ActionButton
                  size="slim"
                  kind="secondary"
                  disabled={!productId}
                  onClick={() =>
                    triggerProductAction(
                      `Improve description for ${productTitle}`,
                      ["descriptionHtml"]
                    )
                  }
                >
                  Improve Description
                </ActionButton>
                <ActionButton
                  size="slim"
                  kind="secondary"
                  disabled={!productId}
                  onClick={() =>
                    triggerProductAction(`Improve SEO for ${productTitle}`, ["seo"])
                  }
                >
                  Improve SEO
                </ActionButton>
                <ActionButton
                  size="slim"
                  kind="secondary"
                  disabled={!productId}
                  onClick={() =>
                    triggerProductAction(
                      `Suggest a better image for ${productTitle}`,
                      ["media"]
                    )
                  }
                >
                  Suggest Image
                </ActionButton>
              </InlineStack>
            )}
          </BlockStack>
        </>
      )}
    </BlockStack>
  );
}
