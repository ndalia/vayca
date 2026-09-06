# Ownership isolation implementation — 2026-09-06

## Status

Task 2 containment and authenticated account-linking source are implemented. Full task/release closure remains **blocked** under the Fix Finding skill: real-data migration/binding review needs approval, user-facing linking needs the remaining delivery-reconciliation/rollout gates and an authenticated client gateway, and native verification needs Xcode license acceptance. Tasks 3–8 remain roadmap work. This is not a production-security certification.

## Boundaries changed

- New verified WhatsApp senders never inherit the configured bootstrap user. Existing phone bindings remain stable; previously incorrect bindings are not automatically rewritten. Concurrent first messages resolve to one dedicated sender identity.
- Direct private API messages retain the authenticated user and cannot invoke WhatsApp sender rebinding. Both the HTTP model and runtime reject arbitrary storage keys/provider media IDs. Verified webhooks retain provider-media download behavior. Resend provider attachment IDs now remain external IDs, not local storage keys.
- Conversation lookups require tenant and owner. Explicit foreign or ownerless conversation IDs cannot be claimed; foreign duplicate-message IDs fail closed. New per-owner uniqueness permits two owners to use the same external thread independently.
- Runtime checkpoints use a bounded `v2` tenant/owner/authorized-conversation namespace; event state is separately keyed. Persisted conversation ID replaces caller metadata as authority. Responses omit internal graph state. Approval lookup still checks trip access and the original requester's namespace; legacy/mismatched checkpoint keys are rejected.
- Reprocessing accepts a server-generated attachment ID resolved through an owned message and conversation. The shared extraction-record write also checks sender ownership. Storage containment remains intact; general URL DNS/egress hardening (S8) is still separate work.
- Mobile session changes cancel/clear QueryClient and reset workflow/local screen state. Token-read, response, logout and local camera-roll completion races are guarded. Persisted import manifests already filter by both tenant and owner; those predicates remain unchanged.

Changed production paths are `services/vayca-agent/src/vayca_agent/{api,channels,db,domain,graph,services}`, mobile `lib/{api,store,query-client}.ts`, and the layout/import/settings consumers. Regression additions are `tests/integration/test_identity_isolation.py`, runtime/API/channel tests, and `apps/mobile/tests/session-boundary.test.cjs`.

## Verification

- Before patching, runtime regressions reproduced direct-API sender rebinding and three principals using the same checkpoint key: **2 failed, 13 passed**.
- Final Python suite with `APP_ENV=test` and dedicated `TEST_DATABASE_URL` for `vayca_intake_test_0904`: **112 passed**. It includes real PostgreSQL owner/conversation/attachment checks, concurrent sender registration, legacy approval refusal, actual in-memory LangGraph sentinel isolation after forced context failure, and owned reprocessing controls. No production data was used.
- `pnpm typecheck`, `pnpm test` and `pnpm build` pass. Mobile tests execute the real transpiled API/store modules with deterministic SecureStore/network seams, covering logout/switch/401, late responses, token-read microtask races, local photo results and late logout. These are not native device screenshots.
- Focused Ruff, changed-file Prettier and `git diff --check` pass. Existing root formatting and lockfile warnings were not bulk-fixed in this slice.
- One fresh read-only review found an alternate provider-media ID path, token-read race, late camera-roll write and late-logout race. Each was confirmed and patched with a regression. No second review cycle was performed.

## Migration and rollback

`0003_conversation_owner_scope` replaces only the conversation unique constraint, adding `owner_user_id`. It does not relink accounts or rewrite checkpoints. Tests execute upgrade and downgrade on the disposable database. Downgrade refuses when different owners now share an external thread, rather than deleting or merging conversations.

Before applying to real trip data: obtain operator approval; stop intake/worker traffic; take and verify a database backup; inventory ownerless conversations and existing phone bindings with restricted operator access; apply the migration; deploy matching code; verify two-user isolation and provider callbacks; resume traffic. Never print phone numbers, tokens or raw messages in a shared report.

