/* eslint-disable react/prop-types */
import { useState } from "react";
import {
  Card,
  BlockStack,
  InlineStack,
  InlineGrid,
  Text,
  Box,
  Divider,
  Modal,
  Button,
  Icon,
  Badge,
  Spinner,
  Banner,
  Tooltip,
} from "@shopify/polaris";
import { PlusIcon, ChatIcon, ClockIcon, DeleteIcon } from "@shopify/polaris-icons";
import { ActionButton } from "../chat/ActionButton";

function formatThreadTimestamp(conv) {
  const rawDate = conv?.updated_at || conv?.created_at;
  if (!rawDate) return "";
  const date = new Date(rawDate);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleDateString([], {
    month: "short",
    day: "numeric",
  });
}

export function ConversationList({
  conversations = [],
  activeConversationId,
  onSelectConversation,
  onNewConversation,
  onDeleteConversation,
  onDeleteAllConversations,
  onDeleteSuccess,
  isLoading,
  isConversationsLoading = false,
}) {
  const [pendingDeleteConv, setPendingDeleteConv] = useState(null);
  const [isDeleting, setIsDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState(null);

  const [confirmAllOpen, setConfirmAllOpen] = useState(false);
  const [isDeletingAll, setIsDeletingAll] = useState(false);
  const [deleteAllError, setDeleteAllError] = useState(null);

  const closeDeleteAllModal = () => {
    if (isDeletingAll) return;
    setDeleteAllError(null);
    setConfirmAllOpen(false);
  };

  const confirmDeleteAll = async () => {
    if (!onDeleteAllConversations || isDeletingAll) return;
    setIsDeletingAll(true);
    setDeleteAllError(null);
    try {
      await onDeleteAllConversations();
      setConfirmAllOpen(false);
      onDeleteSuccess?.("All conversations deleted.");
    } catch (err) {
      setDeleteAllError(err?.message || "Unable to delete conversations. Please try again.");
    } finally {
      setIsDeletingAll(false);
    }
  };

  const visibleConversations = conversations.slice(0, 20);

  const openDeleteModal = (convId, title) => {
    setDeleteError(null);
    setPendingDeleteConv({ id: convId, title });
  };

  const closeDeleteModal = () => {
    if (isDeleting) return;
    setDeleteError(null);
    setPendingDeleteConv(null);
  };

  const confirmDelete = async () => {
    if (!pendingDeleteConv || !onDeleteConversation || isDeleting) return;
    setIsDeleting(true);
    setDeleteError(null);
    try {
      await onDeleteConversation(pendingDeleteConv.id);
      setPendingDeleteConv(null);
      onDeleteSuccess?.("Conversation deleted.");
    } catch (err) {
      setDeleteError(
        err?.message || "Unable to delete this conversation. Please try again."
      );
    } finally {
      setIsDeleting(false);
    }
  };

  return (
    <>
      <Card padding="300" roundedAbove="sm">
        <BlockStack gap="300">
          <InlineStack align="space-between" blockAlign="center" gap="200">
            <InlineStack gap="150" blockAlign="center">
              <Text variant="headingSm" as="h3">
                Threads
              </Text>
              <Badge size="small" tone="info">
                {visibleConversations.length}
              </Badge>
            </InlineStack>

            <Tooltip content="Start a new conversation" dismissOnMouseOut>
              <ActionButton
                size="slim"
                kind="primary"
                icon={PlusIcon}
                accessibilityLabel="Start new chat"
                onClick={onNewConversation}
                disabled={isLoading || isDeleting}
              >
                New Chat
              </ActionButton>
            </Tooltip>
          </InlineStack>

          <Divider />
          {conversations.length > 0 && (
            <InlineStack align="end">
              <Button
                variant="plain"
                tone="critical"
                icon={DeleteIcon}
                disabled={isLoading || isDeleting || isDeletingAll}
                onClick={() => {
                  setDeleteAllError(null);
                  setConfirmAllOpen(true);
                }}
              >
                Delete all
              </Button>
            </InlineStack>
          )}

          <Box
            background="bg-surface-secondary"
            padding="150"
            borderRadius="200"
            borderWidth="025"
            borderColor="border"
          >
            <Box paddingInlineEnd="100">
              <div style={{ maxHeight: "520px", overflowY: "auto" }}>
              {isConversationsLoading && visibleConversations.length === 0 ? (
                <Box padding="400">
                  <InlineStack gap="200" align="center" blockAlign="center">
                    <Spinner size="small" accessibilityLabel="Loading conversations" />
                    <Text variant="bodySm" tone="subdued">
                      Loading conversations...
                    </Text>
                  </InlineStack>
                </Box>
              ) : visibleConversations.length === 0 ? (
                <Box padding="400">
                  <BlockStack gap="150" inlineAlign="center">
                    <Icon source={ChatIcon} tone="subdued" />
                    <Text variant="bodySm" fontWeight="semibold" alignment="center">
                      No conversations yet
                    </Text>
                    <Text variant="bodyXs" tone="subdued" alignment="center">
                      Start a new chat to audit products or optimize your catalog.
                    </Text>
                  </BlockStack>
                </Box>
              ) : (
                <BlockStack gap="150">
                  {visibleConversations.map((conv) => {
                    const convId = conv.conversation_id || conv.id || conv._id;
                    const isSelected = convId === activeConversationId;
                    const dateStr = formatThreadTimestamp(conv);
                    const title =
                      conv.title ||
                      conv.last_message ||
                      conv.initial_message ||
                      "Untitled conversation";

                    return (
                      <Box
                        key={convId}
                        padding="250"
                        borderRadius="200"
                        borderWidth="025"
                        borderColor={isSelected ? "border-info" : "border"}
                        background={isSelected ? "bg-surface-selected" : "bg-surface"}
                      >
                        <InlineGrid columns={{ xs: "1fr auto" }} gap="200" alignItems="center">
                          <BlockStack gap="100">
                            <Button
                              variant="plain"
                              textAlign="left"
                              fullWidth
                              icon={ChatIcon}
                              accessibilityLabel={`Open conversation ${title}`}
                              onClick={() => onSelectConversation(convId)}
                            >
                              {title}
                            </Button>

                            <InlineStack gap="150" blockAlign="center" wrap>
                              {dateStr && (
                                <InlineStack gap="100" blockAlign="center">
                                  <Icon source={ClockIcon} tone="subdued" />
                                  <Text variant="bodyXs" tone="subdued">
                                    {dateStr}
                                  </Text>
                                </InlineStack>
                              )}
                              {isSelected && (
                                <Badge size="small" tone="info">
                                  Active
                                </Badge>
                              )}
                            </InlineStack>
                          </BlockStack>

                          <Tooltip content="Delete conversation" dismissOnMouseOut>
                            <ActionButton
                              size="micro"
                              kind="critical"
                              icon={DeleteIcon}
                              accessibilityLabel={`Delete conversation ${title}`}
                              disabled={isLoading || isDeleting}
                              onClick={() => openDeleteModal(convId, title)}
                            />
                          </Tooltip>
                        </InlineGrid>
                      </Box>
                    );
                  })}
                </BlockStack>
              )}
              </div>
            </Box>
          </Box>
        </BlockStack>
      </Card>

      <Modal
        open={Boolean(pendingDeleteConv)}
        onClose={closeDeleteModal}
        title="Delete Conversation"
        primaryAction={{
          content: isDeleting ? "Deleting..." : "Delete",
          destructive: true,
          onAction: confirmDelete,
          loading: isDeleting,
          disabled: isDeleting,
        }}
        secondaryActions={[
          {
            content: "Cancel",
            onAction: closeDeleteModal,
            disabled: isDeleting,
          },
        ]}
      >
        <Modal.Section>
          <BlockStack gap="300">
            {deleteError && (
              <Banner tone="critical" onDismiss={() => setDeleteError(null)}>
                {deleteError}
              </Banner>
            )}
            <Text variant="bodyMd">
              Are you sure you want to permanently delete{" "}
              <strong>&ldquo;{pendingDeleteConv?.title}&rdquo;</strong>?
            </Text>
            <Text variant="bodySm" tone="subdued">
              This will permanently delete this conversation and all its messages. This action cannot be undone. Associated product proposals and store tasks will not be deleted.
            </Text>
          </BlockStack>
        </Modal.Section>
      </Modal>
      <Modal
        open={confirmAllOpen}
        onClose={closeDeleteAllModal}
        title="Delete all conversations"
        primaryAction={{
          content: isDeletingAll ? "Deleting..." : "Delete all",
          destructive: true,
          onAction: confirmDeleteAll,
          loading: isDeletingAll,
          disabled: isDeletingAll,
        }}
        secondaryActions={[
          { content: "Cancel", onAction: closeDeleteAllModal, disabled: isDeletingAll },
        ]}
      >
        <Modal.Section>
          <BlockStack gap="300">
            {deleteAllError && (
              <Banner tone="critical" onDismiss={() => setDeleteAllError(null)}>
                {deleteAllError}
              </Banner>
            )}
            <Text variant="bodyMd">
              Are you sure you want to permanently delete <strong>all conversations</strong> for this store?
            </Text>
            <Text variant="bodySm" tone="subdued">
              This deletes every conversation and its messages. This action cannot be undone. Product proposals, store tasks and your latest catalog audit summary will not be deleted.
            </Text>
          </BlockStack>
        </Modal.Section>
      </Modal>
    </>
  );
}
