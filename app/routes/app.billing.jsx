import { useEffect, useState } from "react";
import { useFetcher, useLoaderData, useRevalidator } from "react-router";
import polarisStyles from "@shopify/polaris/build/esm/styles.css?url";
import {
  Badge,
  Banner,
  BlockStack,
  Box,
  Button,
  Card,
  Collapsible,
  DataTable,
  Divider,
  EmptyState,
  Icon,
  IndexTable,
  InlineGrid,
  InlineStack,
  Layout,
  Modal,
  Page,
  ProgressBar,
  SkeletonBodyText,
  SkeletonPage,
  Spinner,
  Text,
} from "@shopify/polaris";
import {
  AlertCircleIcon,
  CheckCircleIcon,
  ChevronDownIcon,
  ChevronUpIcon,
  ChartVerticalFilledIcon,
  CreditCardIcon,
  DatabaseIcon,
  KeyIcon,
  RefreshIcon,
  ShieldCheckMarkIcon,
  StarFilledIcon,
  WalletIcon,
} from "@shopify/polaris-icons";
import { authenticate } from "../shopify.server";
import {
  BILLING_PLANS,
  buildEmbeddedBillingReturnUrl,
  cancelShopifySubscription,
  createShopifySubscription,
  fetchActiveShopifySubscriptions,
  fetchBillingTransparencyFromBackend,
  fetchSubscriptionStatusByChargeId,
  isBillingTestMode,
  matchVerifiedPlanFromSubscriptions,
  syncBillingWithBackend,
} from "../src/utils/billing.server";
import UniversalAIProviderModal from "../src/components/ai/UniversalAIProviderModal";
import FinOpsIntelligencePanel from "../src/components/billing/FinOpsIntelligencePanel";
import {
  getAiManagerEligibility,
} from "../src/api/aiManager";

export const links = () => [{ rel: "stylesheet", href: polarisStyles }];

function formatDate(value) {
  if (!value) return "Unavailable";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return "Unavailable";
  return d.toLocaleDateString("en-US", {
    year: "numeric",
    month: "long",
    day: "numeric",
  });
}

export const loader = async ({ request }) => {
  const { admin, session } = await authenticate.admin(request);
  const url = new URL(request.url);
  const chargeId = url.searchParams.get("charge_id");
  const returnedFromShopify = Boolean(chargeId);

  let activeSubscriptions = [];
  let shopifyError = null;
  try {
    activeSubscriptions = await fetchActiveShopifySubscriptions(admin);
  } catch (err) {
    shopifyError =
      err?.message || "Unable to verify active Shopify subscriptions right now.";
  }

  const { plan: verifiedPlan, subscription: activeSubscription } =
    matchVerifiedPlanFromSubscriptions(activeSubscriptions);

  let chargeCallbackState = null;
  if (returnedFromShopify && !shopifyError) {
    if (activeSubscription) {
      chargeCallbackState = {
        tone: "success",
        title: `Verified ${verifiedPlan.name} subscription`,
        message: `Shopify confirmed your ${verifiedPlan.name} plan (${verifiedPlan.monthlyCredits.toLocaleString()} monthly credits).`,
      };
    } else {
      const chargeLookup = await fetchSubscriptionStatusByChargeId(admin, chargeId);
      if (chargeLookup.status === "PENDING") {
        chargeCallbackState = {
          tone: "warning",
          title: "Subscription approval is still pending",
          message:
            "Shopify has not activated this subscription yet. Your store remains on the Free plan until Shopify confirms approval.",
        };
      } else if (
        chargeLookup.status === "DECLINED" ||
        chargeLookup.status === "CANCELLED" ||
        chargeLookup.status === "EXPIRED"
      ) {
        chargeCallbackState = {
          tone: "info",
          title: "Subscription approval was not completed",
          message:
            "The subscription approval was declined or cancelled in Shopify. Your store remains on the Free plan.",
        };
      } else {
        chargeCallbackState = {
          tone: "warning",
          title: "Unrecognized subscription charge reference",
          message:
            "No active subscription matched the returned charge reference. Your store remains on the Free plan.",
        };
      }
    }
  }

  let backendSummary = null;
  let initialTransparency = null;
  let backendAvailable = false;
  let backendError = null;

  if (!shopifyError) {
    const [syncResult, transparencyResult] = await Promise.allSettled([
      syncBillingWithBackend({
        shop: session.shop,
        activeSubscriptions,
      }),
      fetchBillingTransparencyFromBackend({
        shop: session.shop,
      }),
    ]);

    if (syncResult.status === "fulfilled") {
      backendSummary = syncResult.value;
      backendAvailable = Boolean(backendSummary);
    } else {
      backendError =
        syncResult.reason?.message ||
        "Application credit service is temporarily unavailable.";
    }

    if (transparencyResult.status === "fulfilled") {
      initialTransparency = transparencyResult.value;
      if (!backendAvailable && initialTransparency?.plan) {
        backendSummary = initialTransparency;
        backendAvailable = true;
        backendError = null;
      }
    }
  }

  return {
    shop: session.shop,
    billingTestMode: isBillingTestMode(),
    verifiedPlan,
    activeSubscription,
    backendSummary,
    initialTransparency,
    backendAvailable,
    backendError,
    shopifyError,
    returnedFromShopify,
    chargeCallbackState,
    plans: Object.values(BILLING_PLANS),
  };
};

