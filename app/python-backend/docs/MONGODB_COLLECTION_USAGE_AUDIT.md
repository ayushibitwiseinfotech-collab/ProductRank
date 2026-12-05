# MongoDB Collection Usage Audit – Shopify Commerce Readiness Agent

**Project:** Shopify Commerce Readiness Agent  
**Database:** `shopify_agent_platform`  
**Host:** MongoDB Atlas Cluster (`cluster0.syjihpr.mongodb.net`)  
**Audit Date:** November 23, 2026  
**Mode:** Complete Read-Only Investigation (No modifications made)

---

## 1. Executive Summary

An exhaustive, read-only architectural and data audit was conducted across the `shopify-commerce-readiness-agent` codebase and its live MongoDB Atlas database (`shopify_agent_platform`). 

Every Python backend module, repository, route, service, agent workflow, and frontend integration was scanned for collection references and direct database operations (`insert_one`, `insert_many`, `find`, `find_one`, `update_one`, `update_many`, `delete_one`, `delete_many`, `aggregate`, `create_index`). Simultaneously, the live MongoDB Atlas database was queried to verify collection existence, document counts, index configurations, schema structures, multi-tenant isolation keys, and timestamp lifecycles.

### Key Audit Findings

- **Total Collections Present in Database:** **20**
- **Actively Used Collections:** **10** (100% backed by active application code, live reads/writes, and current merchant data)
- **Legacy Collections:** **2** (`audits`, `findings` – contain 1 and 6 historical prototype documents dated November 3, 2026; 0 application code references)
- **Unused Collections:** **8** (`agent_runs`, `approvals`, `merchant_approvals`, `merchant_audits`, `products`, `shops`, `stores`, `webhook_events` – 0 documents, 0 application code references; obsolete schema remnants from early pre-commit design experiments)
- **Duplicate / Redundant Collections Identified:** **5 functional clusters** (Audits, Approvals, Stores/Connections, Execution Tracking, Product Data) where legacy/placeholder collections have been completely superseded by canonical active collections.
- **Data Protection & Security:** Live inspection confirmed strict multi-tenant isolation on active collections via composite keys `(application_id, shop_domain)` and Fernet token encryption (`encrypted_access_token`). All credentials remained unexposed during the investigation.

---

## 2. Total Collection Count and Status Breakdown

| Metric | Count | Collections |
| :--- | :---: | :--- |
| **Total Collections in Database** | **20** | All 20 audited collections |
| **Active Collections (Confirmed Current Usage)** | **10** | `agent_conversations`, `agent_messages`, `agent_tasks`, `application_credentials`, `connected_applications`, `description_proposals`, `merchant_rules`, `product_audits`, `shopify_connections`, `store_memories` |
| **Legacy Collections (Old Prototype Data)** | **2** | `audits` (1 doc), `findings` (6 docs) |
| **Unused Collections (Empty / Obsolete Schemas)** | **8** | `agent_runs` (0 docs), `approvals` (0 docs), `merchant_approvals` (0 docs), `merchant_audits` (0 docs), `products` (0 docs), `shops` (0 docs), `stores` (0 docs), `webhook_events` (0 docs) |
| **Collections to Retain in Final Architecture** | **10** | All 10 active collections (plus planned schemas `store_profiles`, `ai_usage_records`) |

---

## 3. Collection-by-Collection Usage Table

| # | Collection Name | Live Doc Count | Code Status | Operation Types | Application Role / Workflow | Duplicate / Redundant With | Recommended Action |
| :-: | :--- | :-: | :---: | :---: | :--- | :--- | :--- |
| 1 | `agent_conversations` | 410 | **ACTIVE** | `insert_one`, `find_one`, `find`, `update_one` | Chat session container & store isolation | Distinct from `store_memories` (working dialog container) | **RETAIN** (Essential) |
| 2 | `agent_messages` | 1,908 | **ACTIVE** | `insert_one`, `find`, `find_one` | Short-term conversation dialog history | None (working memory messages) | **RETAIN** (Essential) |
| 3 | `agent_runs` | 0 | **UNUSED** | None (0 references) | Obsolete execution runner schema | Superseded by `agent_tasks` | **CLEANUP** (Candidate for drop) |
| 4 | `agent_tasks` | 473 | **ACTIVE** | `insert_one`, `find`, `find_one`, `update_one`, `find_one_and_update` | Agent goal planning, state machine, task execution | Replaces `agent_runs` | **RETAIN** (Essential) |
| 5 | `application_credentials` | 12 | **ACTIVE** | `create_index`, `insert_one`, `find_one`, `update_many` | Hashed API keys (`key_id`, `key_hash`, status) | None (security/auth credential registry) | **RETAIN** (Essential) |
| 6 | `approvals` | 0 | **UNUSED** | None (0 references) | Obsolete approval schema | Superseded by `description_proposals` | **CLEANUP** (Candidate for drop) |
| 7 | `audits` | 1 | **LEGACY** | None (0 references) | 2026-11-03 Postman prototype audit | Superseded by `product_audits` | **ARCHIVE / DROP** |
| 8 | `connected_applications` | 8 | **ACTIVE** | `create_index`, `insert_one`, `find_one`, `find`, `find_one_and_update`, `delete_one` | Multi-tenant application registry & permissions | None (multi-tenant tenant registry) | **RETAIN** (Essential) |
| 9 | `description_proposals` | 786 | **ACTIVE** | `insert_one`, `find_one`, `update_one`, `find_one_and_update`, `find` | Product improvement proposals & approval lifecycle | Supersedes `approvals` & `merchant_approvals` | **RETAIN** (Essential) |
| 10 | `findings` | 6 | **LEGACY** | None (0 references) | 2026-11-03 Postman prototype findings | Embedded in `product_audits.audit_report` | **ARCHIVE / DROP** |
| 11 | `merchant_approvals` | 0 | **UNUSED** | None (0 references) | Obsolete merchant approval schema | Superseded by `description_proposals` | **CLEANUP** (Candidate for drop) |
| 12 | `merchant_audits` | 0 | **UNUSED** | None (0 references) | Obsolete audit schema | Superseded by `product_audits` | **CLEANUP** (Candidate for drop) |
| 13 | `merchant_rules` | 28 | **ACTIVE** | `create_index`, `insert_one`, `find`, `find_one`, `find_one_and_update`, `delete_one` | Natural-language merchant guidelines & rules | None (merchant brand/content rules) | **RETAIN** (Essential) |
| 14 | `product_audits` | 291 | **ACTIVE** | `insert_one`, `update_many`, `find` | Catalog readiness scores, issue breakdown, recommendations | Supersedes `audits` & `merchant_audits` | **RETAIN** (Essential) |
| 15 | `products` | 0 | **UNUSED** | None (0 DB references) | Obsolete cached product catalog schema | Superseded by live Shopify Admin GraphQL | **CLEANUP** (Candidate for drop) |
| 16 | `shopify_connections` | 1 | **ACTIVE** | `create_index`, `insert_one`, `find_one`, `update_one`, `update_many`, `find_one_and_update`, `delete_one` | Merchant OAuth tokens (encrypted), store status, scopes | Supersedes `shops` & `stores` | **RETAIN** (Essential) |
| 17 | `shops` | 0 | **UNUSED** | None (0 references) | Obsolete shop identifier placeholder | Superseded by `shopify_connections` | **CLEANUP** (Candidate for drop) |
| 18 | `store_memories` | 28 | **ACTIVE** | `create_index`, `insert_one`, `find`, `find_one`, `find_one_and_update`, `delete_one` | Long-term semantic merchant memory & preferences | Distinct from `agent_conversations` (long-term memory) | **RETAIN** (Essential) |
| 19 | `stores` | 0 | **UNUSED** | None (0 DB references) | Obsolete store connection schema | Superseded by `shopify_connections` | **CLEANUP** (Candidate for drop) |
| 20 | `webhook_events` | 0 | **UNUSED** | None (0 references) | Obsolete webhook event store schema | Handled statelessly in `shopify_oauth.py` | **CLEANUP** (Candidate for drop) |

