# Pre-Implementation Technical Audit: Built-in Shopify AI Image Generation Module

**Document ID:** `docs/IMAGE_GENERATION_PRE_IMPLEMENTATION_AUDIT.md`  
**Date:** November 2026  
**Auditor:** Antigravity AI Assistant  
**Status:** Pre-Implementation Analysis & Technical Architectural Assessment  
**Execution Phase:** Analysis Only (Zero Code, Package, or Data Modifications)

---

## 1. Executive Summary

This pre-implementation technical audit evaluates the feasibility, architecture, dependencies, and integration pathway for introducing a built-in AI product-image generation and enhancement capability into the existing **Shopify Commerce Readiness Agent**.

The project currently operates as an asynchronous, multi-store-isolated e-commerce readiness assistant built on FastAPI (backend), React + Shopify Polaris (frontend), MongoDB (data persistence), and Shopify Admin GraphQL (store synchronization). 

### Key Audit Findings:
1. **Strong Architectural Foundation Already in Place:**
   The codebase already contains a robust GraphQL media upload pipeline (`app/shopify/mutations.py:create_product_media`), media read-back verification (`app/agent/proposals/verifier.py`), multi-store tenant isolation, task tracking, bulk execution batching (`app/services/bulk_job_service.py`), and dynamic prompt generation (`app/services/image_prompt_builder.py`).
2. **Current State of Image Operations:**
   Existing image operations are strictly **prompt-only** and **read-only**. The current workflow (`app/agent/workflows/image_workflow.py`) audits Shopify images for deficiencies (missing images, lack of alt text, low quantity), derives grounded visual attributes from verified catalog facts, and outputs Midjourney/Flux/DALL-E prompts for manual copy-pasting by merchants. `ImageService.generate_product_image` in `app/services/image_generator_service.py` explicitly raises `ImageGenerationError` to block automatic generation.
3. **Hardware Constraint & Local Inference Reality:**
   The host machine has entry-level integrated graphics and no dedicated GPU VRAM. Running heavy open-weight diffusion models (e.g., standard SD 1.5, SDXL, or Flux.1) locally on CPU with `diffusers` requires 4–8 GB of RAM and 1.5 to 4 minutes per 512x512 image, monopolizing CPU resources. However, lightweight Latent Consistency Models (LCM) or fast step-distilled models (SD-Turbo / SDXL-Lightning 1–4 steps) or quantized ONNX/DirectML runtimes can produce previews on CPU in 15–30 seconds. For zero-cost production or heavy batch generation without paid APIs, remote free GPU runtimes (e.g., Kaggle Notebooks with NVIDIA T4 16GB) can be leveraged for offline batch development, but have session and network limitations that preclude using them as 24/7 webhooks without tunneling.
4. **Library Recommendation (Smallest Practical Dependency Set):**
   Only **`Pillow`** is genuinely essential for initial image manipulation, aspect-ratio preservation, format conversion (WebP/JPEG), and thumbnail generation. Complex pipelines like OpenCV, `rembg`, Real-ESRGAN, and Segment Anything should be deferred or omitted to prevent dependency bloat, binary incompatibilities, and excessive RAM footprint.
5. **Feedback & Agent Learning Without Retraining:**
   Merchant approvals and rejections can be learned dynamically through the existing `store_memories` and `description_proposals` MongoDB collections via `app/agent/memory_service.py`. When a merchant rejects an image (e.g., "pot looks fake" or "background too dark"), the system converts that structured critique into persistent negative prompts and store-level styling rules, avoiding expensive model fine-tuning.
6. **No Structural Rewrite Needed:**
   The agent requires zero modifications to existing database schemas, GraphQL mutations, or router signatures. The new image-generation module can sit neatly inside `app/services/image_generation/` as a modular worker, directly reusing the existing proposal lifecycle, bulk job runner, and Shopify client.

---

## 2. Actual Project Architecture

The application is structured into decoupled frontend, backend, agent intelligence, data access, and external integration layers:

```mermaid
flowchart TD
    subgraph Frontend["React 18 + Polaris Frontend (Vite)"]
        UI[AgentChat.jsx / ChatMessage.jsx]
        IPC[ImageProposalCard.jsx (Prompt View)]
        PC[ProposalCard.jsx (Media Diff & Approval)]
        MPC[MissingProductsCard.jsx]
    end

    subgraph API["FastAPI Backend (app/main.py)"]
        R_Chat["/api/v1/message (agent_chat_routes.py)"]
        R_Confirm["/api/v1/confirm (agent_chat_routes.py)"]
        R_Prop["/api/v1/proposals (routes.py)"]
        StaticMount["/static/generated_images (StaticFiles)"]
    end

    subgraph AgentEngine["Agent Orchestration Engine"]
        Router["Intent Router (intent_router.py)"]
        Orchestrator["Agent Orchestrator (orchestrator.py)"]
        Planner["Planner & Task Manager (task_manager.py)"]
        MemSvc["Memory Service (memory_service.py)"]
        PromptBuilder["Image Prompt Builder (image_prompt_builder.py)"]
        BulkSvc["Bulk Job Service (bulk_job_service.py)"]
    end

    subgraph Proposals["Proposal Lifecycle & Governance"]
        PropBuilder["Proposal Builder (builder.py)"]
        PropExecutor["Proposal Executor (executor.py)"]
        PropVerifier["Proposal Verifier (verifier.py)"]
    end

    subgraph ShopifyIntegration["Shopify Admin GraphQL Client"]
        Client["ShopifyClient (client.py)"]
        Scanner["Catalog Scanner (catalog_scanner.py)"]
        Mutations["Mutations (create_product_media, update_product_fields)"]
    end

    subgraph Persistence["MongoDB Atlas / Local"]
        Col_Props[("description_proposals")]
        Col_Tasks[("agent_tasks")]
        Col_Bulk[("bulk_jobs")]
        Col_Mem[("store_memories")]
        Col_Rules[("merchant_rules")]
        Col_Conn[("shopify_connections")]
    end

    UI -->|POST /api/v1/message| R_Chat
    UI -->|POST /api/v1/confirm| R_Confirm
    R_Chat --> Router --> Orchestrator
    Orchestrator --> MemSvc
    Orchestrator --> BulkSvc
    Orchestrator --> PromptBuilder
    Orchestrator --> PropBuilder
    R_Confirm --> PropExecutor
    PropExecutor --> Mutations --> Client
    PropExecutor --> PropVerifier --> Client
    PropBuilder --> Col_Props
    PropExecutor --> Col_Props
    MemSvc --> Col_Mem
    BulkSvc --> Col_Bulk
    StaticMount -.->|Serves previews| UI
```

