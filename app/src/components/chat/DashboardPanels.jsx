/* eslint-disable react/prop-types */
import { useState, useEffect } from "react";
import {
  Card,
  BlockStack,
  InlineStack,
  InlineGrid,
  Text,
  Badge,
  Box,
  Divider,
  Tabs,
  Icon,
  Banner,
  Collapsible,
  Modal,
  Button,
  Spinner,
} from "@shopify/polaris";
import {
  ShieldCheckMarkIcon,
  AutomationIcon,
  CheckCircleIcon,
  ChevronDownIcon,
  ChevronUpIcon,
  KeyIcon,
} from "@shopify/polaris-icons";
import { ActionButton } from "./ActionButton";
import { getAIUsage } from "../../api/products";
import { getAiManagerEligibility } from "../../api/aiManager";
import UniversalAIProviderModal from "../ai/UniversalAIProviderModal";
import { buildMerchantRuleViewModel } from "../../utils/ruleMetadata";
import {
  filterCatalogProductsByCategory,
} from "../../utils/catalogHealth";


export function DashboardPanels({
  catalogProducts = [],
  rules = [],
  rulesError = null,
  isRulesLoading = false,
  onRetryRules = null,
  onOpenRules,
  onToggleRule,
  onViewProductDetails,
  onSelectTip,
  onProductAction,
  isLoading,
}) {
  const [selectedTab, setSelectedTab] = useState(0);
  const [aiUsage, setAiUsage] = useState(null);
  const [busyRuleId, setBusyRuleId] = useState(null);
  const [confirmDisableId, setConfirmDisableId] = useState(null);
  const [expandedRuleId, setExpandedRuleId] = useState(null);
  const [ruleFeedback, setRuleFeedback] = useState(null);
  const [activeHealthFilter, setActiveHealthFilter] = useState(null);
  const [providerModalOpen, setProviderModalOpen] = useState(false);
  const [checkingPro, setCheckingPro] = useState(false);
  const [proAccessError, setProAccessError] = useState(null);

  const handleOpenProviderManager = async () => {
    setProAccessError(null);
    setCheckingPro(true);
    try {
      const eligibility = await getAiManagerEligibility();
      if (eligibility?.eligible) {
        setProviderModalOpen(true);
      } else {
        setProAccessError(
          eligibility?.reason ||
            "Universal AI Provider Manager is available exclusively on the PRO plan."
        );
      }
    } catch (err) {
      setProAccessError(
        err?.message || "Unable to verify PRO subscription eligibility right now."
      );
    } finally {
      setCheckingPro(false);
    }
  };

  useEffect(() => {
    if (selectedTab !== 4 || aiUsage !== null) return undefined;
    let mounted = true;
    getAIUsage()
      .then((res) => {
        if (mounted) setAiUsage(res);
      })
      .catch((err) => {
        // Optional telemetry; never retry on 401/403 or unavailable endpoint
        if (mounted && (err?.status === 401 || err?.status === 403)) {
          setAiUsage(null);
        }
      });
    return () => {
      mounted = false;
    };
  }, [selectedTab, aiUsage]);


  const filteredHealthProducts = filterCatalogProductsByCategory(
    catalogProducts,
    activeHealthFilter
  );

  const healthFilterMeta = {
    critical: { title: "Critical Products", tone: "critical" },
    warning: { title: "Warning Products", tone: "warning" },
    healthy: { title: "Healthy Products", tone: "success" },
  };

  const productRules = rules.filter((r) =>
    ["title", "description", "brand_voice", "general"].includes(
      String(r.category || "general").toLowerCase()
    )
  );
  const seoRules = rules.filter(
    (r) => String(r.category || "").toLowerCase() === "seo"
  );
  const imageRules = rules.filter(
    (r) => String(r.category || "").toLowerCase() === "image"
  );

  const countLabel = (list) =>
    rulesError && rules.length === 0 ? "—" : list.length;

  const tabs = [
    { id: "product-rules", content: `Product Rules (${countLabel(productRules)})` },
    { id: "seo-rules", content: `SEO Rules (${countLabel(seoRules)})` },
    { id: "image-rules", content: `Image Rules (${countLabel(imageRules)})` },
    { id: "security", content: "Security" },
    { id: "ai-usage", content: "AI Usage" },
  ];

  const handleToggleRuleClick = async (vm) => {
    if (!vm.isConfigurable || !onToggleRule || busyRuleId) return;
    if (vm.status.isActive && confirmDisableId !== vm.ruleId) {
      setConfirmDisableId(vm.ruleId);
      setRuleFeedback(null);
      return;
    }
    setBusyRuleId(vm.ruleId);
    setConfirmDisableId(null);
    setRuleFeedback(null);
    try {
      const ok = await onToggleRule(vm.ruleId, !vm.status.isActive);
      if (ok !== false) {
        setRuleFeedback({
          tone: "success",
          text: `${vm.displayName} is now ${!vm.status.isActive ? "Active" : "Inactive"}.`,
        });
      } else {
        setRuleFeedback({
          tone: "critical",
          text: `Unable to update ${vm.displayName}. Please try again.`,
        });
      }
    } catch (err) {
      setRuleFeedback({
        tone: "critical",
        text: err?.message || `Unable to update ${vm.displayName}.`,
      });
    } finally {
      setBusyRuleId(null);
    }
  };

  const renderRuleList = (list, emptyText, enforcementText) => (
    <BlockStack gap="200">
      <Text variant="bodyXs" tone="subdued">
        {enforcementText}
      </Text>
      {rulesError && (
        <Banner
          tone="critical"
          action={onRetryRules ? { content: "Retry", onAction: onRetryRules } : undefined}
        >
          <Text variant="bodyXs" as="p">
            {rulesError}
          </Text>
        </Banner>
      )}
      {isRulesLoading && list.length === 0 ? (
        <InlineStack gap="200" blockAlign="center">
          <Spinner size="small" />
          <Text variant="bodySm" tone="subdued">
            Loading store rules...
          </Text>
        </InlineStack>
      ) : list.length === 0 && !rulesError ? (
        <Box padding="250" background="bg-surface-secondary" borderRadius="200">
          <Text variant="bodySm" tone="subdued">
            {emptyText}
          </Text>
        </Box>
      ) : (
        <BlockStack gap="200">
          {list.map((r, idx) => {
            const vm = buildMerchantRuleViewModel(r);
            const key = vm.ruleId || `rule-${idx}`;
            const isExpanded = expandedRuleId === key;
            const isBusy = busyRuleId === vm.ruleId;
            const isConfirmingDisable = confirmDisableId === vm.ruleId;

            return (
              <Box
                key={key}
                padding="250"
                background="bg-surface-secondary"
                borderRadius="200"
                borderWidth="025"
                borderColor="border"
              >
                <BlockStack gap="150">
                  <InlineStack align="space-between" blockAlign="center" wrap gap="150">
                    <InlineStack gap="150" blockAlign="center">
                      <Icon
                        source={CheckCircleIcon}
                        tone={vm.status.isActive ? "success" : "subdued"}
                      />
                      <Text variant="bodySm" fontWeight="semibold">
                        {vm.displayName}
                      </Text>
                    </InlineStack>
                    <Badge size="small" tone={vm.status.tone}>
                      {vm.status.label}
                    </Badge>
                  </InlineStack>

                  <Text variant="bodyXs" tone={vm.status.isActive ? "base" : "subdued"}>
                    {vm.description}
                  </Text>

                  {vm.createdLabel && (
                    <Text variant="bodyXs" tone="subdued">
                      {vm.createdLabel}
                    </Text>
                  )}

                  {isConfirmingDisable ? (
                    <InlineStack align="space-between" blockAlign="center" wrap gap="150">
                      <Text variant="bodyXs" tone="critical" fontWeight="semibold">
                        Disable this active rule?
                      </Text>
                      <InlineStack gap="100">
                        <ActionButton
                          size="micro"
                          kind="critical"
                          loading={isBusy}
                          onClick={() => handleToggleRuleClick(vm)}
                        >
                          Confirm Disable
                        </ActionButton>
                        <ActionButton
                          size="micro"
                          kind="secondary"
                          disabled={isBusy}
                          onClick={() => setConfirmDisableId(null)}
                        >
                          Cancel
                        </ActionButton>
                      </InlineStack>
                    </InlineStack>
                  ) : (
                    <InlineStack align="space-between" blockAlign="center" wrap gap="150">
                      <ActionButton
                        size="micro"
                        kind="secondary"
                        icon={isExpanded ? ChevronUpIcon : ChevronDownIcon}
                        onClick={() => setExpandedRuleId(isExpanded ? null : key)}
                      >
                        {isExpanded ? "Hide details" : "Rule details"}
                      </ActionButton>

                      {vm.isConfigurable && onToggleRule && (
                        <ActionButton
                          size="micro"
                          kind={vm.status.isActive ? "secondary" : "primary"}
                          loading={isBusy}
                          disabled={Boolean(busyRuleId)}
                          onClick={() => handleToggleRuleClick(vm)}
                        >
                          {vm.status.isActive ? "Disable" : "Enable"}
                        </ActionButton>
                      )}
                    </InlineStack>
                  )}

                  <Collapsible open={isExpanded} id={`panel-rule-${key}`}>
                    <Box paddingBlockStart="150">
                      <BlockStack gap="100">
                        <Divider />
                        <Text variant="bodyXs" tone="subdued">
                          <strong>Where it applies:</strong> {vm.appliesTo.join(", ")}
                        </Text>
                        <Text variant="bodyXs" tone="subdued">
                          <strong>When it runs:</strong> {vm.whenItRuns}
                        </Text>
                        <Text variant="bodyXs" tone="subdued">
                          <strong>Implementation area:</strong> {vm.implementationArea}
                        </Text>
                      </BlockStack>
                    </Box>
                  </Collapsible>
                </BlockStack>
              </Box>
            );
          })}
        </BlockStack>
      )}
    </BlockStack>
  );

  return (
    <>
    <InlineGrid columns={{ xs: 1, lg: 2 }} gap="400">
      {/* 2. Rules & Help */}
      <Card roundedAbove="sm" padding="400">
        <BlockStack gap="300">
          <InlineStack align="space-between" blockAlign="center">
            <InlineStack gap="150" blockAlign="center">
              <Icon source={ShieldCheckMarkIcon} tone="success" />
              <Text variant="headingSm" as="h3">
                Rules & Help
              </Text>
            </InlineStack>
            {onOpenRules && (
              <ActionButton size="slim" kind="secondary" onClick={onOpenRules}>
                Manage Rules
              </ActionButton>
            )}
          </InlineStack>

          <Text variant="bodyXs" tone="subdued">
            Manage product quality rules and understand how ProductRank evaluates your catalog.
          </Text>

          {ruleFeedback && (
            <Banner tone={ruleFeedback.tone} onDismiss={() => setRuleFeedback(null)}>
              {ruleFeedback.text}
            </Banner>
          )}

          <Tabs tabs={tabs} selected={selectedTab} onSelect={setSelectedTab} fitted>
            <Box paddingBlockStart="300">
              {selectedTab === 0 &&
                renderRuleList(
                  productRules,
                  "No custom Product Title or Description rules active.",
                  "Enforced during product audits, title polishing, and description rewriting."
                )}
              {selectedTab === 1 &&
                renderRuleList(
                  seoRules,
                  "No custom SEO rules active.",
                  "Enforced when generating SEO titles and meta descriptions."
                )}
              {selectedTab === 2 &&
                renderRuleList(
                  imageRules,
                  "No custom Image guidelines active.",
                  "Enforced during image quality reviews and alt-text recommendations."
                )}
              {selectedTab === 3 && (
                <BlockStack gap="150">
                  <Badge tone="success">Merchant Approval Required</Badge>
                  <Text variant="bodySm" tone="subdued">
                    Read-only audits never mutate Shopify. All product updates require explicit merchant approval, Ed25519/session verification, and post-mutation read-back verification.
                  </Text>
                </BlockStack>
              )}
              {selectedTab === 4 && (
                <BlockStack gap="150">
                  <InlineGrid columns={2} gap="200">
                    <Box padding="200" background="bg-surface-secondary" borderRadius="150">
                      <Text variant="bodyXs" tone="subdued">
                        Total Requests
                      </Text>
                      <Text variant="headingSm" as="p">
                        {aiUsage?.total_requests ?? aiUsage?.requests ?? 0}
                      </Text>
                    </Box>
                    <Box padding="200" background="bg-surface-secondary" borderRadius="150">
                      <Text variant="bodyXs" tone="subdued">
                        Total Tokens
                      </Text>
                      <Text variant="headingSm" as="p">
                        {aiUsage?.total_tokens ?? aiUsage?.tokens ?? 0}
                      </Text>
                    </Box>
                  </InlineGrid>
                  <Text variant="bodyXs" tone="subdued">
                    AI usage is tracked per connected Shopify store with automatic provider failover.
                  </Text>
                  <Button
                    size="slim"
                    icon={KeyIcon}
                    loading={checkingPro}
                    disabled={checkingPro}
                    onClick={handleOpenProviderManager}
                  >
                    Configure AI Provider
                  </Button>
                  {proAccessError && (
                    <Banner
                      tone="warning"
                      action={{ content: "View Billing & Plans", url: "/app/billing" }}
                      onDismiss={() => setProAccessError(null)}
                    >
                      <Text as="p" variant="bodyXs">
                        {proAccessError}
                      </Text>
                    </Banner>
                  )}
                </BlockStack>
              )}
            </Box>
          </Tabs>
        </BlockStack>
      </Card>

      {/* 3. Quick Tips */}
      <Card roundedAbove="sm" padding="400">
        <BlockStack gap="300">
          <InlineStack gap="150" blockAlign="center">
            <Icon source={AutomationIcon} tone="success" />
            <Text variant="headingSm" as="h3">
              Quick Tips
            </Text>
          </InlineStack>

          <Divider />

          <Text variant="bodyXs" tone="subdued">
            Click any example instruction below to run it immediately in Agent Chat.
          </Text>

          <BlockStack gap="300">
            {[
              {
                category: "Catalog Audit",
                tips: [
                  { label: "Audit my entire product catalog", query: "Audit my entire product catalog" },
                  { label: "Find products with missing SEO information", query: "Find products with missing SEO information" },
                  { label: "Find products with low inventory", query: "Find products with low inventory" },
                ],
              },
              {
                category: "SEO Optimization",
                tips: [
                  { label: "Find products with weak titles", query: "Find products with weak titles" },
                  { label: "Improve product descriptions", query: "Improve product descriptions" },
                  { label: "Identify missing meta descriptions", query: "Identify missing meta descriptions" },
                ],
              },
              {
                category: "Product Quality",
                tips: [
                  { label: "Find products with missing images", query: "Find products with missing images" },
                  { label: "Identify incomplete product information", query: "Identify incomplete product information" },
                  { label: "Find products that need optimization", query: "Find products that need optimization" },
                ],
              },
            ].map((group) => (
              <BlockStack key={group.category} gap="150">
                <Text variant="headingXs" as="h4" tone="subdued">
                  {group.category}
                </Text>
                <BlockStack gap="150">
                  {group.tips.map((tip) => (
                    <ActionButton
                      key={tip.label}
                      size="slim"
                      kind="secondary"
                      fullWidth
                      disabled={isLoading}
                      onClick={() => onSelectTip?.(tip.query)}
                    >
                      {tip.label}
                    </ActionButton>
                  ))}
                </BlockStack>
              </BlockStack>
            ))}
          </BlockStack>
        </BlockStack>
      </Card>
    </InlineGrid>

    {activeHealthFilter && (
      <Modal
        open={Boolean(activeHealthFilter)}
        onClose={() => setActiveHealthFilter(null)}
        title={`${healthFilterMeta[activeHealthFilter]?.title || "Products"} (${filteredHealthProducts.length})`}
        secondaryActions={[
          {
            content: "Close",
            onAction: () => setActiveHealthFilter(null),
          },
        ]}
      >
        <Modal.Section>
          {filteredHealthProducts.length === 0 ? (
            <Banner tone="info">
              No products in this health category for the current audit.
            </Banner>
          ) : (
            <BlockStack gap="300">
              {filteredHealthProducts.map((product) => {
                const pid = product.product_id || product.product_gid || product.title;
                const issueList = Array.isArray(product.issues) ? product.issues : [];
                return (
                  <Box
                    key={pid}
                    padding="300"
                    background="bg-surface-secondary"
                    borderRadius="200"
                    borderWidth="025"
                    borderColor="border"
                  >
                    <BlockStack gap="150">
                      <InlineStack align="space-between" blockAlign="center" wrap gap="200">
                        <Text variant="bodyMd" fontWeight="semibold">
                          {product.title}
                        </Text>
                        <InlineStack gap="150" blockAlign="center">
                          <Badge tone={healthFilterMeta[activeHealthFilter]?.tone || "info"}>
                            {activeHealthFilter.toUpperCase()}
                          </Badge>
                          <Badge tone="info">
                            {`${product.health_score ?? 0}/100`}
                          </Badge>
                        </InlineStack>
                      </InlineStack>

                      {issueList.length === 0 ? (
                        <Text variant="bodyXs" tone="success">
                          All core product and SEO checks passed.
                        </Text>
                      ) : (
                        <BlockStack gap="050">
                          {issueList.slice(0, 4).map((iss, idx) => (
                            <Text key={idx} variant="bodyXs" tone="subdued">
                              • {iss.issue || iss.field || "Needs review"}
                            </Text>
                          ))}
                        </BlockStack>
                      )}

                      {(onViewProductDetails || onProductAction) && (
                        <InlineStack align="end" gap="200" wrap>
                          {onViewProductDetails && product.product_id && (
                            <ActionButton
                              size="micro"
                              kind="secondary"
                              onClick={() => {
                                setActiveHealthFilter(null);
                                onViewProductDetails(product);
                              }}
                            >
                              View Details
                            </ActionButton>
                          )}

                          {onProductAction && (
                            <ActionButton
                              size="micro"
                              kind="primary"
                              disabled={
                                isLoading ||
                                !String(product.product_id || product.product_gid || "")
                                  .trim()
                              }
                              onClick={() => {
                                const rawId = String(
                                  product.product_id || product.product_gid || ""
                                ).trim();

                                const productId = rawId
                                  .replace(/^gid:\/\/shopify\/Product\//i, "")
                                  .split("/")
                                  .pop();

                                if (!productId) return;

                                setActiveHealthFilter(null);
                                onProductAction(
                                  `Fix all issues for ${product.title || "this product"}`,
                                  {
                                    scope: "specific_product",
                                    product_ids: [productId],
                                    target_fields: [
                                      "descriptionHtml",
                                      "seo",
                                      "tags",
                                      "title",
                                      "media",
                                      "productType",
                                    ],
                                  }
                                );
                              }}
                            >
                              Fix Issues
                            </ActionButton>
                          )}
                        </InlineStack>
                      )}
                    </BlockStack>
                  </Box>
                );
              })}
            </BlockStack>
          )}
        </Modal.Section>
      </Modal>
    )}

    <UniversalAIProviderModal
      open={providerModalOpen}
      onClose={() => setProviderModalOpen(false)}
    />
    </>
  );
}