---

## 4. Exact Code References and Function Callers

The 10 actively used collections are integrated across the application as follows:

### 1. `agent_conversations`
- **Definition:** `app/repositories/workflow_state.py:15` (`conversation_collection = database["agent_conversations"]`)
- **Operations:**
  - `insert_one`: `app/repositories/workflow_state.py:create_conversation()` (L102)
  - `find_one`: `app/repositories/workflow_state.py:validate_conversation()` (L120)
  - `find`: `app/repositories/workflow_state.py:list_conversations()` (L239)
  - `update_one`: `app/repositories/workflow_state.py:create_task()` (L352)
- **Callers / Workflows:**
  - `POST /api/v1/agent-chat/message` (`app/api/v1/agent_chat.py`, `agent_chat_routes.py`)
  - `GET /api/v1/agent-chat/conversations`
  - Scoped by `(application_id, store)`.

### 2. `agent_messages`
- **Definition:** `app/repositories/workflow_state.py:14` (`message_collection = database["agent_messages"]`)
- **Operations:**
  - `insert_one`: `app/repositories/workflow_state.py:save_message()` (L632)
  - `find`: `app/repositories/workflow_state.py:get_conversation_messages()` (L152)
  - `find_one`: `app/repositories/workflow_state.py:list_conversations()` (L247)
- **Callers / Workflows:**
  - Chat dialogue logging, context assembly for agent planner (`app/agent/planner.py`), conversation message replay (`GET /api/v1/agent-chat/conversations/{conversation_id}/messages`).

### 3. `agent_tasks`
- **Definition:** `app/repositories/workflow_state.py:13` (`task_collection = database["agent_tasks"]`)
- **Operations:**
  - `insert_one`: `app/repositories/workflow_state.py:create_task()` (L350)
  - `update_one`: `app/repositories/workflow_state.py:update_task()` (L388)
  - `find_one`: `app/repositories/workflow_state.py:get_task()` (L405), `get_latest_task()` (L428), `get_active_task()` (L493), `save_message()` (L589), `app/api/v1/routes.py:_validate_proposal_action()` (L64), `_sync_proposal_task()` (L106)
  - `find`: `app/repositories/workflow_state.py:list_tasks()` (L277), `get_conversation_tasks()` (L460)
  - `find_one_and_update`: `app/repositories/workflow_state.py:transition_task()` (L564)
- **Callers / Workflows:**
  - Orchestrator goal planning (`app/agent/orchestrator.py`), task status lifecycle (`awaiting_confirmation`, `awaiting_research_permission`, `in_progress`, `completed`), proposal linking.

### 4. `application_credentials`
- **Definition:** `app/repositories/application_registry.py:12` (`credential_collection = database["application_credentials"]`)
- **Operations:**
  - `create_index`: `app/repositories/application_registry.py:ensure_application_indexes()` (L37, L43)
  - `insert_one`: `app/repositories/application_registry.py:create_application()` (L86), `create_credential()` (L176)
  - `find_one`: `app/repositories/application_registry.py:validate_api_key()` (L215)
  - `update_many`: `app/repositories/application_registry.py:update_application_status()` (L147)
  - `update_one`: `app/repositories/application_registry.py:revoke_credential()` (L250)
- **Callers / Workflows:**
  - Secure API authentication (`app/integrations/auth.py`), API key hashing and revocation, multi-tenant developer isolation.

