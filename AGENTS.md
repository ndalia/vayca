# VAYCA agent rules

## Layout

Mobile product code lives in `apps/mobile`. The Fastify API is in `apps/api`; asynchronous reconstruction starts in `apps/worker`. Shared types and deterministic rules belong in `packages/domain` and `packages/contracts`. Database schema/migrations belong in `packages/db`.

There is intentionally no `apps/web` yet. Expo web export is a mobile preview only.

## Commands

Use `pnpm install`, `pnpm dev:demo`, `pnpm typecheck`, `pnpm test`, `pnpm build`, and `pnpm format:check`.

## Boundaries

- Every business record has explicit IDs and tenant ownership. Do not trust owner IDs from clients.
- Private API access checks both authenticated `userId` and `tenantId`.
- Mobile never queries Postgres directly and never receives database, auth, storage, or AI secrets.
- Raw media remains private; only explicit published derivatives are public.
- Use stable fixture IDs in demos and generated UUIDs for new records.
- Keep reconstruction asynchronous, stage-based, idempotent, and evidence-bound.
- Do not add likes, comments, stories, chat, booking integrations, rankings, or a floating center action.
- Preserve the paper/navy/cobalt/sand visual system. Do not introduce green branding, pill navigation, or generic AI gradients.

## Done means

Run the smallest relevant checks, name passed and blocked checks, and inspect the mobile UI with Expo screenshots before calling a visual task complete. The web product is a later phase.

## Git workflow

Create a focused local commit for each completed, verified change requested by the user. Stage only that change; never include credentials, raw trip media, local data, or unrelated edits. Report the commit hash and any unverified checks. Push only when requested.

Before committing a completed change, run `sh tools/check-ci.sh all` with a dedicated local
`TEST_DATABASE_URL`. This is the same workspace/agent gate used by CI. Do not substitute
formatting checks on selected files or report skipped database tests as a pass. Name any
blocked checks explicitly. The local `.githooks/pre-push` hook must remain enabled.
