/* eslint-disable react/prop-types */
import { lazy, Suspense, useRef, useState } from "react";
import {
  Page,
  Card,
  BlockStack,
  InlineGrid,
  InlineStack,
  Text,
  Banner,
  Box,
  Divider,
  ProgressBar,
  Spinner,
} from "@shopify/polaris";
import { useAgentChat } from "../../hooks/useAgentChat";
import { ChatHeader } from "./ChatHeader";
import { MessageList } from "./MessageList";
import { MessageInput } from "./MessageInput";
import { ProductDetailsModal } from "./ProductDetailsModal";
import { DashboardPanels } from "./DashboardPanels";
import { ConversationList } from "../sidebar/ConversationList";
import { RulesDrawer } from "../rules/RulesDrawer";

const ProductIntelligenceCenter = lazy(() =>
  import("../intelligence/ProductIntelligenceCenter").then((m) => ({
    default: m.ProductIntelligenceCenter,
  }))
);
const CatalogOverview = lazy(() =>
  import("../catalog/CatalogOverview").then((m) => ({
    default: m.CatalogOverview,
  }))
);
const ManagementWorkspacePanels = lazy(() =>
  import("../workspace/ManagementWorkspacePanels").then((m) => ({
    default: m.ManagementWorkspacePanels,
  }))
);
const CsvSeoPanel = lazy(() =>
  import("../catalog/CsvSeoPanel").then((m) => ({
    default: m.CsvSeoPanel,
  }))
);
const CatalogQualityPanel = lazy(() =>
  import("../catalog/CatalogQualityPanel").then((m) => ({
    default: m.CatalogQualityPanel,
  }))
);

