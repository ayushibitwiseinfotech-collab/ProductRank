import { lazy, Suspense, useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router";
import polarisStyles from "@shopify/polaris/build/esm/styles.css?url";
import {
  Badge,
  Banner,
  BlockStack,
  Box,
  Button,
  Card,
  Divider,
  EmptyState,
  Icon,
  InlineGrid,
  InlineStack,
  Layout,
  Page,
  ProgressBar,
  Select,
  SkeletonBodyText,
  Tabs,
  Text,
} from "@shopify/polaris";
import {
  ChartVerticalFilledIcon,
  CheckCircleIcon,
  ClockIcon,
  RefreshIcon,
} from "@shopify/polaris-icons";
import { boundary } from "@shopify/shopify-app-react-router/server";
import { authenticate } from "../shopify.server";
import { apiClient } from "../src/api/client";
import { getCatalogIntelligence } from "../src/api/agentChat";
import { listProposals } from "../src/api/proposals";

export const links = () => [{ rel: "stylesheet", href: polarisStyles }];

export const loader = async ({ request }) => {
  const { session } = await authenticate.admin(request);
  return { shopDomain: session?.shop || "" };
};

const CatalogOverview = lazy(() =>
  import("../src/components/catalog/CatalogOverview").then((m) => ({
    default: m.CatalogOverview,
  }))
);
const ManagementWorkspacePanels = lazy(() =>
  import("../src/components/workspace/ManagementWorkspacePanels").then((m) => ({
    default: m.ManagementWorkspacePanels,
  }))
);

const DATE_RANGE_OPTIONS = [
  { label: "Last 7 days", value: "7d" },
  { label: "Last 30 days", value: "30d" },
  { label: "This billing period", value: "this_period" },
];

const DASHBOARD_TABS = [
  { id: "intelligence", content: "Intelligence Center" },
  { id: "catalog", content: "Catalog" },
  { id: "workspace", content: "Workspace" },
];

export default function AgentDashboardPage() {
  const navigate = useNavigate();
  const [selectedTab, setSelectedTab] = useState(0);
  const [dateRange, setDateRange] = useState("30d");
  const [loading, setLoading] = useState(true);
  const [runningAnalysis, setRunningAnalysis] = useState(false);
  const [error, setError] = useState(null);
  const [audit, setAudit] = useState(null);
  const [proposals, setProposals] = useState([]);
  const [pendingCount, setPendingCount] = useState(null);

  const loadDashboardData = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [auditRes, proposalsRes, pendingRes] = await Promise.allSettled([
        getCatalogIntelligence(),
        listProposals({ limit: 20 }),
        listProposals({ status: "pending", limit: 1 }),
      ]);

      if (auditRes.status === "fulfilled" && auditRes.value) {
        setAudit(auditRes.value?.summary || auditRes.value);
      } else {
        setAudit(null);
      }

      if (proposalsRes.status === "fulfilled") {
        const items = Array.isArray(proposalsRes.value?.proposals)
          ? proposalsRes.value.proposals
          : Array.isArray(proposalsRes.value)
            ? proposalsRes.value
            : [];
        setProposals(items);
      } else {
        setProposals([]);
      }

      if (pendingRes.status === "fulfilled" && pendingRes.value) {
        const totalPending =
          pendingRes.value?.total ??
          pendingRes.value?.total_count ??
          pendingRes.value?.count ??
          null;
        setPendingCount(
          typeof totalPending === "number" ? totalPending : null
        );
      } else {
        setPendingCount(null);
      }
    } catch (err) {
      setError(err?.message || "Unable to load Agent Dashboard data.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadDashboardData();
  }, [loadDashboardData, dateRange]);

  const handleRunAnalysis = useCallback(async () => {
    if (runningAnalysis) return;
    setRunningAnalysis(true);
    setError(null);
    try {
      const result = await apiClient("/agent/audit", { method: "POST" });
      if (result) {
        setAudit(result);
      }
    } catch (err) {
      setError(err?.message || "Catalog analysis failed. Please try again.");
    } finally {
      setRunningAnalysis(false);
    }
  }, [runningAnalysis]);

  const totalAudited = Number(audit?.scanned_count ?? audit?.total_products ?? 0);
  const healthScore =
    audit?.catalog_health_score != null
      ? Number(audit.catalog_health_score)
      : audit?.health_score != null
        ? Number(audit.health_score)
        : null;
  const criticalCount = Number(audit?.critical_count ?? 0);
  const warningCount = Number(audit?.warning_count ?? 0);
  const healthyCount = Number(
    audit?.healthy_count ?? audit?.products_without_issues ?? 0
  );
  const issuesCount =
    audit?.issues_count !== null && audit?.issues_count !== undefined
      ? Number(audit.issues_count)
      : null;
  const pendingApprovals =
    pendingCount !== null
      ? pendingCount
      : proposals.filter((p) => p?.approval_status === "pending").length;

  const hasAudit = Boolean(audit && audit?.audit_status !== "failed");

  return (
    <Page
      title="Agent Dashboard"
      subtitle="Your catalog intelligence and agent activity at a glance."
      primaryAction={{
        content: runningAnalysis ? "Running Analysis..." : "Run Analysis",
        icon: RefreshIcon,
        loading: runningAnalysis,
        disabled: runningAnalysis,
        onAction: handleRunAnalysis,
      }}
      secondaryActions={[
        {
          content: "Open Agent Chat",
          onAction: () => navigate("/app/agent-chat"),
        },
      ]}
    >
      <Layout>
        <Layout.Section>
          <InlineStack align="space-between" blockAlign="center" wrap gap="300">
            <Tabs
              tabs={DASHBOARD_TABS}
              selected={selectedTab}
              onSelect={setSelectedTab}
            />
            <Box minWidth="200px">
              <Select
                label="Date range"
                labelInline
                options={DATE_RANGE_OPTIONS}
                value={dateRange}
                onChange={setDateRange}
              />
            </Box>
          </InlineStack>
        </Layout.Section>

        {error && (
          <Layout.Section>
            <Banner
              tone="critical"
              title="Unable to complete request"
              action={{ content: "Retry", onAction: loadDashboardData }}
            >
              <Text as="p" variant="bodySm">
                {error}
              </Text>
            </Banner>
          </Layout.Section>
        )}

        {selectedTab === 1 ? (
          <Layout.Section>
            <Suspense fallback={<SkeletonBodyText lines={6} />}>
              <CatalogOverview />
            </Suspense>
          </Layout.Section>
        ) : selectedTab === 2 ? (
          <Layout.Section>
            <Suspense fallback={<SkeletonBodyText lines={6} />}>
              <ManagementWorkspacePanels />
            </Suspense>
          </Layout.Section>
        ) : (
          <>
        {/* Section 1: Product Health Radar */}
        <Layout.Section>
          <Card>
            <BlockStack gap="400">
              <InlineStack align="space-between" blockAlign="center">
                <InlineStack gap="200" blockAlign="center">
                  <Icon source={ChartVerticalFilledIcon} tone="base" />
                  <Text as="h2" variant="headingMd">
                    Product Health Radar
                  </Text>
                </InlineStack>
                {audit?.audit_status && (
                  <Badge
                    tone={
                      audit.audit_status === "failed"
                        ? "critical"
                        : audit.audit_status === "partial"
                          ? "warning"
                          : "success"
                    }
                  >
                    {audit.audit_status}
                  </Badge>
                )}
              </InlineStack>
              <Divider />

              {loading ? (
                <SkeletonBodyText lines={4} />
              ) : !hasAudit ? (
                <EmptyState
                  heading="No audit data"
                  action={{
                    content: "Run Analysis",
                    onAction: handleRunAnalysis,
                    loading: runningAnalysis,
                  }}
                  image=""
                >
                  <p>Run an analysis to evaluate your Shopify catalog health.</p>
                </EmptyState>
              ) : (
                <BlockStack gap="400">
                  <InlineStack align="space-between" blockAlign="center">
                    <Text as="p" variant="bodyMd" fontWeight="semibold">
                      Overall Catalog Health
                    </Text>
                    <Text as="p" variant="headingLg">
                      {healthScore !== null ? `${healthScore}/100` : "Unavailable"}
                    </Text>
                  </InlineStack>
                  {healthScore !== null && (
                    <ProgressBar
                      progress={Math.max(0, Math.min(100, healthScore))}
                      tone={
                        healthScore >= 80
                          ? "success"
                          : healthScore >= 50
                            ? "primary"
                            : "critical"
                      }
                      size="small"
                    />
                  )}
                  <InlineGrid columns={{ xs: 2, md: 4 }} gap="300">
                    <Box padding="300" borderWidth="025" borderColor="border" borderRadius="200">
                      <BlockStack gap="100">
                        <Text as="p" variant="bodySm" tone="subdued">Total Audited Products</Text>
                        <Text as="p" variant="headingMd">{totalAudited}</Text>
                      </BlockStack>
                    </Box>
                    <Box padding="300" borderWidth="025" borderColor="border" borderRadius="200">
                      <BlockStack gap="100">
                        <Text as="p" variant="bodySm" tone="critical">Critical</Text>
                        <Text as="p" variant="headingMd">{criticalCount}</Text>
                      </BlockStack>
                    </Box>
                    <Box padding="300" borderWidth="025" borderColor="border" borderRadius="200">
                      <BlockStack gap="100">
                        <Text as="p" variant="bodySm" tone="caution">Warnings</Text>
                        <Text as="p" variant="headingMd">{warningCount}</Text>
                      </BlockStack>
                    </Box>
                    <Box padding="300" borderWidth="025" borderColor="border" borderRadius="200">
                      <BlockStack gap="100">
                        <Text as="p" variant="bodySm" tone="success">Healthy</Text>
                        <Text as="p" variant="headingMd">{healthyCount}</Text>
                      </BlockStack>
                    </Box>
                  </InlineGrid>
                  <InlineStack gap="200" wrap>
                    <Button onClick={() => navigate("/app/agent-chat?filter=critical")}>
                      View Critical
                    </Button>
                    <Button onClick={() => navigate("/app/agent-chat?filter=warnings")}>
                      View Warnings
                    </Button>
                    <Button onClick={() => navigate("/app/agent-chat?filter=healthy")}>
                      View Healthy
                    </Button>
                  </InlineStack>
                </BlockStack>
              )}
            </BlockStack>
          </Card>
        </Layout.Section>

        {/* Section 2: Agent Insights */}
        <Layout.Section>
          <InlineGrid columns={{ xs: 1, md: 3 }} gap="400">
            <Card>
              <BlockStack gap="200">
                <Text as="h3" variant="headingSm" tone="subdued">
                  Products Analyzed
                </Text>
                <Text as="p" variant="headingXl">
                  {loading ? "—" : totalAudited.toLocaleString()}
                </Text>
              </BlockStack>
            </Card>
            <Card>
              <BlockStack gap="200">
                <Text as="h3" variant="headingSm" tone="subdued">
                  SEO Opportunities
                </Text>
                <Text as="p" variant="headingXl">
                  {loading
                    ? "—"
                    : issuesCount !== null
                      ? issuesCount.toLocaleString()
                      : "Not reported"}
                </Text>
              </BlockStack>
            </Card>
            <Card>
              <BlockStack gap="200">
                <Text as="h3" variant="headingSm" tone="subdued">
                  Pending Approvals
                </Text>
                <Text as="p" variant="headingXl">
                  {loading ? "—" : pendingApprovals.toLocaleString()}
                </Text>
              </BlockStack>
            </Card>
          </InlineGrid>
        </Layout.Section>

        {/* Section 3: Recent Analysis & Section 4: Agent Activity */}
        <Layout.Section>
          <InlineGrid columns={{ xs: 1, md: 2 }} gap="400">
            <Card>
              <BlockStack gap="300">
                <InlineStack gap="200" blockAlign="center">
                  <Icon source={ClockIcon} tone="base" />
                  <Text as="h2" variant="headingMd">
                    Recent Analysis
                  </Text>
                </InlineStack>
                <Divider />
                {loading ? (
                  <SkeletonBodyText lines={3} />
                ) : !audit ? (
                  <Text as="p" variant="bodySm" tone="subdued">
                    No analysis yet
                  </Text>
                ) : (
                  <BlockStack gap="150">
                    <InlineStack align="space-between">
                      <Text as="span" variant="bodySm" fontWeight="semibold">
                        Status
                      </Text>
                      <Badge tone={audit.audit_status === "failed" ? "critical" : "success"}>
                        {audit.audit_status || audit.scan_status || "complete"}
                      </Badge>
                    </InlineStack>
                    <InlineStack align="space-between">
                      <Text as="span" variant="bodySm">Products Analyzed</Text>
                      <Text as="span" variant="bodySm" fontWeight="semibold">{totalAudited}</Text>
                    </InlineStack>
                    {audit.created_at && (
                      <InlineStack align="space-between">
                        <Text as="span" variant="bodySm" tone="subdued">Date</Text>
                        <Text as="span" variant="bodySm" tone="subdued">
                          {new Date(audit.created_at).toLocaleString()}
                        </Text>
                      </InlineStack>
                    )}
                  </BlockStack>
                )}
              </BlockStack>
            </Card>

            <Card>
              <BlockStack gap="300">
                <InlineStack gap="200" blockAlign="center">
                  <Icon source={CheckCircleIcon} tone="base" />
                  <Text as="h2" variant="headingMd">
                    Agent Activity
                  </Text>
                </InlineStack>
                <Divider />
                {loading ? (
                  <SkeletonBodyText lines={3} />
                ) : proposals.length === 0 ? (
                  <Text as="p" variant="bodySm" tone="subdued">
                    No recent activity
                  </Text>
                ) : (
                  <BlockStack gap="200">
                    {proposals.slice(0, 5).map((p, idx) => (
                      <InlineStack
                        key={p.proposal_id || p._id || idx}
                        align="space-between"
                        blockAlign="center"
                      >
                        <BlockStack gap="050">
                          <Text as="p" variant="bodySm" fontWeight="semibold">
                            {p.improvement_type || "Product Optimization"}
                          </Text>
                          <Text as="p" variant="bodyXs" tone="subdued">
                            {p.product_title || p.product_id || "Catalog item"}
                          </Text>
                        </BlockStack>
                        <Badge
                          tone={
                            p.approval_status === "approved"
                              ? "success"
                              : p.approval_status === "rejected"
                                ? "critical"
                                : "attention"
                          }
                        >
                          {p.approval_status || "pending"}
                        </Badge>
                      </InlineStack>
                    ))}
                  </BlockStack>
                )}
              </BlockStack>
            </Card>
          </InlineGrid>
        </Layout.Section>
          </>
        )}
      </Layout>
    </Page>
  );
}

export const ErrorBoundary = boundary.error;
