# ProductRank AI Agent — Agent Chat Page

**Application:** ProductRank AI Agent  
**Shopify store:** `ayusplash.myshopify.com`  
**Route:** `/app/agent-chat`  
**Shopify Admin URL:** `https://admin.shopify.com/store/ayusplash/apps/productrank-ai-agent/app/agent-chat`  
**Documentation status:** Functional reference assembled from the ProductRank AI Agent project context and previously described workflows. The Shopify Admin page itself did not expose readable page content to the documentation process. Confirm labels, exact controls, and route names against the current running application before treating this as a definitive UI specification.

---

## 1. Purpose

The Agent Chat page is the conversational workspace for asking ProductRank AI Agent to inspect a Shopify catalog, analyze products, prepare SEO recommendations, and guide the user through approved catalog improvements.

The page combines:

- Natural-language requests.
- Product and catalog context resolution.
- Read-only analysis.
- SEO and content proposals.
- Generated-image workflows.
- Approval-gated Shopify mutations.
- Verification and status reporting.
- Conversation history and persisted workflow state.
- Audit history and eligible Undo/restoration actions.

The agent should interpret the user's request, identify the relevant product or catalog scope, select the appropriate supported workflow, and present the result in a clear conversational format. It must not treat a generated recommendation as authorization to change Shopify.

## 2. Main page areas

The exact visual arrangement can change with the current frontend implementation. Functionally, the Agent Chat workspace includes the following areas.

### 2.1 Conversation workspace

The conversation area displays the user's requests and the agent's responses.

Typical message content includes:

- User instructions.
- Clarifying questions when the target product or requested action is ambiguous.
- Analysis summaries.
- Product details.
- SEO audit findings.
- Proposed product improvements.
- Generated-image previews and related actions.
- Approval requests and approval status.
- Shopify mutation results.
- Verification results.
- Failure details and next steps.

Conversation history should be restored when the user revisits or reloads the page. Restored messages must retain the associated workflow and proposal metadata; a history reload must not silently discard approval, verification, restoration, or Undo state.

### 2.2 Message composer

The composer is where the user enters a natural-language request.

Examples of supported request intent include:

- Ask for details about a specific product.
- Audit product SEO or catalog readiness.
- Request SEO improvement recommendations.
- Ask for a product description or metadata improvement.
- Request image generation for a specific product.
- Ask to review a previous proposal or operation.
- Ask for the status of a generated image upload or verification.

The agent should preserve the user's intended target and requested action. If the product cannot be resolved confidently, it should ask for clarification rather than choosing an unrelated product.

### 2.3 Message actions and result cards

Agent responses may contain structured result cards instead of plain text alone. Depending on the workflow, cards can show:

- Product identity and Shopify reference.
- Analysis results.
- Proposed values.
- Before and After comparisons.
- Generated-image preview.
- Approval state.
- Apply or verification actions.
- Success, pending, failed, or manual-review status.
- Undo availability or unavailability.

Actions shown in a card must reflect the backend's persisted state. A button must not be shown merely because a message contains old or incomplete proposal data.

### 2.4 Conversation and workflow state

The page uses persisted conversation/workflow state to reconnect messages with their related proposals and operations.

Relevant state may include:

- Conversation and message identifiers.
- Product or collection identifiers.
- Proposal identifiers.
- Approval state.
- Lifecycle state.
- Verification state.
- Audit record references.
- Undo/restoration metadata.
- Generated-image identifiers and Shopify media references.

The frontend should render the current persisted state after initial load, refresh, and navigation back to the conversation.

## 3. Natural-language intent and workflow selection

The agent should translate a user request into a supported workflow before performing work.

### 3.1 Product identification

The agent may resolve a product using available Shopify catalog information such as:

- Exact product title.
- Product ID / Shopify GraphQL GID.
- Product handle.
- Unambiguous title or token match.

The selected product context should be retained through analysis, proposal generation, approval, mutation, verification, and any later Undo.

The system must not silently switch to another product when a match is ambiguous or missing.

### 3.2 Workflow categories

The Agent Chat workflow can route requests to supported operations such as:

