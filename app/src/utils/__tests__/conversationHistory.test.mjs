import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const ROOT = process.cwd();

test("useAgentChat handles diagnostic history errors, cancellation, pagination, and non-blocking catalog summary", () => {
  const hookSource = fs.readFileSync(path.join(ROOT, "app", "src", "hooks", "useAgentChat.js"), "utf8");
  assert.match(hookSource, /getConversationMessagesPage/);
  assert.match(hookSource, /AbortController/);
  assert.match(hookSource, /selectSeqRef/);
  assert.match(hookSource, /status === 401/);
  assert.match(hookSource, /status === 403/);
  assert.match(hookSource, /status === 404/);
  assert.match(hookSource, /status === 429/);
  assert.match(hookSource, /err\?\.isTimeout/);
  assert.match(hookSource, /loadOlderMessages/);
  assert.match(hookSource, /retryLoadConversation/);
  // Catalog summary runs cache-only on startup and is not awaited in Promise.all(tasks)
  assert.match(hookSource, /refreshCatalogSummary\(\{\s*cacheOnly:\s*true/);
});

test("AgentChatWorkspace, MessageList, and MessageItem wire Retry, pagination, and on-demand audit details", () => {
  const workspaceSource = fs.readFileSync(
    path.join(ROOT, "app", "src", "components", "chat", "AgentChatWorkspace.jsx"),
    "utf8"
  );
  assert.match(workspaceSource, /content:\s*"Retry"/);
  assert.match(workspaceSource, /onAction:\s*retryLoadConversation/);
  assert.match(workspaceSource, /lazy\(\(\)\s*=>/);
  assert.match(workspaceSource, /onLoadOlderMessages=\{loadOlderMessages\}/);

  const listSource = fs.readFileSync(
    path.join(ROOT, "app", "src", "components", "chat", "MessageList.jsx"),
    "utf8"
  );
  assert.match(listSource, /Load older messages/);
  assert.match(listSource, /hasMoreMessages/);

  const itemSource = fs.readFileSync(
    path.join(ROOT, "app", "src", "components", "chat", "MessageItem.jsx"),
    "utf8"
  );
  assert.match(itemSource, /getMessageAuditDetails/);
  assert.match(itemSource, /View Detailed Results/);
  assert.match(itemSource, /Load more results/);
  assert.match(itemSource, /Task Confirmation/);
  assert.match(itemSource, /Retry Confirmation/);
  assert.match(itemSource, /confirmingProposalId/);
});

test("useAgentChat scopes confirmation attempts uniquely, tracks executionStage, and ignores stale running ops", () => {
  const hookSource = fs.readFileSync(path.join(ROOT, "app", "src", "hooks", "useAgentChat.js"), "utf8");
  assert.match(hookSource, /executionStage/);
  assert.match(hookSource, /confirmingProposalId/);
  assert.match(hookSource, /attemptSuffix/);
  assert.match(hookSource, /task_confirmation_failed/);
  assert.match(hookSource, /ageMs < 180000/);
});

test("app.billing.jsx fetches billing sync and transparency concurrently without 30s conversation polling", () => {
  const billingSource = fs.readFileSync(path.join(ROOT, "app", "routes", "app.billing.jsx"), "utf8");
  assert.match(billingSource, /Promise\.allSettled\(\[\s*syncBillingWithBackend/);
  assert.doesNotMatch(billingSource, /conversationsInFlightRef/);
});