### Architectural Flow of an Image Request Today:
1. **Merchant Instruction:** The merchant types *"Improve image for product X"* or *"Generate image prompts for products with missing images"*.
2. **Intent Classification (`app/agent/intent_router.py`):**
   - Wording is normalized (`normalize_message`).
   - `classify_intent` detects `mentions_image` (regex pattern: `images?|photos?|media|alt-text|photography|...`).
   - Flags request with `is_image_request = True`, `improvement_type = "image"`, and `target_fields = ["media"]`.
3. **Execution Branch (`app/agent/service.py` & `app/agent/workflows/image_workflow.py`):**
   - Resolves active store context (`application_id`, `shop_domain`).
   - Fetches live product record via `ShopifyClient.get_product_by_id`.
   - Runs vision or heuristic analysis (`ImageService.analyze_existing_images_vision`).
   - Builds dynamic prompt via `generate_ai_image_prompt` (using Gemini text client or deterministic fallback).
   - Generates read-only proposal document in `description_proposals` with `status: "prompt_generated"` and `proposed_updates: {}`.
4. **Frontend Presentation (`frontend/src/components/agent/ChatMessage.jsx`):**
   - Inspects proposal: detects `improvement_type === "image"`.
   - Renders `ImageProposalCard.jsx` displaying Current Shopify Media, Tailored Photography Prompt, Negative Prompt, Recommended Alt Text, and a "Copy Image Prompt" button.

---

## 3. Existing Image Functionality Audit

| File | Actual Responsibility | Core Functions / Classes | Inputs & Outputs | Where & How Called | Functional Status | Reuse / Extension Strategy |
|---|---|---|---|---|---|---|
| `app/agent/workflows/image_workflow.py` | Orchestrates single-product image proposal creation (currently prompt-only). | `create_dedicated_image_proposal()` | **In:** `product_id`, `shopify_client`, `proposal_collection`, `task_id`, `message`, `product_data`.<br>**Out:** Proposal dict with `prompt`, `status: "prompt_generated"`, `is_read_only: True`. | Called by `app/agent/service.py:create_proposal` when `improvement_type == "image"`. | **100% Functional** (as prompt generator). | **EXTEND**: Add optional generation flag (`generate_image=True`) to populate `proposed_updates.media` when image generation is enabled. |
| `app/agent/image_service.py` | Legacy/alternative image proposal generator with botanical/fact fallback. | `prepare_product_image_proposal()` | **In:** `product`, `message`, `verified_facts`.<br>**Out:** Dict with `concepts`, `generation_prompt`, `reason`, `has_prompt_only: True`. | Called in secondary recommender paths. | **Functional** (concept generator). | **REUSE**: Extract scene concept structure (Studio, Detail Macro, Lifestyle) for multi-angle generation prompts. |
| `app/services/image_generator_service.py` | Vision inspection and image readiness auditing. | `ImageService.analyze_existing_images_vision()`, `ImageService._heuristic_image_analysis()`, `generate_product_image()` | **In:** `product`, `image_urls`.<br>**Out:** Dict with `scores` (sharpness, lighting, background, overall), `is_weak`, `issues`, `strengths`. | Called by `image_workflow.py` line 76 to evaluate image health. | **Functional** (Vision & heuristic auditing). Note: `generate_product_image()` raises `ImageGenerationError`. | **EXTEND**: Keep vision analysis untouched; implement concrete backend in `generate_product_image()` or delegate to new module. |
| `app/services/image_prompt_builder.py` | Commercial prompt assembly from verified Shopify catalog data. | `generate_ai_image_prompt()`, `build_ecommerce_image_prompt()` | **In:** `product`, `merchant_preferences`, `image_analysis`, `variation_seed`.<br>**Out:** Dict with `prompt`, `negative_prompt`, `alt_text`, `status`. | Called by `image_workflow.py` and `image_service.py`. | **100% Functional** with fallback logic. | **REUSE DIRECTLY**: Excellent grounded prompt builder; enforces negative constraints and verified product identity without inventing traits. |
| `app/agent_guides/image/analyzer.py` | Visual merchandising gap analyzer based on catalog completeness. | `ImageAnalyzer.analyze()` | **In:** `product`.<br>**Out:** Dict with `missing_angles` (hero, lifestyle, macro), `evaluation`. | Called by `ImageRecommender` during guidance synthesis. | **100% Functional**. | **REUSE DIRECTLY**: Identifies which angles to generate for products missing images. |
| `app/agent_guides/image/evaluator.py` | Classifies photography coverage as MISSING, WEAK, or GOOD. | `ImageEvaluator.evaluate()` | **In:** `product`.<br>**Out:** Dict with `status`, `image_count`, `missing_alt_count`, `issues`, `strengths`. | Called by `ImageAnalyzer` and catalog auditors. | **100% Functional**. | **REUSE DIRECTLY**: Fast, deterministic image coverage audit. |
| `app/agent_guides/image/recommender.py` | Generates text guidance explaining photographic standards to merchants. | `ImageRecommender.recommend()`, `format_guidance()` | **In:** `product`.<br>**Out:** Merchandising guidance dict with structured recommendations. | Called during merchant recommendations. | **100% Functional**. | **REUSE DIRECTLY**: Text advice engine. |
| `app/agent/memory_service.py` | Stores merchant guidelines, approved styles, and feedback. | `retrieve_store_context_for_product()`, `learn_from_merchant_instruction()`, `learn_from_proposal_approval()`, `learn_from_merchant_feedback()` | **In:** `application_id`, `shop_domain`, `product`, `message`, `feedback_text`.<br>**Out:** Dict with `active_rules`, `relevant_memories`, `prompt_context`. | Called across `orchestrator.py` during approval, rejection, and chat. | **100% Functional**. | **EXTEND**: Add image-specific extraction rules to `learn_from_merchant_feedback` and memory search. |
| `app/agent/proposals/builder.py` | Whitelist enforcement and proposal generation. | `APPROVABLE_PRODUCT_FIELDS`, `create_shopify_facts_proposal()`, `create_description_proposal()` | **In:** `product_id`, `updates`, `evidence`.<br>**Out:** Persisted proposal document. | Called by `service.py` and workflow modules. | **100% Functional**. | **REUSE DIRECTLY**: Whitelist already includes `"media"`. |
| `app/agent/proposals/executor.py` | State-locking and mutation execution for merchant-approved proposals. | `approve_description_proposal()`, `_resolve_proposal_store()` | **In:** `proposal_id`, `application_id`, `shop_domain`, `approved_fields`.<br>**Out:** Applied status dict and verification result. | Called by `/api/v1/proposals/{id}/approve` and `/api/v1/confirm`. | **100% Functional**. | **REUSE DIRECTLY**: Enforces pre-mutation state locking (`update_started`), prevents double mutations, executes via `shopify_client.update_product_fields`. |
| `app/agent/proposals/verifier.py` | Reconciles Shopify live state against approved proposal updates. | `_compare_approved_fields()`, `verify_proposal_update()` | **In:** `product`, `updates`.<br>**Out:** Read-back matching status dict. | Called post-mutation and via reconciliation endpoints. | **100% Functional**. Lines 57–98 already have dedicated media verification! | **REUSE DIRECTLY**: Already matches `altText` and URL patterns in `featuredImage`, `images.nodes`, and `media.nodes`. |
| `app/shopify/client.py` | Main Shopify GraphQL client. | `ShopifyClient.create_product_media()`, `update_product_fields()`, `get_product_by_id()` | **In:** GraphQL queries/mutations, variables.<br>**Out:** GraphQL data dict or raw response. | Central client used by all agent operations. | **100% Functional**. | **REUSE DIRECTLY**: Already exposes `create_product_media`. |
| `app/services/bulk_job_service.py` | Manages batched catalog-wide proposal generation and tracking. | `BulkJobService.create_or_resume_bulk_job()`, `process_next_batch()` | **In:** `task_id`, `candidates`, `create_proposal_fn`, `batch_size`.<br>**Out:** Progress dict with `completed_product_ids`, `failed_product_ids`, `proposal_ids`. | Called by orchestrator during bulk catalog improvements. | **100% Functional**. | **REUSE DIRECTLY**: Supports batching, state resume, duplicate proposal prevention, and serialization. |