### 5. `connected_applications`
- **Definition:** `app/repositories/application_registry.py:11` (`application_collection = database["connected_applications"]`)
- **Operations:**
  - `create_index`: `app/repositories/application_registry.py:ensure_application_indexes()` (L26, L32)
  - `insert_one`: `app/repositories/application_registry.py:create_application()` (L81)
  - `find_one`: `app/repositories/application_registry.py:get_application()` (L103)
  - `find`: `app/repositories/application_registry.py:list_applications()` (L114)
  - `find_one_and_update`: `app/repositories/application_registry.py:update_application_status()` (L131)
  - `delete_one`: `app/repositories/application_registry.py:create_application()` rollback (L93)
- **Callers / Workflows:**
  - `GET /api/v1/applications`, `POST /api/v1/applications/register`, external API permission scoping (`catalog:read`, `audit:read`, etc.).

### 6. `description_proposals`
- **Definition:** `app/db/mongodb.py:19` and `app/repositories/workflow_state.py:16` (`proposal_collection = database["description_proposals"]`)
- **Operations:**
  - `find_one`: `app/agent/proposals/builder.py:create_description_proposal()` (L221), `create_shopify_facts_proposal()` (L342); `app/agent/proposals/executor.py:approve_description_proposal()` (L61, L180, L229), `reject_description_proposal()` (L618); `app/agent/proposals/verifier.py:verify_proposal_update()` (L246); `app/repositories/workflow_state.py:get_conversation_messages()` (L201)
  - `insert_one`: `app/agent/proposals/builder.py:create_description_proposal()` (L240), `create_shopify_facts_proposal()` (L365)
  - `update_one`: `app/agent/proposals/executor.py` (L163, L301, L331, L368, L412, L457, L534, L576); `verifier.py` (L304, L330, L359, L383, L420)
  - `find`: `app/agent/proposals/views.py:list_proposals()`
- **Callers / Workflows:**
  - Proposal generation, research evidence tracking, merchant approval (`POST /api/v1/agent/proposals/{proposal_id}/approve`), Shopify mutation verification (`POST /api/v1/agent/proposals/{proposal_id}/verify`).

### 7. `merchant_rules`
- **Definition:** `app/db/mongodb.py:22` and `app/repositories/merchant_rules.py:26` (`merchant_rule_collection = database["merchant_rules"]`)
- **Operations:**
  - `create_index`: `app/repositories/merchant_rules.py:ensure_merchant_rule_indexes()` (L35, L43)
  - `insert_one`: `app/repositories/merchant_rules.py:create_merchant_rule()` (L108)
  - `find`: `app/repositories/merchant_rules.py:list_merchant_rules()` (L127), `get_active_rules()` (L146)
  - `find_one`: `app/repositories/merchant_rules.py:get_merchant_rule()` (L161)
  - `find_one_and_update`: `app/repositories/merchant_rules.py:update_merchant_rule()` (L183), `toggle_merchant_rule()` (L204)
  - `delete_one`: `app/repositories/merchant_rules.py:delete_merchant_rule()` (L221)
- **Callers / Workflows:**
  - `POST /api/v1/agent-chat/rules`, `GET /api/v1/agent-chat/rules`, context builder in `app/agent/memory_service.py:build_conversation_context()` to enforce merchant guidelines during proposal generation.

### 8. `product_audits`
- **Definition:** `app/db/mongodb.py:18` (`audit_collection = database["product_audits"]`)
- **Operations:**
  - `insert_one`: `app/agent/catalog_service.py:run_product_audit()` (L461)
  - `update_many`: `app/agent/proposals/executor.py:approve_description_proposal()` (L495)
  - `find`: `app/agent/service.py:audit_catalog_products()`
- **Callers / Workflows:**
  - Catalog readiness auditing (`POST /api/v1/agent/audit`), product readiness scoring, issue detection, and post-approval audit status reconciliation.

### 9. `shopify_connections`
- **Definition:** `app/db/mongodb.py:20` and `app/repositories/shopify_connections.py:26` (`connection_collection = database["shopify_connections"]`)
- **Operations:**
  - `create_index`: `app/repositories/shopify_connections.py:ensure_shopify_connection_indexes()` (L42, L52, L61, L68)
  - `insert_one` / `update_one`: `app/repositories/shopify_connections.py:save_shopify_connection()` (L158), `set_active_store()` (L389)
  - `find_one`: `app/repositories/shopify_connections.py:get_shopify_connection()` (L205), `get_active_store()` (L314); `app/integrations/auth.py:authenticate_application()` (L29); `app/integrations/merchant_context.py:resolve_store_context()` (L303)
  - `find`: `app/repositories/shopify_connections.py:list_shopify_connections()` (L246)
  - `find_one_and_update`: `app/services/store_verification.py:verify_store_connection()` (L176)
  - `update_one`: `app/shopify/auth.py:MerchantTokenAuthProvider.invalidate()` (L275, L289), `app/services/store_verification.py` (L98, L130)
  - `update_many`: `app/api/v1/shopify_oauth.py:handle_shopify_app_uninstalled()` (L697)
  - `delete_one`: `app/repositories/shopify_connections.py:delete_shopify_connection()` (L439)
- **Callers / Workflows:**
  - Multi-tenant store connection management, encrypted token persistence, automatic token renewal upon HTTP 401, live catalog size and store verification.

### 10. `store_memories`
- **Definition:** `app/db/mongodb.py:23` and `app/repositories/store_memory.py:28` (`store_memory_collection = database["store_memories"]`)
- **Operations:**
  - `create_index`: `app/repositories/store_memory.py:ensure_store_memory_indexes()` (L50, L59)
  - `insert_one`: `app/repositories/store_memory.py:create_memory()` (L130)
  - `find`: `app/repositories/store_memory.py:list_memories()` (L160)
  - `find_one`: `app/repositories/store_memory.py:get_memory()` (L174)
  - `find_one_and_update`: `app/repositories/store_memory.py:update_memory()` (L213)
  - `delete_one`: `app/repositories/store_memory.py:delete_memory()` (L235)
