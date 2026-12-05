/* eslint-disable react/prop-types */
import { useEffect, useState, useCallback } from "react";
import {
  Modal,
  BlockStack,
  InlineStack,
  InlineGrid,
  Text,
  Badge,
  Box,
  Divider,
  Thumbnail,
  Banner,
  SkeletonBodyText,
  SkeletonDisplayText,
  SkeletonThumbnail,
  Icon,
} from "@shopify/polaris";
import {
  ImageIcon,
  AlertCircleIcon,
  AutomationIcon,
  InfoIcon,
  CashDollarIcon,
  InventoryIcon,
} from "@shopify/polaris-icons";
import { getProductDetails } from "../../api/agentChat";
import { ActionButton } from "./ActionButton";
import { normalizeAuditIssue } from "../../utils/auditFormatters";

export function ProductDetailsModal({
  open,
  productId,
  initialProduct = null,
  onClose,
}) {
  const [details, setDetails] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);

  const loadDetails = useCallback(async () => {
    if (!productId) return;
    setLoading(true);
    setError(null);
    try {
      const res = await getProductDetails(productId);
      setDetails(res?.product || res || null);
    } catch (err) {
      setError(err?.message || "Unable to retrieve product details. Please try again.");
    } finally {
      setLoading(false);
    }
  }, [productId]);

  useEffect(() => {
    if (open && productId) {
      setDetails(null);
      loadDetails();
    }
  }, [open, productId, loadDetails]);

  const product = details || initialProduct || {};
  const title = product.title || product.product_title || "Product Details";
  const score = product.health_score ?? product.readiness_score;
  const issues = Array.isArray(product.issues) ? product.issues : [];
  const recommendations = Array.isArray(product.recommendations) ? product.recommendations : [];
  const tags = Array.isArray(product.tags) ? product.tags : [];

  return (
    <Modal
      open={open}
      onClose={onClose}
      title={loading ? "Loading Product Details..." : title}
      size="large"
      primaryAction={{
        content: "Close",
        onAction: onClose,
      }}
    >
      <Modal.Section>
        {loading ? (
          <BlockStack gap="400">
            <InlineGrid columns={{ xs: "auto 1fr" }} gap="300" alignItems="center">
              <SkeletonThumbnail size="large" />
              <BlockStack gap="200">
                <SkeletonDisplayText size="small" />
                <SkeletonBodyText lines={2} />
              </BlockStack>
            </InlineGrid>
            <Divider />
            <SkeletonBodyText lines={5} />
          </BlockStack>
        ) : error ? (
          <BlockStack gap="300">
            <Banner tone="critical">{error}</Banner>
            <InlineStack>
              <ActionButton kind="primary" onClick={loadDetails}>
                Retry
              </ActionButton>
            </InlineStack>
          </BlockStack>
        ) : (
          <BlockStack gap="400">
            {/* Header Summary */}
            <Box padding="300" background="bg-surface-secondary" borderRadius="200">
              <InlineStack gap="300" blockAlign="center" wrap>
                {product.image_url ? (
                  <Thumbnail
                    source={product.image_url}
                    alt={product.image_alt_text || title}
                    size="large"
                  />
                ) : (
                  <Box
                    padding="300"
                    background="bg-surface"
                    borderRadius="200"
                    borderWidth="025"
                    borderColor="border"
                  >
                    <Icon source={ImageIcon} tone="subdued" />
                  </Box>
                )}

                <BlockStack gap="150">
                  <Text variant="headingMd" as="h3">
                    {title}
                  </Text>
                  <InlineStack gap="150" wrap>
                    {product.status && <Badge>{String(product.status).toUpperCase()}</Badge>}
                    {score !== undefined && score !== null && (
                      <Badge tone={score >= 80 ? "success" : score >= 50 ? "warning" : "critical"}>
                        Health Score: {score}/100
                      </Badge>
                    )}
                  </InlineStack>
                  <InlineStack gap="300" wrap>
                    {product.vendor && (
                      <Text variant="bodyXs" tone="subdued">
                        Vendor: {product.vendor}
                      </Text>
                    )}
                    {product.product_type && (
                      <Text variant="bodyXs" tone="subdued">
                        Type: {product.product_type}
                      </Text>
                    )}
                    {product.handle && (
                      <Text variant="bodyXs" tone="subdued">
                        Handle: {product.handle}
                      </Text>
                    )}
                  </InlineStack>
                </BlockStack>
              </InlineStack>
            </Box>

            {/* Commerce Metadata: Price, Inventory, Tags */}
            <InlineStack gap="300" wrap>
              <Box padding="250" background="bg-surface-secondary" borderRadius="200">
                <InlineStack gap="150" blockAlign="center">
                  <Icon source={CashDollarIcon} tone="success" />
                  <Text variant="bodySm" fontWeight="semibold">
                    Price: {product.price ? `$${product.price}` : "Not set"}
                  </Text>
                </InlineStack>
              </Box>

              <Box padding="250" background="bg-surface-secondary" borderRadius="200">
                <InlineStack gap="150" blockAlign="center">
                  <Icon source={InventoryIcon} tone="success" />
                  <Text variant="bodySm" fontWeight="semibold">
                    Inventory: {product.inventory !== null && product.inventory !== undefined ? product.inventory : "N/A"}
                  </Text>
                </InlineStack>
              </Box>

              <Box padding="250" background="bg-surface-secondary" borderRadius="200">
                <InlineStack gap="150" blockAlign="center" wrap>
                  <Icon source={InfoIcon} tone="success" />
                  <Text variant="bodySm" fontWeight="semibold">
                    Tags: {tags.length > 0 ? tags.join(", ") : "None"}
                  </Text>
                </InlineStack>
              </Box>
            </InlineStack>

            <Divider />

            {/* Description & SEO */}
            <BlockStack gap="250">
              <Text variant="headingSm" as="h4">
                Product Description
              </Text>
              <Box padding="300" background="bg-surface-secondary" borderRadius="200">
                <Text variant="bodySm" as="p">
                  {product.description_text || "No description provided in Shopify."}
                </Text>
              </Box>

              <Text variant="headingSm" as="h4">
                Search Engine Listing (SEO)
              </Text>
              <Box padding="300" background="bg-surface-secondary" borderRadius="200">
                <BlockStack gap="150">
                  <Text variant="bodySm">
                    <strong>SEO Title:</strong> {product.seo_title || "Missing"}
                  </Text>
                  <Text variant="bodySm">
                    <strong>Meta Description:</strong> {product.seo_description || "Missing"}
                  </Text>
                </BlockStack>
              </Box>
            </BlockStack>

            <Divider />

            {/* Detected Issues */}
            <BlockStack gap="200">
              <InlineStack gap="150" blockAlign="center">
                <Icon source={AlertCircleIcon} tone="critical" />
                <Text variant="headingSm" as="h4">
                  Detected Issues ({issues.length})
                </Text>
              </InlineStack>

              {issues.length === 0 ? (
                <Box padding="250" background="bg-surface-success-subdued" borderRadius="200">
                  <Text variant="bodySm" tone="success">
                    No issues detected. This product meets commerce readiness standards.
                  </Text>
                </Box>
              ) : (
                <BlockStack gap="150">
                  {issues.map((rawIss, idx) => {
                    const iss = normalizeAuditIssue(rawIss, idx);
                    return (
                      <Box key={iss.key} padding="250" background="bg-surface-critical-subdued" borderRadius="200">
                        <InlineStack gap="150" blockAlign="center" wrap>
                          <Badge size="small" tone={iss.tone}>
                            {iss.fieldLabel || "Issue"}
                          </Badge>
                          <Text variant="bodySm">{iss.explanation}</Text>
                        </InlineStack>
                      </Box>
                    );
                  })}
                </BlockStack>
              )}
            </BlockStack>

            {/* Smart Recommendations */}
            {recommendations.length > 0 && (
              <>
                <Divider />
                <BlockStack gap="200">
                  <InlineStack gap="150" blockAlign="center">
                    <Icon source={AutomationIcon} tone="success" />
                    <Text variant="headingSm" as="h4">
                      Improvement Recommendations
                    </Text>
                  </InlineStack>
                  <BlockStack gap="150">
                    {recommendations.map((rec, idx) => (
                      <Box key={idx} padding="200" background="bg-surface-secondary" borderRadius="150">
                        <InlineStack gap="150" blockAlign="center" wrap>
                          <Badge size="small" tone={rec.priority === "critical" ? "critical" : "info"}>
                            {String(rec.priority || "recommended").toUpperCase()}
                          </Badge>
                          <Text variant="bodySm">
                            {rec.order || idx + 1}. {rec.recommendation || rec}
                          </Text>
                        </InlineStack>
                      </Box>
                    ))}
                  </BlockStack>
                </BlockStack>
              </>
            )}
          </BlockStack>
        )}
      </Modal.Section>
    </Modal>
  );
}
