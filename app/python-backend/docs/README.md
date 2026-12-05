# Shopify Commerce Readiness Agent

A FastAPI + MongoDB backend and React/Vite frontend for Shopify product-readiness audits, product research, improvement proposals, and merchant-approved updates.

## Current implementation scope

- Catalog audit and product-level inspection.
- Product suggestions and evidence-aware description proposals.
- Conversation and task persistence in MongoDB.
- Explicit research confirmation and separate individual proposal approval.
- Shopify mutation verification; uncertain updates are not automatically retried.
- Deterministic handling for greetings, task status, stop requests, unsupported price/SKU/barcode/inventory mutations, and questions about the active proposal.
- Browser conversation ID persistence and conversation-history restoration.
- Automatic bounded AI failover for text generation: Gemini, local Ollama, then xAI Grok.

## Important deployment limitation

This version is still a **single-store development build**. `SHOPIFY_STORE_DOMAIN`, `SHOPIFY_CLIENT_ID`, and `SHOPIFY_CLIENT_SECRET` configure one store for the whole backend process. The backend exchanges the Dev Dashboard app credentials for a short-lived Admin API access token and caches it until shortly before expiration. Shopify Client Credentials Grant works only when the app and store belong to the same Shopify organization. Do not deploy this build as a public multi-merchant SaaS or share credentials between unrelated merchants.

Before accepting independent merchant stores, implement and security-test Shopify OAuth (state + HMAC validation, nonce/session handling, installation/uninstallation webhooks), encrypted per-merchant offline tokens, a merchant identity/authentication layer, and mandatory `merchant_id`/`shop_domain` scoping for every task, conversation, proposal, audit, and Shopify client. A `.env` file cannot safely represent multiple merchants. See `docs/PRODUCTION_READINESS.md`.

## Requirements

- Python 3.12 recommended.
- Node.js 20+ (use a currently supported LTS release).
- MongoDB 7+ or MongoDB Atlas.
- A Shopify development store and a custom app with the required Admin API scopes.
- A configured AI text provider: Gemini, local Ollama, or xAI Grok.

## Local setup — Windows PowerShell

### 1. Backend

```powershell
cd path\to\shopify-commerce-readiness-agent
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
```

Edit `.env` and provide your MongoDB URI, one development store domain, the Shopify Dev Dashboard Client ID and Client Secret for an app installed on that store, and configure at least one AI provider. Ollama can run locally without an AI API key. Keep `.env` private; never commit it or put Shopify credentials or tokens in frontend variables. Do not put the Client ID or Client Secret in `SHOPIFY_ADMIN_ACCESS_TOKEN`.

Start the backend:

```powershell
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Check `http://127.0.0.1:8000/health` and API docs at `http://127.0.0.1:8000/docs`.

### 2. Frontend

Open a second PowerShell terminal:

```powershell
cd path\to\shopify-commerce-readiness-agent\frontend
npm ci
npm run dev
```

For a separately hosted frontend, create `frontend/.env` with:

```env
VITE_API_URL=https://your-backend-domain.example
```

`VITE_API_URL` is a public API origin only. Never put Shopify credentials or AI keys in any `VITE_` variable.

### AI provider failover

The backend tries configured Gemini key/model combinations, configured Ollama
models, then configured xAI Grok key/model combinations. Provider attempts have
request timeouts, limited transient retries, and cooldowns. Unavailable
providers become eligible again after their cooldown; no provider credentials
are written to logs.

Existing `GEMINI_API_KEY` and `GEMINI_MODEL` remain supported. Optional
comma-separated `GEMINI_API_KEYS` and `GEMINI_MODELS` take precedence when set.
Configure Ollama with `OLLAMA_BASE_URL` and `OLLAMA_MODELS`; configure xAI with
`GROK_API_KEYS` (or `GROK_API_KEY`) and `GROK_MODELS`. `AI_PROVIDER_COOLDOWN_SECONDS`,
`AI_RETRY_DELAY_SECONDS`, and `AI_MAX_RETRIES_PER_REQUEST` control bounded
recovery behavior. `GROQ_API_KEY`/`GROQ_MODEL` are existing Groq settings and
are not used as xAI credentials.

External product research remains Gemini Google Search-grounded. Ollama and
xAI are used for text generation only; they do not substitute for grounded
sources. If Gemini grounding is unavailable, the existing conservative
Shopify-data-only fallback and evidence validation remain in force.

## Safety model

1. Audits, inspection, suggestions, and research are read-only.
2. Permission to research is not permission to update Shopify.
3. Every product proposal requires its own explicit approval.
4. Price, SKU, barcode, inventory, and other unsupported changes are not applied.
5. Shopify update results must be verified before the workflow advances.
6. A failed or uncertain update is not automatically retried.

## Project structure

```text
app/
  agent/       # Agent orchestration, intent, planning, research, proposals, tasks
  api/v1/      # HTTP routes and chat API
  core/        # Environment configuration
  db/          # MongoDB connection and collections
  shopify/     # Shopify Admin API client
frontend/
  src/
    services/  # Backend API and response formatting
    App.jsx    # Main chat experience
    main.jsx   # Frontend entry point
docs/          # Agent flow and production-readiness notes
```

## Tests and validation

Run Python syntax validation:

```powershell
python -m compileall app
```

Run frontend checks:

```powershell
cd frontend
npm run lint
npm run build
```

A passing syntax/build check does not replace live Shopify, MongoDB, AI-provider, OAuth, or multi-merchant security tests. Do not use real merchant data until the production-readiness items are complete.


## Shopify authentication (single-store development)

The current Shopify client uses `app/shopify/auth.py` as the single token manager. `app/shopify/client.py` owns the GraphQL methods and obtains a cached access token from that manager for each request. It reads Shopify's returned `expires_in` value and requests a replacement before expiration. The access token is held in backend process memory; it is not stored in the frontend or written to `.env`.

For this client-credentials setup, create the app in the Shopify Dev Dashboard, configure the required Admin API scopes, install it on the development store, and ensure the app and store are in the same Shopify organization. For stores owned by other merchants or other organizations, implement Shopify's merchant installation OAuth flow before offering the application as a multi-merchant SaaS.