- **Callers / Workflows:**
  - `POST /api/v1/agent-chat/memories`, `GET /api/v1/agent-chat/memories`, semantic context injection via `app/agent/memory_service.py` to preserve merchant brand instructions.

---

## 5. Actual MongoDB Data & Sample Structure

Live inspection of all 20 collections via the configured MongoDB URI yielded the following details:

### 1. `agent_conversations` (410 Documents)
- **Indexes:** `_id_`
- **Sample Document Structure:**
  ```json
  {
    "_id": ObjectId("6aec6d1d2e709d8e487b777a"),
    "store": "greenroot-vaezy4pd.myshopify.com",
    "application_id": "app_fe133542b00d41e29b5eec11f64e75db",
    "created_at": "2026-11-05T11:48:45.751000Z",
    "updated_at": "2026-11-23T09:09:46.612000Z"
  }
  ```
- **Distinct Stores:** `greenroot-vaezy4pd.myshopify.com`
- **Distinct Applications:** `app_fe133542b00d41e29b5eec11f64e75db`, `security-test-app`, `legacy_default`
- **Status:** Actively created and updated up to the present hour.

### 2. `agent_messages` (1,908 Documents)
- **Indexes:** `_id_`
- **Sample Document Structure:**
  ```json
  {
    "_id": ObjectId("6aeb2cd0a50496e403a386a8"),
    "task_id": "6aeb2cd0a50496e403a386a7",
    "conversation_id": "6aec6d1d2e709d8e487b777a",
    "role": "merchant",
    "content": "Audit my entire Shopify catalog and find products that need improvement.",
    "created_at": "2026-11-04T13:02:08.669000Z"
  }
  ```
- **Relationships:** Foreign key references `task_id` and `conversation_id`.
- **Status:** Actively written during every chat turn.

### 3. `agent_runs` (0 Documents)
- **Indexes:** `_id_`, `store_id_1_created_at_-1`
- **Sample Document:** None (Empty collection).
- **Status:** Obsolete schema remnant.

### 4. `agent_tasks` (473 Documents)
- **Indexes:** `_id_`
- **Sample Document Structure:**
  ```json
  {
    "_id": ObjectId("6aeb2cd0a50496e403a386a7"),
    "merchant_message": "Audit my entire Shopify catalog...",
    "plan": {
      "task_type": "audit_catalog",
      "scope": "all_products",
      "goals": ["Inspect Shopify products", "Identify missing product information"],
      "requires_research": false,
      "requires_merchant_approval": true
    },
    "status": "awaiting_confirmation",
    "result": { "message": "I inspected your Shopify catalog..." },
    "created_at": "2026-11-04T13:02:08.285000Z",
    "updated_at": "2026-11-23T09:09:47.284000Z",
    "store": "greenroot-vaezy4pd.myshopify.com",
    "application_id": "app_fe133542b00d41e29b5eec11f64e75db"
  }
  ```
- **Status:** Actively written and transitioned across 16 different workflow statuses.

### 5. `application_credentials` (12 Documents)
- **Indexes:** `_id_`, `unique_credential_key_id`, `credential_application_id`
- **Sample Document Structure:**
  ```json
  {
    "_id": ObjectId("6afbe72bdc738717ed7d766a"),
    "key_id": "[REDACTED_KEY_ID]",
    "application_id": "app_fe133542b00d41e29b5eec11f64e75db",
    "key_hash": "[REDACTED_HASH]",
    "status": "active",
    "created_at": "2026-11-17T05:33:31.475000Z",
    "revoked_at": null
  }
  ```
- **Status:** Multi-tenant credential store. Plaintext keys are never stored.

### 6. `approvals` (0 Documents)
- **Indexes:** `_id_`, `store_id_1_status_1`
- **Sample Document:** None (Empty collection).
- **Status:** Obsolete prototype index.

### 7. `audits` (1 Document)
- **Indexes:** `_id_`, `store_id_1_created_at_-1`
- **Sample Document Structure:**
  ```json
  {
    "_id": ObjectId("6ae9c3e16b8f4bacb5e99617"),
    "audit_id": "7db068d4-652e-4dc7-8240-9671b866586b",
    "store_id": "manual-postman-test",
    "source": "postman",
    "agent": "catalog_readiness",
    "agent_version": "1.0.0",
    "total_products": 3,
    "total_issues": 6,
    "average_score": 75.0,
    "products": [ ... ],
    "created_at": "2026-11-03T11:22:09.859000Z"
  }
  ```
- **Status:** Isolated prototype record created on November 3, 2026 during initial manual Postman API testing. Never updated since.

### 8. `connected_applications` (8 Documents)
- **Indexes:** `_id_`, `unique_application_id`, `application_status`
- **Sample Document Structure:**
  ```json
  {
    "_id": ObjectId("6afbe72bdc738717ed7d7669"),
    "application_id": "app_fe133542b00d41e29b5eec11f64e75db",
    "name": "Shopify Readiness Agent Frontend",
    "description": "Primary frontend application",
    "connection_types": ["shopify"],
    "permissions": ["catalog:read", "audit:read", "proposals:write"],
    "status": "active",
    "created_at": "2026-11-17T05:33:31.475000Z",
    "updated_at": "2026-11-17T05:33:31.475000Z"
  }
  ```
- **Status:** Active tenant registry supporting multi-application isolation.

