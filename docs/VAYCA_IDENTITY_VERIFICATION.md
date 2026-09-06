# Ownership isolation implementation — 2026-09-06

## Status

Task 2 containment is implemented. Full task/release closure remains **blocked** under the Fix Finding skill: authenticated existing-account linking is not yet implemented, real-data migration/binding review needs approval, and native verification needs Xcode license acceptance. Tasks 3–8 remain roadmap work. This is not a production-security certification.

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

Complete an authenticated, expiring, single-use linking challenge before offering account linking to users. Keep implicit bootstrap linking disabled. Then implement the durable inbox/batch/outbox slice (task 3) using Postgres, with crash/replay tests and separately approved migration rollout.
