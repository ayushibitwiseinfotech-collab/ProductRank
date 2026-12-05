/* eslint-disable react/prop-types */
import { useState, useEffect, useCallback } from "react";
import {
  Card,
  BlockStack,
  InlineStack,
  Text,
  Badge,
  Box,
  Banner,
  SkeletonBodyText,
  Divider,
  Icon,
} from "@shopify/polaris";
import {
  ChartVerticalIcon,
  AutomationIcon,
  ViewIcon,
  RefreshIcon,
  ImageIcon,
  CheckCircleIcon,
} from "@shopify/polaris-icons";
import { getCatalogIntelligence } from "../../api/agentChat";
import { ActionButton } from "../chat/ActionButton";

const PRIORITY_TONE = {
  critical: "critical",
  high: "warning",
  medium: "info",
  low: "success",
};

export function ProductIntelligenceCenter({
  onViewDetails,
  onImproveProduct,
  isActionLoading = false,
}) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [visibleCount, setVisibleCount] = useState(15);

  const loadIntelligence = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await getCatalogIntelligence();
      setData(res);
    } catch (err) {
      setError(err?.message || "Unable to load Product Intelligence Center.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadIntelligence();
  }, [loadIntelligence]);

  const summary = data?.summary || {};
  const products = Array.isArray(data?.products) ? data.products : [];
  const priorityCounts = summary.priority_counts || {};

  return (
    <Card roundedAbove="sm" padding="400">
      <BlockStack gap="400">
        <InlineStack align="space-between" blockAlign="center" wrap gap="200">
          <InlineStack gap="200" blockAlign="center">
            <Box
              background="bg-surface-success-subdued"
              padding="150"
              borderRadius="full"
            >
              <Icon source={ChartVerticalIcon} tone="success" />
            </Box>
            <BlockStack gap="050">
              <Text variant="headingMd" as="h2">
                Product Intelligence Center
              </Text>
              <Text variant="bodyXs" tone="subdued">
                Live Health Scores, Smart Priorities, and Verified Improvement Tracking
              </Text>
            </BlockStack>
          </InlineStack>

          <ActionButton
            size="slim"
            kind="secondary"
            icon={RefreshIcon}
            onClick={loadIntelligence}
            loading={loading}
          >
            Refresh Analysis
          </ActionButton>
        </InlineStack>

        <Divider />

        {error && (
          <Banner tone="critical" onDismiss={() => setError(null)}>
            {error}
          </Banner>
        )}

        {loading && !data ? (
          <BlockStack gap="300">
            <SkeletonBodyText lines={3} />
            <SkeletonBodyText lines={5} />
          </BlockStack>
        ) : (
          <>
            {/* Summary Metrics */}
            <Box padding="300" background="bg-surface-secondary" borderRadius="200">
              <InlineStack gap="300" align="space-between" wrap>
                <BlockStack gap="050">
                  <Text variant="bodyXs" tone="subdued">
                    Average Health Score
                  </Text>
                  <Text variant="headingLg" as="p">
                    {summary.average_health_score ?? 0}/100
                  </Text>
                </BlockStack>

                <BlockStack gap="050">
                  <Text variant="bodyXs" tone="subdued">
                    Catalog Inspected
                  </Text>
                  <Text variant="headingLg" as="p">
                    {summary.total_products ?? 0}
                  </Text>
                </BlockStack>

                <BlockStack gap="050">
                  <Text variant="bodyXs" tone="subdued">
                    Needing Attention
                  </Text>
                  <Text variant="headingLg" as="p">
                    {summary.products_needing_attention ?? 0}
                  </Text>
                </BlockStack>

                <BlockStack gap="050">
                  <Text variant="bodyXs" tone="subdued">
                    Verified Improvements
                  </Text>
                  <Text variant="headingLg" as="p">
                    {summary.completed_improvements ?? 0}
                  </Text>
                </BlockStack>
              </InlineStack>
            </Box>

            <InlineStack gap="150" wrap>
              <Badge tone="critical">Critical: {priorityCounts.critical || 0}</Badge>
              <Badge tone="warning">High: {priorityCounts.high || 0}</Badge>
              <Badge tone="info">Medium: {priorityCounts.medium || 0}</Badge>
              <Badge tone="success">Low: {priorityCounts.low || 0}</Badge>
            </InlineStack>

            {/* Prioritized Product List */}
            {products.length === 0 ? (
              <Box padding="400" background="bg-surface-secondary" borderRadius="200">
                <Text variant="bodyMd" tone="subdued" alignment="center">
                  No Shopify products found for this store yet.
                </Text>
              </Box>
            ) : (
              <BlockStack gap="250">
                {products.slice(0, visibleCount).map((item) => {
                  const tracking = item.improvement_tracking || {};
                  const recs = Array.isArray(item.recommendations)
                    ? item.recommendations
                    : [];

                  return (
                    <Box
                      key={item.product_id || item.title}
                      padding="300"
                      background="bg-surface"
                      borderRadius="200"
                      borderWidth="025"
                      borderColor="border"
                    >
                      <BlockStack gap="250">
                        <InlineStack align="space-between" blockAlign="start" wrap gap="200">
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
                              {item.image_url ? (
                                <img
                                  src={item.image_url}
                                  alt={item.image_alt_text || item.title}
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
                                <Text variant="bodyMd" fontWeight="semibold">
                                  {item.title}
                                </Text>
                              <InlineStack gap="150" wrap>
                                {item.handle && (
                                  <Text variant="bodyXs" tone="subdued">
                                    /{item.handle}
                                  </Text>
                                )}
                                <Badge
                                  size="small"
                                  tone={
                                    item.health_score >= 80
                                      ? "success"
                                      : item.health_score >= 50
                                      ? "warning"
                                      : "critical"
                                  }
                                >
                                  Health Score: {item.health_score}/100
                                </Badge>
                                <Badge
                                  size="small"
                                  tone={PRIORITY_TONE[item.priority] || "info"}
                                >
                                  {String(item.priority || "medium").toUpperCase()} PRIORITY
                                </Badge>
                              </InlineStack>
                              </BlockStack>
                            </div>
                          </InlineStack>

                          {/* Improvement Tracking */}
                          <InlineStack gap="150" wrap>
                            {tracking.completed_count > 0 ? (
                              <Badge tone="success" size="small">
                                {tracking.original_health_score} → {tracking.latest_health_score} ({tracking.completed_count} verified)
                              </Badge>
                            ) : (
                              <Badge tone="info" size="small">
                                {tracking.remaining_issue_count ?? item.issue_count} remaining issue(s)
                              </Badge>
                            )}
                          </InlineStack>
                        </InlineStack>

                        {/* Smart Recommendations */}
                        {recs.length > 0 ? (
                          <Box padding="200" background="bg-surface-secondary" borderRadius="150">
                            <BlockStack gap="100">
                              <Text variant="bodyXs" fontWeight="bold" tone="subdued">
                                PRIORITIZED RECOMMENDATIONS
                              </Text>
                              {recs.slice(0, 4).map((rec, idx) => (
                                <Text key={idx} variant="bodySm">
                                  {rec.order || idx + 1}. {rec.recommendation}
                                </Text>
                              ))}
                            </BlockStack>
                          </Box>
                        ) : (
                          <InlineStack gap="100" blockAlign="center">
                            <Icon source={CheckCircleIcon} tone="success" />
                            <Text variant="bodySm" tone="success">
                              All primary readiness checks passed.
                            </Text>
                          </InlineStack>
                        )}

                        <InlineStack gap="200" wrap>
                          {item.issue_count > 0 && onImproveProduct && (
                            <ActionButton
                              size="slim"
                              kind="primary"
                              icon={AutomationIcon}
                              disabled={isActionLoading || !item.product_id}
                              onClick={() => onImproveProduct(item)}
                            >
                              Improve in Chat
                            </ActionButton>
                          )}
                          {onViewDetails && (
                            <ActionButton
                              size="slim"
                              kind="secondary"
                              icon={ViewIcon}
                              onClick={() => onViewDetails(item.product_id, item)}
                            >
                              View Details
                            </ActionButton>
                          )}
                        </InlineStack>
                      </BlockStack>
                    </Box>
                  );
                })}

                {products.length > visibleCount && (
                  <InlineStack align="center">
                    <ActionButton
                      size="slim"
                      kind="secondary"
                      onClick={() => setVisibleCount((prev) => prev + 20)}
                    >
                      Show more ({products.length - visibleCount} remaining)
                    </ActionButton>
                  </InlineStack>
                )}
              </BlockStack>
            )}
          </>
        )}
      </BlockStack>
    </Card>
  );
}
