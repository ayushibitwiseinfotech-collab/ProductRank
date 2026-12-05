# ProductRank AI Agent — Collections Page

**Application:** ProductRank AI Agent  
**Shopify store:** `ayusplash.myshopify.com`  
**Route:** `/app/collections`  
**Shopify Admin URL:** `https://admin.shopify.com/store/ayusplash/apps/productrank-ai-agent/app/collections`  
**Documentation status:** Feature and workflow reference based on the Collections page behavior and implementation details recorded for this project. Confirm any environment-specific controls against the running app before treating this document as a release checklist.

---

## 1. Purpose

The Collections page provides a workspace for reviewing Shopify collections, understanding their SEO readiness, selecting a collection, reviewing its products, and preparing collection-level and product-level SEO improvements.

It keeps two optimization scopes separate:

- **Collection SEO:** Changes fields belonging to the Shopify collection itself.
- **Product SEO:** Changes fields belonging to products contained in the selected collection.

The page is designed to support proposal review, explicit approval, Shopify mutation, read-back verification, optimization history, and safe Undo. It uses Shopify Polaris UI components and follows the existing ProductRank AI Agent architecture.

## 2. Collections overview

The page provides a collection overview and summary metrics.

### Summary metrics

The overview includes these collection-level counts:

| Metric | Meaning |
|---|---|
| Total collections | Number of collections returned for the connected Shopify store. |
| Active (with products) | Active collections that contain products. |
| Automated collections | Collections managed by Shopify automated rules. |
| Manual collections | Collections managed manually. |
| Missing SEO info | Collections that are missing one or more supported SEO fields. |

The counts are based on the collection data loaded for the current store. They should not be interpreted as product counts.

### Collection list

The collection list is intended to make it easy to scan and locate collections. Supported information includes:

| Field | Description |
|---|---|
| Collection image | Collection image/thumbnail when available. |
| Name | Shopify collection title. |
| Type | Manual or automated collection type. |
| Product count | Number of products in the collection. |
| Status | Shopify collection status where available. |
| SEO title | Current search-engine title. |
| Meta description | Current search-engine description. |
| SEO status | Indicates whether the collection has missing SEO information or is ready. |
| Updated date | Last-updated information when available. |
| Actions | Opens or selects the collection for inspection and optimization. |

If Shopify does not provide a value (for example, an image or SEO field), the UI should display an appropriate empty state rather than inventing a value.

## 3. Search, filters, sorting, and navigation

### Search

The collection search field supports finding collections by collection name and/or handle.

### Filters

The page provides filtering controls for:

- **Collection type:** All types, manual, or automated.
- **Status:** All statuses and the available Shopify collection statuses.
- **SEO status:** All SEO states and the available readiness/missing-information states.

Filters should combine with the search query so users can narrow the collection list.

### Sorting

The collection list supports sorting so users can organize results by available collection attributes. The exact options shown can depend on the current implementation and returned data.

### Pagination

The collection list supports pagination so that larger catalogs can be navigated without requiring every collection to be displayed at once. Page changes should preserve the active search/filter/sort context where supported.

### Loading, empty, and error states

The page should clearly distinguish:

- Initial loading and refresh states.
- A successful response containing no collections.
- A search/filter combination with no matching collections.
- A request or backend error, with a useful error message and retry path where available.

## 4. Selecting and inspecting a collection

Selecting a collection opens its details/optimization workspace.

Collection details can include:

- Collection title.
- Shopify collection ID and handle.
- Collection type (manual or automated).
- Collection status.
- Collection image, when present.
- Product count.
- Products belonging to the collection.
- Current collection description and SEO values.
- Collection optimization proposals and history.

The selected collection's products are loaded for the separate product optimization workflow. Products shared by multiple selected collections should be deduplicated for a batch operation and retain their collection-membership context (`collectionIds`) so a shared product is not processed repeatedly.

A collection with zero products can still be reviewed and optimized at the collection SEO level.

## 5. Collection SEO optimization

Collection SEO is a separate workflow from product SEO. It prepares proposed changes for the selected collection and does not update Shopify merely because a proposal has been generated.