| Workflow | Purpose | Shopify write? |
|---|---|---|
| Product details | Retrieve information about a specific product. | No |
| Catalog listing/search | Find products or inspect catalog records. | No |
| SEO audit | Analyze catalog/product SEO issues. | No |
| SEO recommendation | Prepare proposed improvements for review. | No, proposal only |
| Product optimization | Apply explicitly approved product changes. | Yes, after approval |
| Image generation | Generate a product image and store it for preview/download. | No Shopify write |
| Generated-image upload | Upload a selected generated image to its bound Shopify product. | Yes, after explicit approval |
| Upload verification | Read Shopify media state to verify an earlier upload. | No |
| Undo/restoration | Restore eligible fields from an audited operation. | Yes, with required authorization |

The agent should prefer a deterministic, exact-product workflow when a product title/ID/handle is clearly present. It should not route a product-details request to a generic SEO audit or optimization workflow.

## 4. Product details and catalog inspection

A product-details request should retrieve the matching product from the connected Shopify catalog and return the relevant available fields.

Possible product details include:

- Product title.
- Shopify product ID / GID.
- Handle.
- Product status and product type.
- Description.
- Tags.
- Images.
- Inventory information when available.
- SEO title.
- Meta description.

The response should identify the product clearly and distinguish unavailable data from empty values.

Catalog inspection and product detail retrieval are read-only. They must not mutate Shopify.

## 5. SEO audit workflow

The SEO audit workflow evaluates products and reports issues without changing Shopify.

It can inspect supported catalog fields such as:

- Product title.
- Product description.
- SEO title.
- Meta description.
- Tags.
- Image alt text.
- Other supported catalog completeness signals.

### Audit results

The result should summarize:

- Number of products analyzed.
- Issues found.
- Issue/severity distribution.
- Priority distribution.
- Products matching the user's requested scope.
- Recommended next steps.

An audit is a read-only operation. The UI should make it clear that recommendations are not yet applied.

## 6. SEO recommendation and optimization workflow

The agent can prepare proposed product improvements from a user's request or an audit result.

### 6.1 Proposal generation

Proposal generation should:

1. Resolve the target product(s).
2. Read the current Shopify values.
3. Generate proposed values for supported fields.
4. Persist the proposal and its product/store identity.
5. Present original and proposed values for review.
6. Wait for explicit user approval before applying any Shopify changes.

Possible product fields include:

- Title.
- Description (`descriptionHtml`).
- SEO title.
- Meta description.
- Tags.
- Supported image alt text.

Only fields included in the approved proposal should be changed.

### 6.2 Proposal review

The proposal card should make clear:

- Which product will be changed.
- Which fields are included.
- Current/original values.
- Proposed values.
- Whether the proposal is awaiting approval, approved, applied, verified, failed, or otherwise unresolved.
- What action is available next.

A recommendation must never be represented as a completed Shopify update.

### 6.3 Explicit approval and apply

The mutation workflow is approval-gated:

1. Generate and persist the proposal.
2. Display the proposed changes.
3. Obtain explicit user approval.
4. Validate the approval and proposal state on the backend.
5. Apply only the approved fields to the correct Shopify product.
6. Read the product back from Shopify.
7. Compare actual values with approved values.
8. Persist the final result and audit metadata.
9. Update the conversation card with the verified outcome.

A UI click alone is not sufficient authorization unless the backend validates the corresponding approval state.

## 7. Before & After comparison

For optimization workflows, the Agent Chat result should distinguish the following values:

| Value | Meaning |
|---|---|
| Before / Original | Value read from Shopify before the mutation. |
| Proposed | Value suggested by the agent and awaiting review/approval. |
| Verified / Actual | Value read back from Shopify after the mutation. |
| Failed / Unverified | Mutation or read-back did not confirm the intended value. |

The page should not show a proposal as the actual saved Shopify value.

A successful mutation request is not proof of persistence. The backend must perform read-back verification and the UI must render the resulting status.

## 8. Generated-image workflow

The Agent Chat page supports generated product-image workflows.

### 8.1 Generate and store

The generation flow can:

1. Resolve and retain the intended product identity.
2. Prepare an image-generation prompt.
3. Generate an image.
4. Store the generated image binary in the existing GridFS storage.
5. Persist image metadata and product/store binding.
6. Display an image preview.
7. Provide a download action.

Generation, GridFS storage, preview, and download do not themselves modify Shopify.

### 8.2 Product binding and identity

A generated image intended for a product must retain its original binding, including the available identity fields:

- `shopify_product_gid`
- `shopify_product_id`
- `product_id`
- `product_title`
- `product_handle`
- `shop_domain`

The upload workflow must use the stored binding. It must not guess a product, bind an image to an unrelated product, or silently change the target.

### 8.3 Upload to Shopify

Uploading a generated image to Shopify is a separate, externally visible mutation.

Requirements:

- Explicit user approval is mandatory.
- The image must be uploaded only to its originally bound product.
- The backend must validate the approval and product/store binding.
- The upload operation must be recorded in the existing audit history.
- A generated image must never be automatically uploaded or replace a Shopify product image.
- Generation or previewing an image must never be interpreted as approval to upload it.

### 8.4 Main-image ordering

If the workflow requests that the uploaded image become the product's main image, the system must verify the resulting Shopify media order.

A successful media upload does not prove that the image is in position `0`.

If media reordering fails or times out:

1. Preserve the fact that the image may already have uploaded.
2. Do not upload the same image again merely to retry ordering/verification.
3. Perform a read-only reconciliation against Shopify media state.
4. Mark the result verified only if the expected position is confirmed.
5. Otherwise retain a pending/manual-review state and explain what could not be confirmed.

### 8.5 Upload verification

The read-only verification operation checks the state of an existing upload.

Known endpoint:

`POST /api/v1/agent-chat/generated-images/{image_id}/verify`

Verification must not call Shopify media creation again. It must not require a new upload approval because it is read-only, but it must validate that the image and product binding are legitimate.

The UI may offer **Retry verification** when the upload exists but its final state is uncertain.

Possible user-facing statuses include:

- **Success — Verified in Shopify**
- **Verification pending**
- **Needs verification**
- **Manual review**
- **Failed**

The exact status should be driven by persisted backend state.

## 9. Undo and restoration

The Agent Chat page can display Undo for eligible product optimization operations.

### 9.1 Undo eligibility

Undo is available only when a valid original-value/audit record exists and the operation is eligible for restoration.

A verified proposal without a valid Undo reference should not be presented as safely undoable. The UI should explain that Undo is unavailable when required metadata is missing.

An operation that failed verification and has no `product_undo` record must not receive a fabricated Undo action.

### 9.2 Source of truth and storage

All Undo/restoration metadata must remain in the existing MongoDB `audit_history` collection.

- Product Undo audit records use `record_type: "product_undo"`.
- The proposal may reference the audit record through `undo_snapshot_id`.
- Conversation history serialization must preserve `undo_snapshot_id`, `restoration_status`, `verified`, and `is_restoration` when those fields exist.
- The UI serializer should be able to recover a missing proposal reference from the appropriate `audit_history` record where supported.

**Do not create or use an `undo_snapshots` collection.**

### 9.3 Safe Undo process

A safe restoration flow should:

1. Confirm that the proposal is eligible for Undo.
2. Locate its original audit record.
3. Read the current Shopify product.
4. Detect external changes/conflicts.
5. Restore only the fields changed by the original operation.
6. Enforce the applicable authorization/approval checks.
7. Read the product back from Shopify.
8. Verify the restored values.
9. Persist restoration status in `audit_history`.
10. Update the conversation card and history.

Undo must not restore unrelated fields or bypass approval safeguards.

### 9.4 Undo UI states

The proposal card should communicate states clearly:

| State | UI meaning |
|---|---|
| Available to Undo | A valid audit record exists and restoration is permitted. |
| Undone ✓ | Restoration has completed; do not offer the same Undo again. |
| Undo unavailable | Required original/audit metadata is missing or the operation is not eligible. |
| Restoration pending | Restoration has been requested but is not yet verified. |
| Restoration failed / conflict | Shopify state did not permit safe restoration or verification failed. |