export function AgentChatWorkspace({ shopDomain = "" }) {
  const chatScrollRef = useRef(null);

  const {
    conversationId,
    conversations,
    messages,
    hasMoreMessages,
    isLoadingOlder,
    rules,
    rulesError,
    isRulesLoading,
    catalogSummary,
    catalogProducts,
    storeInfo,
    summaryError,
    isSummaryLoading,
    isConversationsLoading,
    isLoading,
    executionStage,
    confirmingProposalId,
    error,
    isHistoryError,
    clearError,
    sendMessage,
    selectConversation,
    loadOlderMessages,
    retryLoadConversation,
    startNewConversation,
    handleDecision,
    attachRestorationProposal,
    handleToggleRule,
    handleDeleteConversation,
    handleDeleteAllConversations,
    handleDeleteMessage,
    refreshRules,
    refreshCatalogSummary,
  } = useAgentChat();

  const [rulesOpen, setRulesOpen] = useState(false);
  const chatCardRef = useRef(null);
  const productActionInFlightRef = useRef(false);
  const [activeView, setActiveView] = useState("chat");
  const [toastMessage, setToastMessage] = useState(null);
  const [actionError, setActionError] = useState(null);
  const [detailsModal, setDetailsModal] = useState({
    open: false,
    productId: null,
    initialProduct: null,
  });

  const handleShowSuccessToast = (msg) => {
    setToastMessage(msg);
    if (typeof window !== "undefined" && window.shopify?.toast?.show) {
      try {
        window.shopify.toast.show(msg);
      } catch {
        // Fallback banner handles standalone mode
      }
    }
  };

  const handleOpenViewDetails = (productId, productObj = null) => {
    if (!productId) return;
    setDetailsModal({
      open: true,
      productId,
      initialProduct: productObj,
    });
  };

  const handleCloseViewDetails = () => {
    setDetailsModal({
      open: false,
      productId: null,
      initialProduct: null,
    });
  };

  const normalizeProductId = (value) => {
    const raw = String(value || "").trim();
    if (!raw) return "";
    return raw.replace(/^gid:\/\/shopify\/Product\//i, "").split("/").pop();
  };

  const scrollToChatWhenReady = () => {
    if (typeof window === "undefined") return;

    window.requestAnimationFrame(() => {
      window.requestAnimationFrame(() => {
        const target = chatCardRef.current;
        if (!target) return;

        const rect = target.getBoundingClientRect();
        const isFullyVisible =
          rect.top >= 0 && rect.bottom <= window.innerHeight;

        if (isFullyVisible) return;

        const chatPosition = rect.top + window.scrollY;

        window.scrollTo({
          top: Math.max(0, chatPosition - 24),
          behavior: "smooth",
        });
      });
    });
  };

  const handleProductAction = async (actionQuery, options = {}) => {
    if (!String(actionQuery || "").trim()) return false;
    if (isLoading || productActionInFlightRef.current) return false;

    const isProductScoped = options.scope === "specific_product";
    const productId = normalizeProductId(options.product_ids?.[0]);

    if (isProductScoped && !productId) {
      setActionError(
        "This product action cannot start because the product ID is missing. Please reopen the product details and try again."
      );
      return false;
    }

    setActionError(null);
    productActionInFlightRef.current = true;

    try {
      setActiveView("chat");
      scrollToChatWhenReady();

      return await sendMessage(
        actionQuery,
        isProductScoped
          ? { ...options, product_ids: [productId] }
          : options
      );
    } finally {
      productActionInFlightRef.current = false;
    }
  };

  const handleImproveFromIntelligence = (product) => {
    const productId = normalizeProductId(product?.product_id);
    return handleProductAction(
      `Fix all issues for ${product?.title || "this product"}`,
      {
        scope: "specific_product",
        product_ids: productId ? [productId] : [],
      }
    );
  };

  const totalProducts = catalogSummary?.total_products ?? null;
  const optimizedProducts =
    typeof catalogSummary?.optimized_products === "number"
      ? catalogSummary.optimized_products
      : null;
  const healthScore = catalogSummary?.average_health_score ?? null;

  return (
    <Page
      title="ProductRank AI Agent"
      subtitle="Autonomous Product SEO & Catalog Readiness Management"
      fullWidth
    >
      <BlockStack gap="400">
        {toastMessage && (
          <Banner tone="success" onDismiss={() => setToastMessage(null)}>
            {toastMessage}
          </Banner>
        )}

        {actionError && (
          <Banner tone="critical" onDismiss={() => setActionError(null)}>
            {actionError}
          </Banner>
        )}

        {error && (
          <Banner
            tone="critical"
            onDismiss={clearError}
            action={
              isHistoryError
                ? {
                    content: "Retry",
                    onAction: retryLoadConversation,
                  }
                : undefined
            }
          >
            {error}
          </Banner>
        )}

        {/* 1. Persistent Top Header across the page */}
        <Box position="sticky" insetBlockStart="0" zIndex="20">
          <Card roundedAbove="sm" padding="300">
            <ChatHeader
              shopDomain={shopDomain}
              conversationId={conversationId}
              rulesCount={rules.length}
              activeView={activeView}
              onChangeView={setActiveView}
              onOpenRules={() => setRulesOpen(true)}
              onRunAudit={() => {
                setActiveView("chat");
                sendMessage("Audit my catalog.");
              }}
              isLoading={isLoading}
            />
          </Card>
        </Box>

        <InlineGrid columns={{ xs: 1, lg: "2fr 1fr" }} gap="400" alignItems="start">
          {/* 2. Main Agent Chat / Intelligence / Catalog Area on the left */}
          <Box minWidth="0">
            {activeView === "intelligence" ? (
              <Suspense fallback={<Card padding="400"><InlineStack gap="200" blockAlign="center"><Spinner size="small" /><Text variant="bodySm" tone="subdued">Loading Product Intelligence...</Text></InlineStack></Card>}>
                <ProductIntelligenceCenter
                  onViewDetails={handleOpenViewDetails}
                  onImproveProduct={handleImproveFromIntelligence}
                  isActionLoading={isLoading}
                />
              </Suspense>
            ) : activeView === "workspace" ? (
              <Suspense fallback={<Card padding="400"><InlineStack gap="200" blockAlign="center"><Spinner size="small" /><Text variant="bodySm" tone="subdued">Loading Workspace...</Text></InlineStack></Card>}>
                <ManagementWorkspacePanels
                  onDecision={handleDecision}
                  onProductAction={handleProductAction}
                  onRestorationProposalCreated={(prop) => {
                    attachRestorationProposal(prop);
                    setActiveView("chat");
                  }}
                  onViewDetails={handleOpenViewDetails}
                  isActionLoading={isLoading}
                />
              </Suspense>
            ) : activeView === "csv" ? (
              <Suspense fallback={<Card padding="400"><InlineStack gap="200" blockAlign="center"><Spinner size="small" /><Text variant="bodySm" tone="subdued">Loading CSV SEO Management...</Text></InlineStack></Card>}>
                <CsvSeoPanel />
              </Suspense>
            ) : activeView === "quality" ? (
              <Suspense fallback={<Card padding="400"><InlineStack gap="200" blockAlign="center"><Spinner size="small" /><Text variant="bodySm" tone="subdued">Loading SKU, Weight & Variant Management...</Text></InlineStack></Card>}>
                <CatalogQualityPanel />
              </Suspense>
            ) : activeView === "catalog" ? (
              <Suspense fallback={<Card padding="400"><InlineStack gap="200" blockAlign="center"><Spinner size="small" /><Text variant="bodySm" tone="subdued">Loading Catalog Overview...</Text></InlineStack></Card>}>
                <CatalogOverview
                  onViewDetails={handleOpenViewDetails}
                  onInspectProduct={(item) => {
                    const pid = normalizeProductId(item?.product_id);
                    return handleProductAction(
                      `Inspect product ${item?.title || "this product"}`,
                      {
                        scope: "specific_product",
                        product_ids: pid ? [pid] : [],
                      }
                    );
                  }}
                />
              </Suspense>
            ) : (
              <BlockStack gap="400">
                {/* Welcome & Live Catalog Summary */}
                <Card roundedAbove="sm" padding="400">
                  <BlockStack gap="300">
                    <InlineStack align="space-between" blockAlign="center" wrap gap="200">
                      <BlockStack gap="100">
                        <Text variant="headingMd" as="h2">
                          Welcome to ProductRank AI Agent!
                        </Text>
                        <Text variant="bodySm" tone="subdued">
                          Your intelligent Shopify product management assistant.
                        </Text>
                      </BlockStack>
                      {storeInfo?.shop_domain && (
                        <Text variant="bodyXs" tone="subdued">
                          Store: <strong>{storeInfo.shop_name || storeInfo.shop_domain}</strong>
                          {storeInfo.currency ? ` • ${storeInfo.currency}` : ""}
                          {storeInfo.country ? ` • ${storeInfo.country}` : ""}
                        </Text>
                      )}
                    </InlineStack>

                    <Divider />

                    {summaryError && (
                      <Banner tone="warning" onDismiss={() => {}}>
                        {summaryError}
                      </Banner>
                    )}

                    {isSummaryLoading && !catalogSummary ? (
                      <InlineStack gap="200" blockAlign="center">
                        <Spinner size="small" accessibilityLabel="Loading catalog summary" />
                        <Text variant="bodySm" tone="subdued">
                          Loading live catalog statistics...
                        </Text>
                      </InlineStack>
                    ) : (
                      <InlineGrid columns={{ xs: 1, sm: 3 }} gap="300">
                        <Box
                          padding="300"
                          background="bg-surface-secondary"
                          borderRadius="200"
                        >
                          <BlockStack gap="100">
                            <Text variant="bodyXs" tone="subdued">
                              Total Products
                            </Text>
                            <Text variant="headingLg" as="p">
                              {totalProducts !== null ? totalProducts : "—"}
                            </Text>
                          </BlockStack>
                        </Box>

                        <Box
                          padding="300"
                          background="bg-surface-secondary"
                          borderRadius="200"
                        >
                          <BlockStack gap="100">
                            <Text variant="bodyXs" tone="subdued">
                              Optimized Products
                            </Text>
                            <Text variant="headingLg" as="p">
                              {optimizedProducts !== null ? optimizedProducts : "—"}
                            </Text>
                            {optimizedProducts === 0 && (
                              <Text variant="bodyXs" tone="subdued">
                                No products have completed a verified optimization yet.
                              </Text>
                            )}
                          </BlockStack>
                        </Box>

                        <Box
                          padding="300"
                          background="bg-surface-secondary"
                          borderRadius="200"
                        >
                          <BlockStack gap="150">
                            <InlineStack align="space-between" blockAlign="center">
                              <Text variant="bodyXs" tone="subdued">
                                Catalog Health Score
                              </Text>
                              <Text variant="bodySm" fontWeight="bold">
                                {healthScore !== null ? `${healthScore}/100` : "—"}
                              </Text>
                            </InlineStack>
                            {healthScore !== null && (
                              <ProgressBar
                                progress={healthScore}
                                size="small"
                                tone={healthScore >= 80 ? "success" : "primary"}
                              />
                            )}
                          </BlockStack>
                        </Box>
                      </InlineGrid>
                    )}
                  </BlockStack>
                </Card>

                {/* Main Conversation Card with Static Bottom Chat Composer */}
                <div
                  ref={chatCardRef}
                  style={{ scrollMarginTop: "110px" }}
                >
                <Card
                  roundedAbove="sm"
                  padding="400"
                >
                  <BlockStack gap="400">
                    <Box paddingInlineEnd="100">
                      <div
                        ref={chatScrollRef}
                        style={{
                          minHeight: "380px",
                          maxHeight: "560px",
                          overflowY: "auto",
                          overflowAnchor: "none",
                        }}
                      >
                        <div style={{ display: "contents", overflowAnchor: "none" }}>
          <MessageList
            chatScrollRef={chatScrollRef}
                        conversationId={conversationId}
                        messages={messages}
                        products={catalogProducts}
                        isLoading={isLoading}
                        executionStage={executionStage}
                        confirmingProposalId={confirmingProposalId}
                        hasMoreMessages={hasMoreMessages}
                        isLoadingOlder={isLoadingOlder}
                        onLoadOlderMessages={loadOlderMessages}
                        onActionClick={(actionQuery, options) =>
                          options?.scope === "specific_product"
                            ? handleProductAction(actionQuery, options)
                            : sendMessage(actionQuery, options)
                        }
                        onProductAction={handleProductAction}
                        onViewDetails={handleOpenViewDetails}
                        onDecision={handleDecision}
                        onRestorationProposalCreated={attachRestorationProposal}
                        onDeleteMessage={
                          conversationId
                            ? (msgId) => handleDeleteMessage(msgId, conversationId)
                            : null
                        }
                        disabled={isLoading}
                      />
                        </div>
                      </div>
                    </Box>

                    <Box
                      position="sticky"
                      insetBlockEnd="0"
                      background="bg-surface"
                      paddingBlockStart="300"
                      paddingBlockEnd="100"
                    >
                      <BlockStack gap="200">
                        <Divider />
                        <MessageInput
                          onSendMessage={sendMessage}
                          isLoading={isLoading}
                          disabled={isLoading}
                          conversationId={conversationId}
                          products={catalogProducts}
                        />
                      </BlockStack>
                    </Box>
                  </BlockStack>
                </Card>
                </div>
              </BlockStack>
            )}
          </Box>

          {/* 3. Static Persistent Threads Sidebar on the right */}
          <Box position="sticky" insetBlockStart="1600" minWidth="0">
            <ConversationList
              conversations={conversations}
              activeConversationId={conversationId}
              onSelectConversation={(convId) => {
                setActiveView("chat");
                selectConversation(convId);
              }}
              onNewConversation={() => {
                setActiveView("chat");
                startNewConversation();
              }}
              onDeleteConversation={handleDeleteConversation}
              onDeleteAllConversations={handleDeleteAllConversations}
              onDeleteSuccess={handleShowSuccessToast}
              isLoading={isLoading}
              isConversationsLoading={isConversationsLoading}
            />
          </Box>
        </InlineGrid>

        {/* Bottom Dashboard Sections: Product Health Radar, Rules & Help, Quick Tips */}
        <DashboardPanels
          catalogSummary={catalogSummary}
          catalogProducts={catalogProducts}
          isSummaryLoading={isSummaryLoading}
          summaryError={summaryError}
          onRetrySummary={() => refreshCatalogSummary({ cacheOnly: true })}
          rules={rules}
          rulesError={rulesError}
          isRulesLoading={isRulesLoading}
          onRetryRules={refreshRules}
          onRunAnalysis={refreshCatalogSummary}
          onOpenRules={() => setRulesOpen(true)}
          onToggleRule={handleToggleRule}
          onViewProductDetails={handleOpenViewDetails}
          onProductAction={handleProductAction}
          onSelectTip={(query) => handleProductAction(query)}
          isLoading={isLoading}
        />

        {/* Product View Details Modal */}
        <ProductDetailsModal
          open={detailsModal.open}
          productId={detailsModal.productId}
          initialProduct={detailsModal.initialProduct}
          onClose={handleCloseViewDetails}
        />

        {/* Store Rules & Guidelines Modal */}
        <RulesDrawer
          open={rulesOpen}
          onClose={() => setRulesOpen(false)}
          rules={rules}
          onToggleRule={handleToggleRule}
          onRefreshRules={refreshRules}
        />
      </BlockStack>
    </Page>
  );
}
