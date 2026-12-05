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

export default function FinOpsIntelligencePanel({
  finops,
  providerBreakdown,
  creditsRemaining = 0,
  monthlyAllowance = 0,
  plans = [],
}) {
  const [simOperation, setSimOperation] = useState("optimize_products");
  const [simQuantity, setSimQuantity] = useState("50");

  const efficiency = finops?.efficiency;
  const forecast = finops?.forecast;
  const wasteAlerts = finops?.waste_alerts || [];
  const healthMonitor = finops?.health_monitor;
  const planAdvisor = finops?.plan_advisor;
  const simResult = useMemo(() => {
    const simDefaults = finops?.simulator_defaults || {};
    const qty = Math.max(0, Number.parseInt(simQuantity || "0", 10) || 0);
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
  }, [simOperation, simQuantity, finops?.simulator_defaults, creditsRemaining, monthlyAllowance]);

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

  return (
    <BlockStack gap="500">
      {/* AI Provider Usage Breakdown */}
      {providerBreakdown && (
        <Card>
          <BlockStack gap="300">
            <InlineStack align="space-between" blockAlign="center">
              <Text as="h2" variant="headingMd">
                AI Provider Usage Breakdown
              </Text>
              <Badge tone="info">Unified Credit Ledger</Badge>
            </InlineStack>
            <Divider />
            <InlineGrid columns={{ xs: 1, md: 2 }} gap="400">
              <Box padding="300" borderWidth="025" borderColor="border" borderRadius="200">
                <BlockStack gap="150">
                  <Text as="h3" variant="headingSm">
                    Platform-Managed Gemini
                  </Text>
                  <Text as="p" variant="bodySm">
                    Requests:{" "}
                    <Text as="span" fontWeight="semibold">
                      {Number(providerBreakdown.platform_managed?.requests ?? 0).toLocaleString()}
                    </Text>
                  </Text>
                  <Text as="p" variant="bodySm">
                    Credits Consumed:{" "}
                    <Text as="span" fontWeight="semibold">
                      {Number(providerBreakdown.platform_managed?.credits_consumed ?? 0).toLocaleString()}
                    </Text>
                  </Text>
                  <Text as="p" variant="bodySm" tone="subdued">
                    Estimated Platform Provider Expense:{" "}
                    {providerBreakdown.platform_managed?.estimated_provider_cost != null
                      ? `$${Number(providerBreakdown.platform_managed.estimated_provider_cost).toFixed(4)}`
                      : "Unavailable"}
                  </Text>
                </BlockStack>
              </Box>
              <Box padding="300" borderWidth="025" borderColor="border" borderRadius="200">
                <BlockStack gap="150">
                  <Text as="h3" variant="headingSm">
                    Merchant Gemini BYOK
                  </Text>
                  <Text as="p" variant="bodySm">
                    Requests:{" "}
                    <Text as="span" fontWeight="semibold">
                      {Number(providerBreakdown.merchant_byok?.requests ?? 0).toLocaleString()}
                    </Text>
                  </Text>
                  <Text as="p" variant="bodySm">
                    Credits Consumed:{" "}
                    <Text as="span" fontWeight="semibold">
                      {Number(providerBreakdown.merchant_byok?.credits_consumed ?? 0).toLocaleString()}
                    </Text>
                  </Text>
                  <Text as="p" variant="bodySm" tone="subdued">
                    ProductRank-Billed Provider Expense: $0 (Merchant-owned API key)
                  </Text>
                </BlockStack>
              </Box>
            </InlineGrid>
          </BlockStack>
        </Card>
      )}

      {/* Billing Health Monitor & AI Plan Fit Advisor */}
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
            {healthMonitor?.checks?.length ? (
              <BlockStack gap="200">
                {healthMonitor.checks.map((chk) => (
                  <InlineStack key={chk.id} align="space-between" blockAlign="start" gap="200">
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
                          ? "Attention"
                          : "Action"}
                    </Badge>
                  </InlineStack>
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
                  AI Plan Fit Advisor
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
                    {recommendedPlanObj?.name || planAdvisor.recommended_plan_id?.toUpperCase()}
                  </Text>
                </Text>
                <Text as="p" variant="bodySm" tone="subdued">
                  {planAdvisor.reason}
                </Text>
                <InlineStack gap="400">
                  <Text as="p" variant="bodySm">
                    Estimated Monthly Need:{" "}
                    <Text as="span" fontWeight="semibold">
                      {Number(planAdvisor.estimated_monthly_credit_need || 0).toLocaleString()} credits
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
                Plan fit recommendation will appear once billing data is loaded.
              </Text>
            )}
          </BlockStack>
        </Card>
      </InlineGrid>

      {/* ProductRank AI FinOps Intelligence */}
      <Card>
        <BlockStack gap="400">
          <InlineStack align="space-between" blockAlign="center">
            <InlineStack gap="200" blockAlign="center">
              <Icon source={ChartVerticalFilledIcon} tone="base" />
              <Text as="h2" variant="headingLg">
                ProductRank AI FinOps Intelligence
              </Text>
            </InlineStack>
            <Badge tone="info">Read-Only Simulator &amp; Forecast</Badge>
          </InlineStack>
          <Divider />

          <InlineGrid columns={{ xs: 1, md: 2 }} gap="400">
            {/* Credit Consumption Simulator */}
            <Box padding="300" borderWidth="025" borderColor="border" borderRadius="200">
              <BlockStack gap="300">
                <Text as="h3" variant="headingMd">
                  Credit Consumption Simulator
                </Text>
                <Text as="p" variant="bodySm" tone="subdued">
                  Estimate credit impact before running bulk AI operations. No real AI operation is executed.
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
                  max={5000}
                  value={simQuantity}
                  onChange={setSimQuantity}
                  autoComplete="off"
                />
                <Divider />
                <BlockStack gap="150">
                  <InlineStack align="space-between">
                    <Text as="span" variant="bodySm">Estimated Credits Required</Text>
                    <Text as="span" variant="bodyMd" fontWeight="bold">
                      {simResult.estimatedCredits.toLocaleString()} credits
                    </Text>
                  </InlineStack>
                  <InlineStack align="space-between">
                    <Text as="span" variant="bodySm">Available Credits</Text>
                    <Text as="span" variant="bodySm">
                      {creditsRemaining.toLocaleString()} credits
                    </Text>
                  </InlineStack>
                  <InlineStack align="space-between">
                    <Text as="span" variant="bodySm">Remaining After Operation</Text>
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
                </BlockStack>
              </BlockStack>
            </Box>

            {/* Efficiency Score & Forecast */}
            <BlockStack gap="300">
              <Box padding="300" borderWidth="025" borderColor="border" borderRadius="200">
                <BlockStack gap="200">
                  <InlineStack align="space-between" blockAlign="center">
                    <Text as="h3" variant="headingMd">
                      AI Credit Efficiency Score
                    </Text>
                    <Badge
                      tone={
                        efficiency?.insufficient_data
                          ? "info"
                          : (efficiency?.score ?? 0) >= 75
                            ? "success"
                            : "warning"
                      }
                    >
                      {efficiency?.insufficient_data
                        ? "Unavailable"
                        : `${efficiency?.score}/100 (${efficiency?.grade})`}
                    </Badge>
                  </InlineStack>
                  <Text as="p" variant="bodySm" tone="subdued">
                    {efficiency?.explanation || "No efficiency data available yet."}
                  </Text>
                </BlockStack>
              </Box>

              <Box padding="300" borderWidth="025" borderColor="border" borderRadius="200">
                <BlockStack gap="200">
                  <InlineStack align="space-between" blockAlign="center">
                    <Text as="h3" variant="headingMd">
                      AI Credit Forecast
                    </Text>
                    <Badge tone={forecast?.insufficient_data ? "info" : "attention"}>
                      {forecast?.insufficient_data ? "Insufficient Data" : forecast?.trend}
                    </Badge>
                  </InlineStack>
                  {forecast?.insufficient_data ? (
                    <Text as="p" variant="bodySm" tone="subdued">
                      {forecast.methodology}
                    </Text>
                  ) : (
                    <BlockStack gap="100">
                      <Text as="p" variant="bodySm">
                        Average Daily Usage:{" "}
                        <Text as="span" fontWeight="semibold">
                          {forecast?.avg_daily_usage} credits/day
                        </Text>
                      </Text>
                      <Text as="p" variant="bodySm">
                        Predicted End-of-Cycle Usage:{" "}
                        <Text as="span" fontWeight="semibold">
                          {Number(forecast?.predicted_end_of_cycle_usage || 0).toLocaleString()} credits
                        </Text>
                      </Text>
                      <Text as="p" variant="bodySm" tone="subdued">
                        {forecast?.methodology}
                      </Text>
                    </BlockStack>
                  )}
                </BlockStack>
              </Box>
            </BlockStack>
          </InlineGrid>

          {/* Credit Waste Detector */}
          {wasteAlerts.length > 0 && (
            <BlockStack gap="200">
              <InlineStack gap="200" blockAlign="center">
                <Icon source={AlertCircleIcon} tone="warning" />
                <Text as="h3" variant="headingMd">
                  Credit Waste Detector
                </Text>
              </InlineStack>
              {wasteAlerts.map((alert) => (
                <Banner
                  key={alert.id}
                  tone={alert.severity === "critical" ? "critical" : "warning"}
                  title={alert.title}
                >
                  <BlockStack gap="100">
                    <Text as="p" variant="bodySm">{alert.description}</Text>
                    <Text as="p" variant="bodySm" fontWeight="semibold">
                      Suggestion: {alert.suggestion}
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
