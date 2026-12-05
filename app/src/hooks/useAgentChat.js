/* @refresh reset */
import { useState, useEffect, useCallback, useRef } from "react";
import {
  sendAgentMessage,
  confirmAgentTask,
  getConversations,
  getConversationMessages,
  getConversationMessagesPage,
  getConversationOperations,
  getOperationStatus,
  getMerchantRules,
  toggleMerchantRule,
  deleteConversation,
  deleteAllConversations,
  deleteMessage,
  getCatalogIntelligence,
  getProductDetails,
} from "../api/agentChat";
import { getProposal } from "../api/proposals";

const TERMINAL_OP_STATUSES = new Set([
  "completed",
  "awaiting_approval",
  "failed",
  "verification_pending",
  "cancelled",
]);

function isRecoverableTimeoutOrProxyError(err) {
  const msg = String(err?.message || "").toLowerCase();
  const status = err?.status;
  return (
    msg.includes("timed out") ||
    msg.includes("timeout") ||
    msg.includes("unable to reach") ||
    status === 502 ||
    status === 503 ||
    status === 504 ||
    status === 524
  );
}

function createCancelledError() {
  const err = new Error("Operation polling cancelled.");
  err.name = "AbortError";
  err.isCancelled = true;
  return err;
}

function abortableSleep(ms, signal) {
  if (signal?.aborted) {
    return Promise.reject(createCancelledError());
  }
  return new Promise((resolve, reject) => {
    const onAbort = () => {
      clearTimeout(timer);
      reject(createCancelledError());
    };
    const timer = setTimeout(() => {
      if (signal) {
        signal.removeEventListener("abort", onAbort);
      }
      resolve();
    }, ms);
    if (signal) {
      signal.addEventListener("abort", onAbort, { once: true });
    }
  });
}

async function pollOperationUntilDone(operationId, { maxAttempts = 120, intervalMs = 2000, signal = null } = {}) {
  let consecutiveErrors = 0;
  for (let attempt = 0; attempt < maxAttempts; attempt += 1) {
    if (signal?.aborted) {
      throw createCancelledError();
    }
    try {
      const op = await getOperationStatus(operationId, { signal });
      consecutiveErrors = 0;
      const st = String(op?.operation_status || op?.status || "").toLowerCase();
      if (TERMINAL_OP_STATUSES.has(st)) {
        return op;
      }
    } catch (err) {
      if (err?.isCancelled || err?.name === "AbortError" || signal?.aborted) {
        throw err?.isCancelled ? err : createCancelledError();
      }
      if (err?.status === 401 || err?.isAuthError || err?.status === 403 || err?.status === 404) {
        throw err;
      }
      consecutiveErrors += 1;
      if (consecutiveErrors >= 5 && !isRecoverableTimeoutOrProxyError(err)) {
        throw err;
      }
    }
    await abortableSleep(intervalMs, signal);
  }
  const stillProcessingErr = new Error(
    "Operation is still processing in the background. Refresh to check the latest status."
  );
  stillProcessingErr.isPollingTimeout = true;
  throw stillProcessingErr;
}

const INITIAL_WELCOME_MESSAGE = {
  id: "welcome-msg",
  role: "agent",
  content:
    "Hello! I am ProductRank AI, your autonomous Product SEO Management Agent. I can help you audit your Shopify catalog, identify product issues, improve descriptions, optimize SEO, and manage product improvement proposals. What would you like to work on today?",
  created_at: null,
};

