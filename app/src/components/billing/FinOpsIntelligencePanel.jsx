/* eslint-disable react/prop-types */
import { useMemo, useState } from "react";
import {
  Badge,
  Banner,
  BlockStack,
  Box,
  Card,
  Divider,
  Icon,
  InlineGrid,
  InlineStack,
  ProgressBar,
  Select,
  Text,
  TextField,
} from "@shopify/polaris";
import {
  AlertCircleIcon,
  ChartVerticalFilledIcon,
  CheckCircleIcon,
  ShieldCheckMarkIcon,
} from "@shopify/polaris-icons";

const SIMULATOR_OPTIONS = [
  { label: "Optimize Products (12 credits/product)", value: "optimize_products" },
  { label: "Generate Product Images (25 credits/image)", value: "generate_images" },
  { label: "Optimize Collections (15 credits/collection)", value: "optimize_collections" },
  { label: "Full Catalog Audit (40 credits/audit)", value: "catalog_audit" },
];

function formatDateLabel(value) {
  if (!value) return null;
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return null;
  return d.toLocaleDateString("en-US", {
    year: "numeric",
    month: "short",
    day: "numeric",
  });
}

export default function FinOpsIntelligencePanel({
  finops,
  providerBreakdown,
  creditsRemaining = 0,
  monthlyAllowance = 0,
  plans = [],
  currentPlanPriceUsd = 0,
}) {
  const [simOperation, setSimOperation] = useState("optimize_products");
  const [simQuantity, setSimQuantity] = useState("50");

  const efficiency = finops?.efficiency;
  const forecast = finops?.forecast;
  const wasteAlerts = finops?.waste_alerts || [];
  const healthMonitor = finops?.health_monitor;
  const planAdvisor = finops?.plan_advisor;

  const parsedQty = Number.parseInt(simQuantity || "0", 10);
  const qtyInvalid =
    simQuantity.trim() !== "" &&
    (!Number.isFinite(parsedQty) || parsedQty < 1 || parsedQty > 10000);

  const simResult = useMemo(() => {
    const simDefaults = finops?.simulator_defaults || {};
    const qty = Math.max(0, Number.isFinite(parsedQty) ? parsedQty : 0);
    const config = simDefaults[simOperation] || {
      label: "Operation",
      credits_per_unit: 12,
    };
    const perUnit = Number(config.credits_per_unit || 12);
    const estimatedCredits = qty * perUnit;
    const remainingAfter = creditsRemaining - estimatedCredits;
    const fits = remainingAfter >= 0;
    const capacityPct =
      monthlyAllowance > 0
        ? Math.min(100, Math.round((estimatedCredits / monthlyAllowance) * 100))
        : 0;
    return {
      label: config.label,
      qty,
      perUnit,
      estimatedCredits,
      remainingAfter,
      fits,
      capacityPct,
    };
  }, [
    simOperation,
    parsedQty,
    finops?.simulator_defaults,
    creditsRemaining,
    monthlyAllowance,
  ]);

  const healthTone =
    !healthMonitor?.status
      ? "info"
      : healthMonitor.status === "action_required"
        ? "critical"
        : healthMonitor.status === "needs_attention"
          ? "warning"
          : "success";

  const healthLabel =
    !healthMonitor?.status
      ? "Unavailable"
      : healthMonitor.status === "action_required"
        ? "Action Required"
        : healthMonitor.status === "needs_attention"
          ? "Needs Attention"
          : "Healthy";

  const recommendedPlanObj = plans.find(
    (p) => p.id === planAdvisor?.recommended_plan_id
  );

  const hasEfficiencyScore =
    efficiency &&
    !efficiency.insufficient_data &&
    efficiency.score != null &&
    Number.isFinite(Number(efficiency.score));

  const platformManaged = providerBreakdown?.platform_managed;
  const merchantByok = providerBreakdown?.merchant_byok;
  const platformPricingAvailable = Boolean(
    platformManaged?.pricing_available &&
      platformManaged?.estimated_provider_cost != null
  );

  const exhaustionLabel = formatDateLabel(forecast?.exhaustion_date);

  return (
    <BlockStack gap="500">
      {/* SECTION 7: AI Provider Usage Breakdown */}
      <Card>
        <BlockStack gap="400">
          <InlineStack align="space-between" blockAlign="center" wrap gap="200">
            <BlockStack gap="050">
              <Text as="h2" variant="headingLg">
                AI Provider Usage Breakdown
              </Text>
              <Text as="p" variant="bodySm" tone="subdued">
                Clear separation between platform-managed AI provider expenses, merchant BYOK expenses, Shopify subscription charges (${Number(currentPlanPriceUsd || 0).toFixed(2)} USD/month), and ProductRank AI credits.
              </Text>
            </BlockStack>
            <Badge tone="info">Unified Credit Ledger</Badge>
          </InlineStack>
          <Divider />
          {providerBreakdown ? (
            <InlineGrid columns={{ xs: 1, md: 2 }} gap="400">
              <Box
                padding="400"
                borderWidth="025"
                borderColor="border"
                borderRadius="200"
                background="bg-surface-secondary"
              >
                <BlockStack gap="200">
                  <InlineStack align="space-between" blockAlign="center">
                    <Text as="h3" variant="headingSm">
                      Platform-Managed Gemini
                    </Text>
                    <Badge tone="info">Platform Key</Badge>
                  </InlineStack>
                  <Divider />
                  <InlineStack align="space-between">
                    <Text as="span" variant="bodySm" tone="subdued">
                      Requests
                    </Text>
                    <Text as="span" variant="bodySm" fontWeight="semibold">
                      {Number(platformManaged?.requests ?? 0).toLocaleString()}
                    </Text>
                  </InlineStack>
                  <InlineStack align="space-between">
                    <Text as="span" variant="bodySm" tone="subdued">
                      Credits Consumed
                    </Text>
                    <Text as="span" variant="bodySm" fontWeight="semibold">
                      {Number(platformManaged?.credits_consumed ?? 0).toLocaleString()}
                    </Text>
                  </InlineStack>
                  <InlineStack align="space-between">
                    <Text as="span" variant="bodySm" tone="subdued">
                      Estimated Provider Expense
                    </Text>
                    <Text as="span" variant="bodySm" fontWeight="semibold">
                      {platformPricingAvailable
                        ? `$${Number(platformManaged.estimated_provider_cost).toFixed(4)} USD`
                        : "Cost unavailable"}
                    </Text>
                  </InlineStack>
                </BlockStack>
              </Box>

              <Box
                padding="400"
                borderWidth="025"
                borderColor="border"
                borderRadius="200"
                background="bg-surface-secondary"
              >
                <BlockStack gap="200">
                  <InlineStack align="space-between" blockAlign="center">
                    <Text as="h3" variant="headingSm">
                      Merchant Gemini BYOK
                    </Text>
                    <Badge tone="success">Merchant Key</Badge>
                  </InlineStack>
                  <Divider />
                  <InlineStack align="space-between">
                    <Text as="span" variant="bodySm" tone="subdued">
                      Requests
                    </Text>
                    <Text as="span" variant="bodySm" fontWeight="semibold">
                      {Number(merchantByok?.requests ?? 0).toLocaleString()}
                    </Text>
                  </InlineStack>
                  <InlineStack align="space-between">
                    <Text as="span" variant="bodySm" tone="subdued">
                      Credits Consumed
                    </Text>
                    <Text as="span" variant="bodySm" fontWeight="semibold">
                      {Number(merchantByok?.credits_consumed ?? 0).toLocaleString()}
                    </Text>
                  </InlineStack>
                  <InlineStack align="space-between">
                    <Text as="span" variant="bodySm" tone="subdued">
                      ProductRank-Billed Provider Expense
                    </Text>
                    <Text as="span" variant="bodySm" fontWeight="semibold">
                      $0 (Billed directly by provider)
                    </Text>
                  </InlineStack>
                </BlockStack>
              </Box>
            </InlineGrid>
          ) : (
            <Banner tone="info">
              <Text as="p" variant="bodySm">
                Provider usage breakdown is unavailable until billing analytics finish loading.
              </Text>
            </Banner>
          )}
        </BlockStack>
      </Card>

      {/* SECTION 9: Billing Health Monitor & AI Plan Fit Advisor */}
      <InlineGrid columns={{ xs: 1, md: 2 }} gap="400">
        <Card>
          <BlockStack gap="300">
            <InlineStack align="space-between" blockAlign="center">
              <InlineStack gap="200" blockAlign="center">
                <Icon source={ShieldCheckMarkIcon} tone="base" />
                <Text as="h2" variant="headingMd">
                  Billing Health Monitor
                </Text>
              </InlineStack>
              <Badge tone={healthTone}>{healthLabel}</Badge>
            </InlineStack>
            <Divider />
            {healthMonitor?.status === "action_required" && (
              <Banner tone="critical" title="Action required on AI request health">
                <Text as="p" variant="bodySm">
                  Elevated AI request failure rate detected in this period. Review the Failed AI Requests Analysis below.
                </Text>
              </Banner>
            )}
            {healthMonitor?.checks?.length ? (
              <BlockStack gap="300">
                {healthMonitor.checks.map((chk) => (
                  <Box
                    key={chk.id}
                    padding="300"
                    background="bg-surface-secondary"
                    borderRadius="200"
                  >
                    <InlineStack align="space-between" blockAlign="start" gap="200">
                      <BlockStack gap="050">
                        <Text as="p" variant="bodyMd" fontWeight="semibold">
                          {chk.label}
                        </Text>
                        <Text as="p" variant="bodySm" tone="subdued">
                          {chk.detail}
                        </Text>
                      </BlockStack>
                      <Badge
                        tone={
                          chk.status === "action_required"
                            ? "critical"
                            : chk.status === "needs_attention"
                              ? "warning"
                              : "success"
                        }
                      >
                        {chk.status === "healthy"
                          ? "Healthy"
                          : chk.status === "needs_attention"
                            ? "Needs Attention"
                            : "Critical"}
                      </Badge>
                    </InlineStack>
                  </Box>
                ))}
              </BlockStack>
            ) : (
              <Text as="p" variant="bodySm" tone="subdued">
                Billing health checks will appear once usage data is loaded.
              </Text>
            )}
          </BlockStack>
        </Card>

        <Card>
          <BlockStack gap="300">
            <InlineStack align="space-between" blockAlign="center">
              <InlineStack gap="200" blockAlign="center">
                <Icon source={CheckCircleIcon} tone="base" />
                <Text as="h2" variant="headingMd">
                  Plan Fit Summary
                </Text>
              </InlineStack>
              {planAdvisor?.is_current_optimal ? (
                <Badge tone="success">Optimal Plan</Badge>
              ) : (
                <Badge tone="info">Estimate</Badge>
              )}
            </InlineStack>
            <Divider />
            {planAdvisor ? (
              <BlockStack gap="200">
                <Text as="p" variant="bodyMd">
                  Recommended Plan:{" "}
                  <Text as="span" fontWeight="bold">
                    {recommendedPlanObj?.name ||
                      planAdvisor.recommended_plan_id?.toUpperCase()}
                  </Text>
                </Text>
                <Text as="p" variant="bodySm" tone="subdued">
                  {planAdvisor.reason}
                </Text>
                <InlineStack gap="400" wrap>
                  <Text as="p" variant="bodySm">
                    Estimated Monthly Need:{" "}
                    <Text as="span" fontWeight="semibold">
                      {Number(
                        planAdvisor.estimated_monthly_credit_need || 0
                      ).toLocaleString()}{" "}
                      credits
                    </Text>
                  </Text>
                  <Text as="p" variant="bodySm">
                    Utilization:{" "}
                    <Text as="span" fontWeight="semibold">
                      {planAdvisor.current_utilization_percent ?? 0}%
                    </Text>
                  </Text>
                </InlineStack>
              </BlockStack>
            ) : (
              <Text as="p" variant="bodySm" tone="subdued">
                Plan fit summary will appear once billing data is loaded.
              </Text>
            )}
          </BlockStack>
        </Card>
      </InlineGrid>

      {/* SECTION 10, 11, 12: AI Usage & Cost Insights, Efficiency & Forecast */}
      <Card>
        <BlockStack gap="400">
          <InlineStack align="space-between" blockAlign="center" wrap gap="200">
            <InlineStack gap="200" blockAlign="center">
              <Icon source={ChartVerticalFilledIcon} tone="base" />
              <BlockStack gap="050">
                <Text as="h2" variant="headingLg">
                  AI Usage &amp; Cost Insights
                </Text>
                <Text as="p" variant="bodySm" tone="subdued">
                  Understand your AI credit consumption, provider usage and estimated operating costs.
                </Text>
              </BlockStack>
            </InlineStack>
            <Badge tone="info">Read-Only Simulator &amp; Forecast</Badge>
          </InlineStack>

          <Box
            padding="300"
            background="bg-surface-secondary"
            borderRadius="200"
          >
            <BlockStack gap="100">
              <Text as="p" variant="bodySm">
                • <Text as="span" fontWeight="semibold">AI credits</Text> are ProductRank&apos;s internal monthly usage allowance.
              </Text>
              <Text as="p" variant="bodySm">
                • <Text as="span" fontWeight="semibold">Input tokens</Text> represent product data and rules sent to an AI model; <Text as="span" fontWeight="semibold">output tokens</Text> represent generated SEO content or responses.
              </Text>
              <Text as="p" variant="bodySm">
                • <Text as="span" fontWeight="semibold">Platform-managed Gemini</Text> uses ProductRank&apos;s provider configuration; <Text as="span" fontWeight="semibold">BYOK</Text> uses the merchant&apos;s own Gemini API key. <Text as="span" fontWeight="semibold">Shopify subscription charges</Text> are billed separately by Shopify.
              </Text>
            </BlockStack>
          </Box>

          <Divider />

          <InlineGrid columns={{ xs: 1, md: 2 }} gap="400">
            {/* Credit Consumption Simulator */}
            <Box
              padding="400"
              borderWidth="025"
              borderColor="border"
              borderRadius="200"
            >
              <BlockStack gap="300">
                <Text as="h3" variant="headingMd">
                  Credit Consumption Simulator
                </Text>
                <Text as="p" variant="bodySm" tone="subdued">
                  Estimate credit impact before running bulk AI operations. This simulator never executes an AI operation or deducts credits.
                </Text>
                <Select
                  label="Operation"
                  options={SIMULATOR_OPTIONS}
                  value={simOperation}
                  onChange={setSimOperation}
                />
                <TextField
                  label="Quantity"
                  type="number"
                  min={1}
                  max={10000}
                  value={simQuantity}
                  onChange={setSimQuantity}
                  error={
                    qtyInvalid
                      ? "Enter a valid quantity between 1 and 10,000."
                      : undefined
                  }
                  autoComplete="off"
                />
                <Divider />
                <BlockStack gap="150">
                  <InlineStack align="space-between">
                    <Text as="span" variant="bodySm">
                      Estimated Credits Required
                    </Text>
                    <Text as="span" variant="bodyMd" fontWeight="bold">
                      {simResult.estimatedCredits.toLocaleString()} credits
                    </Text>
                  </InlineStack>
                  <InlineStack align="space-between">
                    <Text as="span" variant="bodySm">
                      Available Credits
                    </Text>
                    <Text as="span" variant="bodySm">
                      {creditsRemaining.toLocaleString()} credits
                    </Text>
                  </InlineStack>
                  <InlineStack align="space-between">
                    <Text as="span" variant="bodySm">
                      Remaining After Operation
                    </Text>
                    <Badge tone={simResult.fits ? "success" : "critical"}>
                      {simResult.fits
                        ? `${simResult.remainingAfter.toLocaleString()} credits left`
                        : `Short by ${Math.abs(simResult.remainingAfter).toLocaleString()} credits`}
                    </Badge>
                  </InlineStack>
                  <ProgressBar
                    progress={simResult.capacityPct}
                    tone={simResult.fits ? "primary" : "critical"}
                    size="small"
                  />
                  {!simResult.fits && (
                    <Banner tone="warning">
                      <Text as="p" variant="bodySm">
                        {`Estimated credits (${simResult.estimatedCredits.toLocaleString()}) exceed your remaining balance (${creditsRemaining.toLocaleString()}). Consider reducing batch size or upgrading your plan.`}
                      </Text>
                    </Banner>
                  )}
                </BlockStack>
              </BlockStack>
            </Box>

            {/* SECTION 11 & 12: Efficiency Score & Forecast */}
            <BlockStack gap="300">
              <Box
                padding="400"
                borderWidth="025"
                borderColor="border"
                borderRadius="200"
              >
                <BlockStack gap="200">
                  <InlineStack align="space-between" blockAlign="center">
                    <Text as="h3" variant="headingMd">
                      AI Credit Efficiency
                    </Text>
                    <Badge
                      tone={
                        !hasEfficiencyScore
                          ? "info"
                          : Number(efficiency.score) >= 75
                            ? "success"
                            : "warning"
                      }
                    >
                      {hasEfficiencyScore
                        ? `${efficiency.score}/100 (${efficiency.grade})`
                        : "Unavailable"}
                    </Badge>
                  </InlineStack>
                  <Text as="p" variant="bodySm" tone="subdued">
                    {hasEfficiencyScore
                      ? efficiency.explanation
                      : "Not enough usage data to calculate an efficiency score."}
                  </Text>
                </BlockStack>
              </Box>

              <Box
                padding="400"
                borderWidth="025"
                borderColor="border"
                borderRadius="200"
              >
                <BlockStack gap="200">
                  <InlineStack align="space-between" blockAlign="center">
                    <Text as="h3" variant="headingMd">
                      AI Credit Forecast
                    </Text>
                    <Badge
                      tone={
                        !forecast || forecast.insufficient_data
                          ? "info"
                          : forecast.trend === "increasing"
                            ? "warning"
                            : "success"
                      }
                    >
                      {!forecast || forecast.insufficient_data
                        ? "Unavailable"
                        : forecast.trend === "increasing"
                          ? "Above Allowance Pace"
                          : "Within Allowance"}
                    </Badge>
                  </InlineStack>
                  {!forecast || forecast.insufficient_data ? (
                    <Text as="p" variant="bodySm" tone="subdued">
                      {forecast?.methodology ||
                        "Forecast is unavailable because there is insufficient historical usage data in this billing period."}
                    </Text>
                  ) : (
                    <BlockStack gap="150">
                      <InlineStack align="space-between">
                        <Text as="span" variant="bodySm" tone="subdued">
                          Average Daily Usage
                        </Text>
                        <Text as="span" variant="bodySm" fontWeight="semibold">
                          {Number(forecast.avg_daily_usage || 0).toLocaleString()} credits/day
                        </Text>
                      </InlineStack>
                      <InlineStack align="space-between">
                        <Text as="span" variant="bodySm" tone="subdued">
                          Predicted End-of-Cycle Consumption
                        </Text>
                        <Text as="span" variant="bodySm" fontWeight="semibold">
                          {Number(
                            forecast.predicted_end_of_cycle_usage || 0
                          ).toLocaleString()}{" "}
                          credits
                        </Text>
                      </InlineStack>
                      <InlineStack align="space-between">
                        <Text as="span" variant="bodySm" tone="subdued">
                          Estimated Remaining Credits
                        </Text>
                        <Text as="span" variant="bodySm" fontWeight="semibold">
                          {Number(
                            forecast.predicted_remaining_credits ?? creditsRemaining
                          ).toLocaleString()}{" "}
                          credits
                        </Text>
                      </InlineStack>
                      {exhaustionLabel && (
                        <InlineStack align="space-between">
                          <Text as="span" variant="bodySm" tone="subdued">
                            Estimated Exhaustion Date
                          </Text>
                          <Badge tone="warning">{exhaustionLabel}</Badge>
                        </InlineStack>
                      )}
                      <Text as="p" variant="bodyXs" tone="subdued">
                        {forecast.methodology}
                      </Text>
                    </BlockStack>
                  )}
                </BlockStack>
              </Box>
            </BlockStack>
          </InlineGrid>

          {wasteAlerts.length > 0 && (
            <BlockStack gap="200">
              <InlineStack gap="200" blockAlign="center">
                <Icon source={AlertCircleIcon} tone="warning" />
                <Text as="h3" variant="headingMd">
                  Usage Alerts
                </Text>
              </InlineStack>
              {wasteAlerts.map((alert) => (
                <Banner
                  key={alert.id}
                  tone={alert.severity === "critical" ? "critical" : "warning"}
                  title={alert.title}
                >
                  <BlockStack gap="100">
                    <Text as="p" variant="bodySm">
                      {alert.description}
                    </Text>
                    <Text as="p" variant="bodySm" fontWeight="semibold">
                      Recommended Action: {alert.suggestion}
                    </Text>
                  </BlockStack>
                </Banner>
              ))}
            </BlockStack>
          )}
        </BlockStack>
      </Card>
    </BlockStack>
  );
}