---

## 4. Identify All Reusable Functions

Existing functions already fulfill over 85% of the plumbing required for AI image generation.

### Existing Functionality Reuse Matrix

| Existing Function / File | Current Purpose | Reuse Directly? | Required Extension | Risk / Considerations |
|---|---|---|---|---|
| `ShopifyClient.get_product_by_id` (`app/shopify/client.py`) | Fetches complete product details including `images` and `featuredImage`. | **REUSE** | None | Low. Fast, single-call GraphQL query. |
| `ImageEvaluator.evaluate` (`app/agent_guides/image/evaluator.py`) | Flags 0-image products (`MISSING`) and 1–2 image products (`WEAK`). | **REUSE** | None | Zero risk. Deterministic and fully covered by tests. |
| `generate_ai_image_prompt` (`app/services/image_prompt_builder.py`) | Builds commercial studio prompt from verified product facts. | **REUSE** | None | Low. Has automatic fallback to deterministic facts prompt. |
| `ImageAnalyzer.analyze` (`app/agent_guides/image/analyzer.py`) | Identifies missing image perspectives (hero, lifestyle, detail). | **REUSE** | None | Zero risk. Pure logic. |
| `APPROVABLE_PRODUCT_FIELDS` (`app/agent/proposals/builder.py`) | Whitelist of mutable fields: `{"title", "descriptionHtml", "productType", "tags", "seo", "media"}`. | **REUSE** | None | `"media"` is already in the whitelist. |
| `create_product_media` (`app/shopify/mutations.py`) | Executes Shopify `productCreateMedia` GraphQL mutation. | **REUSE** | None | Low. Requires a publicly reachable HTTPS image source or staged upload. |
| `_compare_approved_fields` (`app/agent/proposals/verifier.py`) | Read-back verification of media altText and image presence. | **REUSE** | None | Verified in `test_22_image_intent_and_media_workflow.py`. |
| `BulkJobService.create_or_resume_bulk_job` (`app/services/bulk_job_service.py`) | Tracks multi-product batching, resumes interrupted jobs, avoids duplicates. | **REUSE** | None | Already handles `improvement_type == "image"`. |
| `retrieve_store_context_for_product` (`app/agent/memory_service.py`) | Injects active rules and merchant preferences into prompt context. | **REUSE** | None | Prevents prompt bloat with top-K relevance limits. |
| `learn_from_merchant_feedback` (`app/agent/memory_service.py`) | Stores merchant critique and corrections in MongoDB `store_memories`. | **EXTEND** | Tag image-specific feedback with `image_style` or `negative_prompt`. | Low risk. Pure additive tagging. |
| `create_dedicated_image_proposal` (`app/agent/workflows/image_workflow.py`) | Creates proposal document in `description_proposals`. | **EXTEND** | Set `proposed_updates: {"media": {"url": ..., "altText": ...}}` when image is actually generated. | Must keep backward compatibility for prompt-only requests. |
| `ImageService.analyze_existing_images_vision` (`app/services/image_generator_service.py`) | Inspects existing image quality using Gemini Vision or heuristics. | **REUSE** | None | Stable heuristic fallback if Vision API key is absent. |

---

## 5. Python Image-Processing Library Assessment