export function useAgentChat() {
  const [conversationId, setConversationId] = useState(null);
  const [conversations, setConversations] = useState([]);
  const [messages, setMessages] = useState([INITIAL_WELCOME_MESSAGE]);
  const [activeTask, setActiveTask] = useState(null);
  const [activeProposal, setActiveProposal] = useState(null);
  const [activeProposals, setActiveProposals] = useState([]);
  const [rules, setRules] = useState([]);
  const [rulesError, setRulesError] = useState(null);
  const [isRulesLoading, setIsRulesLoading] = useState(false);
  const [catalogSummary, setCatalogSummary] = useState(null);
  const [catalogProducts, setCatalogProducts] = useState([]);
  const [storeInfo, setStoreInfo] = useState(null);
  const [summaryError, setSummaryError] = useState(null);
  const [isSummaryLoading, setIsSummaryLoading] = useState(false);
  const [isConversationsLoading, setIsConversationsLoading] = useState(true);
  const [isLoading, setIsLoading] = useState(false);
  const [executionStage, setExecutionStage] = useState(null);
  const [confirmingProposalId, setConfirmingProposalId] = useState(null);
  const [isLoadingOlder, setIsLoadingOlder] = useState(false);
  const [hasMoreMessages, setHasMoreMessages] = useState(false);
  const [nextBeforeId, setNextBeforeId] = useState(null);
  const [isInitializing, setIsInitializing] = useState(true);
  const [error, setError] = useState(null);
  const [isHistoryError, setIsHistoryError] = useState(false);

  const activeConvIdRef = useRef(conversationId);
  activeConvIdRef.current = conversationId;
  const isSummaryRefreshingRef = useRef(false);
  const selectAbortRef = useRef(null);
  const activePollAbortRef = useRef(null);
  const selectSeqRef = useRef(0);

  const abortActivePoll = useCallback(() => {
    if (activePollAbortRef.current) {
      activePollAbortRef.current.abort();
      activePollAbortRef.current = null;
    }
  }, []);

  // Fetch latest 20 conversations (newest first)
  const refreshConversations = useCallback(async ({ signal } = {}) => {
    setIsConversationsLoading(true);
    try {
      const data = await getConversations({ limit: 20, signal });
      const list = Array.isArray(data) ? data : data?.conversations || [];
      setConversations(list.slice(0, 20));
    } catch (err) {
      if (err?.isCancelled || err?.name === "AbortError") return;
      console.warn("[useAgentChat] Failed to load conversations:", err);
    } finally {
      setIsConversationsLoading(false);
    }
  }, []);

  // Fetch rules
  const refreshRules = useCallback(async ({ signal } = {}) => {
    setIsRulesLoading(true);
    setRulesError(null);
    try {
      const data = await getMerchantRules({ active_only: false, signal });
      const list = Array.isArray(data) ? data : data?.rules || [];
      setRules(list);
    } catch (err) {
      if (err?.isCancelled || err?.name === "AbortError") return;
      console.warn("[useAgentChat] Failed to load rules:", err);
      setRulesError(err?.message || "Unable to load store rules. Please retry.");
    } finally {
      setIsRulesLoading(false);
    }
  }, []);

  // Fetch live catalog summary & store metadata (deduplicated against concurrent calls)
  const refreshCatalogSummary = useCallback(async ({ refresh = false, cacheOnly = false, signal } = {}) => {
    if (isSummaryRefreshingRef.current) return;
    isSummaryRefreshingRef.current = true;
    setIsSummaryLoading(true);
    setSummaryError(null);
    try {
      const data = await getCatalogIntelligence({ refresh, cacheOnly, signal });
      if (data?.summary) {
        setCatalogSummary(data.summary);
      }
      if (Array.isArray(data?.products)) {
        setCatalogProducts(data.products);
      }
      if (data?.store) {
        setStoreInfo(data.store);
      }
    } catch (err) {
      if (err?.isCancelled || err?.name === "AbortError") return;
      console.warn("[useAgentChat] Failed to load catalog summary:", err);
      setSummaryError(err?.message || "Unable to load live Shopify catalog statistics.");
    } finally {
      isSummaryRefreshingRef.current = false;
      setIsSummaryLoading(false);
    }
  }, []);

  // Select and load a conversation thread with cancellation, pagination, and diagnostic errors
  const selectConversation = useCallback(async (convId, { isStartupRestore = false } = {}) => {
    if (!convId) return;

    if (selectAbortRef.current) {
      selectAbortRef.current.abort();
    }
    abortActivePoll();
    const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
    selectAbortRef.current = controller;
    const seq = ++selectSeqRef.current;

    const isSameConversation = activeConvIdRef.current === convId;
    setError(null);
    setIsHistoryError(false);
    setIsLoading(true);
    setConversationId(convId);
    if (!isSameConversation) {
      setHasMoreMessages(false);
      setNextBeforeId(null);
      setActiveProposal(null);
      setActiveProposals([]);
      setActiveTask(null);
    }
    if (typeof window !== "undefined") {
      try {
        window.sessionStorage.setItem("productrank_active_conv", String(convId));
      } catch {
        // ignore storage errors
      }
    }

    try {
      const [pageResult, opsResult] = await Promise.allSettled([
        getConversationMessagesPage(convId, { limit: 25, signal: controller?.signal }),
        getConversationOperations(convId, { limit: 5, signal: controller?.signal }),
      ]);

      if (seq !== selectSeqRef.current) return;

      if (pageResult.status === "rejected") {
        throw pageResult.reason;
      }

      const page = pageResult.value;
      const list = Array.isArray(page?.messages) ? page.messages : [];
      setMessages(list);
      setHasMoreMessages(Boolean(page?.has_more));
      setNextBeforeId(page?.next_before_id || null);

      // Resume polling only if an operation in this conversation is genuinely recent and still running
      if (opsResult.status === "fulfilled") {
        const ops = Array.isArray(opsResult.value?.operations) ? opsResult.value.operations : [];
        const runningOp = ops.find((o) => {
          const st = String(o?.operation_status || o?.status || "").toLowerCase();
          if (st !== "queued" && st !== "running") return false;
          const ts = o?.updated_at || o?.created_at;
          if (!ts) return false;
          const ageMs = Date.now() - new Date(ts).getTime();
          return Number.isFinite(ageMs) && ageMs >= 0 && ageMs < 180000;
        });
        if (runningOp?.operation_id) {
          setExecutionStage(
            runningOp?.progress?.label ||
              (runningOp.request_type === "proposal_approval"
                ? "Confirming task & applying Shopify changes..."
                : "Processing your request...")
          );
          pollOperationUntilDone(runningOp.operation_id, {
            maxAttempts: 45,
            intervalMs: 2000,
            signal: controller?.signal,
          })
            .then(async () => {
              if (seq !== selectSeqRef.current || controller?.signal?.aborted) return;
              const updatedPage = await getConversationMessagesPage(convId, {
                limit: 25,
                signal: controller?.signal,
              });
              if (seq !== selectSeqRef.current || controller?.signal?.aborted) return;
              setMessages(Array.isArray(updatedPage?.messages) ? updatedPage.messages : []);
              setHasMoreMessages(Boolean(updatedPage?.has_more));
              setNextBeforeId(updatedPage?.next_before_id || null);
            })
            .catch((pollErr) => {
              if (
                pollErr?.isCancelled ||
                pollErr?.name === "AbortError" ||
                seq !== selectSeqRef.current
              ) {
                return null;
              }
              if (pollErr?.status === 401 || pollErr?.isAuthError) {
                setError(
                  pollErr?.message ||
                    "Your Shopify session expired while tracking progress. Refresh the app to check the latest status."
                );
              }
              return null;
            })
            .finally(() => {
              if (seq === selectSeqRef.current) {
                setIsLoading(false);
                setExecutionStage(null);
              }
            });
          return;
        }
      }
    } catch (err) {
      if (err?.isCancelled || err?.name === "AbortError" || seq !== selectSeqRef.current) {
        return;
      }
      console.error("[useAgentChat] Failed to load messages:", err);
      const status = err?.status;

      if (status === 404 && isStartupRestore) {
        setConversationId(null);
        setMessages([INITIAL_WELCOME_MESSAGE]);
        if (typeof window !== "undefined") {
          try {
            window.sessionStorage.removeItem("productrank_active_conv");
          } catch {
            // ignore
          }
        }
        return;
      }

      let diagnostic = "Failed to load conversation history. Please retry.";
      if (status === 401) {
        diagnostic = "Your Shopify session expired. Please reload the app to continue.";
      } else if (status === 403) {
        diagnostic = "You do not have permission to view this conversation.";
      } else if (status === 404) {
        diagnostic = "This conversation is no longer available.";
        refreshConversations();
      } else if (status === 429) {
        diagnostic = "Too many requests right now. Please wait a moment and retry.";
      } else if (err?.isTimeout) {
        diagnostic = "Loading conversation history timed out. Please retry.";
      } else if (status >= 500) {
        diagnostic = "Unable to load conversation history due to a temporary server issue. Please retry.";
      }

      setIsHistoryError(status !== 404);
      setError(diagnostic);
    } finally {
      if (seq === selectSeqRef.current) {
        setIsLoading(false);
      }
    }
  }, [refreshConversations, abortActivePoll]);

  const loadOlderMessages = useCallback(async () => {
    const convId = activeConvIdRef.current;
    if (!convId || !nextBeforeId || isLoadingOlder) return;
    setIsLoadingOlder(true);
    try {
      const page = await getConversationMessagesPage(convId, {
        limit: 25,
        before_id: nextBeforeId,
      });
      if (activeConvIdRef.current !== convId) return;
      const older = Array.isArray(page?.messages) ? page.messages : [];
      if (older.length > 0) {
        setMessages((prev) => {
          const seen = new Set(prev.map((m) => m.id || m._id).filter(Boolean));
          const uniqueOlder = older.filter((m) => {
            const mid = m.id || m._id;
            return !mid || !seen.has(mid);
          });
          return [...uniqueOlder, ...prev];
        });
      }
      setHasMoreMessages(Boolean(page?.has_more));
      setNextBeforeId(page?.next_before_id || null);
    } catch (err) {
      console.warn("[useAgentChat] Failed to load older messages:", err);
      setIsHistoryError(true);
      setError("Could not load older messages. Please retry.");
    } finally {
      setIsLoadingOlder(false);
    }
  }, [nextBeforeId, isLoadingOlder]);

  const retryLoadConversation = useCallback(() => {
    const convId = activeConvIdRef.current;
    if (convId) {
      return selectConversation(convId);
    }
    return refreshConversations();
  }, [selectConversation, refreshConversations]);

  // Start new conversation thread
  const startNewConversation = useCallback(() => {
    if (selectAbortRef.current) {
      selectAbortRef.current.abort();
    }
    abortActivePoll();
    setConversationId(null);
    if (typeof window !== "undefined") {
      try {
        window.sessionStorage.removeItem("productrank_active_conv");
      } catch {
        // ignore
      }
    }
    setMessages([INITIAL_WELCOME_MESSAGE]);
    setActiveProposal(null);
    setActiveProposals([]);
    setActiveTask(null);
    setError(null);
  }, [abortActivePoll]);

  // Send merchant message to agent
  const sendMessage = useCallback(async (text, options = {}) => {
    const trimmed = (text || "").trim();
    if (!trimmed) return;

    setError(null);
    setIsLoading(true);
    setExecutionStage("Understanding request and analyzing products...");

    const tempUserMsg = {
      role: "merchant",
      content: trimmed,
      created_at: new Date().toISOString(),
      id: `temp_${Date.now()}`,
    };

    setMessages((prev) => [...prev, tempUserMsg]);

    const clientRequestId =
      options.clientRequestId ||
      `req_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;

    let acceptedOperationId = null;
    try {
      const currentConvId = activeConvIdRef.current;
      let response;
      try {
        response = await sendAgentMessage({
          message: trimmed,
          conversation_id: currentConvId,
          scope: options.scope,
          product_ids: options.product_ids,
          target_fields: options.target_fields,
          async_mode: true,
          client_request_id: clientRequestId,
        });
      } catch (sendErr) {
        if (!isRecoverableTimeoutOrProxyError(sendErr)) {
          throw sendErr;
        }
        // Recover existing operation idempotently without starting a duplicate request
        response = await sendAgentMessage({
          message: trimmed,
          conversation_id: currentConvId,
          scope: options.scope,
          product_ids: options.product_ids,
          target_fields: options.target_fields,
          async_mode: true,
          client_request_id: clientRequestId,
        });
      }

      if (!response) {
        throw new Error("No response received from agent.");
      }

      const initialOpStatus = String(
        response.operation_status || response.status || ""
      ).toLowerCase();
      if (
        response.operation_id &&
        (initialOpStatus === "running" || initialOpStatus === "queued")
      ) {
        acceptedOperationId = response.operation_id;
        const opConvId = response.conversation_id || currentConvId;
        if (opConvId && opConvId !== currentConvId) {
          setConversationId(opConvId);
        }
        abortActivePoll();
        const pollController = typeof AbortController !== "undefined" ? new AbortController() : null;
        activePollAbortRef.current = pollController;
        const finalOp = await pollOperationUntilDone(response.operation_id, {
          signal: pollController?.signal,
        });
        if (activePollAbortRef.current === pollController) {
          activePollAbortRef.current = null;
        }
        response = finalOp;
        if (String(finalOp?.operation_status || "").toLowerCase() === "failed") {
          throw new Error(
            finalOp?.error_details || "Unable to complete the request. Please try again."
          );
        }
      }

      const newConvId = response.conversation_id || currentConvId;
      if (newConvId) {
        if (newConvId !== currentConvId) {
          setConversationId(newConvId);
        }
        if (typeof window !== "undefined") {
          try {
            window.sessionStorage.setItem("productrank_active_conv", String(newConvId));
          } catch {
            // ignore
          }
        }
        refreshConversations();
      }

      // Process agent output message
      const agentReplyText = response.result?.message || 
        (typeof response.result === "string" ? response.result : "I have completed processing your request.");

      // Check if proposals are awaiting approval and ensure inline attachment
      let resolvedProposals = Array.isArray(response.result?.proposals)
        ? response.result.proposals
        : [];

      if (resolvedProposals.length === 0) {
        const propId = response.result?.current_proposal_id;
        if (propId) {
          try {
            const propDetails = await getProposal(propId);
            const normalizedProp = propDetails?.proposal || propDetails;
            resolvedProposals = [normalizedProp];
          } catch {
            resolvedProposals = [{ proposal_id: propId }];
          }
        }
      }

      const agentMsg = {
        role: "agent",
        content: agentReplyText,
        created_at: new Date().toISOString(),
        id: `agent_${Date.now()}`,
        status: response.status,
        task_id: response.task_id,
        result: {
          ...(typeof response.result === "object" && response.result !== null
            ? response.result
            : {}),
          ...(resolvedProposals.length > 0 ? { proposals: resolvedProposals } : {}),
        },
      };

      setMessages((prev) => [...prev, agentMsg]);

      // Sync persisted MongoDB message IDs so individual message deletion works immediately
      if (newConvId) {
        try {
          const persisted = await getConversationMessages(newConvId, { limit: 50 });
          const list = Array.isArray(persisted) ? persisted : persisted?.messages || [];
          if (list.length > 0) {
            setMessages(() => {
              return list.map((m, idx) => {
                if (idx === list.length - 1 && m.role !== "merchant" && !m.result?.proposals?.length && resolvedProposals.length > 0) {
                  return {
                    ...m,
                    result: {
                      ...(m.result || {}),
                      proposals: resolvedProposals,
                    },
                  };
                }
                return m;
              });
            });
          }
        } catch {
          // Non-fatal: keep optimistic messages if history sync fails
        }
      }

      // Check if a task was triggered or updated
      if (response.task_id) {
        setActiveTask({
          task_id: response.task_id,
          status: response.status,
          task_type: response.result?.task_type,
          result: response.result,
        });
      }

      if (resolvedProposals.length > 0) {
        setActiveProposals(resolvedProposals);
        const firstPending =
          resolvedProposals.find(
            (p) =>
              (p.approval_status === "pending" || p.status === "pending") &&
              !p.is_read_only
          ) || resolvedProposals[0];
        setActiveProposal(firstPending);
      } else {
        setActiveProposal(null);
        setActiveProposals([]);
      }
      return true;
    } catch (err) {
      if (err?.isCancelled || err?.name === "AbortError") {
        return false;
      }
      console.error("[useAgentChat] Send message failed:", err);
      const isAuthOrPollInterruption =
        Boolean(acceptedOperationId) &&
        (err?.status === 401 || err?.isAuthError || err?.isPollingTimeout);
      const errMsg = isAuthOrPollInterruption
        ? "Your Shopify session expired or polling was interrupted while this request was running. Refresh the page or reload the conversation to view its latest status."
        : err.message || "Unable to communicate with ProductRank AI. Please try again.";
      setError(errMsg);
      setMessages((prev) => [
        ...prev,
        {
          role: "agent",
          content: errMsg,
          isError: true,
          retryText: isAuthOrPollInterruption ? null : trimmed,
          retryOptions: isAuthOrPollInterruption ? null : { ...options, clientRequestId },
          created_at: new Date().toISOString(),
          id: `err_${Date.now()}`,
        },
      ]);
      return false;
    } finally {
      setIsLoading(false);
      setExecutionStage(null);
    }
  }, [refreshConversations, abortActivePoll]);

  // Handle proposal/task confirmation decision
  const handleDecision = useCallback(async ({ approved, proposalId = null, taskId = null }) => {
    const targetPropId = proposalId || activeProposal?.proposal_id || activeProposal?.id || null;
    const targetTaskId = taskId || activeTask?.task_id || null;
    const confirmKey = targetPropId || targetTaskId || "batch";
    const attemptSuffix = Date.now().toString(36);
    const confirmRequestId = `confirm_${confirmKey}_${approved ? "approve" : "reject"}_${attemptSuffix}`;

    setIsLoading(true);
    setConfirmingProposalId(confirmKey);
    setExecutionStage(
      approved
        ? "Confirming task and applying approved Shopify changes..."
        : "Recording declined proposal..."
    );
    setError(null);

    let acceptedConfirmOpId = null;
    try {
      let response;
      try {
        response = await confirmAgentTask({
          task_id: targetTaskId,
          approved,
          proposal_id: targetPropId,
          conversation_id: activeConvIdRef.current,
          async_mode: true,
          client_request_id: confirmRequestId,
        });
      } catch (confirmErr) {
        if (!isRecoverableTimeoutOrProxyError(confirmErr)) {
          throw confirmErr;
        }
        response = await confirmAgentTask({
          task_id: targetTaskId,
          approved,
          proposal_id: targetPropId,
          conversation_id: activeConvIdRef.current,
          async_mode: true,
          client_request_id: confirmRequestId,
        });
      }

      const initialConfirmStatus = String(
        response?.operation_status || response?.status || ""
      ).toLowerCase();
      if (
        response?.operation_id &&
        (initialConfirmStatus === "running" || initialConfirmStatus === "queued")
      ) {
        acceptedConfirmOpId = response.operation_id;
        abortActivePoll();
        const pollController = typeof AbortController !== "undefined" ? new AbortController() : null;
        activePollAbortRef.current = pollController;
        const finalConfirmOp = await pollOperationUntilDone(response.operation_id, {
          signal: pollController?.signal,
        });
        if (activePollAbortRef.current === pollController) {
          activePollAbortRef.current = null;
        }
        response = finalConfirmOp;
        if (String(finalConfirmOp?.operation_status || "").toLowerCase() === "failed") {
          throw new Error(
            finalConfirmOp?.error_details || "Failed to apply approved changes."
          );
        }
      }

      const decisionText = approved ? "Approved and applied to Shopify." : "Changes rejected.";
      const returnedProposals = Array.isArray(response.result?.proposals)
        ? response.result.proposals
        : null;

      // Update the original inline proposal card in messages without creating duplicates
      const normalizeNumId = (val) =>
        String(val || "").trim().replace(/\/+$/, "").split("/").pop();

      let updatedProduct =
        response.result?.shopify_updated === true
          ? response.result?.updated_product || null
          : null;

      // Fallback: if Shopify was updated & verified but updated_product was omitted, fetch fresh details
      if (response.result?.shopify_updated === true && !updatedProduct) {
        const fallbackPid =
          response.result?.approval_result?.product_id ||
          activeProposal?.product_id ||
          returnedProposals?.find((p) => (p.proposal_id || p.id || p._id) === targetPropId)?.product_id;
        const cleanFallbackPid = normalizeNumId(fallbackPid);
        if (cleanFallbackPid) {
          try {
            const details = await getProductDetails(cleanFallbackPid);
            if (details && details.product_id) {
              updatedProduct = details;
            }
          } catch {
            // Non-fatal fallback
          }
        }
      }

      const updatedNumericId = updatedProduct?.product_id
        ? normalizeNumId(updatedProduct.product_id)
        : null;

      const syncAuditList = (list) => {
        if (!Array.isArray(list) || !updatedProduct || !updatedNumericId) return list;
        return list.map((item) => {
          const itemNumId = normalizeNumId(item?.product_id);
          if (itemNumId && itemNumId === updatedNumericId) {
            return {
              ...item,
              ...updatedProduct,
              product_title: updatedProduct.title || item.product_title,
              health_score: updatedProduct.readiness_score ?? item.health_score,
            };
          }
          return item;
        });
      };

      setMessages((prev) => {
        const updatedMsgs = prev.map((msg) => {
          if (msg.role === "merchant") {
            return msg;
          }
          let changed = false;
          let nextProps = msg.result?.proposals;
          if (Array.isArray(msg.result?.proposals)) {
            nextProps = msg.result.proposals.map((p) => {
              const pid = p.proposal_id || p.id || p._id;
              const matchedFromResponse = returnedProposals?.find(
                (rp) => (rp.proposal_id || rp.id || rp._id) === pid
              );
              if (matchedFromResponse) {
                changed = true;
                return { ...p, ...matchedFromResponse };
              }
              if (pid && pid === targetPropId) {
                changed = true;
                return {
                  ...p,
                  approval_status: approved ? "approved" : "rejected",

              undo_snapshot_id:
                response.result?.undo_snapshot_id ||
                response.result?.approval_result?.undo_snapshot_id ||
                p.undo_snapshot_id,
              restoration_status:
                response.result?.restoration_status ||
                response.result?.approval_result?.restoration_status ||
                p.restoration_status,
                  lifecycle_status: approved
                    ? response.result?.lifecycle_status || "verified"
                    : "rejected",
                  status: approved
                    ? response.result?.lifecycle_status || "verified"
                    : "rejected",
                };
              }
              return p;
            });
          }

          let nextAuditResults = msg.result?.audit_results;
          let nextCandidates = msg.result?.candidates;
          if (updatedProduct && updatedNumericId) {
            if (Array.isArray(msg.result?.audit_results)) {
              nextAuditResults = syncAuditList(msg.result.audit_results);
              changed = true;
            }
            if (Array.isArray(msg.result?.candidates)) {
              nextCandidates = syncAuditList(msg.result.candidates);
              changed = true;
            }
          }

          if (!changed) return msg;
          return {
            ...msg,
            result: {
              ...msg.result,
              ...(nextProps ? { proposals: nextProps } : {}),
              ...(nextAuditResults ? { audit_results: nextAuditResults } : {}),
              ...(nextCandidates ? { candidates: nextCandidates } : {}),
            },
          };
        });

        const ackResult = response.result
          ? {
              ...response.result,
              proposals: [],
              task_confirmation: response.result.task_confirmation || {
                task_name: `${approved ? "Approve & Apply" : "Decline"}: ${
                  updatedProduct?.title ||
                  response.result?.current_product_title ||
                  activeProposal?.product_title ||
                  "Catalog Task"
                }`,
                task_id: targetTaskId || response.task_id || null,
                proposal_id: targetPropId || response.result?.proposal_id || null,
                product_title:
                  updatedProduct?.title ||
                  response.result?.current_product_title ||
                  activeProposal?.product_title ||
                  "Catalog Task",
                requested_operation: approved
                  ? "Apply approved changes to Shopify"
                  : "Decline proposal",
                confirmation_status: approved ? "Task confirmed" : "Declined",
                execution_status:
                  response.execution_status === "applied" || response.result?.shopify_updated
                    ? "Applied"
                    : !approved
                    ? "Not executed"
                    : "In progress",
                verification_status:
                  response.verification_status === "verified" || response.result?.shopify_updated
                    ? "Verified"
                    : response.verification_status === "verification_pending"
                    ? "Verification pending"
                    : !approved
                    ? "Not applicable"
                    : "Not applied",
                timestamp: new Date().toISOString(),
              },
            }
          : { proposals: [] };

        return [
          ...updatedMsgs,
          {
            role: "agent",
            content: response.result?.message || `Proposal ${decisionText}`,
            created_at: new Date().toISOString(),
            id: `decision_${Date.now()}`,
            status: response.status,
            task_id: targetTaskId,
            result: ackResult,
          },
        ];
      });

      if (response.result?.proposals && Array.isArray(response.result.proposals)) {
        setActiveProposals(response.result.proposals);
        const nextPending = response.result.proposals.find(
          (p) =>
            (p.approval_status === "pending" || p.status === "pending") &&
            !p.is_read_only
        );
        setActiveProposal(nextPending || null);
      } else {
        setActiveProposals((prev) =>
          prev.map((p) =>
            (p.proposal_id || p.id) === targetPropId
              ? {
                  ...p,
                  approval_status: approved ? "approved" : "declined",
                  lifecycle_status: approved ? "verified" : "declined",
                  status: approved ? "verified" : "declined",
                }
              : p
          )
        );
        setActiveProposal(null);
      }

      if (
        response.status === "completed" ||
        (!approved &&
          (!response.result?.proposals ||
            !response.result.proposals.some(
              (p) => p.approval_status === "pending"
            )))
      ) {
        setActiveTask(null);
      }

      if (approved) {
        refreshCatalogSummary({ refresh: true });
      }
      refreshConversations();
      return true;
    } catch (err) {
      if (err?.isCancelled || err?.name === "AbortError") {
        return false;
      }
      console.error("[useAgentChat] Confirmation failed:", err);
      const isPollInterruptedAfterAccept =
        Boolean(acceptedConfirmOpId) &&
        (err?.isAuthError || err?.status === 401 || err?.isPollingTimeout || err?.isTimeout);
      const errMsg = isPollInterruptedAfterAccept
        ? "Session expired or status check was interrupted while applying your decision. Refresh conversation history before retrying so you do not duplicate changes."
        : err?.message || "Failed to confirm task.";
      setError(errMsg);
      setMessages((prev) => [
        ...prev,
        {
          role: "agent",
          content: isPollInterruptedAfterAccept ? errMsg : `Task confirmation failed: ${errMsg}`,
          isError: true,
          created_at: new Date().toISOString(),
          id: `confirm_err_${Date.now()}`,
          task_id: targetTaskId,
          retryDecision: isPollInterruptedAfterAccept
            ? null
            : {
                approved,
                proposalId: targetPropId,
                taskId: targetTaskId,
              },
          result: {
            task_type: isPollInterruptedAfterAccept
              ? "task_confirmation_pending"
              : "task_confirmation_failed",
            task_confirmation: {
              task_name: `${approved ? "Approve & Apply" : "Decline"}: ${
                activeProposal?.product_title || "Catalog Task"
              }`,
              task_id: targetTaskId || null,
              proposal_id: targetPropId || null,
              product_title: activeProposal?.product_title || "Catalog Task",
              requested_operation: approved
                ? "Apply approved changes to Shopify"
                : "Decline proposal",
              confirmation_status: isPollInterruptedAfterAccept
                ? "Verification pending"
                : "Confirmation failed",
              execution_status: isPollInterruptedAfterAccept
                ? "Verification pending"
                : "Execution failed",
              verification_status: isPollInterruptedAfterAccept
                ? "Pending refresh"
                : "Failed",
              timestamp: new Date().toISOString(),
              error: errMsg,
            },
          },
        },
      ]);
      return false;
    } finally {
      setIsLoading(false);
      setConfirmingProposalId(null);
      setExecutionStage(null);
    }
  }, [activeProposal, activeTask, refreshCatalogSummary, refreshConversations, abortActivePoll]);

  // Toggle rule
  const handleToggleRule = useCallback(
    async (ruleId, nextActive) => {
      try {
        const targetState = Boolean(nextActive);
        const updated = await toggleMerchantRule(ruleId, targetState);
        setRules((prev) =>
          prev.map((r) =>
            (r.rule_id || r.id || r._id) === ruleId
              ? { ...r, ...(updated || {}), is_active: targetState, active: targetState }
              : r
          )
        );
        await refreshRules();
        return true;
      } catch (err) {
        console.error("[useAgentChat] Toggle rule failed:", err);
        setError(err.message || "Failed to update rule status.");
        return false;
      }
    },
    [refreshRules]
  );

  const attachRestorationProposal = useCallback((proposal) => {
    if (!proposal || typeof proposal !== "object") return;
    const propId = proposal.proposal_id || proposal.id || proposal._id;
    const title = proposal.product_title || "this product";
    setActiveProposal(proposal);
    setActiveProposals((prev) => [proposal, ...prev]);
    setMessages((prev) => [
      ...prev,
      {
        role: "agent",
        content: `Prepared a restoration proposal for ${title}. Review the previous values below and click Approve to restore them on live Shopify. No Shopify changes have been made yet.`,
        created_at: new Date().toISOString(),
        id: `restore_prop_${propId || Date.now()}`,
        status: "awaiting_proposal_approval",
        result: {
          proposals: [proposal],
          requires_merchant_approval: true,
        },
      },
    ]);
  }, []);

  const clearError = useCallback(() => setError(null), []);

  // Delete an individual conversation
  const handleDeleteConversation = useCallback(
    async (convId) => {
      if (!convId) return false;
      setIsLoading(true);
      setError(null);
      try {
        await deleteConversation(convId);

        const getId = (c) => c?.conversation_id || c?.id || c?._id;
        let remaining = [];
        setConversations((prev) => {
          remaining = prev.filter((c) => getId(c) !== convId);
          return remaining;
        });

        // If the active conversation was deleted, clear stale state & navigate to another thread or empty state
        if (activeConvIdRef.current === convId) {
          if (typeof window !== "undefined") {
            try {
              window.sessionStorage.removeItem("productrank_active_conv");
            } catch {
              // ignore storage errors
            }
          }
          setActiveProposal(null);
          setActiveProposals([]);
          setActiveTask(null);

          const nextConv = remaining[0];
          const nextConvId = nextConv ? getId(nextConv) : null;
          if (nextConvId) {
            await selectConversation(nextConvId);
          } else {
            setConversationId(null);
            setMessages([INITIAL_WELCOME_MESSAGE]);
          }
        }

        await refreshConversations();
        return true;
      } catch (err) {
        console.error("[useAgentChat] Failed to delete conversation:", err);
        setError(err.message || "Failed to delete conversation.");
        throw err;
      } finally {
        setIsLoading(false);
      }
    },
    [refreshConversations, selectConversation]
  );

  // Delete all conversations for the current store
  const handleDeleteAllConversations = useCallback(async () => {
    setIsLoading(true);
    setError(null);
    try {
      const result = await deleteAllConversations();
      abortActivePoll();
      if (typeof window !== "undefined") {
        try {
          window.sessionStorage.removeItem("productrank_active_conv");
        } catch {
          // ignore storage errors
        }
      }
      setActiveProposal(null);
      setActiveProposals([]);
      setActiveTask(null);
      setConversations([]);
      setConversationId(null);
      setMessages([INITIAL_WELCOME_MESSAGE]);
      await refreshConversations();
      return result;
    } catch (err) {
      console.error("[useAgentChat] Failed to delete all conversations:", err);
      setError(err.message || "Failed to delete conversations.");
      throw err;
    } finally {
      setIsLoading(false);
    }
  }, [refreshConversations, abortActivePoll]);

  // Delete an individual message
  const handleDeleteMessage = useCallback(
    async (messageId, convId = null) => {
      const targetConvId = convId || activeConvIdRef.current;
      if (!messageId || !targetConvId) return;
      setIsLoading(true);
      setError(null);
      try {
        await deleteMessage(targetConvId, messageId);
        setMessages((prev) =>
          prev.filter((m) => (m.id || m._id) !== messageId)
        );
        return true;
      } catch (err) {
        console.error("[useAgentChat] Failed to delete message:", err);
        setError(err.message || "Failed to delete message.");
        throw err;
      } finally {
        setIsLoading(false);
      }
    },
    []
  );

  // Initial load: do not block Agent Chat & history on the slow catalog intelligence scan
  useEffect(() => {
    let isMounted = true;
    const initController = typeof AbortController !== "undefined" ? new AbortController() : null;

    async function init() {
      try {
        const tasks = [
          refreshConversations({ signal: initController?.signal }),
          refreshRules({ signal: initController?.signal }),
        ];
        if (typeof window !== "undefined") {
          try {
            const savedConvId = window.sessionStorage.getItem("productrank_active_conv");
            if (savedConvId) {
              tasks.push(selectConversation(savedConvId, { isStartupRestore: true }));
            }
          } catch {
            // ignore
          }
        }
        // Check cached intelligence only on startup so Agent Chat never triggers a full catalog scan automatically
        refreshCatalogSummary({ cacheOnly: true }).catch(() => null);
        await Promise.all(tasks);
      } catch (err) {
        console.warn("[useAgentChat] Init warning:", err);
      } finally {
        if (isMounted) setIsInitializing(false);
      }
    }

    init();
    return () => {
      isMounted = false;
      initController?.abort();
      if (selectAbortRef.current) {
        selectAbortRef.current.abort();
      }
      abortActivePoll();
    };
  }, [refreshConversations, refreshRules, refreshCatalogSummary, selectConversation, abortActivePoll]);

  return {
    conversationId,
    conversations,
    messages,
    hasMoreMessages,
    isLoadingOlder,
    activeTask,
    activeProposal,
    activeProposals,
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
    isInitializing,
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
    refreshConversations,
    refreshRules,
    refreshCatalogSummary,
  };
}