When conversation history is reloaded, the same state must remain visible. It must not disappear because a serializer omitted restoration metadata.

## 10. Conversation history and state restoration

Conversation history is a core part of the Agent Chat workflow.

When loading prior messages:

- Load the conversation's persisted messages.
- Reconcile embedded proposal data with the proposal collection as appropriate.
- Preserve approval and lifecycle status.
- Preserve verification results.
- Preserve Undo and restoration metadata.
- Preserve generated-image identifiers and upload status.
- Enrich the message result before assigning the final serialized result to the response.

The history API/serializer must not overwrite a fully enriched message result with an earlier, incomplete copy.

The UI should render actions from the latest persisted proposal and audit state, not stale message snapshots.

## 11. Status and error communication

The page should distinguish success, pending, failure, and manual review. It should not collapse different backend errors into a generic network error when a meaningful backend response is available.

Recommended user-facing status meanings:

| Status | Meaning |
|---|---|
| Planning / Analyzing | The agent is processing the request. |
| Proposal ready | Recommendations are available for review. |
| Awaiting approval | No Shopify mutation should occur until approval. |
| Approved | User has authorized the proposal; execution may proceed after backend validation. |
| Executing | An approved operation is being applied. |
| Success — Verified | Shopify read-back confirms the intended result. |
| Verification pending | The final Shopify state has not yet been confirmed. |
| Needs verification | A read-only reconciliation is required. |
| Failed | The operation failed. |
| Manual review | The system cannot safely determine or complete the final state automatically. |
| Undone | Restoration completed and was verified. |
| Undo unavailable | Required restoration metadata or eligibility is absent. |

Errors should preserve useful backend details while avoiding exposure of secrets, access tokens, private keys, or internal credentials.

## 12. Backend/API reference

The following Agent Chat API endpoints and helpers are known from the project workflow. Confirm exact router prefixes and request/response schemas against the current source before using this table as an API contract.

### Generated images

| Method | Route | Purpose |
|---|---|---|
| `POST` | `/api/v1/agent-chat/generated-images/{image_id}/upload-to-shopify` | Upload an approved generated image to its bound Shopify product. |
| `POST` | `/api/v1/agent-chat/generated-images/{image_id}/verify` | Read-only verification of an existing Shopify image upload. |

### Collection SEO operations exposed through the Agent Chat API module

| Method | Route | Purpose |
|---|---|---|
| `POST` | `/collections/propose` | Prepare collection SEO proposals. |
| `POST` | `/collections/apply` | Apply explicitly approved collection changes and verify them. |
| `POST` | `/collections/undo/{audit_id}` | Restore eligible collection changes. |
| `GET` | `/collections/history` | Retrieve collection optimization history. |

These collection routes are documented here because they are part of the shared Agent Chat API module; the dedicated Collections page may also call them.

### Frontend API client

Known frontend helper names include:

- `verifyGeneratedImageUpload`
- `proposeCollectionSeo`
- `applyCollectionSeo`
- `undoCollectionSeo`
- `getCollectionSeoHistory`

Product proposal and conversation API helper names should be confirmed from the current `agentChat.js` implementation.

## 13. Security, store isolation, and data integrity

The Agent Chat page must preserve the existing ProductRank architecture.

- Use the existing Shopify authentication/session and API client.
- Do not create a second Shopify token store or duplicate Shopify connection.
- Keep every operation scoped to the correct connected shop.
- Intended live store: `ayusplash.myshopify.com`.
- Do not connect to or run live integration tests against Greenroot.
- Use mocked Shopify data for other stores unless the user explicitly authorizes a different live store.
- Preserve product GIDs, product IDs, handles, and shop domain through the workflow.
- Validate proposal ownership and store identity before mutation.
- Validate approval server-side.
- Keep Undo/restoration records in `audit_history`.
- Keep generated image binaries in the existing GridFS storage.
- Do not create an `undo_snapshots` collection.
- Read-only verification must never repeat the original Shopify mutation.
- Do not expose credentials or secrets in messages, logs, or frontend responses.

## 14. UI framework and interaction expectations