### 9. `description_proposals` (786 Documents)
- **Indexes:** `_id_`
- **Sample Document Structure:**
  ```json
  {
    "_id": ObjectId("6aec55b6ef79704e6c98696b"),
    "store": "greenroot-vaezy4pd.myshopify.com",
    "application_id": "app_fe133542b00d41e29b5eec11f64e75db",
    "product_id": "gid://shopify/Product/15392827637865",
    "original_title": "Grand Duke of Tuscany",
    "proposed_title": "Grand Duke of Tuscany Jasmine Plant",
    "original_description": "...",
    "proposed_description": "...",
    "status": "pending",
    "evidence_report": { "sources": [], "facts": [] },
    "created_at": "2026-11-05T10:08:54.000Z",
    "updated_at": "2026-11-23T08:59:35.000Z"
  }
  ```
- **Status:** Core proposal lifecycle repository.

### 10. `findings` (6 Documents)
- **Indexes:** `_id_`, `store_id_1_audit_id_1`
- **Sample Document Structure:**
  ```json
  {
    "_id": ObjectId("6ae9c3e16b8f4bacb5e99618"),
    "audit_id": "7db068d4-652e-4dc7-8240-9671b866586b",
    "store_id": "manual-postman-test",
    "product_id": "101",
    "code": "MISSING_DESCRIPTION",
    "field": "description",
    "severity": "high",
    "message": "Product description is missing.",
    "created_at": "2026-11-03T11:22:09.859000Z"
  }
  ```
- **Status:** 6 standalone finding rows inserted on November 3, 2026 by the same Postman test as `audits`. No subsequent activity.

### 11. `merchant_approvals` (0 Documents)
- **Indexes:** `_id_`, `approval_id_1` (unique), `store_domain_1`
- **Status:** Empty obsolete collection.

### 12. `merchant_audits` (0 Documents)
- **Indexes:** `_id_`, `created_at_1`
- **Status:** Empty obsolete collection.

### 13. `merchant_rules` (28 Documents)
- **Indexes:** `_id_`
- **Sample Document Structure:**
  ```json
  {
    "_id": ObjectId("6afd542b765b516cb90c955a"),
    "application_id": "app_fe133542b00d41e29b5eec11f64e75db",
    "shop_domain": "greenroot-vaezy4pd.myshopify.com",
    "rule_text": "Do not mention artificial pesticides or chemicals.",
    "category": "content_style",
    "is_active": true,
    "created_at": "2026-11-18T07:30:51.000Z",
    "updated_at": "2026-11-18T07:30:51.000Z"
  }
  ```
- **Status:** Actively read and applied during AI recommendation prompts.

### 14. `product_audits` (291 Documents)
- **Indexes:** `_id_`
- **Sample Document Structure:**
  ```json
  {
    "_id": ObjectId("6aeb2cd2a50496e403a386a9"),
    "store": "greenroot-vaezy4pd.myshopify.com",
    "application_id": "app_fe133542b00d41e29b5eec11f64e75db",
    "timestamp": "2026-11-04T13:02:10.571000Z",
    "products_audited": 61,
    "average_score": 78.4,
    "issue_counts": { "missing_description": 4, "missing_images": 2 },
    "audit_report": [ ... ]
  }
  ```
- **Status:** Actively populated on each catalog audit execution.

### 15. `products` (0 Documents)
- **Indexes:** `_id_`, `store_id_1_shopify_product_id_1` (unique)
- **Status:** Empty obsolete collection. Live product catalog is deliberately fetched directly from Shopify Admin GraphQL API to ensure inventory, pricing, and content are never out-of-sync.

### 16. `shopify_connections` (1 Document)
- **Indexes:** `_id_`
- **Sample Document Structure:**
  ```json
  {
    "_id": ObjectId("6afd4a8c69b97beafed4c384"),
    "application_id": "app_fe133542b00d41e29b5eec11f64e75db",
    "shop_domain": "greenroot-vaezy4pd.myshopify.com",
    "shop_name": "GreenRoot",
    "canonical_domain": "greenroot-vaezy4pd.myshopify.com",
    "encrypted_access_token": "[REDACTED_FERNET_CIPHERTEXT]",
    "scopes": ["read_products", "write_products", "read_inventory", "..."],
    "status": "active",
    "is_active_store": true,
    "product_count": 61,
    "verification_status": "verified",
    "connected_at": "2026-11-23T07:38:35.712000Z",
    "updated_at": "2026-11-23T08:12:04.003000Z"
  }
  ```
- **Status:** Core multi-merchant credential and connection store.

### 17. `shops` (0 Documents)
- **Indexes:** `_id_`
- **Status:** Empty placeholder collection.

### 18. `store_memories` (28 Documents)
- **Indexes:** `_id_`
- **Sample Document Structure:**
  ```json
  {
    "_id": ObjectId("6afd4b4a765b516cb90c9558"),
    "application_id": "app_fe133542b00d41e29b5eec11f64e75db",
    "shop_domain": "greenroot-vaezy4pd.myshopify.com",
    "memory_type": "brand_preference",
    "title": "GreenRoot Packaging",
    "content": "GreenRoot ships in biodegradable packaging.",
    "tags": ["packaging", "eco-friendly"],
    "status": "active",
    "created_at": "2026-11-18T06:52:58.310000Z",
    "updated_at": "2026-11-18T06:52:58.310000Z"
  }
  ```
- **Status:** Actively queried by `memory_service.py` to augment agent knowledge.

### 19. `stores` (0 Documents)
- **Indexes:** `_id_`, `shop_1` (unique)
- **Status:** Empty obsolete collection.

### 20. `webhook_events` (0 Documents)
- **Indexes:** `_id_`, `store_id_1_event_id_1` (unique)
- **Status:** Empty obsolete collection.

---

## 6. Duplicate Collection Analysis