Legacy checkpoints are quarantined by namespace, not copied. Pending approvals in that namespace require a new approved workflow; never bypass the guard to resume them. If rollback cannot restore the old uniqueness constraint, stop and use a reviewed backup restore plan. No real-data migration, channel relinking, live message send, cloud deploy or secret change was performed in this implementation.

## Next

Implement the durable inbox/batch/outbox slice (task 3) using Postgres, with crash/replay tests and separately approved migration rollout. Keep implicit bootstrap linking disabled and do not offer the new linking endpoint directly to mobile clients.

## Authenticated linking slice — 2026-09-06

The missing boundary was explicit proof that an authenticated existing account
controls the phone asking to link. A private, no-store challenge endpoint now
binds a random 256-bit secret to the authenticated tenant/user and expected
international phone for ten minutes. Only a correctly signed WhatsApp webhook
can redeem it. Direct message APIs refuse linking commands.

Challenge consumption, identity creation/validation, and a redacted receipt
share one transaction. Row locks prevent token replay; a tenant/phone advisory
lock serializes linking with ordinary first-message registration. Both stored
`digits` and `+digits` identities are checked. Existing foreign/ownerless or
ambiguous bindings are never transferred. Ordinary messages continue to resolve
to their existing owner; new unlinked phones still receive isolated users.

Changed source: `api/schemas.py`, `main.py`, `db/models.py`,
`services/{channel_linking,coordinator,runtime}.py`, and additive migration
`0004_channel_link_challenges.py`. No model calls or new dependencies were added.
The new PostgreSQL integration test is `tests/integration/test_channel_linking.py`.

Verification command (from `services/vayca-agent`):

```sh
APP_ENV=test TEST_DATABASE_URL=postgresql+asyncpg://neha@127.0.0.1:5432/vayca_intake_test_0904 .venv/bin/pytest -q --tb=short
```

- Full Python suite: **115 passed**. Security controls cover wrong phone/tenant/token,
  expiration/replay, malformed input, missing private authentication, unsigned
  webhooks, body-owner forgery, direct-API bypass, foreign and ownerless legacy
  aliases, two competing accounts, and simultaneous ordinary registration.
- Legitimate control: issue through the private HTTP route, redeem through an
  actual HMAC-verified ASGI webhook, resolve the original account on its next
  message, and suppress a duplicate provider event. Outbound transport is fake;
  no external recipient receives a message.
- Forced failure after identity insert rolls back the identity, receipt and
  consumed state; replay then succeeds. Migration upgrade/downgrade/upgrade is
  tested only on the disposable database. Downgrade removes pending challenges,
  so drain/disable issuance before any separately approved live rollback.
- Focused Ruff and `git diff --check` pass. The existing HTTP 422 constant emits
  one dependency deprecation warning; no behavior change was made for it.
- Native, deployed-origin, live account linking and real delivery are unverified.
  Migration `0004` has not been applied to live data. A committed binding is
  durable, but its post-commit confirmation is not retry-safe until task 3.
- One fresh read-only candidate review found no concrete ownership/redemption
  bypass. It confirmed the post-commit send-failure gap: a retried receipt is
  currently deduplicated without resending the confirmation. This is explicitly
  a release blocker assigned to task 3, not a claim of end-to-end completion.
  The security slice remains **blocked for release**, not certified fixed.

### Follow-up: durable confirmation intent

The task 3 outbox slice now commits the confirmation intent with redemption and
recovers it across a stop-before-send or proven connection failure. The original
lost-confirmation path has an executable regression. See
[delivery verification](VAYCA_DELIVERY_VERIFICATION.md) for current evidence and
remaining ambiguous-acceptance, inbound/batch and rollout gates. The prior
115-test result above is historical; the combined suite currently has 119 tests.