export const action = async ({ request }) => {
  const { admin, session } = await authenticate.admin(request);
  const formData = await request.formData();
  const intent = String(formData.get("intent") || "");

  if (intent === "choose_plan") {
    const planId = String(formData.get("planId") || "").trim().toLowerCase();
    if (!["starter", "growth", "pro"].includes(planId)) {
      return { ok: false, error: "Unsupported paid plan selected." };
    }

    const returnUrl = buildEmbeddedBillingReturnUrl({
      shop: session.shop,
      requestUrl: request.url,
    });

    try {
      const result = await createShopifySubscription(admin, {
        planId,
        returnUrl,
        test: isBillingTestMode(),
      });
      if (result.alreadyActive) {
        const subs = await fetchActiveShopifySubscriptions(admin);
        await syncBillingWithBackend({
          shop: session.shop,
          activeSubscriptions: subs,
        }).catch(() => null);
        return {
          ok: true,
          message: "Your store is already subscribed to this plan.",
        };
      }
      return {
        ok: true,
        confirmationUrl: result.confirmationUrl,
      };
    } catch (err) {
      return {
        ok: false,
        error: err?.message || "Failed to initiate Shopify subscription.",
      };
    }
  }

  if (intent === "cancel_subscription") {
    try {
      const currentSubs = await fetchActiveShopifySubscriptions(admin);
      const { subscription: activeSub } =
        matchVerifiedPlanFromSubscriptions(currentSubs);
      if (!activeSub?.id) {
        return {
          ok: false,
          error: "No active paid Shopify subscription was found to cancel.",
        };
      }
      await cancelShopifySubscription(admin, activeSub.id);
      const updatedSubs = await fetchActiveShopifySubscriptions(admin);
      await syncBillingWithBackend({
        shop: session.shop,
        activeSubscriptions: updatedSubs,
      }).catch(() => null);
      return {
        ok: true,
        message:
          "Subscription cancelled in Shopify. Your store is now on the Free plan.",
      };
    } catch (err) {
      return {
        ok: false,
        error: err?.message || "Failed to cancel Shopify subscription.",
      };
    }
  }

  if (intent === "refresh_status") {
    try {
      const subs = await fetchActiveShopifySubscriptions(admin);
      await syncBillingWithBackend({
        shop: session.shop,
        activeSubscriptions: subs,
      });
      return {
        ok: true,
        message: "Subscription and credit status refreshed from Shopify.",
      };
    } catch (err) {
      return {
        ok: false,
        error: err?.message || "Unable to refresh billing status.",
      };
    }
  }

  return { ok: false, error: "Unsupported billing action." };
};