### Cluster 1: `audits` vs `merchant_audits` vs `product_audits`
- **`product_audits`**: The **ONLY** active audit collection. Actively written by `app/agent/catalog_service.py` (`run_product_audit()`) and read by `app/agent/service.py`. Contains 291 live documents storing full audit results, readiness scores, and product issues.
- **`audits`**: A legacy prototype collection with 1 test document generated on November 3, 2026 by an external Postman run (`store_id: manual-postman-test`). Zero code references exist in the application.
- **`merchant_audits`**: An abandoned schema with 0 documents and 0 code references.
- **Verdict**: `product_audits` is canonical and essential. `audits` and `merchant_audits` are redundant legacy artifacts.

### Cluster 2: `approvals` vs `merchant_approvals` vs `description_proposals`
- **`description_proposals`**: The **ONLY** active collection managing product proposals, merchant approvals, and lifecycle state (`pending`, `approving`, `update_started`, `approved`, `rejected`, `stale`). Holds 786 live documents. Handled by `app/agent/proposals/builder.py`, `executor.py`, and `verifier.py`.
- **`approvals`** & **`merchant_approvals`**: Obsolete prototype schemas holding 0 documents. Zero code references.
- **Verdict**: `description_proposals` is canonical. Both `approvals` and `merchant_approvals` are redundant.

### Cluster 3: `shops` vs `stores` vs `shopify_connections`
- **`shopify_connections`**: The **ONLY** active connection repository. Stores encrypted tokens, verification metadata, active store flags, and multi-tenant isolation IDs. Managed by `app/repositories/shopify_connections.py`.
- **`shops`** & **`stores`**: Obsolete legacy collections holding 0 documents. Zero code references.
- **Verdict**: `shopify_connections` is canonical. Both `shops` and `stores` are redundant.

### Cluster 4: `agent_runs` vs `agent_tasks`
- **`agent_tasks`**: The **ONLY** active execution tracking collection. Tracks goal plans, multi-step agent workflows, and execution statuses. Holds 473 documents. Managed by `app/repositories/workflow_state.py`.
- **`agent_runs`**: An empty prototype collection (0 docs) with index `store_id_1_created_at_-1`.
- **Verdict**: `agent_tasks` is canonical. `agent_runs` is redundant.

### Cluster 5: `products` vs Live Shopify Product Data
- **Live Shopify GraphQL API**: The application deliberately queries Shopify directly for product catalog inspection (`app/shopify/client.py`, `app/shopify/catalog_scanner.py`). It avoids storing static product rows in MongoDB to prevent stale data and sync bugs.
- **`products` collection in MongoDB**: Holds 0 documents. Zero code references write or read from this collection as a database table.
- **Verdict**: The `products` MongoDB collection is an abandoned local caching concept and is redundant.

### Cluster 6: `store_memories` vs `agent_conversations`
- **`agent_conversations`** (accompanied by `agent_messages`): Ephemeral / working chat memory. Represents short-term conversation sessions (sliding window of recent messages for immediate context).
- **`store_memories`**: Long-term persistent store memory. Contains enduring brand preferences, facts, and guidelines injected across *all* sessions.
- **Verdict**: **NOT DUPLICATES.** They serve distinct, complementary architectural roles in the agent memory hierarchy. Both must remain.

---

## 7. Current Database Architecture Diagram

```mermaid
flowchart TD
    subgraph MultiTenantAuth ["1. Multi-Tenant Application & Auth Layer"]
        CA[("connected_applications<br/>(8 docs) - ACTIVE")]
        AC[("application_credentials<br/>(12 docs) - ACTIVE")]
        SC[("shopify_connections<br/>(1 doc) - ACTIVE")]
        CA -->|application_id| AC
        CA -->|application_id| SC
    end

    subgraph AgentWorkflows ["2. Agent Workflow & Execution Layer"]
        AT[("agent_tasks<br/>(473 docs) - ACTIVE")]
        DP[("description_proposals<br/>(786 docs) - ACTIVE")]
        PA[("product_audits<br/>(291 docs) - ACTIVE")]
        SC -->|shop_domain| AT
        AT -->|task_id| DP
        SC -->|shop_domain| PA
    end

    subgraph MemoryHierarchy ["3. Working vs Long-Term Memory Layer"]
        ACV[("agent_conversations<br/>(410 docs) - ACTIVE")]
        AM[("agent_messages<br/>(1908 docs) - ACTIVE")]
        SM[("store_memories<br/>(28 docs) - ACTIVE")]
        MR[("merchant_rules<br/>(28 docs) - ACTIVE")]
        ACV -->|conversation_id| AM
        SC -->|shop_domain| SM
        SC -->|shop_domain| MR
    end

    subgraph LegacyAndUnused ["4. Obsolete / Unused Collection Remnants"]
        direction TB
        L1[("audits (1 doc) - LEGACY")]
        L2[("findings (6 docs) - LEGACY")]
        U1[("agent_runs (0 docs) - UNUSED")]
        U2[("approvals (0 docs) - UNUSED")]
        U3[("merchant_approvals (0 docs) - UNUSED")]
        U4[("merchant_audits (0 docs) - UNUSED")]
        U5[("products (0 docs) - UNUSED")]
        U6[("shops (0 docs) - UNUSED")]
        U7[("stores (0 docs) - UNUSED")]
        U8[("webhook_events (0 docs) - UNUSED")]
    end

    style CA fill:#d4edda,stroke:#28a745
    style AC fill:#d4edda,stroke:#28a745
    style SC fill:#d4edda,stroke:#28a745
    style AT fill:#d4edda,stroke:#28a745
    style DP fill:#d4edda,stroke:#28a745
    style PA fill:#d4edda,stroke:#28a745
    style ACV fill:#d4edda,stroke:#28a745
    style AM fill:#d4edda,stroke:#28a745
    style SM fill:#d4edda,stroke:#28a745
    style MR fill:#d4edda,stroke:#28a745

    style L1 fill:#fff3cd,stroke:#ffc107
    style L2 fill:#fff3cd,stroke:#ffc107
    style U1 fill:#f8d7da,stroke:#dc3545
    style U2 fill:#f8d7da,stroke:#dc3545
    style U3 fill:#f8d7da,stroke:#dc3545
    style U4 fill:#f8d7da,stroke:#dc3545
    style U5 fill:#f8d7da,stroke:#dc3545
    style U6 fill:#f8d7da,stroke:#dc3545
    style U7 fill:#f8d7da,stroke:#dc3545
    style U8 fill:#f8d7da,stroke:#dc3545
```