| Library | Installed? | Used in Repo? | Actually Needed? | CPU & RAM Requirements | Requires Weights? | Requires GPU? | Integration Complexity | Additional Risks | Production Viability |
|---|---|---|---|---|---|---|---|---|---|
| **Pillow (PIL)** | No | No | **YES (Essential)** | Minimal (10–50 MB RAM, fast on CPU). | No | No | Low (`pip install pillow`). | None. Mature C-backed imaging library. | **Production Standard** for e-commerce image resizing, format conversion (PNG $\to$ WebP/JPEG), aspect ratios, and compression. |
| **OpenCV (`opencv-python-headless`)** | No | No | **OPTIONAL / DEFERRED** | Moderate (60–120 MB RAM, fast CPU matrix operations). | No | No | Low to Medium. | Binary bloat (~60 MB package); conflicts if GUI dependencies pulled. | Viable if using `opencv-python-headless` strictly for Laplacian variance blur detection. Can be deferred since Pillow can compute basic edge variance. |
| **rembg** | No | No | **OPTIONAL / DEFERRED** | High (500 MB–1.2 GB RAM, 3–10s per image on CPU). | Yes (`u2net.onnx` ~176 MB). | Recommended for speed; CPU works but is slow. | Medium (`onnxruntime` dependency). | High memory spike on low-RAM machine; ONNX runtime installation overhead. | Good for cutouts, but recommended for Phase 2 after core image generation is stabilized. |
| **Real-ESRGAN** | No | No | **DO NOT IMPLEMENT** | Very High (1–2+ GB RAM, 30–90s per image on CPU). | Yes (60–100 MB PyTorch weights). | Practically requires dedicated CUDA GPU. | High (requires PyTorch + Torchvision). | Extreme CPU lockup on host machine; massive package weight. | Not suitable for entry-level integrated graphics hardware. Standard diffusion outputs (512x512, 1024x1024) are sufficient. |
| **Segment Anything (SAM / SAM 2)** | No | No | **DO NOT IMPLEMENT** | Extreme (2–4+ GB RAM, heavy CPU/RAM). | Yes (350 MB to 2.4 GB weights). | Requires dedicated GPU with $\ge$8 GB VRAM. | High. | PyTorch dependency conflicts; excessive compute overhead for basic product shots. | Unnecessary for standard commercial product photography. |

### Minimum Practical Dependency Set Recommendation:
- **`Pillow >= 10.2.0`** is the **only** required image-processing package for Phase 1.
- Do **not** install OpenCV, rembg, Real-ESRGAN, or SAM in the core application during initial rollout.

---

## 6. AI Image-Generation Model Assessment

The project must operate **without paid APIs**, paid subscriptions, or purchasing hardware.

### Hardware Feasibility Analysis on Host Machine:
- **Host Specs:** Entry-level integrated graphics (shared system memory), no dedicated NVIDIA CUDA GPU VRAM.
- **CPU Inference Reality:**
  - Standard Stable Diffusion 1.5 (50 steps) via PyTorch CPU takes **90 to 240 seconds per image** and consumes 100% of CPU cores.
  - Accelerated 1-to-4 step distilled models (such as **SD-Turbo** or **LCM-LoRA on SD 1.5**) can generate a 512x512 image on a modern multi-core CPU in **12 to 28 seconds**.
  - **Verdict:** Local CPU inference is **feasible for single-image background generation or development verification**, but will choke the machine if used for real-time concurrent bulk catalog runs.

### Open-Weight Model Evaluation:

| Model Architecture | License (Commercial Use) | Weights Size | Min System RAM | VRAM (if GPU available) | CPU Generation Time (512x512) | Suitability for Host PC |
|---|---|---|---|---|---|---|
| **Stable Diffusion 1.5 (Standard)** | CreativeML OpenRAIL-M (Commercial permitted with standard restrictions) | ~4.0 GB | 8 GB | 4 GB | 90–180 seconds | Low for real-time; acceptable for asynchronous background tasks. |
| **SD 1.5 + LCM-LoRA (Latent Consistency)** | CreativeML OpenRAIL-M (Commercial permitted) | ~4.2 GB (SD 1.5 base + 135 MB LoRA) | 8 GB | 4 GB | **15–25 seconds (4 steps)** | **Highest Practical Fit for Local CPU**. Fast step count, reasonable quality. |
| **SD-Turbo** | Non-Commercial Research Only | ~2.5 GB | 8 GB | 4 GB | 10–18 seconds (1 step) | **Do Not Implement for Commercial Store**. License prohibits commercial use. |
| **SDXL-Lightning (4-step)** | OpenRAIL++ (Commercial permitted) | ~6.5 GB | 16 GB | 8 GB | 60–120 seconds | Heavy memory consumption; risk of Out-Of-Memory (OOM) on entry-level host. |
| **Flux.1-schnell** | Apache 2.0 (Commercial permitted) | ~23 GB (BF16) / 12 GB (GGUF/Q4) | 16–32 GB | 12+ GB | Not feasible on CPU without 32GB RAM | **Do Not Implement Locally**. Far too heavy for host PC. |

### Free Compute Strategy (Kaggle GPU vs. Production Deployment):
1. **Kaggle Free GPU Environment (30 hrs/week NVIDIA T4 16GB):**
   - **Role:** Experimentation, prompt tuning, comparing LCM vs. SDXL-Lightning, and offline batch generation.
   - **Integration:** Run a standalone experiment script in Kaggle that reads product data exported from the agent, tests generation parameters, and outputs sample images.
   - **Production Limitation:** Kaggle notebooks terminate after idle periods (40–60 mins) or 12 hours max. Storage is ephemeral (weights and files are wiped upon session restart). Outbound tunnel ports (ngrok) violate Kaggle terms if hosted as persistent public web servers. **Kaggle cannot be used as a permanent 24/7 production backend for Shopify webhooks.**
2. **Local Backend Strategy (Zero External Cost):**
   - Use **SD 1.5 with LCM-LoRA** or ONNX-optimized runtime for lightweight, single-image local generation in the background.
   - For bulk operations (e.g. 20 products), the agent queues the work in `bulk_jobs` and executes items sequentially with a non-blocking background worker (`asyncio.to_thread` or worker thread pool), throttling CPU priority to prevent freezing the FastAPI server.

---

## 7. Merchant Feedback and Agent Learning Architecture

Merchant feedback must improve future images **without retraining or fine-tuning weights**.

### Feedback Loop Mechanism:

```mermaid
flowchart LR
    subgraph MerchantAction["Merchant Review"]
        GenImg["Generated Image Preview"]
        Decision{"Approve or Reject?"}
        Reason["Merchant Reason: 'Plant looks fake, pot is wrong'"]
    end

    subgraph MemoryCapture["Agent Memory Engine"]
        MemSvc["memory_service.py"]
        Extractor["Structured Entity & Feedback Extractor"]
        Storage[("store_memories Collection")]
    end

    subgraph FutureGeneration["Future Image Generation"]
        TargetProd["New Product Request"]
        ContextRetriever["retrieve_store_context_for_product()"]
        PromptAssembler["image_prompt_builder.py"]
        NegativeInjector["Negative Prompt & Styling Injector"]
        FinalPrompt["Tailored, Learned Prompt"]
    end

    GenImg --> Decision
    Decision -->|Approve| MemSvc
    Decision -->|Reject + Feedback| Reason --> MemSvc
    MemSvc --> Extractor --> Storage
    TargetProd --> ContextRetriever
    Storage --> ContextRetriever
    ContextRetriever --> PromptAssembler
    PromptAssembler --> NegativeInjector --> FinalPrompt
```