export default function BillingPage() {
  const {
    shop,
    billingTestMode,
    verifiedPlan,
    activeSubscription,
    backendSummary,
    initialTransparency,
    backendAvailable,
    backendError,
    shopifyError,
    chargeCallbackState,
    plans,
  } = useLoaderData();

  const fetcher = useFetcher();
  const revalidator = useRevalidator();
  const [cancelModalOpen, setCancelModalOpen] = useState(false);
  const [detailsOpen, setDetailsOpen] = useState(false);
  const [faqOpen, setFaqOpen] = useState(false);
  const [submittingPlanId, setSubmittingPlanId] = useState(null);
  const [providerModalOpen, setProviderModalOpen] = useState(false);
  const [proCheckLoading, setProCheckLoading] = useState(false);
  const [proBlockMessage, setProBlockMessage] = useState(null);

  const [transparency, setTransparency] = useState(initialTransparency);
  const [loadingTransparency] = useState(false);

  useEffect(() => {
    setTransparency(initialTransparency);
  }, [initialTransparency]);


  const scrollToPlans = () => {
    if (typeof document !== "undefined") {
      document.getElementById("choose-your-plan")?.scrollIntoView({ behavior: "smooth" });
    }
  };

  const isBusy = fetcher.state !== "idle";
  const isRevalidating = revalidator.state === "loading" && !isBusy;

  useEffect(() => {
    if (fetcher.state === "idle") {
      setSubmittingPlanId(null);
    }
    if (fetcher.data?.confirmationUrl && typeof window !== "undefined") {
      window.open(fetcher.data.confirmationUrl, "_top");
      return;
    }
    if (fetcher.data?.ok) {
      setCancelModalOpen(false);
      revalidator.revalidate();
    }
  }, [fetcher.state, fetcher.data, revalidator]);

  if (isRevalidating && !backendSummary) {
    return (
      <SkeletonPage title="Billing & Plans" primaryAction>
        <Layout>
          <Layout.Section>
            <Card>
              <SkeletonBodyText lines={4} />
            </Card>
          </Layout.Section>
          <Layout.Section>
            <Card>
              <SkeletonBodyText lines={6} />
            </Card>
          </Layout.Section>
        </Layout>
      </SkeletonPage>
    );
  }

  const currentPlan = verifiedPlan || backendSummary?.plan || {
    id: "free",
    name: "Free",
    monthlyPriceUsd: 0,
    monthlyCredits: 200,
  };
  const currentPlanId = currentPlan.id || "free";
  const currentPlanPrice =
    currentPlan.monthly_price_usd ?? currentPlan.monthlyPriceUsd ?? 0;
  const currentPlanCredits =
    currentPlan.monthly_credits ?? currentPlan.monthlyCredits ?? 200;
  const credits = backendSummary?.credits || null;
  const byok = backendSummary?.byok || null;

  const handleChoosePlan = (planId) => {
    setSubmittingPlanId(planId);
    fetcher.submit({ intent: "choose_plan", planId }, { method: "post" });
  };

  const handleCancelSubscription = () => {
    fetcher.submit({ intent: "cancel_subscription" }, { method: "post" });
  };

  const handleRefresh = () => {
    fetcher.submit({ intent: "refresh_status" }, { method: "post" });
  };

  const handleOpenAiProviderManager = async () => {
    setProBlockMessage(null);
    if (currentPlanId !== "pro" || !byok?.eligible) {
      setProBlockMessage("Universal AI Provider Manager is available exclusively on the PRO plan.");
      return;
    }
    setProCheckLoading(true);
    try {
      const eligibility = await getAiManagerEligibility();
      if (eligibility?.eligible) {
        setProviderModalOpen(true);
      } else {
        setProBlockMessage(
          eligibility?.reason ||
            "Universal AI Provider Manager is available exclusively on an active verified PRO plan."
        );
      }
    } catch (err) {
      setProBlockMessage(
        err?.message || "Unable to verify PRO subscription eligibility right now."
      );
    } finally {
      setProCheckLoading(false);
    }
  };

  const planRank = { free: 0, starter: 1, growth: 2, pro: 3 };
  const currentRank = planRank[currentPlanId] ?? 0;

  const planAiProviderLabel = (planId) =>
    planId === "pro" ? "Merchant Gemini BYOK" : "Platform-managed Gemini";

  const statusTone =
    activeSubscription?.status === "ACTIVE"
      ? "success"
      : currentPlanId === "free"
      ? "info"
      : "attention";

  const nextBillingOrReset = formatDate(
    activeSubscription?.currentPeriodEnd ||
      currentPlan.current_period_end ||
      credits?.next_reset_at
  );

  return (
    <Page
      title="Billing & Plans"
      subtitle="Manage your subscription, AI credits, and billing preferences."
      titleMetadata={
        <InlineStack gap="200" blockAlign="center" wrap>
          <Badge tone={statusTone}>
            {`${currentPlan.name} · ${activeSubscription?.status || "Active"}`}
          </Badge>
          <Text as="span" variant="bodySm" tone="subdued">
            {shop}
          </Text>
        </InlineStack>
      }
      primaryAction={{
        content: "Refresh status",
        icon: RefreshIcon,
        onAction: handleRefresh,
        loading: isBusy && !submittingPlanId && !cancelModalOpen,
      }}
    >
      <BlockStack gap="600">
        {shopifyError && (
          <Banner tone="critical" title="Could not verify your Shopify subscription">
            <Text as="p" variant="bodyMd">
              {shopifyError}
            </Text>
          </Banner>
        )}

        {backendError && (
          <Banner tone="warning" title="Credit balance is temporarily unavailable">
            <Text as="p" variant="bodyMd">
              {backendError}
            </Text>
          </Banner>
        )}

        {chargeCallbackState && !shopifyError && (
          <Banner tone={chargeCallbackState.tone} title={chargeCallbackState.title}>
            <Text as="p" variant="bodyMd">
              {chargeCallbackState.message}
            </Text>
          </Banner>
        )}

        {fetcher.data?.error && (
          <Banner tone="critical" title="Could not update subscription">
            <Text as="p" variant="bodyMd">
              {fetcher.data.error}
            </Text>
          </Banner>
        )}

        {fetcher.data?.ok && fetcher.data?.message && (
          <Banner tone="success">
            <Text as="p" variant="bodyMd">
              {fetcher.data.message}
            </Text>
          </Banner>
        )}

        {backendAvailable && credits?.alert_state === "exhausted" && (
          <Banner
            tone="critical"
            title="Your monthly AI credits have been used!"
            action={{ content: "View Available Plans", onAction: scrollToPlans }}
          >
            <Text as="p" variant="bodyMd">
              {`You have consumed all ${credits.allowance.toLocaleString()} of your monthly AI credits. Upgrade your plan to continue using advanced AI-powered catalog optimization and automation.`}
            </Text>
          </Banner>
        )}

        {backendAvailable && credits?.alert_state === "low" && (
          <Banner
            tone="warning"
            title="Low AI credit balance"
            action={{ content: "View Available Plans", onAction: scrollToPlans }}
          >
            <Text as="p" variant="bodyMd">
              Your AI credits are running low. Consider upgrading your plan to avoid interruptions.
            </Text>
          </Banner>
        )}


        {/* Section 9: Choose Your Plan */}
        <div id="choose-your-plan">
        <BlockStack gap="300">
          <BlockStack gap="100">
            <Text as="h2" variant="headingLg">
              Choose your plan
            </Text>
            <Text as="p" variant="bodySm" tone="subdued">
              Simple monthly pricing in USD. Upgrades and cancellations are handled
              securely through Shopify.
            </Text>
          </BlockStack>

          <InlineGrid columns={{ xs: 1, sm: 2, lg: 4 }} gap="400">
            {plans.map((plan) => {
              const isCurrent = currentPlanId === plan.id;
              const isSubmittingThis = isBusy && submittingPlanId === plan.id;
              const isUpgrade = (planRank[plan.id] ?? 0) > currentRank;

              return (
                <Card
                  key={plan.id}
                  background={
                    isCurrent
                      ? "bg-surface-success-secondary"
                      : plan.recommended
                      ? "bg-surface-secondary"
                      : "bg-surface"
                  }
                >
                  <BlockStack gap="600">
                    <BlockStack gap="300">
                      <InlineStack align="space-between" blockAlign="center" wrap>
                        <Text as="h3" variant="headingMd">
                          {plan.name.toUpperCase()}
                        </Text>
                        {isCurrent ? (
                          <Badge tone="success">Current Plan</Badge>
                        ) : plan.recommended ? (
                          <Badge tone="info" icon={StarFilledIcon}>
                            Recommended
                          </Badge>
                        ) : null}
                      </InlineStack>

                      <BlockStack gap="050">
                        <Text as="p" variant="heading2xl">
                          ${plan.monthlyPriceUsd}
                          <Text as="span" variant="bodySm" tone="subdued">
                            /month
                          </Text>
                        </Text>
                        <Text as="p" variant="bodyMd" fontWeight="medium">
                          {plan.monthlyCredits.toLocaleString()} credits / month
                        </Text>
                        <Text as="p" variant="bodyXs" tone="subdued">
                          {planAiProviderLabel(plan.id)}
                        </Text>
                      </BlockStack>

                      <Divider />

                      <BlockStack gap="200">
                        {plan.features.map((feat) => (
                          <InlineStack key={feat} gap="200" blockAlign="start" wrap={false}>
                            <Box>
                              <Icon source={CheckCircleIcon} tone="success" />
                            </Box>
                            <Text as="span" variant="bodySm">
                              {feat}
                            </Text>
                          </InlineStack>
                        ))}
                      </BlockStack>
                    </BlockStack>

                    <Box>
                      {isCurrent ? (
                        <Button fullWidth disabled>
                          Current Plan
                        </Button>
                      ) : plan.id === "free" ? (
                        <Button
                          fullWidth
                          tone="critical"
                          disabled={isBusy || !activeSubscription}
                          onClick={() => setCancelModalOpen(true)}
                        >
                          Switch to Free
                        </Button>
                      ) : (
                        <Button
                          fullWidth
                          variant={plan.recommended ? "primary" : "secondary"}
                          loading={isSubmittingThis}
                          disabled={isBusy}
                          onClick={() => handleChoosePlan(plan.id)}
                        >
                          {isUpgrade ? `Upgrade to ${plan.name}` : `Switch to ${plan.name}`}
                        </Button>
                      )}
                    </Box>
                  </BlockStack>
                </Card>
              );
            })}
          </InlineGrid>
        </BlockStack>



        {/* Section 5: Plan Comparison */}
        <Card padding="0">
          <Box padding="400">
            <BlockStack gap="100">
              <Text as="h2" variant="headingLg">
                Plan comparison
              </Text>
              <Text as="p" variant="bodySm" tone="subdued">
                Compare monthly pricing, AI credit allowances, and key management across all plans.
              </Text>
            </BlockStack>
          </Box>
          <IndexTable
            resourceName={{ singular: "plan", plural: "plans" }}
            itemCount={plans.length}
            selectable={false}
            headings={[
              { title: "Plan" },
              { title: "Monthly Price" },
              { title: "Monthly Credits" },
              { title: "AI Provider" },
              { title: "Billing Cycle" },
              { title: "Management" },
            ]}
          >
            {plans.map((p, index) => {
              const isCurrent = currentPlanId === p.id;
              return (
                <IndexTable.Row id={p.id} key={p.id} position={index}>
                  <IndexTable.Cell>
                    <Box paddingBlock="150">
                      <InlineStack gap="200" blockAlign="center">
                        <Text as="span" variant="headingSm" fontWeight="bold">
                          {p.name}
                        </Text>
                        {isCurrent && <Badge tone="success">Current Plan</Badge>}
                      </InlineStack>
                    </Box>
                  </IndexTable.Cell>
                  <IndexTable.Cell>
                    <Box paddingBlock="150">
                      <Text as="span" variant="headingSm" fontWeight="semibold">
                        ${p.monthlyPriceUsd}
                      </Text>
                      <Text as="span" variant="bodySm" tone="subdued">
                        {" "}/ month
                      </Text>
                    </Box>
                  </IndexTable.Cell>
                  <IndexTable.Cell>
                    <Box paddingBlock="150">
                      <Text as="span" variant="bodyMd" fontWeight="semibold">
                        {p.monthlyCredits.toLocaleString()}
                      </Text>
                      <Text as="span" variant="bodyXs" tone="subdued">
                        {" "}credits
                      </Text>
                    </Box>
                  </IndexTable.Cell>
                  <IndexTable.Cell>
                    <Box paddingBlock="150">
                      <Text as="span" variant="bodySm">
                        {planAiProviderLabel(p.id)}
                      </Text>
                    </Box>
                  </IndexTable.Cell>
                  <IndexTable.Cell>
                    <Box paddingBlock="150">
                      <Text as="span" variant="bodySm" tone="subdued">
                        {p.id === "free" ? "30-day credit reset" : "30-day Shopify recurring"}
                      </Text>
                    </Box>
                  </IndexTable.Cell>
                  <IndexTable.Cell>
                    <Box paddingBlock="150">
                      <Text as="span" variant="bodySm" tone="subdued">
                        {p.id === "free"
                          ? "Cancel paid plan to switch"
                          : "Upgrade or cancel anytime"}
                      </Text>
                    </Box>
                  </IndexTable.Cell>
                </IndexTable.Row>
              );
            })}
          </IndexTable>
        </Card>


        {/* Section 1: Current Plan Summary & Section 2: Credit Balance */}
        <Layout>
          <Layout.Section variant="oneThird">
            <Card>
              <BlockStack gap="400">
                <InlineStack align="space-between" blockAlign="center">
                  <Text as="h2" variant="headingSm" tone="subdued">
                    Current plan
                  </Text>
                  <Badge tone={statusTone}>
                    {activeSubscription?.status || "ACTIVE"}
                  </Badge>
                </InlineStack>

                <BlockStack gap="100">
                  <Text as="p" variant="headingXl">
                    {currentPlan.name}
                  </Text>
                  <Text as="p" variant="headingMd" tone="subdued">
                    ${currentPlanPrice} USD / month
                  </Text>
                </BlockStack>

                <Divider />

                <BlockStack gap="200">
                  <InlineStack align="space-between">
                    <Text as="span" variant="bodySm" tone="subdued">
                      Monthly allowance
                    </Text>
                    <Text as="span" variant="bodySm" fontWeight="medium">
                      {currentPlanCredits.toLocaleString()} AI credits
                    </Text>
                  </InlineStack>
                  <InlineStack align="space-between">
                    <Text as="span" variant="bodySm" tone="subdued">
                      Store
                    </Text>
                    <Text as="span" variant="bodySm" fontWeight="medium">
                      {shop}
                    </Text>
                  </InlineStack>
                  <InlineStack align="space-between">
                    <Text as="span" variant="bodySm" tone="subdued">
                      {activeSubscription ? "Next billing date" : "Next credit reset"}
                    </Text>
                    <Text as="span" variant="bodySm" fontWeight="medium">
                      {nextBillingOrReset}
                    </Text>
                  </InlineStack>
                </BlockStack>

                {activeSubscription && (
                  <Box paddingBlockStart="100">
                    <Button
                      tone="critical"
                      variant="plain"
                      disabled={isBusy}
                      onClick={() => setCancelModalOpen(true)}
                    >
                      Cancel subscription
                    </Button>
                  </Box>
                )}
              </BlockStack>
            </Card>
          </Layout.Section>

          <Layout.Section>
            <Card>
              <BlockStack gap="400">
                <InlineStack align="space-between" blockAlign="center">
                  <Text as="h2" variant="headingSm" tone="subdued">
                    Credit balance
                  </Text>
                  {backendAvailable && credits ? (
                    <Text as="span" variant="bodySm" tone="subdued">
                      {credits.usage_percent}% used
                    </Text>
                  ) : (
                    <Badge tone="warning">Unavailable</Badge>
                  )}
                </InlineStack>

                {backendAvailable && credits ? (
                  <BlockStack gap="400">
                    <BlockStack gap="050">
                      <Text as="p" variant="heading2xl" fontWeight="bold">
                        {credits.remaining.toLocaleString()}
                      </Text>
                      <Text as="p" variant="bodyMd" tone="subdued">
                        credits remaining this month
                      </Text>
                    </BlockStack>

                    <ProgressBar
                      progress={Math.max(0, Math.min(100, credits.usage_percent))}
                      tone={credits.usage_percent >= 90 ? "critical" : "primary"}
                    />

                    <InlineStack align="space-between" wrap gap="200">
                      <Text as="span" variant="bodySm" tone="subdued">
                        {credits.consumed.toLocaleString()} Used · {credits.remaining.toLocaleString()} Remaining
                      </Text>
                      <Text as="span" variant="bodySm" tone="subdued">
                        Credits reset on: {formatDate(credits.next_reset_at)}
                      </Text>
                    </InlineStack>

                    {transparency?.estimated_remaining_operations != null && (
                      <Banner tone="info">
                        <Text as="p" variant="bodySm">
                          {`Estimated capacity: Based on your recent usage, you have approximately ${transparency.estimated_remaining_operations.toLocaleString()} similar AI operations remaining (estimate only).`}
                        </Text>
                      </Banner>
                    )}

                    {(transparency?.usage_trends || []).length > 0 && (
                      <BlockStack gap="150">
                        <Text as="span" variant="bodyXs" fontWeight="semibold" tone="subdued">
                          Recent Daily Credit &amp; Token Activity
                        </Text>
                        <InlineGrid columns={{ xs: 2, sm: 4 }} gap="200">
                          {(transparency.usage_trends || []).slice(-4).map((t) => (
                            <Box key={t.date} padding="200" background="bg-surface-secondary" borderRadius="150">
                              <BlockStack gap="050">
                                <Text as="span" variant="bodyXs" tone="subdued">{t.date}</Text>
                                <Text as="span" variant="bodySm" fontWeight="medium">
                                  {`${t.requests} req · ${Number(t.total_tokens || 0).toLocaleString()} tok`}
                                </Text>
                              </BlockStack>
                            </Box>
                          ))}
                        </InlineGrid>
                      </BlockStack>
                    )}
                  </BlockStack>
                ) : (
                  <EmptyState heading="Credit balance unavailable" image="">
                    <Text as="p" variant="bodyMd">
                      Connect to the application backend to view your monthly credit
                      allowance and remaining balance.
                    </Text>
                  </EmptyState>
                )}
              </BlockStack>
            </Card>
          </Layout.Section>
        </Layout>


        {/* Section 4: AI Token Consumption */}
        <Card>
          <BlockStack gap="400">
            <InlineStack align="space-between" blockAlign="center" wrap gap="200">
              <InlineStack gap="200" blockAlign="center">
                <Icon source={DatabaseIcon} tone="info" />
                <BlockStack gap="050">
                  <Text as="h2" variant="headingLg">
                    AI Token Consumption
                  </Text>
                  <Text as="p" variant="bodySm" tone="subdued">
                    Token usage is recorded from actual AI provider response metadata whenever available.
                  </Text>
                </BlockStack>
              </InlineStack>
              {loadingTransparency && <Spinner size="small" />}
            </InlineStack>

            <InlineGrid columns={{ xs: 2, sm: 3, md: 6 }} gap="300">
              <Box padding="300" background="bg-surface-secondary" borderRadius="200">
                <BlockStack gap="050">
                  <Text as="span" variant="bodyXs" tone="subdued">Total Input Tokens</Text>
                  <Text as="p" variant="headingMd">
                    {(transparency?.token_consumption?.total_input_tokens ?? 0).toLocaleString()}
                  </Text>
                </BlockStack>
              </Box>
              <Box padding="300" background="bg-surface-secondary" borderRadius="200">
                <BlockStack gap="050">
                  <Text as="span" variant="bodyXs" tone="subdued">Total Output Tokens</Text>
                  <Text as="p" variant="headingMd">
                    {(transparency?.token_consumption?.total_output_tokens ?? 0).toLocaleString()}
                  </Text>
                </BlockStack>
              </Box>
              <Box padding="300" background="bg-surface-secondary" borderRadius="200">
                <BlockStack gap="050">
                  <Text as="span" variant="bodyXs" tone="subdued">Total Tokens</Text>
                  <Text as="p" variant="headingMd">
                    {(transparency?.token_consumption?.total_tokens ?? 0).toLocaleString()}
                  </Text>
                </BlockStack>
              </Box>
              <Box padding="300" background="bg-surface-secondary" borderRadius="200">
                <BlockStack gap="050">
                  <Text as="span" variant="bodyXs" tone="subdued">Total AI Requests</Text>
                  <Text as="p" variant="headingMd">
                    {(transparency?.token_consumption?.total_requests ?? 0).toLocaleString()}
                  </Text>
                </BlockStack>
              </Box>
              <Box padding="300" background="bg-surface-secondary" borderRadius="200">
                <BlockStack gap="050">
                  <Text as="span" variant="bodyXs" tone="subdued">Successful Requests</Text>
                  <Text as="p" variant="headingMd" tone="success">
                    {(transparency?.token_consumption?.successful_requests ?? 0).toLocaleString()}
                  </Text>
                </BlockStack>
              </Box>
              <Box padding="300" background="bg-surface-secondary" borderRadius="200">
                <BlockStack gap="050">
                  <Text as="span" variant="bodyXs" tone="subdued">Failed Requests</Text>
                  <Text as="p" variant="headingMd" tone="critical">
                    {(transparency?.token_consumption?.failed_requests ?? 0).toLocaleString()}
                  </Text>
                </BlockStack>
              </Box>
            </InlineGrid>

            {(() => {
              const tc = transparency?.token_consumption || {};
              const inTok = Number(tc.total_input_tokens || 0);
              const outTok = Number(tc.total_output_tokens || 0);
              const sumTok = inTok + outTok;
              const inPct = sumTok > 0 ? Math.round((inTok / sumTok) * 100) : 0;
              const outPct = sumTok > 0 ? 100 - inPct : 0;
              return (
                <BlockStack gap="200">
                  <InlineStack align="space-between">
                    <Text as="span" variant="bodySm" fontWeight="medium">
                      Input vs Output Token Ratio
                    </Text>
                    <Text as="span" variant="bodySm" tone="subdued">
                      {sumTok > 0 ? `${inPct}% Input · ${outPct}% Output` : "No token usage recorded yet"}
                    </Text>
                  </InlineStack>
                  <ProgressBar progress={inPct} tone="primary" size="small" />
                </BlockStack>
              );
            })()}

            {(transparency?.token_consumption?.usage_unavailable_count ?? 0) > 0 && (
              <Banner tone="info">
                <Text as="p" variant="bodySm">
                  {`${transparency.token_consumption.usage_unavailable_count} request(s) (such as image generation or providers without token metadata) are marked Not Applicable rather than fabricated.`}
                </Text>
              </Banner>
            )}
          </BlockStack>
        </Card>

        {/* Section 5: AI Spending Breakdown */}
        <Card>
          <BlockStack gap="400">
            <InlineStack gap="200" blockAlign="center">
              <Icon source={WalletIcon} tone="caution" />
              <BlockStack gap="050">
                <Text as="h2" variant="headingLg">
                  AI Spending Breakdown
                </Text>
                <Text as="p" variant="bodySm" tone="subdued">
                  Clear separation between your Shopify subscription charge, platform-managed AI provider costs, and Pro BYOK usage.
                </Text>
              </BlockStack>
            </InlineStack>

            <DataTable
              columnContentTypes={["text", "text", "text"]}
              headings={["Item", "Type", "Amount (USD)"]}
              rows={[
                [
                  `Shopify Plan Subscription (${currentPlan.name})`,
                  "Actual monthly subscription billed by Shopify",
                  `$${Number(currentPlanPrice || 0).toFixed(2)} USD / month`,
                ],
                [
                  "Platform-Managed AI Provider Cost",
                  "Estimated provider cost (Platform Gemini/failover)",
                  transparency?.spending_breakdown?.pricing_available &&
                  transparency?.spending_breakdown?.platform_ai_cost_usd != null
                    ? `$${Number(transparency.spending_breakdown.platform_ai_cost_usd).toFixed(4)} USD`
                    : "Unavailable",
                ],
                ...(currentPlanId === "pro" || (transparency?.spending_breakdown?.byok_requests ?? 0) > 0
                  ? [
                      [
                        "Merchant BYOK AI Usage (Not billed by ProductRank)",
                        `${transparency?.spending_breakdown?.byok_requests ?? 0} request(s) on merchant key`,
                        transparency?.spending_breakdown?.byok_ai_cost_usd != null
                          ? `$${Number(transparency.spending_breakdown.byok_ai_cost_usd).toFixed(4)} USD (estimated)`
                          : "No BYOK usage recorded",
                      ],
                    ]
                  : []),
                ...(transparency?.spending_breakdown?.purchased_api_credits != null
                  ? [
                      [
                        "Merchant-Entered Purchased API Balance",
                        "Self-reported external provider balance",
                        `$${Number(transparency.spending_breakdown.purchased_api_credits).toFixed(2)} USD`,
                      ],
                    ]
                  : []),
                [
                  "Total Estimated AI Usage Cost",
                  "Estimated provider usage across recorded requests",
                  transparency?.spending_breakdown?.total_estimated_ai_cost_usd != null
                    ? `$${Number(transparency.spending_breakdown.total_estimated_ai_cost_usd).toFixed(4)} USD`
                    : "Unavailable",
                ],
              ]}
            />
          </BlockStack>
        </Card>

        {/* Section 6: Feature-wise Usage Breakdown & Most Expensive Features */}
        <Card>
          <BlockStack gap="400">
            <InlineStack gap="200" blockAlign="center">
              <Icon source={ChartVerticalFilledIcon} tone="success" />
              <BlockStack gap="050">
                <Text as="h2" variant="headingLg">
                  Feature-wise Usage Breakdown
                </Text>
                <Text as="p" variant="bodySm" tone="subdued">
                  Requests, tokens, credits consumed, and estimated AI cost by ProductRank feature.
                </Text>
              </BlockStack>
            </InlineStack>

            {(transparency?.token_consumption?.by_feature || []).length === 0 ? (
              <Banner tone="info">
                <Text as="p" variant="bodySm">
                  No feature-level AI usage recorded for this billing period yet.
                </Text>
              </Banner>
            ) : (
              <>
                <DataTable
                  columnContentTypes={["text", "numeric", "text", "text", "text", "numeric", "text"]}
                  headings={["Feature", "Requests", "Input Tokens", "Output Tokens", "Total Tokens", "Credits Consumed", "Estimated Cost"]}
                  rows={(transparency?.token_consumption?.by_feature || []).map((f) => [
                    f.feature,
                    Number(f.requests || 0).toLocaleString(),
                    f.usage_available ? Number(f.input_tokens || 0).toLocaleString() : "Not Applicable",
                    f.usage_available ? Number(f.output_tokens || 0).toLocaleString() : "Not Applicable",
                    f.usage_available ? Number(f.total_tokens || 0).toLocaleString() : "Not Applicable",
                    Number(f.credits_consumed || 0).toLocaleString(),
                    f.pricing_available && f.estimated_cost_usd != null
                      ? `$${Number(f.estimated_cost_usd).toFixed(4)} USD`
                      : "Unavailable",
                  ])}
                />

                {(transparency?.most_expensive_features || []).length > 0 && (
                  <BlockStack gap="200">
                    <Text as="h3" variant="headingSm">
                      Most Resource-Intensive AI Features
                    </Text>
                    <InlineGrid columns={{ xs: 1, sm: 2 }} gap="300">
                      {(transparency.most_expensive_features || []).slice(0, 4).map((item) => (
                        <Box key={item.feature} padding="200" background="bg-surface-secondary" borderRadius="150">
                          <BlockStack gap="100">
                            <InlineStack align="space-between">
                              <Text as="span" variant="bodySm" fontWeight="medium">{item.feature}</Text>
                              <Text as="span" variant="bodySm" tone="subdued">{`${item.share_percent}%`}</Text>
                            </InlineStack>
                            <ProgressBar progress={Math.min(100, Math.max(0, Number(item.share_percent || 0)))} size="small" />
                          </BlockStack>
                        </Box>
                      ))}
                    </InlineGrid>
                  </BlockStack>
                )}
              </>
            )}
          </BlockStack>
        </Card>

        {/* Section 8: Monthly Billing & Reset Information */}
        <Card>
          <BlockStack gap="300">
            <Text as="h2" variant="headingLg">
              Monthly Billing &amp; Reset Information
            </Text>
            <InlineGrid columns={{ xs: 1, sm: 2, md: 5 }} gap="300">
              <Box padding="200" background="bg-surface-secondary" borderRadius="150">
                <Text as="p" variant="bodyXs" tone="subdued">Current Period Start</Text>
                <Text as="p" variant="bodySm" fontWeight="medium">
                  {formatDate(credits?.billing_period_start)}
                </Text>
              </Box>
              <Box padding="200" background="bg-surface-secondary" borderRadius="150">
                <Text as="p" variant="bodyXs" tone="subdued">Next Reset Date</Text>
                <Text as="p" variant="bodySm" fontWeight="medium">
                  {nextBillingOrReset}
                </Text>
              </Box>
              <Box padding="200" background="bg-surface-secondary" borderRadius="150">
                <Text as="p" variant="bodyXs" tone="subdued">Monthly Allowance</Text>
                <Text as="p" variant="bodySm" fontWeight="medium">
                  {`${(credits?.allowance ?? currentPlanCredits).toLocaleString()} credits`}
                </Text>
              </Box>
              <Box padding="200" background="bg-surface-secondary" borderRadius="150">
                <Text as="p" variant="bodyXs" tone="subdued">Consumed This Period</Text>
                <Text as="p" variant="bodySm" fontWeight="medium">
                  {`${(credits?.consumed ?? 0).toLocaleString()} credits`}
                </Text>
              </Box>
              <Box padding="200" background="bg-surface-secondary" borderRadius="150">
                <Text as="p" variant="bodyXs" tone="subdued">Remaining Credits</Text>
                <Text as="p" variant="bodySm" fontWeight="medium">
                  {`${(credits?.remaining ?? currentPlanCredits).toLocaleString()} credits`}
                </Text>
              </Box>
            </InlineGrid>
          </BlockStack>
        </Card>


        {/* Section 6: Unlock Your Own AI Power (Bring Your Own Gemini API Key) */}
        <Card background="bg-surface-secondary">
          <InlineStack align="space-between" blockAlign="center" wrap gap="400">
            <InlineStack gap="400" blockAlign="start" wrap={false}>
              <Box
                padding="300"
                background="bg-surface-info-secondary"
                borderRadius="300"
              >
                <Icon
                  source={byok?.eligible ? ShieldCheckMarkIcon : KeyIcon}
                  tone="info"
                />
              </Box>
              <BlockStack gap="150">
                <InlineStack gap="200" blockAlign="center" wrap>
                  <Text as="h2" variant="headingLg">
                    Unlock Your Own AI Power
                  </Text>
                  {byok?.eligible ? (
                    <Badge tone={byok.configured ? "success" : "attention"}>
                      {byok.configured ? "Key configured" : "Not configured"}
                    </Badge>
                  ) : (
                    <Badge tone="info">Pro Plan Only</Badge>
                  )}
                </InlineStack>
                <Text as="p" variant="bodyMd" fontWeight="medium">
                  Connect your own Gemini API key and manage your AI credentials.
                </Text>
                <Text as="p" variant="bodySm" tone="subdued">
                  {byok?.eligible
                    ? byok.configured && byok.masked_key
                      ? `Pro subscribers can configure their own Gemini API key in Agent Chat credentials. Active key: ${byok.masked_key}`
                      : "Pro subscribers can configure their own Gemini API key in Agent Chat credentials."
                    : "Pro subscribers can configure their own Gemini API key in Agent Chat credentials. Platform-managed Gemini credentials remain active on Free, Starter, and Growth plans."}
                </Text>
              </BlockStack>
            </InlineStack>

            <Box>
              {byok?.eligible ? (
                <Button
                  variant="primary"
                  icon={KeyIcon}
                  loading={proCheckLoading}
                  disabled={proCheckLoading}
                  onClick={handleOpenAiProviderManager}
                >
                  Configure AI Provider
                </Button>
              ) : (
                <Button
                  variant="primary"
                  icon={StarFilledIcon}
                  loading={isBusy && submittingPlanId === "pro"}
                  disabled={isBusy}
                  onClick={() => handleChoosePlan("pro")}
                >
                  Upgrade to Pro
                </Button>
              )}
            </Box>
          </InlineStack>
          {proBlockMessage && (
            <Box paddingBlockStart="300">
              <Banner tone="warning" onDismiss={() => setProBlockMessage(null)}>
                <Text as="p" variant="bodySm">
                  {proBlockMessage}
                </Text>
              </Banner>
            </Box>
          )}
        </Card>

        {/* Section 7: Subscription & Payment Details (Collapsible) */}
        <Card>
          <BlockStack gap="300">
            <InlineStack align="space-between" blockAlign="center" wrap gap="200">
              <InlineStack gap="200" blockAlign="center">
                <Icon source={CreditCardIcon} tone="subdued" />
                <BlockStack gap="050">
                  <Text as="h2" variant="headingMd">
                    Subscription &amp; Payment Details
                  </Text>
                  <Text as="p" variant="bodyXs" tone="subdued">
                    {activeSubscription
                      ? `Status: ${activeSubscription.status} · Next billing date: ${formatDate(
                          activeSubscription.currentPeriodEnd
                        )}`
                      : `Status: Active (Free plan) · Next credit reset: ${nextBillingOrReset}`}
                  </Text>
                </BlockStack>
              </InlineStack>
              <Button
                variant="plain"
                icon={detailsOpen ? ChevronUpIcon : ChevronDownIcon}
                onClick={() => setDetailsOpen((prev) => !prev)}
                ariaExpanded={detailsOpen}
                ariaControls="billing-technical-details"
              >
                {detailsOpen ? "Hide details" : "Show details"}
              </Button>
            </InlineStack>

            <Collapsible
              open={detailsOpen}
              id="billing-technical-details"
              transition={{ duration: "200ms", timingFunction: "ease-in-out" }}
            >
              <Box paddingBlockStart="200">
                <BlockStack gap="300">
                  <Divider />
                  {activeSubscription ? (
                    <BlockStack gap="200">
                      <InlineStack align="space-between">
                        <Text as="span" variant="bodySm" tone="subdued">
                          Verified subscription status
                        </Text>
                        <Text as="span" variant="bodySm" fontWeight="medium">
                          {activeSubscription.status}
                          {activeSubscription.test || billingTestMode ? " (Test mode)" : ""}
                        </Text>
                      </InlineStack>
                      <InlineStack align="space-between">
                        <Text as="span" variant="bodySm" tone="subdued">
                          Subscription ID
                        </Text>
                        <Text as="span" variant="bodySm" fontWeight="medium">
                          {String(activeSubscription.id || "").split("/").pop()}
                        </Text>
                      </InlineStack>
                      <InlineStack align="space-between">
                        <Text as="span" variant="bodySm" tone="subdued">
                          Next billing date
                        </Text>
                        <Text as="span" variant="bodySm">
                          {formatDate(activeSubscription.currentPeriodEnd)}
                        </Text>
                      </InlineStack>
                      <InlineStack align="space-between">
                        <Text as="span" variant="bodySm" tone="subdued">
                          Payment provider
                        </Text>
                        <Text as="span" variant="bodySm">
                          Shopify Billing API
                        </Text>
                      </InlineStack>
                    </BlockStack>
                  ) : (
                    <BlockStack gap="200">
                      <InlineStack align="space-between">
                        <Text as="span" variant="bodySm" tone="subdued">
                          Verified subscription status
                        </Text>
                        <Text as="span" variant="bodySm" fontWeight="medium">
                          Free plan (no active paid charge)
                        </Text>
                      </InlineStack>
                      <InlineStack align="space-between">
                        <Text as="span" variant="bodySm" tone="subdued">
                          Payment provider
                        </Text>
                        <Text as="span" variant="bodySm">
                          Shopify Billing API
                        </Text>
                      </InlineStack>
                    </BlockStack>
                  )}
                </BlockStack>
              </Box>
            </Collapsible>
          </BlockStack>
        </Card>
        </div>

        {/* ProductRank AI FinOps Intelligence, Health Monitor & Plan Fit Advisor */}
        <FinOpsIntelligencePanel
          finops={transparency?.finops}
          providerBreakdown={transparency?.provider_breakdown}
          creditsRemaining={Number(credits?.remaining ?? credits?.credits_remaining ?? 0)}
          monthlyAllowance={Number(credits?.allowance ?? credits?.monthly_allowance ?? 0)}
          plans={plans}
        />

        {/* Section 10: Billing FAQs and Credit Explanation */}
        <Card>
          <BlockStack gap="300">
            <InlineStack align="space-between" blockAlign="center" wrap gap="200">
              <InlineStack gap="200" blockAlign="center">
                <Icon source={AlertCircleIcon} tone="info" />
                <BlockStack gap="050">
                  <Text as="h2" variant="headingMd">
                    Billing FAQs &amp; Credit Explanation
                  </Text>
                  <Text as="p" variant="bodyXs" tone="subdued">
                    Understand AI credits, input/output tokens, monthly resets, and BYOK vs platform-managed AI.
                  </Text>
                </BlockStack>
              </InlineStack>
              <Button
                variant="plain"
                icon={faqOpen ? ChevronUpIcon : ChevronDownIcon}
                onClick={() => setFaqOpen((prev) => !prev)}
                ariaExpanded={faqOpen}
              >
                {faqOpen ? "Hide guide" : "Read guide"}
              </Button>
            </InlineStack>

            <Collapsible open={faqOpen} id="billing-faq-collapsible">
              <Box paddingBlockStart="200">
                <BlockStack gap="300">
                  <Divider />
                  <BlockStack gap="100">
                    <Text as="h3" variant="headingSm">What are AI credits?</Text>
                    <Text as="p" variant="bodySm" tone="subdued">
                      AI credits measure your monthly ProductRank AI allowance. Standard operations consume fewer credits, while web-grounded research or multi-field catalog optimizations consume more.
                    </Text>
                  </BlockStack>
                  <BlockStack gap="100">
                    <Text as="h3" variant="headingSm">What do input and output tokens mean?</Text>
                    <Text as="p" variant="bodySm" tone="subdued">
                      Input tokens represent the product data, rules, and instructions sent to the AI model. Output tokens represent the SEO titles, descriptions, alt text, or chat responses generated by the model.
                    </Text>
                  </BlockStack>
                  <BlockStack gap="100">
                    <Text as="h3" variant="headingSm">How do monthly credits reset?</Text>
                    <Text as="p" variant="bodySm" tone="subdued">
                      Your monthly credit allowance automatically resets at the start of each 30-day billing cycle. Your historical usage logs remain preserved for auditing.
                    </Text>
                  </BlockStack>
                  <BlockStack gap="100">
                    <Text as="h3" variant="headingSm">How does Pro BYOK differ from platform-managed AI?</Text>
                    <Text as="p" variant="bodySm" tone="subdued">
                      On Free, Starter, and Growth plans, ProductRank uses platform-managed Gemini keys. On the Pro plan, you can connect your own AI provider keys (BYOK), and any external provider API usage is tracked separately and billed directly by your AI provider—not by ProductRank.
                    </Text>
                  </BlockStack>
                </BlockStack>
              </Box>
            </Collapsible>
          </BlockStack>
        </Card>

        <Modal
          open={cancelModalOpen}
          onClose={() => {
            if (!isBusy) setCancelModalOpen(false);
          }}
          title="Cancel Shopify subscription?"
          primaryAction={{
            content: "Confirm cancellation",
            destructive: true,
            loading: isBusy,
            onAction: handleCancelSubscription,
          }}
          secondaryActions={[
            {
              content: "Keep current plan",
              disabled: isBusy,
              onAction: () => setCancelModalOpen(false),
            },
          ]}
        >
          <Modal.Section>
            <Text as="p" variant="bodyMd">
              Cancelling your {currentPlan.name} subscription will end recurring
              Shopify billing and move your store to the Free plan (200 credits/month).
            </Text>
          </Modal.Section>
        </Modal>

        <UniversalAIProviderModal
          open={providerModalOpen}
          onClose={() => setProviderModalOpen(false)}
          onProvidersUpdated={() => revalidator.revalidate()}
        />
      </BlockStack>
    </Page>
  );
}