### Supported collection fields

The collection optimization workflow supports proposals for:

- **Title**
- **Description** (`descriptionHtml`)
- **SEO title** (`seo.title`)
- **Meta description** (`seo.description`)
- **Handle**

Optional user instructions can be supplied to guide the proposal.

### Collection proposal lifecycle

The collection workflow follows an approval-first sequence:

1. Select a collection.
2. Request collection SEO proposals.
3. Review the proposed field values.
4. Select the proposals intended for approval.
5. Explicitly approve the selected changes.
6. Apply the approved changes to Shopify.
7. Read the collection back from Shopify.
8. Compare the saved values with the approved proposal.
9. Mark the result as verified, failed, or requiring verification.
10. Retain the operation in optimization history.

Generating or selecting a proposal is not the same as approving it. Approval must be explicit before a Shopify mutation.

### Collection optimization summary

The collection proposal workspace can summarize the lifecycle using counts such as:

| Status | Meaning |
|---|---|
| Proposed | Proposal has been generated but is not approved. |
| Selected | Proposal has been selected for the approval step. |
| Approved | User has approved the proposal; it is eligible for the apply step. |
| Saved & verified | Shopify was updated and read-back verification confirmed the saved values. |
| Failed | The mutation or verification did not complete successfully. |

The summary should not count a proposal as saved and verified merely because an update request was sent.

## 6. Product SEO optimization within a collection

Product optimization is available in the selected collection workspace, but it remains independent of collection-level SEO.

### Product fields and content areas

The product optimization workspace can review/propose improvements for supported product content such as:

- Product title.
- Product description (`descriptionHtml`).
- Product SEO title.
- Product meta description.
- Tags.
- Image alt text for the supported product image/featured image.

The actual fields proposed depend on the selected workflow and the product data available from Shopify.

### Product analysis summary

The product summary can report:

| Metric | Meaning |
|---|---|
| Analyzed | Number of products inspected. |
| With changes | Number of products for which proposed changes exist. |
| Updated & verified | Number of products whose approved changes were saved and verified. |
| Unchanged | Number of products for which no change is required. |

Products without a required improvement should remain unchanged. Product proposals must not be confused with collection proposals.

### Shared products

If the same product appears in more than one selected collection, it should be processed once in a batch operation. The UI/data model should retain the relevant collection memberships so the user can understand why that product appeared in the selection.

## 7. Before & After comparison

The comparison workspace is used to review proposed changes and confirm the actual values saved in Shopify.

### Comparison states

For each supported field, the workflow distinguishes:

- **Before / Original:** Value read from Shopify before the mutation.
- **Proposed:** Value generated for user review.
- **Verified / Saved:** Value read back from Shopify after the mutation.
- **Failed / Unverified:** A mutation or verification did not complete successfully.

Original values must be captured before a mutation. A proposal must not be presented as a verified Shopify value.

### Comparison controls

The comparison panel supports the following review controls where applicable:

- **All:** Show all compared records.
- **Changed:** Show records with a difference between original and proposed/saved values.
- **Unchanged:** Show records with no effective change.
- **Failed:** Show records whose mutation or verification failed.
- **Expand all / Collapse all:** Expand or collapse comparison details.
- Field-level comparison, including tag differences where applicable.
- Optimization Summary.
- History view.

Collection-level and product-level comparisons remain separate so that collection fields are not mistaken for product fields.

### Verification outcomes

- A successful read-back match is marked as saved and verified.
- A mismatch is marked as requiring verification (for example, `verification_required`) and must not be represented as a verified success.
- A Shopify mutation error is marked failed; original values must be retained.
- A successful request alone is not sufficient proof that Shopify persisted the intended values.

## 8. Approval and Shopify mutation safeguards

The page follows an explicit approval model.

