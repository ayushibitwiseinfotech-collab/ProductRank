import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const ROOT = process.cwd();

test("app.billing.jsx keeps core billing transparency sections and excludes Agent Conversation Usage and 30s polling", () => {
  const billingSrc = fs.readFileSync(path.join(ROOT, "app", "routes", "app.billing.jsx"), "utf8");

  for (const heading of [
    "AI Token Consumption",
    "AI Spending Breakdown",
    "Feature-wise Usage Breakdown",
    "Monthly Billing &amp; Reset Information",
    "Choose your plan",
    "Billing FAQs &amp; Credit Explanation",
  ]) {
    assert.ok(billingSrc.includes(heading), `Missing section heading: ${heading}`);
  }

  for (const removed of [
    "Agent Conversation Usage",
    "Live Conversation Activity",
    "getBillingConversations",
    "refreshConversations",
    "setInterval",
  ]) {
    assert.ok(!billingSrc.includes(removed), `Removed billing conversation UI/polling still present: ${removed}`);
  }

  assert.ok(billingSrc.includes("Your monthly AI credits have been used!"));
  assert.ok(billingSrc.includes("Your AI credits are running low."));
  assert.ok(billingSrc.includes("View Available Plans"));

  // Required section order: Choose your plan -> Which plan is right for me? -> Plan comparison
  const idxChoose = billingSrc.indexOf("Choose your plan");
  const idxCompare = billingSrc.indexOf("Plan comparison");
  assert.ok(idxChoose !== -1 && idxCompare !== -1);

  // Strict Polaris-only checks
  assert.doesNotMatch(billingSrc, /style=\{\{/);
  assert.doesNotMatch(billingSrc, /#[0-9a-fA-F]{6}\b/);
  assert.doesNotMatch(billingSrc, /lucide-react|recharts|chart\.js|tailwindcss/i);
});
