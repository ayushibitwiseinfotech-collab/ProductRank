/* eslint-disable react/prop-types */
import { InlineStack, Badge, Text, Box, Icon } from "@shopify/polaris";
import {
  SettingsIcon,
  RefreshIcon,
  CheckCircleIcon,
  StoreIcon,
  ChatIcon,
  ExportIcon,
} from "@shopify/polaris-icons";
import { ActionButton } from "./ActionButton";

export function ChatHeader({
  shopDomain,
  conversationId,
  rulesCount = 0,
  activeView = "chat",
  onChangeView,
  onOpenRules,
  onRunAudit,
  isLoading,
}) {
  return (
    <Box paddingBlock="100">
      <InlineStack align="space-between" blockAlign="center" wrap gap="200">
        <InlineStack gap="200" blockAlign="center" wrap>
          <Box
            background="bg-surface-success-subdued"
            padding="150"
            borderRadius="full"
          >
            <Icon source={StoreIcon} tone="success" />
          </Box>

          <BlockStackTitle shopDomain={shopDomain} />

          <Badge tone="success" size="small" icon={CheckCircleIcon}>
            Verified AI
          </Badge>

          {conversationId ? (
            <Badge tone="info" size="small">
              Thread: {String(conversationId).slice(-6)}
            </Badge>
          ) : (
            <Badge tone="new" size="small">
              New Session
            </Badge>
          )}
        </InlineStack>

        <InlineStack gap="200" blockAlign="center" wrap>
          {onChangeView && (
            <>
              <ActionButton
                size="slim"
                kind={activeView === "chat" ? "primary" : "secondary"}
                icon={ChatIcon}
                onClick={() => onChangeView("chat")}
              >
                Agent Chat
              </ActionButton>
              <ActionButton
                size="slim"
                kind={activeView === "csv" ? "primary" : "secondary"}
                icon={ExportIcon}
                onClick={() => onChangeView("csv")}
              >
                CSV SEO
              </ActionButton>
              <ActionButton
                size="slim"
                kind={activeView === "quality" ? "primary" : "secondary"}
                icon={CheckCircleIcon}
                onClick={() => onChangeView("quality")}
              >
                SKU / Weight / Variants
              </ActionButton>
            </>
          )}

          <ActionButton
            size="slim"
            kind="secondary"
            icon={RefreshIcon}
            onClick={onRunAudit}
            disabled={isLoading}
          >
            Audit Catalog
          </ActionButton>

          <ActionButton
            size="slim"
            kind="secondary"
            icon={SettingsIcon}
            onClick={onOpenRules}
          >
            Rules ({rulesCount})
          </ActionButton>
        </InlineStack>
      </InlineStack>
    </Box>
  );
}

function BlockStackTitle({ shopDomain }) {
  return (
    <InlineStack gap="150" blockAlign="center">
      <Text variant="headingSm" as="h2">
        ProductRank AI Agent
      </Text>
      {shopDomain && (
        <Text variant="bodyXs" tone="subdued">
          ({shopDomain})
        </Text>
      )}
    </InlineStack>
  );
}