- Proposal generation is not approval.
- Selecting a proposal is not approval.
- Only explicitly approved proposals may proceed to a Shopify write operation.
- The backend must validate the approval state before mutation.
- The UI must show the distinction between Proposed, Selected, Approved, Saved & verified, and Failed.
- Product and collection mutations must remain scoped to the correct Shopify store and resource.
- A failed or uncertain operation must not be silently shown as successful.
- Retrying a read-only verification must not repeat the Shopify mutation.

Any future image upload/replacement action must also retain the existing explicit user-approval requirement. Generating, storing, previewing, or downloading an image does not itself authorize uploading it to Shopify.

## 9. Optimization history and audit trail

The page provides an Optimization History/History view for reviewing previous collection optimization activity.

History is intended to retain:

- Collection/resource identity.
- Store identity.
- Original values.
- Proposed values.
- Fields changed.
- Approval and mutation state.
- Verification result.
- Timestamps and operation metadata.
- Restoration/Undo metadata where applicable.

Collection SEO audit records are stored in the existing MongoDB `audit_history` collection using `record_type: "collection_optimization"`.

History should distinguish an attempted operation from a completed, verified operation. Failed and partially verified operations should remain visible for diagnosis rather than being discarded.

## 10. Undo and restoration

Undo is available only when the system has sufficient original-value and audit metadata to safely restore a previously applied change.

### Storage rule

All Undo and restoration records/metadata must remain in the existing MongoDB `audit_history` collection.

- Product Undo records use `record_type: "product_undo"`.
- Collection optimization history uses `record_type: "collection_optimization"` and its associated restoration metadata.
- Do **not** create or use an `undo_snapshots` collection.
- Do not duplicate generated image binaries; existing generated-image binaries remain in GridFS.

### Safe Undo behavior

A safe Undo operation should:

1. Locate the corresponding audit record.
2. Confirm that the operation is eligible for Undo.
3. Read the current Shopify resource values.
4. Compare current values with the values originally written by the optimization.
5. Detect external edits/conflicts.
6. Restore only the fields changed by the original operation.
7. Require the applicable explicit authorization/approval safeguards.
8. Read the resource back from Shopify.
9. Verify the restored values.
10. Record the restoration result in `audit_history`.

Undo must not overwrite unrelated fields or bypass approval safeguards. If the original snapshot/audit metadata is missing, the UI should clearly explain that Undo is unavailable; it must not fabricate a restoration record.

An already-restored operation should display an appropriate **Undone** state and must not offer a second restoration.

## 11. Backend/API workflow reference

The collection SEO routes added to the backend are:

| Method | Route | Purpose |
|---|---|---|
| `POST` | `/collections/propose` | Generate collection SEO proposals. |
| `POST` | `/collections/apply` | Apply explicitly approved collection SEO changes and verify the result. |
| `POST` | `/collections/undo/{audit_id}` | Restore eligible collection changes using the audit record. |
| `GET` | `/collections/history` | Retrieve collection optimization history. |

These routes are part of the existing Agent Chat API routing module. The frontend API client exposes corresponding collection SEO helpers:

- `proposeCollectionSeo`
- `applyCollectionSeo`
- `undoCollectionSeo`
- `getCollectionSeoHistory`

The generated-image upload workflow and product SEO endpoints are separate from these collection routes.

## 12. Data integrity and store isolation

The Collections page must preserve the existing Shopify app architecture:

- Use the existing Shopify authentication/session and API client.
- Do not create a second Shopify token store or a separate Shopify connection.
- Keep each operation scoped to the connected shop; do not mix data between stores.
- Preserve Shopify collection and product IDs/GIDs and handles.
- Use the existing MongoDB repositories and `audit_history` collection.
- Keep generated image binaries in the existing GridFS storage.
- Do not create a parallel Undo collection.
- Do not perform live Shopify writes during tests; use mocked Shopify data for automated tests.
- The intended live store for this project is `ayusplash.myshopify.com`. Do not connect to or run live integration tests against another store unless the user explicitly authorizes it.

## 13. UI and accessibility expectations

- Use Shopify Polaris components, patterns, and official Polaris icons only.
- Keep labels and status wording clear and consistent.
- Make destructive or externally visible actions distinct from read-only review actions.
- Provide loading, empty, error, and success feedback.
- Keep the page usable at different viewport sizes.
- Do not rely on color alone to communicate a proposal or verification state.
- Preserve keyboard-accessible controls and meaningful accessible labels.

