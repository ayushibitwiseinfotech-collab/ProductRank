/* eslint-disable react/prop-types */
import { useCallback, useEffect, useState } from "react";
import {
  Badge,
  Banner,
  BlockStack,
  Box,
  Button,
  Card,
  DataTable,
  Divider,
  EmptyState,
  Icon,
  InlineGrid,
  InlineStack,
  Modal,
  Pagination,
  ProgressBar,
  Select,
  SkeletonBodyText,
  Spinner,
  Tabs,
  Text,
  TextField,
} from "@shopify/polaris";
import {
  AlertCircleIcon,
  ChartVerticalFilledIcon,
  CheckCircleIcon,
  ClockIcon,
  CreditCardIcon,
  DatabaseIcon,
  DeleteIcon,
  KeyIcon,
  LockIcon,
  PlusIcon,
  RefreshIcon,
  SettingsIcon,
  ShieldCheckMarkIcon,
  StarFilledIcon,
  StatusActiveIcon,
  WalletIcon,
  XCircleIcon,
} from "@shopify/polaris-icons";
import {
  addAiProvider,
  deleteAiProvider,
  getAiManagerAnalytics,
  saveAiCostSettings,
  setDefaultAiProvider,
  toggleAiProvider,
  updateAiProvider,
  verifyDraftAiProvider,
  verifySavedAiProvider,
} from "../../api/aiManager";

const DATE_RANGE_OPTIONS = [
  { label: "Today", value: "today" },
  { label: "Yesterday", value: "yesterday" },
  { label: "Last 7 days", value: "7d" },
  { label: "Last 30 days", value: "30d" },
  { label: "This month", value: "this_month" },
  { label: "Last month", value: "last_month" },
  { label: "Custom date range", value: "custom" },
  { label: "All time", value: "all" },
];

const PROVIDER_OPTIONS = [
  { label: "Google Gemini", value: "gemini" },
  { label: "OpenAI", value: "openai" },
  { label: "Anthropic Claude", value: "anthropic" },
  { label: "OpenRouter", value: "openrouter" },
  { label: "Groq", value: "groq" },
  { label: "Mistral AI", value: "mistral" },
  { label: "Custom OpenAI-Compatible Provider", value: "custom" },
];

const CURRENCY_OPTIONS = [
  { label: "USD ($)", value: "USD" },
  { label: "EUR (€)", value: "EUR" },
  { label: "GBP (£)", value: "GBP" },
  { label: "INR (₹)", value: "INR" },
];

const PURCHASE_TYPE_OPTIONS = [
  { label: "Pay-as-you-go", value: "pay_as_you_go" },
  { label: "Prepaid", value: "prepaid" },
];

function formatNumber(val) {
  if (val === null || val === undefined) return "Unavailable";
  return Number(val).toLocaleString("en-US");
}

function formatCost(val, currency = "USD") {
  if (val === null || val === undefined) return "Unavailable";
  return `${currency} ${Number(val).toFixed(4)}`;
}