### Feedback-Based Learning Specifications:
1. **What is Persisted per Generation Event:**
   In `description_proposals` and `store_memories`:
   - `store`: Resolved shop domain (`*.myshopify.com`).
   - `product_id`: Target Shopify product GID.
   - `product_type` & `category`: Domain classification (e.g., "Ceramics", "Apparel", "Houseplants").
   - `original_prompt`: The positive generation prompt.
   - `negative_prompt`: Active negative constraints.
   - `model_name`: Model identifier (e.g., `sd15-lcm-v1`).
   - `generation_params`: `{"steps": 4, "guidance_scale": 1.5, "seed": 42189}`.
   - `generated_image_url`: Local or staged URL of the generated candidate.
   - `decision`: `"approved"` or `"rejected"`.
   - `rejection_reason`: Merchant's raw input (e.g., *"white background too harsh, prefer warm natural wooden surface"*).
   - `timestamp`: UTC ISO timestamp.
2. **Reuse Existing MongoDB Collections vs. New Collections:**
   - **REUSE `store_memories`:** Already supports `memory_type="feedback_correction"`, store scoping, relevance keyword search, and credential sanitization.
   - **REUSE `description_proposals`:** Already holds full before-and-after snapshots, proposal versioning, and status transitions.
   - **Genuine Need for New Collection?** **NO.** Creating a separate collection introduces synchronization risks. Enhancing the existing `store_memories` document schema with an `image_feedback` sub-object or dedicated tag is completely sufficient.
3. **Store-Specific Isolation:**
   All queries strictly filter by `{"application_id": application_id, "store": shop_domain}`. Store A's preference for dark moody backgrounds will never pollute Store B's clean minimalist nursery catalog.
4. **How Feedback Dynamically Influences Prompts:**
   - When `learn_from_merchant_feedback` receives *"pot looks artificial"*, it registers:
     - Rule Tag: `plants`, `pots`.
     - Positive Guideline: *"Preserve authentic ceramic / terracotta texture for plant containers."*
     - Negative Additions: *"No plastic sheen, no synthetic artificial pots."*
   - During the next run of `generate_ai_image_prompt`, `retrieve_store_context_for_product` fetches relevant memories and automatically appends these constraints to the prompt.
5. **Handling Conflicting Preferences & Scope Guardrails:**
   - Feedback is scoped by **product tags and categories** rather than global store defaults. A preference for a "wooden background" for kitchenware will not be applied to apparel.
   - A recency-weighted top-K mechanism (already built in `store_memory.py:search_relevant_memories`) prioritizes recent merchant decisions over older ones.

---

## 8. Future Image-Generation Architecture

The module must be cleanly isolated within the existing `app/` hierarchy without creating a second app or secondary database.

### Proposed Architecture & Module Responsibilities:

```
app/
├── services/
│   ├── image_generation/                 # [NEW] Independent image module
│   │   ├── __init__.py
│   │   ├── config.py                     # Model paths, device selector (CPU/DirectML), defaults
│   │   ├── generator.py                  # Model loader & inference wrapper (Diffusers / ONNX)
│   │   ├── processor.py                  # Pillow image processing (resize, format, optimize)
│   │   ├── storage.py                    # Local filesystem management in static/generated_images
│   │   └── validator.py                  # Aspect ratio, dimension, and quality checks
│   ├── image_prompt_builder.py           # [REUSE] Existing prompt builder
│   └── bulk_job_service.py               # [REUSE] Existing bulk batch orchestrator
├── agent/
│   ├── workflows/
│   │   └── image_workflow.py             # [EXTEND] Connect prompt builder to generator
│   └── proposals/
│       ├── builder.py                    # [REUSE] Whitelist enforcement
│       ├── executor.py                   # [REUSE] Mutation execution
│       └── verifier.py                   # [REUSE] Shopify read-back verification
```

### Core Responsibilities:
1. **`config.py`:** Reads `IMAGE_MODEL_NAME`, `IMAGE_GENERATION_DEVICE` (defaults to `cpu`), and paths.
2. **`generator.py`:** Lazily loads model pipeline into memory only upon request; provides `generate_image(prompt, negative_prompt, seed, steps)` interface.
3. **`processor.py`:** Takes raw PIL Image, ensures standard e-commerce dimensions (e.g., 1024x1024 or 2048x2048), converts to high-quality WebP or JPEG, applies compression to keep file size under Shopify's 20MB limit.
4. **`storage.py`:** Saves to `static/generated_images/{store_domain}/{clean_product_id}_{hash}.webp` and returns the local static URL path (`/static/generated_images/...`).
5. **`validator.py`:** Validates resolution, ensures non-empty image data, checks contrast and basic clarity.

---

## 9. Complete Merchant Workflow Analysis

### Step-by-Step Scenario:
**Merchant Command:** *"Generate professional images for all 20 products with missing images."*

```mermaid
sequenceDiagram
    autonumber
    actor Merchant
    participant Agent as Agent Chat & Orchestrator
    participant Bulk as BulkJobService
    participant Prompt as ImagePromptBuilder
    participant Gen as Image Generator & Pillow
    participant DB as MongoDB (bulk_jobs / proposals)
    participant UI as React UI (Polaris)
    participant Shopify as Shopify Admin GraphQL

    Merchant->>Agent: "Generate professional images for all 20 products with missing images"
    Agent->>Shopify: Scan catalog / query products with image_count == 0
    Shopify-->>Agent: Returns 20 matching product records
    Agent->>Bulk: create_or_resume_bulk_job(candidates, batch_size=5)
    Bulk->>DB: Save job state (20 candidates, index=0)
    
    loop For each batch (e.g. 5 products)
        Bulk->>Prompt: Build product-specific prompt from verified facts
        Prompt-->>Bulk: Returns detailed studio prompt
        Bulk->>Gen: Generate candidate image (LCM/SD) + Pillow optimize
        Gen-->>Bulk: Generated image stored locally in /static/generated_images/
        Bulk->>DB: Insert Proposal (proposed_updates.media = {url, altText}, status="pending")
    end

    Bulk-->>Agent: Batch complete (proposals prepared)
    Agent-->>UI: Display Batch Review: Cards showing Generated Previews + Approve / Reject
    
    Merchant->>UI: Clicks "Approve" on Product A
    UI->>Agent: POST /api/v1/proposals/{id}/approve
    Agent->>Shopify: productCreateMedia mutation (upload image to product)
    Shopify-->>Agent: Media created (status: UPLOADED/PROCESSING)
    Agent->>Shopify: Read-back verification (verifier.py)
    Shopify-->>Agent: Verified media attached
    Agent->>DB: Update proposal status: "verified"
    Agent->>Merchant: "Product A image successfully updated and verified in Shopify!"
```