- Use Shopify Polaris components and official Polaris icons only.
- Preserve the established ProductRank page styling and working interactions.
- Use clear status labels and accessible action names.
- Make read-only actions visually distinct from Shopify mutations.
- Show explicit approval context before a write action.
- Disable or hide actions that are not valid for the current persisted state.
- Avoid duplicate or contradictory success/error banners.
- Provide loading, empty, error, retry, and manual-review states.
- Ensure conversation history remains understandable after a page reload.
- Do not rely on color alone to communicate status.

## 15. Testing and regression checklist

### Conversation and intent
- [ ] New user messages are submitted and rendered correctly.
- [ ] Conversation history reloads without losing messages.
- [ ] Exact product title/ID/handle requests resolve to the correct product.
- [ ] Ambiguous product requests do not select an unrelated product.
- [ ] Product-details intent routes to product details rather than generic audit.
- [ ] SEO audit and SEO recommendation workflows remain distinct.

### Product SEO and approval
- [ ] Audit is read-only.
- [ ] Proposal generation is read-only.
- [ ] Original and proposed values are shown separately.
- [ ] No mutation occurs before explicit approval.
- [ ] Backend validates approval and store/resource identity.
- [ ] Only approved fields are changed.
- [ ] Shopify read-back verification determines the final status.
- [ ] Failures and mismatches remain visible.

### Generated images
- [ ] Generation stores binaries in existing GridFS.
- [ ] Preview and download work without Shopify approval.
- [ ] Image remains bound to its original product and store.
- [ ] Upload requires explicit approval.
- [ ] Upload does not target an unrelated product.
- [ ] Main-image ordering is verified separately from media upload.
- [ ] Retry verification does not upload/create another Shopify image.
- [ ] Backend error details are not replaced by a misleading generic proxy error.
- [ ] Pending/manual-review state is retained when Shopify state cannot be confirmed.

### Undo and history
- [ ] Verified proposals retain a valid `product_undo` audit reference.
- [ ] Failed verification without an Undo record does not show an available Undo button.
- [ ] Conversation reload preserves `undo_snapshot_id`.
- [ ] Conversation reload preserves `restoration_status`, `verified`, and `is_restoration`.
- [ ] Missing references are reconciled from `audit_history` where supported.
- [ ] Undo restores only the original changed fields.
- [ ] External conflicts are detected.
- [ ] Restoration is read-back verified.
- [ ] Already-undone proposals cannot be undone again.
- [ ] No `undo_snapshots` collection is created or used.

### Quality and safety
- [ ] Backend Python compilation passes.
- [ ] Relevant backend regression tests pass.
- [ ] Frontend lint passes.
- [ ] Frontend production build passes.
- [ ] Automated tests use mocked Shopify responses.
- [ ] No unintended live Shopify mutations occur during tests.
- [ ] Existing Shopify auth, catalog, collection, SEO, and image workflows remain functional.

## 16. Known implementation references

These are known project modules associated with Agent Chat and its workflows. Verify exact current paths before editing:

- `app/python-backend/app/api/v1/agent_chat_routes.py` — Agent Chat API routes, generated-image upload/verification, and collection SEO routes.
- `app/python-backend/app/services/workflow_state.py` — Conversation message loading and persisted workflow-state serialization.
- `app/python-backend/app/services/verifier.py` — Proposal read-back verification.
- `app/python-backend/app/services/executor.py` — Approved operation execution and fallback verification.
- `app/python-backend/app/services/shopify_upload.py` — Generated-image Shopify upload and media-position verification.
- `app` frontend `agentChat.js` — Agent Chat API client helpers (confirm exact path).
- `ProposalCard.jsx` — Product proposal and Undo status UI (confirm exact path).
- `proposalFormatters.js` — Proposal status/formatting helpers (confirm exact path).
- `MessageItem.jsx` — Conversation message and generated-image status/actions (confirm exact path).

> This document is a functional reference, not proof that every listed feature is currently enabled in the deployed app. Before changing implementation, inspect the current source and running UI, preserve existing working behavior, create timestamped backups, and test the smallest relevant workflow.