---

## 8. Verification of the 12 Core Agent Workflows

| # | Agent Workflow | Supporting Active Collections | Supporting Backend Files & Functions | Verification Outcome |
| :-: | :--- | :--- | :--- | :--- |
| 1 | **Merchant Authentication & Shopify Connection** | `shopify_connections`, `connected_applications`, `application_credentials` | `app/api/v1/shopify_oauth.py:initiate_shopify_oauth()`, `app/shopify/auth.py:MerchantTokenAuthProvider`, `app/repositories/shopify_connections.py:save_shopify_connection()` | **Verified.** Tokens encrypted with Fernet; automatic 401 renewal active. |
| 2 | **Store Selection & Multi-Merchant Isolation** | `shopify_connections`, `agent_conversations`, `agent_tasks` | `app/integrations/merchant_context.py:resolve_store_context()`, `app/repositories/shopify_connections.py:set_active_store()`, `app/repositories/workflow_state.py:_task_scope_query()` | **Verified.** Scoped strictly by `(application_id, shop_domain)`. |
| 3 | **Product Catalog Retrieval** | *None in MongoDB* (Live Shopify Admin GraphQL) | `app/shopify/client.py:get_products()`, `app/shopify/catalog_scanner.py:scan_catalog()`, `app/agent/catalog_service.py` | **Verified.** Direct GraphQL queries prevent stale catalog data. MongoDB `products` collection is unused. |
| 4 | **Product Readiness Audits** | `product_audits` | `app/agent/catalog_service.py:run_product_audit()`, `app/agent/auditor.py:audit_products()` | **Verified.** Scores, issue breakdowns, and recommendations saved to `product_audits`. |
| 5 | **Audit Findings** | `product_audits` | `app/agent/auditor.py`, `app/agent/catalog/issue_analyzer.py` | **Verified.** Findings are embedded in `product_audits.audit_report`. Standalone `findings` collection is obsolete prototype data. |
| 6 | **Description & SEO Proposals** | `description_proposals` | `app/agent/proposals/builder.py:create_description_proposal()`, `app/agent_guides/description/generator.py`, `app/agent_guides/seo/generator.py` | **Verified.** Fact verification and research evidence stored alongside proposals. |
| 7 | **Merchant Approval and Rejection** | `description_proposals`, `agent_tasks`, `product_audits` | `app/agent/proposals/executor.py:approve_description_proposal()`, `reject_description_proposal()`, `app/agent/workflows/proposal_approval.py` | **Verified.** Full state machine (`pending` -> `approving` -> `update_started` -> `approved`). |
| 8 | **Shopify Product Mutations** | `description_proposals` | `app/shopify/mutations.py:update_product()`, `app/agent/proposals/executor.py` | **Verified.** State transitions to `update_started` before live GraphQL `productUpdate` call to ensure idempotency. |
| 9 | **Live Shopify Mutation Verification** | `description_proposals` | `app/agent/proposals/verifier.py:verify_proposal_update()`, `app/api/v1/routes.py:verify_proposal()` | **Verified.** Read-only reconciliation comparing approved fields against live Shopify data. |
| 10 | **Chat History & Conversation Memory** | `agent_conversations`, `agent_messages`, `store_memories`, `merchant_rules` | `app/repositories/workflow_state.py`, `app/repositories/store_memory.py`, `app/repositories/merchant_rules.py`, `app/agent/memory_service.py` | **Verified.** Dual-tier architecture: working dialogue context + enduring brand preferences. |
| 11 | **Agent Task Execution & Status Tracking** | `agent_tasks` | `app/repositories/workflow_state.py:create_task()`, `transition_task()`, `app/agent/workflows/task_execution.py` | **Verified.** Tracks task plan, progress, and results across 16 states. |
| 12 | **Webhook Processing** | `shopify_connections` | `app/api/v1/shopify_oauth.py:handle_shopify_app_uninstalled()` | **Verified.** Statelessly marks store connection `disconnected`. No reliance on `webhook_events`. |

---

## 9. Recommended Final Database Architecture

The recommended final database architecture consists of the **10 active collections**, with clean functional grouping:

```mermaid
graph TD
    subgraph AuthAndTenancy ["Tenant & Connection Control"]
        T1["connected_applications"]
        T2["application_credentials"]
        T3["shopify_connections"]
    end

    subgraph AgentTaskEngine ["Execution & Proposal Engine"]
        E1["agent_tasks"]
        E2["description_proposals"]
        E3["product_audits"]
    end

    subgraph MemoryAndContext ["Memory & Knowledge Context"]
        M1["agent_conversations"]
        M2["agent_messages"]
        M3["store_memories"]
        M4["merchant_rules"]
    end

    T1 -->|auth & permissions| T2
    T1 -->|multi-store ownership| T3
    T3 -->|store context| E1
    T3 -->|catalog audit target| E3
    E1 -->|generates & tracks| E2
    T3 -->|dialogue container| M1
    M1 -->|chat messages| M2
    T3 -->|brand instructions| M3
    T3 -->|store guidelines| M4
```