### Edge-Case Handling & Robustness Analysis:

1. **What happens if one product fails?**
   `BulkJobService.process_next_batch` wraps each product in an isolated `try/except`. A single generation or prompt failure appends the product ID to `failed_product_ids`, records the failure explanation, and continues processing the remaining 19 products. The job never aborts midway.
2. **What happens if all images fail?**
   The job transitions to `status: "completed"` with `failed_product_ids` containing all 20 items. The agent returns a clear failure summary banner in the UI with detailed error notes (e.g., CPU timeout or memory limit) and a "Retry Batch" button.
3. **What happens if Shopify upload succeeds but verification fails?**
   Shopify media processing is asynchronous; when an image is first created via `productCreateMedia`, its status may temporarily be `PROCESSING`. `verifier.py` (lines 85–92) explicitly recognizes `m.get("status") in ("UPLOADED", "PROCESSING", "READY")` as a valid in-flight match. If read-back fails completely after timeout, the proposal status becomes `verification_required` with no retry mutation sent, preventing duplicate uploads.
4. **How duplicate uploads are prevented?**
   - In MongoDB, pending proposals are uniquely keyed by `(product_id, store, improvement_type)`. If a proposal already exists for that product, the bulk job adopts the existing proposal rather than generating duplicates.
   - In `executor.py`, an atomic MongoDB `$set` with `approval_status: "update_started"` locks the proposal before calling Shopify.
5. **How jobs resume after interruptions?**
   `BulkJobService.create_or_resume_bulk_job` searches for an active job with `{"task_id": task_id, "status": "in_progress"}`. It resumes from `current_index`, automatically skipping all `completed_product_ids`.
6. **How merchant cancellation works?**
   The merchant can issue *"Cancel job"*, which triggers `bulk_jobs.update_one({"_id": job_id}, {"$set": {"status": "cancelled"}})`. Active batch items complete, but no subsequent batches are dequeued.
7. **Storage and generation limits:**
   - Enforce an environment ceiling: `MAX_GENERATED_IMAGES_PER_JOB = 10` and `MAX_DISK_STORAGE_MB = 1024`.
   - Old temporary preview images older than 7 days can be pruned via a simple cleanup utility.

---

## 10. Existing Frontend Integration

### Current Frontend State in `frontend/src/`:
1. **`ImageProposalCard.jsx` (`frontend/src/components/agent/ImageProposalCard.jsx`):**
   - **Current State:** Designed exclusively for prompt copy-pasting (`promptStatus`, `handleCopyPrompt`, `View Product in Shopify ↗`).
   - **Missing:** Does not display a generated AI image preview or Approve/Reject buttons because it expects `is_read_only === true`.
2. **`ProposalCard.jsx` (`frontend/src/components/agent/ProposalCard.jsx`):**
   - **Current State:** Contains fully functional media display logic (lines 163–230)! If `proposed_updates.media` has a `url`, it renders:
     - Side-by-side comparison: "Current Shopify Image" vs. "Proposed Image & Alt Text".
     - Action buttons: "Approve Changes" and "Reject".
     - Evidence badges and field reasons.
3. **`ChatMessage.jsx` (`frontend/src/components/agent/ChatMessage.jsx`):**
   - Lines 322–335 check:
     ```javascript
     const isImage = prop.improvement_type === 'image' || ...;
     if (isImage) {
       return <ImageProposalCard ... />
     }
     ```
   - Currently routes *all* image proposals to `ImageProposalCard`.

### Frontend Integration Plan (Zero Framework or CSS Changes):
- **Option A (Preferred & Cleanest):** Extend `ImageProposalCard.jsx` to check if `proposal.generated_image_url` or `proposal.proposed_updates?.media?.url` exists.
  - If present: Render the generated image preview, alt text, and the Polaris `<Button variant="primary" onClick={() => onConfirm(taskId, true)}>Approve & Upload to Shopify</Button>` and `<Button tone="critical" onClick={() => onConfirm(taskId, false)}>Reject</Button>`.
  - If absent (prompt-only): Render the existing prompt copy box.
- **Bulk Progress Display:** `ChatMessage.jsx` (lines 293–319) already has a Polaris `Job Progress` banner with a *"Process next batch →"* button. This works out-of-the-box for multi-product image jobs.

---

## 11. API and Database Impact

### Existing Endpoints Assessment:

| Endpoint | Method | Current Purpose | Request / Response | Reusability for Image Generation |
|---|---|---|---|---|
| `/api/v1/message` | `POST` | Primary conversational interaction with agent. | **Req:** `AgentMessageRequest` (`message`, `conversation_id`, `task_id`).<br>**Resp:** Task status, chat message, inline proposals. | **REUSE DIRECTLY**. Natural-language image commands route seamlessly here. |
| `/api/v1/confirm` | `POST` | Merchant approval/rejection of proposal. | **Req:** `AgentConfirmationRequest` (`task_id`, `approved`, `feedback`).<br>**Resp:** Execution result, verified Shopify status. | **REUSE DIRECTLY**. Approves media proposals and triggers upload. |
| `/api/v1/proposals` | `GET` | Lists store proposals filtered by status. | Query params: `status`, `product_id`, `limit`. | **REUSE DIRECTLY**. Returns media proposals. |
| `/api/v1/proposals/{id}/approve` | `POST` | REST approval endpoint for a single proposal. | Path param: `proposal_id`.<br>**Resp:** Updated product data, verification result. | **REUSE DIRECTLY**. Executes `create_product_media`. |
| `/api/v1/proposals/{id}/reject` | `POST` | Rejection of proposal with optional feedback. | Path param: `proposal_id`. | **REUSE DIRECTLY**. Captures feedback for learning without Shopify mutation. |
| `/static/generated_images` | `GET` | Mounted static directory in `main.py:27`. | Static file serving. | **REUSE DIRECTLY**. Already mounted for serving generated images. |

