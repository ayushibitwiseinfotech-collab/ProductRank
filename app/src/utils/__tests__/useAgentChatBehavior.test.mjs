import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const ROOT = process.cwd();

test("useAgentChat.js and AgentChatWorkspace.jsx declare all React hooks unconditionally before callbacks/effects", () => {
  const hookSrc = fs.readFileSync(path.join(ROOT, "app", "src", "hooks", "useAgentChat.js"), "utf8");
  const wsSrc = fs.readFileSync(path.join(ROOT, "app", "src", "components", "chat", "AgentChatWorkspace.jsx"), "utf8");

  assert.match(hookSrc, /\/\* @refresh reset \*\//);

  // Extract body of useAgentChat()
  const hookStart = hookSrc.indexOf("export function useAgentChat()");
  assert.ok(hookStart !== -1);
  const hookBody = hookSrc.slice(hookStart);

  // No useState/useRef calls inside if/for/while blocks inside useAgentChat
  assert.doesNotMatch(hookBody, /if\s*\([^)]*\)\s*\{[^}]*\buse(State|Ref|Effect|Callback|Memo)\s*\(/);
  assert.doesNotMatch(wsSrc, /if\s*\([^)]*\)\s*\{[^}]*\buse(State|Ref|Effect|Callback|Memo)\s*\(/);
});

test("useAgentChat.js handles polling abort, 401 stop, and preserves mutation status on poll interruption", () => {
  const hookSrc = fs.readFileSync(path.join(ROOT, "app", "src", "hooks", "useAgentChat.js"), "utf8");
  const agentChatApiSrc = fs.readFileSync(path.join(ROOT, "app", "src", "api", "agentChat.js"), "utf8");

  assert.match(agentChatApiSrc, /getOperationStatus\(operationId,\s*\{\s*signal\s*\}/);
  assert.match(hookSrc, /abortableSleep/);
  assert.match(hookSrc, /activePollAbortRef/);
  assert.match(hookSrc, /abortActivePoll\(\)/);
  assert.match(hookSrc, /err\?\.status === 401 \|\| err\?\.isAuthError/);
  assert.match(hookSrc, /task_confirmation_pending/);
  assert.match(hookSrc, /Verification pending/);
});

test("useAgentChat.js and DashboardPanels.jsx separate rulesError and summaryError from genuine empty state", () => {
  const hookSrc = fs.readFileSync(path.join(ROOT, "app", "src", "hooks", "useAgentChat.js"), "utf8");
  const panelsSrc = fs.readFileSync(path.join(ROOT, "app", "src", "components", "chat", "DashboardPanels.jsx"), "utf8");

  assert.match(hookSrc, /const \[rulesError, setRulesError\] = useState\(null\)/);
  assert.match(hookSrc, /const \[isRulesLoading, setIsRulesLoading\] = useState\(false\)/);
  assert.match(hookSrc, /setRulesError\(err\?\.message/);
  assert.match(panelsSrc, /rulesError && rules\.length === 0 \? "—" : list\.length/);
  assert.match(panelsSrc, /rulesError && \(/);
  assert.match(panelsSrc, /summaryError && \(/);
});

test("app.billing.jsx Which plan is right for me renders 4 Polaris identity cards without custom CSS", () => {
  const billingSrc = fs.readFileSync(path.join(ROOT, "app", "routes", "app.billing.jsx"), "utf8");

  for (const text of [
    "Which plan is right for me?",
    "Explore",
    "New stores and basic catalog analysis.",
    "Grow",
    "Stores beginning product optimization.",
    "Optimize",
    "Stores managing larger catalogs and frequent optimization.",
    "Scale",
    "Stores requiring advanced catalog management.",
  ]) {
    assert.ok(billingSrc.includes(text), `Missing Billing identity card content: ${text}`);
  }
  assert.doesNotMatch(billingSrc, /style=\{\{/);
  assert.doesNotMatch(billingSrc, /#[0-9a-fA-F]{6}\b/);
  assert.doesNotMatch(billingSrc, /lucide-react|tailwindcss/i);
});