## 14. Known workflow status vocabulary

The implementation may use more detailed internal states, but the user-facing workflow should communicate these meanings consistently:

| User-facing state | Meaning |
|---|---|
| Proposed | Generated; not yet approved. |
| Selected | Chosen for the approval step. |
| Approved | Explicitly authorized for the write step. |
| Saved & verified | Shopify read-back confirmed the saved values. |
| Verification pending / required | The final Shopify state has not yet been confirmed. |
| Failed | The write or verification failed. |
| Available to Undo | A valid restoration record exists and the operation is eligible. |
| Undone | Restoration completed; do not offer the same Undo again. |
| Undo unavailable | Required original/audit metadata is absent or the operation is not eligible. |

Internal lifecycle fields may include `approval_status`, `lifecycle_status`, `status`, `verification_status`, `restoration_status`, and `undo_snapshot_id`. These fields must be serialized consistently when conversation history is reloaded so the UI does not lose the Undo state.

## 15. Testing and release checklist

### Collection listing and navigation
- [ ] Collections load for the intended Shopify store.
- [ ] Summary metrics match the returned collection data.
- [ ] Search works by collection name/handle.
- [ ] Type, status, and SEO filters work together.
- [ ] Sorting and pagination work.
- [ ] Loading, empty, no-results, and error states are clear.
- [ ] Selecting a collection loads the correct details and products.
- [ ] A zero-product collection can still use collection SEO.

### Collection SEO
- [ ] Proposals are generated without mutating Shopify.
- [ ] Title, description, SEO title, meta description, and handle are compared correctly.
- [ ] Selected and approved states are distinct.
- [ ] Unapproved proposals cannot be applied.
- [ ] Successful updates are read back from Shopify.
- [ ] Mismatches and mutation failures remain visible.
- [ ] History is persisted and can be reloaded.

### Product SEO
- [ ] Product optimization remains separate from collection SEO.
- [ ] Shared products are deduplicated in batch operations.
- [ ] Original values are captured before mutation.
- [ ] Product changes are verified by Shopify read-back.
- [ ] Unchanged products remain unchanged.

### Comparison, history, and Undo
- [ ] Before, Proposed, and Verified values are not conflated.
- [ ] All/Changed/Unchanged/Failed filters work.
- [ ] History survives a page reload.
- [ ] Undo metadata survives conversation-history reload.
- [ ] Undo is offered only when a valid audit record exists.
- [ ] Undo restores only changed fields and detects external conflicts.
- [ ] Restoration is read-back verified.
- [ ] An already-undone operation cannot be undone again.
- [ ] No `undo_snapshots` collection is created or used.

### Safety and regression
- [ ] All Shopify writes require explicit approval.
- [ ] Read-only verification never repeats an upload or mutation.
- [ ] Store isolation is tested.
- [ ] Automated tests use mocks rather than unintended live Shopify writes.
- [ ] Python tests, frontend lint, and production build pass.

---

## 16. Implementation references

Known frontend/backend files associated with the Collections page and collection SEO workflow:

- `app/routes/app.collections.jsx` — Collections route and page workflow.
- `app/src/components/collections/CollectionComparisonPanel.jsx` — Before & After comparison and history UI (confirm exact path in the current checkout).
- `app/python-backend/app/services/collection_seo_service.py` — Collection SEO proposal/apply/verification/Undo service.
- `app/python-backend/app/shopify/client.py` — Shopify collection read/update client methods.
- `app/python-backend/app/shopify/mutations.py` — Collection mutation validation and GraphQL mutation helpers.
- `app/python-backend/app/api/v1/agent_chat_routes.py` — Collection SEO API routes.
- `agentChat.js` — Frontend API client helpers (confirm exact path in the current checkout).

> This document describes the page and its intended safety behavior. If the live UI or current source code differs, update this document to match the verified implementation rather than assuming a feature is present.