### Are New Endpoints Genuinely Necessary?
- **NO new mandatory endpoints are required.** The entire lifecycle (request, generation, preview delivery, approval, and rejection) fits cleanly within `/api/v1/message`, `/api/v1/confirm`, and static asset serving.
- *(Optional)* `/api/v1/images/generate` could be added in a future phase if an external client wants a direct REST endpoint outside of the conversational chat flow.

### MongoDB Impact:
- **`description_proposals` collection:**
  - **No schema migration needed.** Document stores `improvement_type: "image"`, `proposed_updates: {"media": {"url": "...", "altText": "..."}}`, `image_analysis`, `generation_params`.
- **`store_memories` collection:**
  - **No schema migration needed.** Document stores learned preferences with `memory_type: "brand_preference"` or `"feedback_correction"`.
- **`bulk_jobs` collection:**
  - **No schema migration needed.** Already tracks candidate products, current index, and proposal IDs.

---

## 12. Testing and Risk Assessment

### Existing Test Coverage Audit:
- **`tests/test_22_image_intent_and_media_workflow.py` (425 lines):**
  - Verifies intent detection for image modifications (`test_intent_image_change_hanging_pot`).
  - Verifies `APPROVABLE_PRODUCT_FIELDS` includes `"media"`.
  - Verifies `validate_and_build_product_input` validates media structure and rejects invalid URLs.
  - Verifies `create_product_media` GraphQL mutation execution.
  - Verifies read-back verification matches media when altText or URL aligns.
  - Verifies read-back verification fails on media mismatch.
- **`tests/test_image_improvement_workflow.py` (564 lines):**
  - Verifies missing image detection and weak image detection.
  - Verifies dynamic prompt generation from verified facts.
  - Verifies bulk prompt generation across multi-product catalog.
  - Verifies dedicated prompt proposal is strictly read-only (`test_dedicated_image_proposal_is_strictly_read_only`).
  - Verifies automatic image generation is currently disabled (`test_no_automatic_image_generation_invocation`).
- **`tests/test_09_approval_workflow.py` & `test_bulk_approval_flow.py`:**
  - Verifies approval, rejection, idempotency, and pre-mutation state locking.

### Missing Test Cases for Image Generation:
1. Unit test verifying generated image file creation in `static/generated_images/` with valid headers and dimensions.
2. Unit test verifying Pillow image optimization (format conversion to WebP and size compression).
3. Integration test for proposal creation with active `proposed_updates.media` (transition from read-only to actionable proposal).
4. Unit test verifying merchant rejection feedback updates prompt negative constraints in subsequent runs.
5. Unit test verifying timeout and graceful failure when image generator exceeds allowable time limits.

### Integration Risks & Mitigations:
- **Risk 1: Local Server Starvation on Host CPU.**
  - *Mitigation:* Offload generation to `asyncio.to_thread` with a worker concurrency limit of 1. Never generate multiple images in parallel on CPU.
- **Risk 2: Shopify Inability to Fetch `localhost` Static URLs.**
  - *Mitigation:* Shopify's `productCreateMedia` requires a publicly reachable HTTPS URL. For local development/testing without a tunnel (ngrok/Cloudflare), unit tests mock the mutation, or the system uses Shopify's `stagedUploadsCreate` API.
- **Risk 3: Model Weight Bloat.**
  - *Mitigation:* Keep weights strictly in user cache (`~/.cache/huggingface/`) and exclude all `.safetensors`, `.bin`, `.pt`, and `.onnx` files in `.gitignore`.

---

## 13. Security, GitHub and Deployment Considerations

### Repository & GitHub Safety:
- **`.gitignore` Audit:**
  - Currently ignores `.env`, `*.log`, `__pycache__`, `node_modules/`, `dist/`.
  - **Required Addition:** Must explicitly ensure model weight directories and generated image caches are ignored:
    ```gitignore
    # Generated images and AI models
    static/generated_images/*
    !static/generated_images/.gitkeep
    models/
    *.safetensors
    *.bin
    *.onnx
    *.pt
    ```
- **Secret Handling:**
  - No API keys or Shopify access tokens are stored in plain text or committed to Git. `ShopifyAuthManager` and `token_encryption.py` handle credentials securely with Fernet encryption.

### Deployment Assessment:
- The existing container (`Dockerfile` based on `python:3.12-slim`) does not include CUDA libraries.
- Adding heavy packages like `torch` with CUDA (+2.5 GB) would balloon the container image size from ~300 MB to over 3.5 GB.
- Keeping image processing to `Pillow` maintains a lean Docker image. If local CPU diffusion is bundled, use CPU-only wheels (`--extra-index-url https://download.pytorch.org/whl/cpu`) to avoid multi-gigabyte CUDA bloat.

---

## 14. Potential Integration Conflicts

1. **`test_no_automatic_image_generation_invocation` in `test_image_improvement_workflow.py`:**
   - This test asserts that calling `ImageService.generate_product_image` raises `ImageGenerationError`.
   - *Conflict:* When actual generation is implemented, modifying `ImageService` directly could break this regression test.
   - *Resolution:* Keep `ImageService.generate_product_image` untouched or gate it behind a feature flag (`ENABLE_BUILTIN_IMAGE_GENERATION=False` by default in test suite).
2. **`is_read_only` Flag in Proposals:**
   - Existing code treats `improvement_type == "image"` as read-only (`is_read_only: True`).
   - *Resolution:* Introduce an explicit differentiator: prompt proposals remain `improvement_type: "image"`, `is_read_only: True`; generation proposals have `is_read_only: False` and populate `proposed_updates.media`.
3. **Frontend Card Routing in `ChatMessage.jsx`:**
   - `ChatMessage.jsx` routes all image proposals to `ImageProposalCard`.
   - *Resolution:* Either extend `ImageProposalCard` to show approval actions when `proposed_updates.media` is present, or route actionable image proposals to `ProposalCard.jsx`.

---

## 15. Files That Must Remain Untouched

To preserve system stability and pass all existing tests, the following files must **not** have their existing signatures or behaviors changed:

1. `app/agent/intent_router.py` (Preserve all regexes, weights, and return schemas).
2. `app/agent/proposals/builder.py` (Preserve `APPROVABLE_PRODUCT_FIELDS` and evidence validation).
3. `app/agent/proposals/executor.py` (Preserve pre-mutation state locking and verification hooks).
4. `app/agent/proposals/verifier.py` (Preserve read-back verification logic).
5. `app/shopify/client.py` & `app/shopify/mutations.py` (Preserve GraphQL mutation contracts).
6. `app/repositories/*` (Preserve store-scoping, encryption, and indexing logic).
7. `app/db/mongodb.py` (Preserve database connection and collection definitions).

---

## 16. Recommended Implementation Phases

```mermaid
flowchart TD
    P1["Phase 1: Foundation & Pillow Processing (No AI Model Yet)"]
    P2["Phase 2: Local Lightweight Inference / External Worker Engine"]
    P3["Phase 3: Merchant Feedback Learning & UI Polish"]
    P4["Phase 4: Bulk Generation & Production Staging"]

    P1 --> P2 --> P3 --> P4
```

### Phase 1: Foundation & Safe Image Processing (Zero GPU required)
- Add `Pillow` to `requirements.txt`.
- Create `app/services/image_generation/processor.py` for aspect ratio formatting, WebP conversion, and compression.
- Update `static/generated_images/` with `.gitkeep` and update `.gitignore`.
- Add unit tests for image validation and processing.

### Phase 2: Lightweight Model Integration / Adapter
- Create `app/services/image_generation/generator.py` supporting CPU LCM/SD 1.5 or an abstract adapter interface.
- Implement sequential asynchronous queue in `bulk_job_service.py` to prevent CPU throttling.
- Extend `create_dedicated_image_proposal` to support `generate_image=True`.

### Phase 3: Feedback Learning & Frontend Preview
- Extend `learn_from_merchant_feedback` in `app/agent/memory_service.py` with image-specific tags.
- Update `ImageProposalCard.jsx` to render the generated image preview alongside the prompt, with Approve / Reject buttons.

### Phase 4: Production Hardening & Staging Uploads
- Add Shopify Staged Uploads API support (`stagedUploadsCreate`) in `app/shopify/mutations.py` for local development environments where Shopify cannot reach `localhost`.
- Add storage cleanup routines for temporary assets.

---

## 17. Dependencies That Are Genuinely Required

### Add Later (During Implementation):
- **`Pillow >= 10.2.0`** (Essential for image handling, compression, and WebP generation).
- **`torch` & `diffusers` (CPU-only)** (Required ONLY when local model inference is enabled):
  - Must be installed with `--extra-index-url https://download.pytorch.org/whl/cpu` to avoid downloading 2.5GB of unneeded CUDA binaries on the host machine.

### Do NOT Add:
- `opencv-python` (Too heavy; defer in favor of Pillow).
- `rembg` (High memory spike; defer).
- `real-esrgan` (Requires dedicated CUDA GPU).
- `segment-anything` (Requires dedicated CUDA GPU).

---

## 18. Known Limitations and Unresolved Decisions

1. **Local Host Hardware Limit:**
   Generating high-resolution images locally on CPU will take ~20 seconds per image with a distilled model (SD 1.5 LCM). Generating 20 products sequentially will take ~6 to 8 minutes of background CPU work.
2. **Shopify Image URL Reachability:**
   Shopify's Admin API requires an HTTPS URL to import media via `productCreateMedia`. In production deployments (where the agent has a public domain), `/static/generated_images/...` works immediately. In local development on `localhost`, Shopify cannot reach your local disk; development requires a public tunnel (e.g. Cloudflare Tunnel, ngrok) or implementation of Shopify's Staged Uploads API.
3. **Model Choice Decision:**
   - If 100% open-weight and commercially usable: **Stable Diffusion 1.5 + LCM-LoRA** is the recommended choice.
   - SD-Turbo must be avoided due to its non-commercial research license.

---

## 19. Classification of All Recommendations

- **REUSE:**
  - `ShopifyClient.get_product_by_id`
  - `ImageEvaluator.evaluate`
  - `ImageAnalyzer.analyze`
  - `generate_ai_image_prompt` (`image_prompt_builder.py`)
  - `create_product_media` (`app/shopify/mutations.py`)
  - `_compare_approved_fields` (`app/agent/proposals/verifier.py`)
  - `approve_description_proposal` (`app/agent/proposals/executor.py`)
  - `BulkJobService` (`app/services/bulk_job_service.py`)
  - `store_memories` & `description_proposals` MongoDB collections
  - Static mount `/static/generated_images` (`app/main.py`)
- **EXTEND:**
  - `app/agent/workflows/image_workflow.py` (Support populating `proposed_updates.media`)
  - `app/agent/memory_service.py` (Add image-specific feedback parsing)
  - `frontend/src/components/agent/ImageProposalCard.jsx` (Add preview image and Approve/Reject buttons)
- **NEW:**
  - `app/services/image_generation/processor.py` (Pillow processing & format conversion)
  - `app/services/image_generation/generator.py` (Inference engine wrapper)
  - `.gitignore` entry for `static/generated_images/*` and `models/`
- **OPTIONAL:**
  - OpenCV sharpness verification (`opencv-python-headless`)
  - Background removal via `rembg`
  - Direct REST endpoint `/api/v1/images/generate`
- **DO NOT IMPLEMENT:**
  - Real-ESRGAN upscaler (Unviable on entry-level CPU/integrated graphics)
  - Segment Anything (SAM) (Excessive memory and compute requirements)
  - SD-Turbo (Non-commercial license violation)
  - Retraining or fine-tuning models on merchant feedback (Overkill; prompt steering via memory is far superior)
  - Separate database or microservice architecture (Unnecessary complexity)

---

## 20. Final Recommendation & Implementation Roadmap

The existing Shopify Commerce Readiness Agent is exceptionally well-architected for this capability. The proposal pipeline, approval verification, GraphQL media mutations, and prompt builders are already built and tested. 

**Recommendation:**
Proceed with implementation following the phased roadmap. Start by introducing `Pillow` and the image processing pipeline (Phase 1), wire the generation adapter to an LCM 4-step CPU engine or Kaggle-tested pipeline (Phase 2), connect merchant feedback directly to negative prompt steering (Phase 3), and deploy without modifying existing core routing or database collections.