function formatDateTime(iso) {
  if (!iso) return "Never";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "Unavailable";
  return d.toLocaleString("en-US", {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function formatChangeLabel(pct) {
  if (pct === null || pct === undefined) return "Insufficient prior data";
  const sign = pct > 0 ? "+" : "";
  return `${sign}${pct}% vs previous period`;
}

export default function UniversalAIProviderModal({ open, onClose, onProvidersUpdated }) {
  const [selectedTab, setSelectedTab] = useState(0);
  const [rangeKey, setRangeKey] = useState("30d");
  const [customStart, setCustomStart] = useState("");
  const [customEnd, setCustomEnd] = useState("");
  const [activityPage, setActivityPage] = useState(1);

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [feedback, setFeedback] = useState(null);
  const [data, setData] = useState(null);

  // Settings form state
  const [providerType, setProviderType] = useState("gemini");
  const [displayName, setDisplayName] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [apiKeyInput, setApiKeyInput] = useState("");
  const [draftVerifyResult, setDraftVerifyResult] = useState(null);
  const [submitting, setSubmitting] = useState(false);
  const [actionProviderId, setActionProviderId] = useState(null);

  // Update key state
  const [editingProviderId, setEditingProviderId] = useState(null);
  const [editKeyValue, setEditKeyValue] = useState("");

  // Delete confirmation state
  const [deleteTarget, setDeleteTarget] = useState(null);

  // Cost settings form state
  const [purchaseAmount, setPurchaseAmount] = useState("");
  const [costCurrency, setCostCurrency] = useState("USD");
  const [purchaseType, setPurchaseType] = useState("pay_as_you_go");
  const [budgetLimit, setBudgetLimit] = useState("");
  const [alertThreshold, setAlertThreshold] = useState("");
  const [savingCostSettings, setSavingCostSettings] = useState(false);

  const loadAnalytics = useCallback(async () => {
    if (!open) return;
    setLoading(true);
    setError(null);
    try {
      const res = await getAiManagerAnalytics({
        range: rangeKey,
        startDate: rangeKey === "custom" ? customStart : undefined,
        endDate: rangeKey === "custom" ? customEnd : undefined,
        page: activityPage,
        limit: 15,
      });
      setData(res);
      const cs = res?.cost_settings || {};
      setPurchaseAmount(cs.purchase_amount != null ? String(cs.purchase_amount) : "");
      setCostCurrency(cs.currency || "USD");
      setPurchaseType(cs.purchase_type || "pay_as_you_go");
      setBudgetLimit(cs.budget_limit != null ? String(cs.budget_limit) : "");
      setAlertThreshold(cs.alert_threshold_pct != null ? String(cs.alert_threshold_pct) : "");
    } catch (err) {
      setError(err?.message || "Unable to load Universal AI Provider Manager.");
    } finally {
      setLoading(false);
    }
  }, [open, rangeKey, customStart, customEnd, activityPage]);

  useEffect(() => {
    if (open) {
      loadAnalytics();
    }
  }, [open, loadAnalytics]);

  const handleVerifyDraft = async () => {
    if (!apiKeyInput.trim()) {
      setFeedback({ tone: "critical", text: "Enter an API key to verify the connection." });
      return;
    }
    setSubmitting(true);
    setFeedback(null);
    setDraftVerifyResult(null);
    try {
      const res = await verifyDraftAiProvider({
        provider_type: providerType,
        api_key: apiKeyInput.trim(),
        base_url: providerType === "custom" ? baseUrl.trim() : undefined,
      });
      setDraftVerifyResult(res);
      if (res.ok) {
        setFeedback({
          tone: "success",
          text: res.detected_model
            ? `Connection verified. Detected model: ${res.detected_model}`
            : "Connection verified. Model information unavailable.",
        });
      } else {
        setFeedback({
          tone: "critical",
          text: res.error || "Unable to verify this API connection. Please check your provider settings.",
        });
      }
    } catch (err) {
      setFeedback({
        tone: "critical",
        text: err?.message || "Unable to verify this API connection.",
      });
    } finally {
      setSubmitting(false);
    }
  };

  const handleSaveProvider = async () => {
    if (!apiKeyInput.trim()) {
      setFeedback({ tone: "critical", text: "Enter an API key before saving." });
      return;
    }
    setSubmitting(true);
    setFeedback(null);
    try {
      const res = await addAiProvider({
        provider_type: providerType,
        api_key: apiKeyInput.trim(),
        display_name: providerType === "custom" ? displayName.trim() : undefined,
        base_url: providerType === "custom" ? baseUrl.trim() : undefined,
        verify_now: true,
      });
      setApiKeyInput("");
      setDisplayName("");
      setBaseUrl("");
      setDraftVerifyResult(null);
      const prov = res?.provider;
      setFeedback({
        tone: prov?.validation_status === "verified" ? "success" : "warning",
        text:
          prov?.validation_status === "verified"
            ? `${prov.display_name} saved and verified (${prov.masked_key}).`
            : `${prov?.display_name || "Provider"} saved, but verification reported: ${prov?.last_error || "Check settings."}`,
      });
      await loadAnalytics();
      onProvidersUpdated?.();
    } catch (err) {
      setFeedback({ tone: "critical", text: err?.message || "Failed to save provider." });
    } finally {
      setSubmitting(false);
    }
  };

  const handleVerifySaved = async (providerId) => {
    setActionProviderId(providerId);
    setFeedback(null);
    try {
      const res = await verifySavedAiProvider(providerId);
      const ok = res?.verification?.ok;
      setFeedback({
        tone: ok ? "success" : "critical",
        text: ok
          ? `Verified ${res?.provider?.display_name}. Model: ${res?.provider?.detected_model || "Model information unavailable."}`
          : res?.verification?.error || "Unable to verify this API connection. Please check your provider settings.",
      });
      await loadAnalytics();
      onProvidersUpdated?.();
    } catch (err) {
      setFeedback({ tone: "critical", text: err?.message || "Verification failed." });
    } finally {
      setActionProviderId(null);
    }
  };

  const handleToggleProvider = async (provider) => {
    setActionProviderId(provider.provider_id);
    setFeedback(null);
    try {
      await toggleAiProvider(provider.provider_id, !provider.enabled);
      setFeedback({
        tone: "success",
        text: `${provider.display_name} ${provider.enabled ? "disabled" : "enabled"}.`,
      });
      await loadAnalytics();
      onProvidersUpdated?.();
    } catch (err) {
      setFeedback({ tone: "critical", text: err?.message || "Failed to update provider status." });
    } finally {
      setActionProviderId(null);
    }
  };

  const handleSetDefault = async (provider) => {
    setActionProviderId(provider.provider_id);
    setFeedback(null);
    try {
      await setDefaultAiProvider(provider.provider_id);
      setFeedback({
        tone: "success",
        text: `${provider.display_name} is now your default provider.`,
      });
      await loadAnalytics();
      onProvidersUpdated?.();
    } catch (err) {
      setFeedback({ tone: "critical", text: err?.message || "Failed to set default provider." });
    } finally {
      setActionProviderId(null);
    }
  };

  const handleUpdateKey = async (providerId) => {
    if (!editKeyValue.trim()) {
      setFeedback({ tone: "critical", text: "Enter a new API key to update." });
      return;
    }
    setActionProviderId(providerId);
    setFeedback(null);
    try {
      await updateAiProvider(providerId, { api_key: editKeyValue.trim(), verify_now: true });
      setEditingProviderId(null);
      setEditKeyValue("");
      setFeedback({ tone: "success", text: "API key updated and encrypted securely." });
      await loadAnalytics();
      onProvidersUpdated?.();
    } catch (err) {
      setFeedback({ tone: "critical", text: err?.message || "Failed to update API key." });
    } finally {
      setActionProviderId(null);
    }
  };

  const handleConfirmDelete = async () => {
    if (!deleteTarget) return;
    setActionProviderId(deleteTarget.provider_id);
    setFeedback(null);
    try {
      await deleteAiProvider(deleteTarget.provider_id);
      setFeedback({
        tone: "info",
        text: `${deleteTarget.display_name} deleted. Historical usage analytics remain preserved.`,
      });
      setDeleteTarget(null);
      await loadAnalytics();
      onProvidersUpdated?.();
    } catch (err) {
      setFeedback({ tone: "critical", text: err?.message || "Failed to delete provider." });
    } finally {
      setActionProviderId(null);
    }
  };

  const handleSaveCostSettings = async () => {
    setSavingCostSettings(true);
    setFeedback(null);
    try {
      await saveAiCostSettings({
        purchase_amount: purchaseAmount.trim() !== "" ? Number(purchaseAmount) : null,
        currency: costCurrency,
        purchase_type: purchaseType,
        budget_limit: budgetLimit.trim() !== "" ? Number(budgetLimit) : null,
        alert_threshold_pct: alertThreshold.trim() !== "" ? Number(alertThreshold) : null,
      });
      setFeedback({ tone: "success", text: "Purchase and budget settings saved." });
      await loadAnalytics();
    } catch (err) {
      setFeedback({ tone: "critical", text: err?.message || "Failed to save cost settings." });
    } finally {
      setSavingCostSettings(false);
    }
  };

  const providers = data?.providers || [];
  const defaultProvider = providers.find((p) => p.is_default && p.enabled) || null;
  const primaryProvider = defaultProvider || providers[0] || null;
  const overview = data?.overview || {};
  const tokenAnalytics = data?.token_analytics || {};
  const costAnalytics = data?.cost_analytics || {};
  const healthByProvider = data?.health_by_provider || {};
  const recentActivity = data?.recent_activity || { items: [], total: 0, page: 1, total_pages: 1 };
  const costSettings = data?.cost_settings || {};
  const appCredits = data?.application_credits || {};

  const tabs = [
    { id: "overview", content: "Overview" },
    { id: "tokens", content: "Token Usage" },
    { id: "costs", content: "Cost Analytics" },
    { id: "health", content: "API Health" },
    { id: "settings", content: "Settings" },
  ];

  const dateFilterBar = (
    <Card>
      <InlineStack align="space-between" blockAlign="end" wrap gap="300">
        <Box minWidth="220px">
          <Select
            label="Date range"
            options={DATE_RANGE_OPTIONS}
            value={rangeKey}
            onChange={(val) => {
              setRangeKey(val);
              setActivityPage(1);
            }}
          />
        </Box>
        {rangeKey === "custom" && (
          <InlineStack gap="200" wrap>
            <TextField
              label="Start date"
              type="date"
              value={customStart}
              onChange={setCustomStart}
              autoComplete="off"
            />
            <TextField
              label="End date"
              type="date"
              value={customEnd}
              onChange={setCustomEnd}
              autoComplete="off"
            />
          </InlineStack>
        )}
        <Button icon={RefreshIcon} onClick={loadAnalytics} loading={loading}>
          Refresh analytics
        </Button>
      </InlineStack>
    </Card>
  );

  return (
    <>
      <Modal
        open={open}
        onClose={onClose}
        size="large"
        title={
          <InlineStack gap="200" blockAlign="center" wrap>
            <Icon source={KeyIcon} tone="info" />
            <Text as="span" variant="headingLg">
              Universal AI Provider Manager
            </Text>
            <Badge tone="success">PRO</Badge>
          </InlineStack>
        }
        secondaryActions={[{ content: "Close", onAction: onClose }]}
      >
        <Modal.Section>
          <BlockStack gap="400">
            <Text as="p" variant="bodyMd" tone="subdued">
              Connect your AI providers, manage API keys, and monitor usage and costs.
            </Text>

            {error && (
              <Banner tone="critical" title="Unable to load AI Provider Manager">
                <Text as="p" variant="bodySm">
                  {error}
                </Text>
              </Banner>
            )}

            {feedback && (
              <Banner tone={feedback.tone} onDismiss={() => setFeedback(null)}>
                <Text as="p" variant="bodySm">
                  {feedback.text}
                </Text>
              </Banner>
            )}

            <Tabs tabs={tabs} selected={selectedTab} onSelect={setSelectedTab}>
              <Box paddingBlockStart="400">
                {loading && !data ? (
                  <Card>
                    <BlockStack gap="300">
                      <InlineStack gap="200" blockAlign="center">
                        <Spinner size="small" />
                        <Text as="span" variant="bodyMd">
                          Loading Universal AI Provider Manager...
                        </Text>
                      </InlineStack>
                      <SkeletonBodyText lines={5} />
                    </BlockStack>
                  </Card>
                ) : (
                  <>
                    {/* TAB 1: OVERVIEW */}
                    {selectedTab === 0 && (
                      <BlockStack gap="400">
                        {dateFilterBar}

                        <InlineGrid columns={{ xs: 1, sm: 2, md: 4 }} gap="300">
                          <Card>
                            <BlockStack gap="150">
                              <InlineStack align="space-between" blockAlign="center">
                                <Text as="span" variant="bodyXs" tone="subdued">
                                  Input Tokens
                                </Text>
                                <Icon source={DatabaseIcon} tone="info" />
                              </InlineStack>
                              <Text as="p" variant="headingLg">
                                {formatNumber(overview.input_tokens ?? 0)}
                              </Text>
                              <Text as="span" variant="bodyXs" tone="subdued">
                                {formatChangeLabel(overview.comparison?.input_tokens_change_pct)}
                              </Text>
                            </BlockStack>
                          </Card>

                          <Card>
                            <BlockStack gap="150">
                              <InlineStack align="space-between" blockAlign="center">
                                <Text as="span" variant="bodyXs" tone="subdued">
                                  Output Tokens
                                </Text>
                                <Icon source={ChartVerticalFilledIcon} tone="success" />
                              </InlineStack>
                              <Text as="p" variant="headingLg">
                                {formatNumber(overview.output_tokens ?? 0)}
                              </Text>
                              <Text as="span" variant="bodyXs" tone="subdued">
                                {formatChangeLabel(overview.comparison?.output_tokens_change_pct)}
                              </Text>
                            </BlockStack>
                          </Card>

                          <Card>
                            <BlockStack gap="150">
                              <InlineStack align="space-between" blockAlign="center">
                                <Text as="span" variant="bodyXs" tone="subdued">
                                  Total Token Usage
                                </Text>
                                <Icon source={StatusActiveIcon} tone="base" />
                              </InlineStack>
                              <Text as="p" variant="headingLg">
                                {formatNumber(overview.total_tokens ?? 0)}
                              </Text>
                              <Text as="span" variant="bodyXs" tone="subdued">
                                {`${formatNumber(overview.total_requests ?? 0)} requests · Avg ${overview.avg_tokens_per_request ?? 0}/req`}
                              </Text>
                            </BlockStack>
                          </Card>

                          <Card>
                            <BlockStack gap="150">
                              <InlineStack align="space-between" blockAlign="center">
                                <Text as="span" variant="bodyXs" tone="subdued">
                                  Estimated API Cost
                                </Text>
                                <Icon source={WalletIcon} tone="caution" />
                              </InlineStack>
                              <Text as="p" variant="headingLg">
                                {overview.pricing_available
                                  ? formatCost(overview.total_estimated_cost, data?.currency || "USD")
                                  : "Unavailable"}
                              </Text>
                              <Text as="span" variant="bodyXs" tone="subdued">
                                {overview.pricing_available
                                  ? formatChangeLabel(overview.comparison?.cost_change_pct)
                                  : "Pricing information is unavailable for this model."}
                              </Text>
                            </BlockStack>
                          </Card>
                        </InlineGrid>

                        <Card>
                          <BlockStack gap="300">
                            <InlineStack align="space-between" blockAlign="center" wrap>
                              <Text as="h3" variant="headingMd">
                                Provider Overview
                              </Text>
                              {!primaryProvider && (
                                <Button
                                  variant="primary"
                                  icon={PlusIcon}
                                  onClick={() => setSelectedTab(4)}
                                >
                                  Connect AI Provider
                                </Button>
                              )}
                            </InlineStack>
                            {!primaryProvider ? (
                              <Banner tone="info">
                                <Text as="p" variant="bodySm">
                                  Connect an AI provider to start tracking your usage.
                                </Text>
                              </Banner>
                            ) : (
                              <InlineGrid columns={{ xs: 1, sm: 2, md: 3 }} gap="300">
                                <Box padding="300" background="bg-surface-secondary" borderRadius="200">
                                  <BlockStack gap="050">
                                    <Text as="span" variant="bodyXs" tone="subdued">
                                      Connected Provider
                                    </Text>
                                    <Text as="span" variant="bodyMd" fontWeight="semibold">
                                      {primaryProvider.display_name}
                                    </Text>
                                  </BlockStack>
                                </Box>
                                <Box padding="300" background="bg-surface-secondary" borderRadius="200">
                                  <BlockStack gap="050">
                                    <Text as="span" variant="bodyXs" tone="subdued">
                                      Connection Status
                                    </Text>
                                    <Badge
                                      tone={
                                        primaryProvider.validation_status === "verified"
                                          ? "success"
                                          : primaryProvider.validation_status === "failed"
                                          ? "critical"
                                          : "attention"
                                      }
                                    >
                                      {primaryProvider.validation_status === "verified"
                                        ? "Verified"
                                        : primaryProvider.validation_status === "failed"
                                        ? "Failed"
                                        : "Unverified"}
                                    </Badge>
                                  </BlockStack>
                                </Box>
                                <Box padding="300" background="bg-surface-secondary" borderRadius="200">
                                  <BlockStack gap="050">
                                    <Text as="span" variant="bodyXs" tone="subdued">
                                      Actual Model Used
                                    </Text>
                                    <Text as="span" variant="bodyMd" fontWeight="medium">
                                      {overview.latest_actual_model ||
                                        primaryProvider.detected_model ||
                                        "Model information unavailable."}
                                    </Text>
                                  </BlockStack>
                                </Box>
                                <Box padding="300" background="bg-surface-secondary" borderRadius="200">
                                  <BlockStack gap="050">
                                    <Text as="span" variant="bodyXs" tone="subdued">
                                      Default Provider
                                    </Text>
                                    <Text as="span" variant="bodyMd">
                                      {defaultProvider ? defaultProvider.display_name : "Platform default active"}
                                    </Text>
                                  </BlockStack>
                                </Box>
                                <Box padding="300" background="bg-surface-secondary" borderRadius="200">
                                  <BlockStack gap="050">
                                    <Text as="span" variant="bodyXs" tone="subdued">
                                      Last Successful Request
                                    </Text>
                                    <Text as="span" variant="bodySm">
                                      {formatDateTime(
                                        overview.latest_successful_request_at ||
                                          healthByProvider[primaryProvider.provider_type]?.last_success_at
                                      )}
                                    </Text>
                                  </BlockStack>
                                </Box>
                                <Box padding="300" background="bg-surface-secondary" borderRadius="200">
                                  <BlockStack gap="050">
                                    <Text as="span" variant="bodyXs" tone="subdued">
                                      Last Verification Date
                                    </Text>
                                    <Text as="span" variant="bodySm">
                                      {formatDateTime(primaryProvider.last_verified_at)}
                                    </Text>
                                  </BlockStack>
                                </Box>
                              </InlineGrid>
                            )}
                          </BlockStack>
                        </Card>

                        <Card>
                          <BlockStack gap="300">
                            <Text as="h3" variant="headingMd">
                              Feature-wise Usage Overview
                            </Text>
                            {(tokenAnalytics.by_feature || []).length === 0 ? (
                              <Text as="p" variant="bodySm" tone="subdued">
                                No API usage recorded for this period.
                              </Text>
                            ) : (
                              <DataTable
                                columnContentTypes={["text", "numeric", "numeric", "numeric", "numeric", "text"]}
                                headings={["Feature", "Input Tokens", "Output Tokens", "Total Tokens", "Requests", "Estimated Cost"]}
                                rows={(tokenAnalytics.by_feature || []).map((f) => [
                                  f.feature,
                                  formatNumber(f.input_tokens),
                                  formatNumber(f.output_tokens),
                                  formatNumber(f.total_tokens),
                                  formatNumber(f.requests),
                                  f.pricing_available ? formatCost(f.estimated_cost, data?.currency) : "Unavailable",
                                ])}
                              />
                            )}
                          </BlockStack>
                        </Card>

                        <Card>
                          <BlockStack gap="300">
                            <Text as="h3" variant="headingMd">
                              Recent Activity
                            </Text>
                            {recentActivity.items.length === 0 ? (
                              <EmptyState
                                heading="No API usage recorded for this period."
                                image=""
                              >
                                <Text as="p" variant="bodySm" tone="subdued">
                                  Usage from Agent Chat, Product SEO, Collection SEO, Descriptions, and Image Analysis will appear here automatically.
                                </Text>
                              </EmptyState>
                            ) : (
                              <>
                                <DataTable
                                  columnContentTypes={["text", "text", "text", "text", "numeric", "numeric", "numeric", "text", "text"]}
                                  headings={[
                                    "Date & Time",
                                    "Feature",
                                    "Provider",
                                    "Actual Model",
                                    "Input",
                                    "Output",
                                    "Total",
                                    "Estimated Cost",
                                    "Status",
                                  ]}
                                  rows={recentActivity.items.map((item) => [
                                    formatDateTime(item.timestamp),
                                    item.sub_feature ? `${item.feature} · ${item.sub_feature}` : item.feature,
                                    item.provider,
                                    item.actual_model || "Model information unavailable.",
                                    item.usage_available ? formatNumber(item.input_tokens) : "Unavailable",
                                    item.usage_available ? formatNumber(item.output_tokens) : "Unavailable",
                                    item.usage_available ? formatNumber(item.total_tokens) : "Unavailable",
                                    item.pricing_available ? formatCost(item.estimated_cost, item.currency) : "Unavailable",
                                    item.request_status === "success" ? "Success" : "Failed",
                                  ])}
                                />
                                {recentActivity.total_pages > 1 && (
                                  <InlineStack align="center">
                                    <Pagination
                                      hasPrevious={recentActivity.page > 1}
                                      onPrevious={() => setActivityPage((p) => Math.max(1, p - 1))}
                                      hasNext={recentActivity.page < recentActivity.total_pages}
                                      onNext={() =>
                                        setActivityPage((p) => Math.min(recentActivity.total_pages, p + 1))
                                      }
                                    />
                                  </InlineStack>
                                )}
                              </>
                            )}
                          </BlockStack>
                        </Card>
                      </BlockStack>
                    )}

                    {/* TAB 2: TOKEN USAGE */}
                    {selectedTab === 1 && (
                      <BlockStack gap="400">
                        {dateFilterBar}

                        {tokenAnalytics.usage_unavailable_count > 0 && (
                          <Banner tone="info">
                            <Text as="p" variant="bodySm">
                              {`${tokenAnalytics.usage_unavailable_count} request(s) did not return token usage metadata from the provider and are not fabricated.`}
                            </Text>
                          </Banner>
                        )}

                        <InlineGrid columns={{ xs: 1, sm: 2, md: 3 }} gap="300">
                          <Card>
                            <BlockStack gap="100">
                              <Text as="span" variant="bodyXs" tone="subdued">Total Input Tokens</Text>
                              <Text as="p" variant="headingMd">{formatNumber(tokenAnalytics.input_tokens ?? 0)}</Text>
                              <Text as="span" variant="bodyXs" tone="subdued">
                                {`Avg ${tokenAnalytics.avg_input_tokens_per_request ?? 0} / request`}
                              </Text>
                            </BlockStack>
                          </Card>
                          <Card>
                            <BlockStack gap="100">
                              <Text as="span" variant="bodyXs" tone="subdued">Total Output Tokens</Text>
                              <Text as="p" variant="headingMd">{formatNumber(tokenAnalytics.output_tokens ?? 0)}</Text>
                              <Text as="span" variant="bodyXs" tone="subdued">
                                {`Avg ${tokenAnalytics.avg_output_tokens_per_request ?? 0} / request`}
                              </Text>
                            </BlockStack>
                          </Card>
                          <Card>
                            <BlockStack gap="100">
                              <Text as="span" variant="bodyXs" tone="subdued">Total Tokens & Requests</Text>
                              <Text as="p" variant="headingMd">{formatNumber(tokenAnalytics.total_tokens ?? 0)}</Text>
                              <Text as="span" variant="bodyXs" tone="subdued">
                                {`${formatNumber(tokenAnalytics.total_requests ?? 0)} requests · Cached: ${formatNumber(tokenAnalytics.cached_input_tokens ?? 0)}`}
                              </Text>
                            </BlockStack>
                          </Card>
                        </InlineGrid>

                        <Card>
                          <BlockStack gap="300">
                            <Text as="h3" variant="headingMd">Provider-wise Token Usage</Text>
                            {(tokenAnalytics.by_provider || []).length === 0 ? (
                              <Text as="p" variant="bodySm" tone="subdued">No API usage recorded for this period.</Text>
                            ) : (
                              <DataTable
                                columnContentTypes={["text", "text", "numeric", "numeric", "numeric", "numeric"]}
                                headings={["Provider", "Model", "Input Tokens", "Output Tokens", "Total Tokens", "Requests"]}
                                rows={(tokenAnalytics.by_provider || []).map((row) => [
                                  row.provider,
                                  row.model,
                                  formatNumber(row.input_tokens),
                                  formatNumber(row.output_tokens),
                                  formatNumber(row.total_tokens),
                                  formatNumber(row.requests),
                                ])}
                              />
                            )}
                          </BlockStack>
                        </Card>

                        <Card>
                          <BlockStack gap="300">
                            <Text as="h3" variant="headingMd">Feature-wise Token Usage</Text>
                            {(tokenAnalytics.by_feature || []).length === 0 ? (
                              <Text as="p" variant="bodySm" tone="subdued">No API usage recorded for this period.</Text>
                            ) : (
                              <DataTable
                                columnContentTypes={["text", "numeric", "numeric", "numeric", "numeric"]}
                                headings={["Feature", "Input Tokens", "Output Tokens", "Total Tokens", "Requests"]}
                                rows={(tokenAnalytics.by_feature || []).map((row) => [
                                  row.feature,
                                  formatNumber(row.input_tokens),
                                  formatNumber(row.output_tokens),
                                  formatNumber(row.total_tokens),
                                  formatNumber(row.requests),
                                ])}
                              />
                            )}
                          </BlockStack>
                        </Card>
                      </BlockStack>
                    )}

                    {/* TAB 3: COST ANALYTICS */}
                    {selectedTab === 2 && (
                      <BlockStack gap="400">
                        {dateFilterBar}

                        <InlineGrid columns={{ xs: 1, sm: 2, md: 4 }} gap="300">
                          <Card>
                            <BlockStack gap="100">
                              <Text as="span" variant="bodyXs" tone="subdued">Estimated API Usage Cost</Text>
                              <Text as="p" variant="headingMd">
                                {costAnalytics.pricing_available
                                  ? formatCost(costAnalytics.total_estimated_cost, costAnalytics.currency)
                                  : "Unavailable"}
                              </Text>
                              <Text as="span" variant="bodyXs" tone="subdued">
                                {`Input: ${formatCost(costAnalytics.input_cost, costAnalytics.currency)} · Output: ${formatCost(costAnalytics.output_cost, costAnalytics.currency)}`}
                              </Text>
                            </BlockStack>
                          </Card>
                          <Card>
                            <BlockStack gap="100">
                              <Text as="span" variant="bodyXs" tone="subdued">Avg Cost / Request & 1K Tokens</Text>
                              <Text as="p" variant="headingMd">
                                {costAnalytics.pricing_available
                                  ? formatCost(costAnalytics.avg_cost_per_request, costAnalytics.currency)
                                  : "Unavailable"}
                              </Text>
                              <Text as="span" variant="bodyXs" tone="subdued">
                                {`Per 1K tokens: ${formatCost(costAnalytics.cost_per_1k_tokens, costAnalytics.currency)}`}
                              </Text>
                            </BlockStack>
                          </Card>
                          <Card>
                            <BlockStack gap="100">
                              <Text as="span" variant="bodyXs" tone="subdued">Merchant-Entered Purchase / Budget</Text>
                              <Text as="p" variant="headingMd">
                                {costSettings.purchase_amount != null
                                  ? `${costSettings.currency || "USD"} ${Number(costSettings.purchase_amount).toFixed(2)}`
                                  : "Not set"}
                              </Text>
                              <Text as="span" variant="bodyXs" tone="subdued">
                                {costSettings.budget_limit != null
                                  ? `Budget: ${costSettings.currency || "USD"} ${Number(costSettings.budget_limit).toFixed(2)}`
                                  : "No budget set"}
                              </Text>
                            </BlockStack>
                          </Card>
                          <Card>
                            <BlockStack gap="100">
                              <Text as="span" variant="bodyXs" tone="subdued">ProductRank Monthly Credits</Text>
                              <Text as="p" variant="headingMd">
                                {`${formatNumber(appCredits.remaining ?? 0)} / ${formatNumber(appCredits.allowance ?? 30000)}`}
                              </Text>
                              <Text as="span" variant="bodyXs" tone="subdued">
                                Separate from external provider API billing
                              </Text>
                            </BlockStack>
                          </Card>
                        </InlineGrid>

                        <Banner tone="info">
                          <Text as="p" variant="bodySm">
                            {primaryProvider?.supports_balance_check && primaryProvider?.provider_balance != null
                              ? `Provider-reported balance (${primaryProvider.display_name}): USD ${Number(primaryProvider.provider_balance).toFixed(4)}`
                              : "Balance information is not available from this provider."}
                          </Text>
                        </Banner>

                        <Card>
                          <BlockStack gap="300">
                            <Text as="h3" variant="headingMd">Provider-wise Estimated Cost</Text>
                            {(costAnalytics.by_provider || []).length === 0 ? (
                              <Text as="p" variant="bodySm" tone="subdued">No API usage recorded for this period.</Text>
                            ) : (
                              <DataTable
                                columnContentTypes={["text", "text", "text", "text", "text"]}
                                headings={["Provider", "Model", "Input Cost", "Output Cost", "Total Estimated Cost"]}
                                rows={(costAnalytics.by_provider || []).map((row) => [
                                  row.provider,
                                  row.model,
                                  row.pricing_available ? formatCost(row.input_cost, costAnalytics.currency) : "Unavailable",
                                  row.pricing_available ? formatCost(row.output_cost, costAnalytics.currency) : "Unavailable",
                                  row.pricing_available ? formatCost(row.total_estimated_cost, costAnalytics.currency) : "Unavailable",
                                ])}
                              />
                            )}
                          </BlockStack>
                        </Card>

                        <Card>
                          <BlockStack gap="300">
                            <Text as="h3" variant="headingMd">Feature-wise Estimated Cost</Text>
                            {(costAnalytics.by_feature || []).length === 0 ? (
                              <Text as="p" variant="bodySm" tone="subdued">No API usage recorded for this period.</Text>
                            ) : (
                              <DataTable
                                columnContentTypes={["text", "numeric", "numeric", "text"]}
                                headings={["Feature", "Total Tokens", "Requests", "Estimated Cost"]}
                                rows={(costAnalytics.by_feature || []).map((row) => [
                                  row.feature,
                                  formatNumber(row.total_tokens),
                                  formatNumber(row.requests),
                                  row.pricing_available ? formatCost(row.estimated_cost, costAnalytics.currency) : "Unavailable",
                                ])}
                              />
                            )}
                          </BlockStack>
                        </Card>

                        <Card>
                          <BlockStack gap="300">
                            <Text as="h3" variant="headingMd">Purchase & Budget Tracking</Text>
                            <InlineGrid columns={{ xs: 1, sm: 2, md: 3 }} gap="300">
                              <TextField
                                label="Purchase amount"
                                type="number"
                                value={purchaseAmount}
                                onChange={setPurchaseAmount}
                                placeholder="e.g. 50.00"
                                autoComplete="off"
                              />
                              <Select
                                label="Currency"
                                options={CURRENCY_OPTIONS}
                                value={costCurrency}
                                onChange={setCostCurrency}
                              />
                              <Select
                                label="Purchase type"
                                options={PURCHASE_TYPE_OPTIONS}
                                value={purchaseType}
                                onChange={setPurchaseType}
                              />
                              <TextField
                                label="Monthly budget (optional)"
                                type="number"
                                value={budgetLimit}
                                onChange={setBudgetLimit}
                                placeholder="e.g. 100.00"
                                autoComplete="off"
                              />
                              <TextField
                                label="Spending alert threshold (%)"
                                type="number"
                                value={alertThreshold}
                                onChange={setAlertThreshold}
                                placeholder="e.g. 80"
                                autoComplete="off"
                              />
                            </InlineGrid>
                            <InlineStack>
                              <Button
                                variant="primary"
                                icon={CreditCardIcon}
                                loading={savingCostSettings}
                                onClick={handleSaveCostSettings}
                              >
                                Save Purchase & Budget Settings
                              </Button>
                            </InlineStack>
                          </BlockStack>
                        </Card>
                      </BlockStack>
                    )}

                    {/* TAB 4: API HEALTH */}
                    {selectedTab === 3 && (
                      <BlockStack gap="400">
                        {providers.length === 0 ? (
                          <Card>
                            <EmptyState heading="Connect an AI provider to monitor API health." image="">
                              <Button variant="primary" onClick={() => setSelectedTab(4)}>
                                Go to Settings
                              </Button>
                            </EmptyState>
                          </Card>
                        ) : (
                          providers.map((prov) => {
                            const h = healthByProvider[prov.provider_type] || {};
                            const successRate = h.success_rate_pct ?? (prov.validation_status === "verified" ? 100 : 0);
                            return (
                              <Card key={prov.provider_id}>
                                <BlockStack gap="300">
                                  <InlineStack align="space-between" blockAlign="center" wrap>
                                    <InlineStack gap="200" blockAlign="center">
                                      <Icon
                                        source={
                                          prov.validation_status === "verified"
                                            ? CheckCircleIcon
                                            : prov.validation_status === "failed"
                                            ? XCircleIcon
                                            : AlertCircleIcon
                                        }
                                        tone={
                                          prov.validation_status === "verified"
                                            ? "success"
                                            : prov.validation_status === "failed"
                                            ? "critical"
                                            : "subdued"
                                        }
                                      />
                                      <Text as="h3" variant="headingMd">
                                        {prov.display_name}
                                      </Text>
                                      <Badge tone={prov.enabled ? "success" : "subdued"}>
                                        {prov.enabled ? "Enabled" : "Disabled"}
                                      </Badge>
                                      <Badge
                                        tone={
                                          prov.validation_status === "verified"
                                            ? "success"
                                            : prov.validation_status === "failed"
                                            ? "critical"
                                            : "attention"
                                        }
                                      >
                                        {prov.validation_status === "verified"
                                          ? "Validated"
                                          : prov.validation_status === "failed"
                                          ? "Validation failed"
                                          : "Unverified"}
                                      </Badge>
                                      {prov.rate_limited && <Badge tone="warning">Rate limited</Badge>}
                                    </InlineStack>
                                    <Button
                                      icon={RefreshIcon}
                                      loading={actionProviderId === prov.provider_id}
                                      onClick={() => handleVerifySaved(prov.provider_id)}
                                    >
                                      Test Connection
                                    </Button>
                                  </InlineStack>

                                  <BlockStack gap="100">
                                    <InlineStack align="space-between">
                                      <Text as="span" variant="bodyXs" tone="subdued">
                                        Success Rate
                                      </Text>
                                      <Text as="span" variant="bodyXs" fontWeight="medium">
                                        {`${successRate}%`}
                                      </Text>
                                    </InlineStack>
                                    <ProgressBar
                                      progress={Math.max(0, Math.min(100, Number(successRate) || 0))}
                                      tone={successRate >= 90 ? "success" : successRate >= 50 ? "primary" : "critical"}
                                      size="small"
                                    />
                                  </BlockStack>

                                  <InlineGrid columns={{ xs: 2, sm: 4 }} gap="200">
                                    <Box padding="200" background="bg-surface-secondary" borderRadius="150">
                                      <Text as="p" variant="bodyXs" tone="subdued">Requests (OK / Fail)</Text>
                                      <Text as="p" variant="bodySm" fontWeight="medium">
                                        {`${h.total_requests ?? 0} (${h.successful_requests ?? 0} / ${h.failed_requests ?? 0})`}
                                      </Text>
                                    </Box>
                                    <Box padding="200" background="bg-surface-secondary" borderRadius="150">
                                      <Text as="p" variant="bodyXs" tone="subdued">Avg Response Time</Text>
                                      <Text as="p" variant="bodySm" fontWeight="medium">
                                        {h.avg_latency_ms != null
                                          ? `${h.avg_latency_ms} ms`
                                          : prov.last_latency_ms != null
                                          ? `${prov.last_latency_ms} ms`
                                          : "Unavailable"}
                                      </Text>
                                    </Box>
                                    <Box padding="200" background="bg-surface-secondary" borderRadius="150">
                                      <Text as="p" variant="bodyXs" tone="subdued">Last Successful Request</Text>
                                      <Text as="p" variant="bodySm">{formatDateTime(h.last_success_at)}</Text>
                                    </Box>
                                    <Box padding="200" background="bg-surface-secondary" borderRadius="150">
                                      <Text as="p" variant="bodyXs" tone="subdued">Last Verification</Text>
                                      <Text as="p" variant="bodySm">{formatDateTime(prov.last_verified_at)}</Text>
                                    </Box>
                                  </InlineGrid>

                                  {(prov.last_error || (prov.validation_status !== "verified" && h.last_error)) && (
                                    <Banner tone="critical">
                                      <Text as="p" variant="bodySm">
                                        {prov.last_error || h.last_error}
                                      </Text>
                                    </Banner>
                                  )}
                                </BlockStack>
                              </Card>
                            );
                          })
                        )}
                      </BlockStack>
                    )}

                    {/* TAB 5: SETTINGS */}
                    {selectedTab === 4 && (
                      <BlockStack gap="400">
                        <Card>
                          <BlockStack gap="300">
                            <InlineStack gap="200" blockAlign="center">
                              <Icon source={LockIcon} tone="info" />
                              <Text as="h3" variant="headingMd">
                                Add AI Provider
                              </Text>
                            </InlineStack>
                            <Text as="p" variant="bodySm" tone="subdued">
                              API keys are encrypted at rest, scoped to your store, and never exposed after saving. Models are detected automatically.
                            </Text>

                            <Select
                              label="AI Provider"
                              options={PROVIDER_OPTIONS}
                              value={providerType}
                              onChange={(val) => {
                                setProviderType(val);
                                setDraftVerifyResult(null);
                              }}
                            />

                            {providerType === "custom" && (
                              <InlineGrid columns={{ xs: 1, sm: 2 }} gap="300">
                                <TextField
                                  label="Provider display name"
                                  value={displayName}
                                  onChange={setDisplayName}
                                  placeholder="e.g. Private vLLM Gateway"
                                  autoComplete="off"
                                />
                                <TextField
                                  label="API endpoint / base URL"
                                  value={baseUrl}
                                  onChange={setBaseUrl}
                                  placeholder="https://api.example.com/v1"
                                  autoComplete="off"
                                />
                              </InlineGrid>
                            )}

                            <TextField
                              label="API key"
                              type="password"
                              value={apiKeyInput}
                              onChange={setApiKeyInput}
                              placeholder="Enter your purchased provider API key"
                              autoComplete="new-password"
                            />

                            {draftVerifyResult && (
                              <Banner tone={draftVerifyResult.ok ? "success" : "critical"}>
                                <Text as="p" variant="bodySm">
                                  {draftVerifyResult.ok
                                    ? `Verified (${draftVerifyResult.latency_ms} ms). Detected model: ${draftVerifyResult.detected_model || "Model information unavailable."}`
                                    : draftVerifyResult.error || "Verification failed."}
                                </Text>
                              </Banner>
                            )}

                            <InlineStack gap="200" wrap>
                              <Button
                                icon={ShieldCheckMarkIcon}
                                loading={submitting}
                                onClick={handleVerifyDraft}
                              >
                                Verify Connection
                              </Button>
                              <Button
                                variant="primary"
                                icon={PlusIcon}
                                loading={submitting}
                                onClick={handleSaveProvider}
                              >
                                Save Provider
                              </Button>
                            </InlineStack>
                          </BlockStack>
                        </Card>

                        <Card>
                          <BlockStack gap="300">
                            <InlineStack gap="200" blockAlign="center">
                              <Icon source={SettingsIcon} tone="base" />
                              <Text as="h3" variant="headingMd">
                                Connected Providers ({providers.length})
                              </Text>
                            </InlineStack>

                            {providers.length === 0 ? (
                              <Text as="p" variant="bodySm" tone="subdued">
                                Connect an AI provider to start tracking your usage.
                              </Text>
                            ) : (
                              <BlockStack gap="300">
                                {providers.map((prov) => (
                                  <Box
                                    key={prov.provider_id}
                                    padding="300"
                                    background="bg-surface-secondary"
                                    borderRadius="200"
                                  >
                                    <BlockStack gap="200">
                                      <InlineStack align="space-between" blockAlign="center" wrap gap="200">
                                        <InlineStack gap="200" blockAlign="center" wrap>
                                          <Text as="span" variant="bodyMd" fontWeight="semibold">
                                            {prov.display_name}
                                          </Text>
                                          <Badge tone={prov.enabled ? "success" : "subdued"}>
                                            {prov.enabled ? "Enabled" : "Disabled"}
                                          </Badge>
                                          {prov.is_default && <Badge tone="info">Default</Badge>}
                                          <Badge
                                            tone={
                                              prov.validation_status === "verified"
                                                ? "success"
                                                : prov.validation_status === "failed"
                                                ? "critical"
                                                : "attention"
                                            }
                                          >
                                            {prov.validation_status}
                                          </Badge>
                                        </InlineStack>
                                        <Text as="span" variant="bodySm" tone="subdued">
                                          {prov.masked_key}
                                        </Text>
                                      </InlineStack>

                                      <InlineStack gap="300" wrap>
                                        <InlineStack gap="100" blockAlign="center">
                                          <Icon source={ClockIcon} tone="subdued" />
                                          <Text as="span" variant="bodyXs" tone="subdued">
                                            {`Model: ${prov.detected_model || "Model information unavailable."}`}
                                          </Text>
                                        </InlineStack>
                                        {prov.base_url && (
                                          <Text as="span" variant="bodyXs" tone="subdued">
                                            {`Endpoint: ${prov.base_url}`}
                                          </Text>
                                        )}
                                      </InlineStack>

                                      <Divider />

                                      {editingProviderId === prov.provider_id ? (
                                        <InlineStack gap="200" blockAlign="end" wrap>
                                          <Box minWidth="260px">
                                            <TextField
                                              label="New API key"
                                              type="password"
                                              value={editKeyValue}
                                              onChange={setEditKeyValue}
                                              placeholder="Enter new API key"
                                              autoComplete="new-password"
                                            />
                                          </Box>
                                          <Button
                                            variant="primary"
                                            loading={actionProviderId === prov.provider_id}
                                            onClick={() => handleUpdateKey(prov.provider_id)}
                                          >
                                            Save Key
                                          </Button>
                                          <Button
                                            onClick={() => {
                                              setEditingProviderId(null);
                                              setEditKeyValue("");
                                            }}
                                          >
                                            Cancel
                                          </Button>
                                        </InlineStack>
                                      ) : (
                                        <InlineStack gap="200" wrap>
                                          <Button
                                            size="slim"
                                            icon={RefreshIcon}
                                            loading={actionProviderId === prov.provider_id}
                                            onClick={() => handleVerifySaved(prov.provider_id)}
                                          >
                                            Verify
                                          </Button>
                                          <Button
                                            size="slim"
                                            icon={KeyIcon}
                                            onClick={() => {
                                              setEditingProviderId(prov.provider_id);
                                              setEditKeyValue("");
                                            }}
                                          >
                                            Update API Key
                                          </Button>
                                          <Button
                                            size="slim"
                                            loading={actionProviderId === prov.provider_id}
                                            onClick={() => handleToggleProvider(prov)}
                                          >
                                            {prov.enabled ? "Disable" : "Enable"}
                                          </Button>
                                          {!prov.is_default && prov.enabled && (
                                            <Button
                                              size="slim"
                                              icon={StarFilledIcon}
                                              loading={actionProviderId === prov.provider_id}
                                              onClick={() => handleSetDefault(prov)}
                                            >
                                              Set Default
                                            </Button>
                                          )}
                                          <Button
                                            size="slim"
                                            tone="critical"
                                            icon={DeleteIcon}
                                            onClick={() => setDeleteTarget(prov)}
                                          >
                                            Delete
                                          </Button>
                                        </InlineStack>
                                      )}
                                    </BlockStack>
                                  </Box>
                                ))}
                              </BlockStack>
                            )}
                          </BlockStack>
                        </Card>
                      </BlockStack>
                    )}
                  </>
                )}
              </Box>
            </Tabs>
          </BlockStack>
        </Modal.Section>
      </Modal>

      <Modal
        open={Boolean(deleteTarget)}
        onClose={() => setDeleteTarget(null)}
        title="Delete AI provider?"
        primaryAction={{
          content: "Delete Provider",
          destructive: true,
          loading: actionProviderId === deleteTarget?.provider_id,
          onAction: handleConfirmDelete,
        }}
        secondaryActions={[
          {
            content: "Cancel",
            onAction: () => setDeleteTarget(null),
          },
        ]}
      >
        <Modal.Section>
          <Text as="p" variant="bodyMd">
            {`Remove ${deleteTarget?.display_name || "this provider"} (${deleteTarget?.masked_key || ""})? Your encrypted API key will be removed, while historical token and cost analytics remain preserved.`}
          </Text>
        </Modal.Section>
      </Modal>
    </>
  );
}
