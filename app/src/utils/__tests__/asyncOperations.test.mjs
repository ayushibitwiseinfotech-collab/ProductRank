import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const ROOT = process.cwd();

test("agentChat.js and useAgentChat.js support async_mode, client_request_id idempotency, and operation polling", () => {
  const apiSrc = fs.readFileSync(path.join(ROOT, "app", "src", "api", "agentChat.js"), "utf8");
  const hookSrc = fs.readFileSync(path.join(ROOT, "app", "src", "hooks", "useAgentChat.js"), "utf8");

  assert.match(apiSrc, /async_mode/);
  assert.match(apiSrc, /client_request_id/);
  assert.match(apiSrc, /getOperationStatus/);
  assert.match(apiSrc, /getConversationOperations/);

  assert.match(hookSrc, /pollOperationUntilDone/);
  assert.match(hookSrc, /isRecoverableTimeoutOrProxyError/);
  assert.match(hookSrc, /getConversationOperations/);
  assert.match(hookSrc, /async_mode:\s*true/);
});
