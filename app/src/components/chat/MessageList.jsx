/* eslint-disable react/prop-types */
import { useState, useRef, useEffect } from "react";
import { BlockStack, Box, Button, InlineStack, Text, Spinner, Modal, Banner } from "@shopify/polaris";
import { MessageItem } from "./MessageItem";
import { annotateAuditMessages } from "../../utils/auditFormatters";

export function MessageList({
  conversationId = null,
  messages = [],
  products = [],
  isLoading,
  executionStage = null,
  confirmingProposalId = null,
  hasMoreMessages = false,
  isLoadingOlder = false,
  onLoadOlderMessages,
  onActionClick,
  onProductAction,
  onViewDetails,
  onDecision,
  onRestorationProposalCreated,
  onDeleteMessage,
  disabled,
  chatScrollRef,
}) {
  const [pendingDeleteMsgId, setPendingDeleteMsgId] = useState(null);
  const [isDeleting, setIsDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState(null);
  const bottomRef = useRef(null);


  useEffect(() => {
    if (typeof window === "undefined") return;

    const last = messages[messages.length - 1];
    if (!last || last.role !== "merchant") return;

    // Give React 100ms to paint the newest task, then scroll BOTH the chat box and the window down
    const timerId = setTimeout(() => {
      const scroller = chatScrollRef?.current;
      
      // 1. Scroll the inner chat box to the bottom
      if (scroller) {
        scroller.scrollTo({
          top: scroller.scrollHeight,
          behavior: "smooth",
        });
      }

      // 2. Scroll the outer window to the bottom of the task list
      const listEl = bottomRef.current?.parentElement;
      const merchantEl = listEl?.children[messages.length - 1];
      if (merchantEl) {
        merchantEl.scrollIntoView({ behavior: "smooth", block: "end" });
      }
    }, 100);

    return () => clearTimeout(timerId);
  }, [messages, chatScrollRef]);

  const confirmDeleteMessage = async () => {
    if (!pendingDeleteMsgId || !onDeleteMessage || isDeleting) return;
    setIsDeleting(true);
    setDeleteError(null);
    try {
      await onDeleteMessage(pendingDeleteMsgId);
      setPendingDeleteMsgId(null);
    } catch (err) {
      setDeleteError(
        err?.message || "Failed to delete message. Please try again."
      );
    } finally {
      setIsDeleting(false);
    }
  };

  if (messages.length === 0 && !isLoading) {
    return (
      <Box padding="600">
        <BlockStack gap="200" inlineAlign="center">
          <Text variant="headingMd" as="h3" alignment="center">
            How can ProductRank AI help your store today?
          </Text>
          <Text variant="bodyMd" tone="subdued" alignment="center">
            Ask the autonomous agent to audit missing descriptions, inspect SEO metadata, improve readiness scores, or review live Shopify products.
          </Text>
        </BlockStack>
      </Box>
    );
  }

  const annotatedMessages = annotateAuditMessages(messages);
  const seenProposalIds = new Set();

  return (
    <>
      <BlockStack gap="400">
        {hasMoreMessages && onLoadOlderMessages && (
          <InlineStack align="center">
            <Button
              size="slim"
              onClick={onLoadOlderMessages}
              loading={isLoadingOlder}
              disabled={isLoading || isLoadingOlder}
            >
              Load older messages
            </Button>
          </InlineStack>
        )}
        {annotatedMessages.map(
          ({ message: msg, suppressAuditResults, namesOnly }, idx) => {
            const rawProps =
              msg.role !== "merchant" && Array.isArray(msg.result?.proposals)
                ? msg.result.proposals
                : [];
            const uniqueProposals = rawProps.filter((p) => {
              if (!p || p.is_read_only) return false;
              const pid = p.proposal_id || p.id || p._id;
              if (!pid) return true;
              if (seenProposalIds.has(String(pid))) return false;
              seenProposalIds.add(String(pid));
              return true;
            });

            return (
              <MessageItem
                key={msg.id || msg._id || idx}
                conversationId={conversationId}
                message={msg}
                products={products}
                inlineProposals={uniqueProposals}
                suppressAuditResults={suppressAuditResults}
                namesOnly={namesOnly}
                onActionClick={onActionClick}
                onProductAction={onProductAction}
                onViewDetails={onViewDetails}
                onDecision={onDecision}
                onRestorationProposalCreated={onRestorationProposalCreated}
                isLoading={isLoading}
                confirmingProposalId={confirmingProposalId}
                onDeleteMessage={
                  onDeleteMessage
                    ? (id) => {
                        setDeleteError(null);
                        setPendingDeleteMsgId(id);
                      }
                    : null
                }
                disabled={disabled || isLoading || isDeleting}
              />
            );
          }
        )}

        {isLoading && (
          <Box padding="300">
            <BlockStack inlineAlign="center" gap="200">
              <Spinner accessibilityLabel="Agent is processing" size="small" />
              <Text variant="bodyXs" tone="subdued">
                {executionStage || "Understanding request and analyzing products..."}
              </Text>
            </BlockStack>
          </Box>
        )}
        <div ref={bottomRef} />
      </BlockStack>

      {/* Confirmation Modal for Message Deletion */}
      <Modal
        open={Boolean(pendingDeleteMsgId)}
        onClose={() => {
          if (!isDeleting) {
            setDeleteError(null);
            setPendingDeleteMsgId(null);
          }
        }}
        title="Delete Message"
        primaryAction={{
          content: isDeleting ? "Deleting..." : "Delete",
          destructive: true,
          onAction: confirmDeleteMessage,
          loading: isDeleting,
          disabled: isDeleting,
        }}
        secondaryActions={[
          {
            content: "Cancel",
            onAction: () => {
              setDeleteError(null);
              setPendingDeleteMsgId(null);
            },
            disabled: isDeleting,
          },
        ]}
      >
        <Modal.Section>
          <BlockStack gap="200">
            {deleteError && (
              <Banner tone="critical" onDismiss={() => setDeleteError(null)}>
                {deleteError}
              </Banner>
            )}
            <Text variant="bodyMd">
              Are you sure you want to delete this message?
            </Text>
            <Text variant="bodySm" tone="subdued">
              This message will be removed from your conversation history. Other messages, tasks, and proposals will remain unaffected.
            </Text>
          </BlockStack>
        </Modal.Section>
      </Modal>
    </>
  );
}
