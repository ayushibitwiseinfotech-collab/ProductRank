# Production readiness and multi-merchant rollout

## What is in this ZIP

This cleaned development baseline retains the existing working agent services and separates deterministic conversational routing into `app/agent/intent_router.py`. It improves common conversation handling and preserves the existing two-stage permission model (research permission first, per-proposal Shopify approval second).

## Not yet production-ready

The current application constructs one `ShopifyClient` from global environment settings in `app/agent/service.py`. Task, conversation, audit, and proposal queries also use `settings.SHOPIFY_STORE_DOMAIN`. This is single-store scoping, not multi-tenant isolation. Do not expose it as a public multi-store service yet.

## Required implementation before multi-merchant launch

1. **Merchant authentication** — authenticate each merchant session; never trust a client-supplied `shop_domain` as identity.
2. **Shopify OAuth** — implement install and callback routes with cryptographically random state, state verification, Shopify HMAC verification, host validation, allowed-shop validation, and replay protection.
3. **Token storage** — store offline Admin API tokens encrypted at rest using a managed key/KMS; never return tokens to the browser or log them.
4. **Per-merchant client factory** — resolve a Shopify client from the authenticated merchant record for every request; remove the global singleton client.
5. **Database isolation** — add required `merchant_id` and canonical `shop_domain` to every merchant-owned document and include both in every read, update, delete, approval, and verification query. Migrate legacy records explicitly; do not use broad fallback queries in a multi-tenant deployment.
6. **Webhooks** — verify webhook HMAC and handle app/uninstall and token revocation; revoke/delete credentials safely.
7. **Concurrency/idempotency** — use atomic task/proposal transitions and idempotency keys for every mutation path.
8. **Operational controls** — HTTPS, CORS allowlist, rate limits, secrets manager, structured redacted logs, backups, monitoring, retention policy, and incident response.
9. **Regression/security tests** — prove that merchant A cannot read or mutate merchant B's tasks, conversations, proposals, audit results, or Shopify products; test forged callbacks, replayed OAuth state, invalid HMAC, uninstall, expired sessions, and concurrent approvals.
10. **Deployment** — host the API, frontend, and database (or managed MongoDB) in a production environment. A ZIP is source code, not a hosted service.

## Known implementation boundaries

- This build still uses one configured store token. It is suitable for controlled single-store development only.
- Existing research depends on the configured AI provider and its quota/network availability. Source-free research must remain marked insufficient evidence; it must not invent product facts.
- Frontend is the existing chat interface; it has not been converted to Shopify Polaris in this cleanup pass.
- No live external service tests can be certified from a source ZIP alone. Complete tests against a dedicated development store and isolated MongoDB before release.
