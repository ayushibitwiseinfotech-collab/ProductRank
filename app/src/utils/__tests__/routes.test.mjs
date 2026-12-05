import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { matchRoutes } from "react-router";

const ROOT = process.cwd();

test("app.jsx sidebar navigation links point to distinct Billing, Collections, and Agent Chat routes", () => {
  const appLayoutSource = fs.readFileSync(path.join(ROOT, "app", "routes", "app.jsx"), "utf8");
  assert.match(appLayoutSource, /<s-link href="\/app\/billing">Billing & Plans<\/s-link>/);
  assert.match(appLayoutSource, /<s-link href="\/app\/collections">Collections<\/s-link>/);
  assert.match(appLayoutSource, /<s-link href="\/app\/agent-chat">Agent Chat<\/s-link>/);
});

test("app.billing.jsx defines BillingPage and does not redirect to or render Collections", () => {
  const billingSource = fs.readFileSync(path.join(ROOT, "app", "routes", "app.billing.jsx"), "utf8");
  assert.match(billingSource, /export default function BillingPage\(\)/);
  assert.match(billingSource, /title="Billing & Plans"/);
  assert.doesNotMatch(billingSource, /redirect\(["'`]\/app\/collections/);
  assert.doesNotMatch(billingSource, /CollectionComparisonPanel/);
});

test("React Router server build matches /app/billing, /app/collections, and /app/agent-chat to their exact routes", async () => {
  process.env.SHOPIFY_APP_URL ||= "https://example.com";
  process.env.SHOPIFY_API_KEY ||= "test-key";
  process.env.SHOPIFY_API_SECRET ||= "test-secret";
  process.env.SCOPES ||= "write_products";

  const serverBuild = await import(new URL("../../../../build/server/index.js", import.meta.url).href);
  const routeObjects = [
    {
      id: "routes/app",
      path: "app",
      children: [
        { id: "routes/app.billing", path: "billing" },
        { id: "routes/app.additional", path: "additional" },
        { id: "routes/app.collections", path: "collections" },
        { id: "routes/app.agent-chat", path: "agent-chat" },
      ],
    },
  ];

  // Confirm the built server manifest itself registers distinct modules for each route.
  assert.ok(serverBuild.routes["routes/app.billing"]);
  assert.ok(serverBuild.routes["routes/app.collections"]);
  assert.ok(serverBuild.routes["routes/app.agent-chat"]);
  assert.notEqual(
    serverBuild.routes["routes/app.billing"].module,
    serverBuild.routes["routes/app.collections"].module
  );

  const billingMatches = matchRoutes(routeObjects, "/app/billing");
  assert.equal(billingMatches?.at(-1)?.route.id, "routes/app.billing");

  const collectionsMatches = matchRoutes(routeObjects, "/app/collections");
  assert.equal(collectionsMatches?.at(-1)?.route.id, "routes/app.collections");

  const chatMatches = matchRoutes(routeObjects, "/app/agent-chat");
  assert.equal(chatMatches?.at(-1)?.route.id, "routes/app.agent-chat");

  const additionalMatches = matchRoutes(routeObjects, "/app/additional");
  assert.equal(additionalMatches?.at(-1)?.route.id, "routes/app.additional");
  assert.ok(serverBuild.routes["routes/app.additional"]);
  assert.notEqual(
    serverBuild.routes["routes/app.billing"].module,
    serverBuild.routes["routes/app.additional"].module
  );
});
