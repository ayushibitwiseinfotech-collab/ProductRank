import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const ROOT = process.cwd();

test("UniversalAIProviderModal uses Polaris components/icons only and includes all 5 tabs", () => {
  const modalPath = path.join(ROOT, "app", "src", "components", "ai", "UniversalAIProviderModal.jsx");
  const src = fs.readFileSync(modalPath, "utf8");

  assert.match(src, /from "@shopify\/polaris"/);
  assert.match(src, /from "@shopify\/polaris-icons"/);
  assert.match(src, /Universal AI Provider Manager/);

  for (const tabLabel of ["Overview", "Token Usage", "Cost Analytics", "API Health", "Settings"]) {
    assert.ok(src.includes(`content: "${tabLabel}"`), `Missing tab: ${tabLabel}`);
  }

  // Strict Polaris-only checks: no inline styles, no hex colors, no custom SVG/chart libs
  assert.doesNotMatch(src, /style=\{\{/);
  assert.doesNotMatch(src, /#[0-9a-fA-F]{6}\b/);
  assert.doesNotMatch(src, /<svg\b/i);
  assert.doesNotMatch(src, /lucide-react|recharts|chart\.js|tailwindcss/i);

  // Explicit empty/unavailable messaging
  assert.ok(src.includes("Balance information is not available from this provider."));
  assert.ok(src.includes("Model information unavailable."));
});

test("Configure AI Provider entry points enforce PRO verification and no separate AI dashboard route exists", () => {
  const billingSrc = fs.readFileSync(path.join(ROOT, "app", "routes", "app.billing.jsx"), "utf8");
  const panelsSrc = fs.readFileSync(path.join(ROOT, "app", "src", "components", "chat", "DashboardPanels.jsx"), "utf8");
  const appLayoutSrc = fs.readFileSync(path.join(ROOT, "app", "routes", "app.jsx"), "utf8");

  assert.match(billingSrc, /Configure AI Provider/);
  assert.match(billingSrc, /getAiManagerEligibility/);
  assert.match(billingSrc, /UniversalAIProviderModal/);

  assert.match(panelsSrc, /Configure AI Provider/);
  assert.match(panelsSrc, /getAiManagerEligibility/);
  assert.match(panelsSrc, /UniversalAIProviderModal/);

  // No new sidebar navigation item added
  assert.doesNotMatch(appLayoutSrc, /ai-provider|ai-manager|ai-dashboard/i);
});
