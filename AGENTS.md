# VAYCA agent rules

## Layout

Mobile product code lives in `apps/mobile`. The Fastify API is in `apps/api`; asynchronous reconstruction starts in `apps/worker`. Shared types and deterministic rules belong in `packages/domain` and `packages/contracts`. Database schema/migrations belong in `packages/db`.

There is intentionally no `apps/web` yet. Expo web export is a mobile preview only.

## Product architecture

VAYCA is a travel intelligence and coordination product. Keep these conceptual
areas explicit rather than building one coupled agent system:

- itinerary generation and presentation
- traveler preferences, constraints, and context/state changes
- replanning, decision, and reliability logic
- provider/tool integrations for flights, weather, maps, locations, search, and travel data
- evaluations and simulations
- the future consumer web experience (there is no tracked `apps/web` product yet)

The current execution boundaries are:

- `services/vayca-agent` — canonical itinerary/replanning service: FastAPI, SQLAlchemy,
  Alembic, LangGraph, provider seams, and Python evals.
- `apps/mobile` — Expo Router native/photo-discovery surface; it is not the canonical
  Python itinerary implementation.
- `apps/api` and `apps/worker` — TypeScript Fastify demo API and bounded reconstruction
  worker.
- `packages/domain`, `packages/contracts`, and `packages/db` — shared TypeScript rules,
  public contracts, and Drizzle schema/migrations.

Planning/business logic stays separate from presentation. Provider-specific code stays
behind interfaces. Evaluation code stays separate from production execution where
reasonable. Prefer typed, explicit interfaces and avoid hidden global state.

## Agent workflow

The primary Codex agent is the manager. For any substantive feature or bug fix, it
must inspect the real execution path, infer the requested outcome, define observable
acceptance criteria, plan dependencies, route bounded work to the right specialist,
and enforce the verification gate in `docs/codex/agent-workflow.md`.

Use the repository specialists when useful: `architect` for boundaries and shared
contracts, `product-engineer` for a small cohesive full-stack change, `frontend` for
user-facing UI, `backend` for APIs/persistence/jobs, `travel-intelligence` for
itinerary and replanning behavior, `integrations` for external providers, `evals` for
independent behavioral verification, and `reviewer` for an independent diff review.
`explorer` remains the read-only execution-path tracer. Parallelize only independent
work after unstable shared contracts are defined.

Code written is not task completion. The manager must keep requested outcome,
acceptance criteria, verification plan, implementation state, and evidence visible in
its working process. It may report `VERIFIED` only after relevant static checks,
tests/evals, product inspection when applicable, independent evaluation, review, and
regression checks pass. Otherwise use `IMPLEMENTED BUT UNVERIFIED`, `BLOCKED`, or
`FAILED`; never report unverified behavior as done or say it "should work".

For the reusable version of this workflow, invoke `$vayca-feature-completion` or
follow `docs/codex/agent-workflow.md`. Keep the root file navigational; durable
architecture and verification detail belongs in the linked documents.

## Parallel worktrees

Multiple Codex agents work in isolated Git worktrees. Every agent must:

- stay within its assigned workstream and inspect the real execution path first;
- assume other agents are active and avoid unrelated files, broad formatting, and duplicate abstractions;
- never merge another branch, rebase a shared branch, switch another worktree, or merge into `main`/`master`;
- never modify another worktree or silently expand scope across a workstream boundary;
- explicitly report shared contracts/interfaces changed and document dependencies instead of silently widening scope;
- avoid database/schema migrations unless the task explicitly owns the migration and its verification.

Preserve backward compatibility unless the task explicitly changes the contract. Do not
parallelize work that is simultaneously inventing both sides of an unstable interface:
stabilize and integrate the shared contract first, then parallelize downstream work.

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

Before declaring work complete, run relevant tests, type checking, and linting; add a
regression test for meaningful behavior changes; inspect the final diff for unrelated
changes; summarize changed files, architectural decisions, shared contracts, and
follow-up dependencies.

## Git workflow

`master` is integration-only. For every code change, fetch `origin` and create a focused
`codex/<scope>` branch/worktree from the current `origin/master`; never commit or push
directly to `master`.

Stage only the requested change; never include credentials, raw trip media, local data, or
unrelated edits. Before committing, run `sh tools/check-ci.sh all` with a dedicated local
`TEST_DATABASE_URL`. This is the same workspace/agent gate used by CI. Do not substitute
formatting checks on selected files or report skipped database tests as a pass.

Publish the branch and open or update one GitHub pull request for the cohesive change. Keep
the PR description and comments as the audit trail: record the outcome, scope and concise
decisions, exact verification evidence, independent evaluation/review, and blockers or
follow-up. Record rationale and evidence, never secrets or private chain-of-thought.

Merge only after applicable GitHub checks, the final independent evaluation/review, and
concrete findings are clear. If a local hook or infrastructure blocks a check, document the
exact result and label the work `IMPLEMENTED BUT UNVERIFIED`, `BLOCKED`, or `FAILED`; never
claim `VERIFIED` without the applicable evidence. The local `.githooks/pre-push` hook must
remain enabled.