---

## 10. Categorized Optimization Lists

### List A: Essential Collections (Must Remain)
These **10 collections** form the backbone of the platform. **Do not remove, rename, or drop them.**
1. `connected_applications` – Multi-tenant application identification and permission scopes.
2. `application_credentials` – Application key hashes and API key verification.
3. `shopify_connections` – Store credentials, Fernet-encrypted OAuth tokens, active store indicator, and verification metadata.
4. `agent_tasks` – Orchestrator task execution state machine, goals, plans, and merchant response payloads.
5. `description_proposals` – Product optimization proposals, evidence grounding, and approval state tracking.
6. `product_audits` – Catalog readiness audit reports, issue tallies, and product readiness scores.
7. `agent_conversations` – Working chat conversation session headers and store scoping.
8. `agent_messages` – Sequential chat dialog turns for recent conversational context.
9. `store_memories` – Long-term store memories, merchant facts, and brand preferences.
10. `merchant_rules` – Dynamic natural-language merchant rules and content constraints.

*(Note: `store_profiles` and `ai_usage_records` have active code models in `app/repositories/` and `app/services/` and will naturally populate as store profiles and AI usage analytics are used).*

---

### List B: Potentially Redundant Collections (Investigate Before Consolidation)
These collections represent functional duplicates that were superseded by active collections:
1. `audits` – Redundant with `product_audits`. Contains 1 legacy document from Nov 3, 2026.
2. `findings` – Redundant with `product_audits.audit_report`. Contains 6 legacy documents from Nov 3, 2026.
3. `approvals` – Redundant with `description_proposals`.
4. `merchant_approvals` – Redundant with `description_proposals`.
5. `shops` – Redundant with `shopify_connections`.
6. `stores` – Redundant with `shopify_connections`.
7. `agent_runs` – Redundant with `agent_tasks`.
8. `products` – Redundant with live Shopify Admin GraphQL API.
9. `merchant_audits` – Redundant with `product_audits`.
10. `webhook_events` – Redundant with stateless webhook handling in `shopify_oauth.py`.

---

### List C: Unused or Legacy Collections (Candidates for Eventual Cleanup)
All 10 collections below have **0 active application code references** and **0 impact** on running features:
- **Zero Document Collections (Safe to drop after database backup):**
  - `agent_runs` (0 docs)
  - `approvals` (0 docs)
  - `merchant_approvals` (0 docs)
  - `merchant_audits` (0 docs)
  - `products` (0 docs)
  - `shops` (0 docs)
  - `stores` (0 docs)
  - `webhook_events` (0 docs)
- **Legacy Prototype Data Collections (Archive before dropping):**
  - `audits` (1 doc – `manual-postman-test`)
  - `findings` (6 docs – `manual-postman-test`)

---

## 11. Safe Future Cleanup and Migration Plan

If and when the engineering team decides to clean up MongoDB Atlas, execute the following phased plan:

### Phase 1: Pre-Cleanup Safety Export (Non-Destructive)
1. Run `mongodump` on the database `shopify_agent_platform` to create an immutable local archive:
   ```bash
   mongodump --uri="<MONGODB_URI>" --db="shopify_agent_platform" --out="./backups/mongodb_pre_cleanup"
   ```
2. Verify the 1 document in `audits` and 6 documents in `findings` are safely captured in the export BSON files.

### Phase 2: Staging Verification
1. In a staging/testing database, drop the 8 empty collections (`agent_runs`, `approvals`, `merchant_approvals`, `merchant_audits`, `products`, `shops`, `stores`, `webhook_events`).
2. Run the automated integration test suite (`pytest tests/`) to confirm that 100% of tests pass without any missing collection errors.

### Phase 3: Production Drop of Empty Collections
1. Execute `db.<collection>.drop()` only on the 8 verified empty collections.
2. Verify that `product_audits`, `shopify_connections`, `agent_tasks`, and `description_proposals` continue operating smoothly.

### Phase 4: Archival of Legacy Prototype Collections
1. If historical test audit data from Nov 3, 2026 is no longer needed, drop `audits` and `findings`.
2. Total database collection count will cleanly reduce from **20** to **10**.

---

## 12. Risks and Dependencies Analysis

| Action | Associated Risk | Mitigating Factor / Solution |
| :--- | :--- | :--- |
| **Dropping the 8 empty collections** | **Zero Risk.** No files, routes, or tests reference these names. | Verified by full codebase AST and regex search. |
| **Dropping `audits` and `findings`** | **Very Low Risk.** Only contains 1 test audit from Postman Nov 3, 2026. | Export documents to JSON/BSON archive before dropping. |
| **Consolidating `products` collection** | **Zero Risk.** The agent is designed to use live Shopify GraphQL. Re-introducing a database products table would create data desynchronization bugs. | Maintain the live GraphQL fetching pattern. |
| **Touching the 10 active collections** | **High Risk.** Breaking changes to tokens, tasks, or proposals would disrupt active agent functionality. | **Do NOT modify, rename, or drop any of the 10 active collections.** |

---

## 13. Final Recommendations

1. **Keep the 10 Active Collections Intact:**  
   The current architecture is well-structured, with strict multi-tenant isolation, Fernet token encryption, robust proposal lifecycle management, and clear separation between short-term chat memory and long-term store memory.
2. **Do Not Store Products in MongoDB:**  
   Continue querying Shopify Admin GraphQL live. The empty `products` collection should remain unused or be dropped to avoid future architectural confusion.
3. **Execute Eventual Cleanup via Staged Migration:**  
   When ready, drop the 8 empty obsolete collections and archive the 2 legacy prototype collections. This will leave a clean, maintainable 10-collection schema with zero dead weight.
