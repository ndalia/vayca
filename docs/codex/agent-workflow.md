# VAYCA agent workflow

This is the durable operating contract for Codex work in VAYCA. It applies to
substantive features and meaningful bug fixes; tiny edits and documentation-only
changes still use judgment.

## Manager contract

The primary agent acts as manager and owns the outcome. Before implementation it
must inspect the real execution path and maintain this compact state:

- **Requested outcome** — the user-visible or operational result the user wants.
- **Acceptance criteria** — observable conditions that must be true.
- **Verification plan** — the command, fixture, eval, or product inspection for each criterion.
- **Implementation state** — what is complete, in progress, or still missing.
- **Verification evidence** — the exact checks that passed, failed, or were blocked.

The manager constructs a dependency DAG. It may delegate bounded work, but remains
responsible for architecture, integration, repair, and the final evidence report.
Do not parallelize two workers that are simultaneously inventing both sides of an
unstable interface.

## Routing

| Work                                                                     | Specialist            |
| ------------------------------------------------------------------------ | --------------------- |
| execution-path exploration                                               | `explorer`            |
| architecture, schemas, shared interfaces, module boundaries              | `architect`           |
| small cohesive full-stack feature                                        | `product-engineer`    |
| consumer UI, mobile/web presentation, accessibility, responsive behavior | `frontend`            |
| API, persistence, services, jobs, authorization                          | `backend`             |
| itinerary, replanning, constraints, preferences, feasibility, decisions  | `travel-intelligence` |
| maps, places, weather, flights, search, provider/tool adapters           | `integrations`        |
| behavioral tests, evals, falsification, regression scenarios             | `evals`               |
| independent diff and architecture review                                 | `reviewer`            |

Use the fewest workers that preserve coherence. Prefer the local `product-engineer`
for a small cross-boundary change. For substantial coupled work use:

```text
inspect → architect/contracts → bounded implementation → integration
       → evals → reviewer → repair → regression verification
```

Workers receive only the requested outcome, bounded scope, relevant contracts/files,
acceptance criteria, and required checks. They must not inherit unnecessary manager
history. Implementation belongs in the assigned Git worktree; read-only specialists
may inspect the integration checkout or a supplied diff.

## VAYCA verification invariants

Preserve the invariants supported by the current architecture and domain code:

- tenant, user, trip, and business-record ownership are explicit and authorized;
- fixed, booked, flight, preserved, and past commitments are not silently moved;
- hard constraints outrank soft preferences and are represented distinctly;
- itinerary items do not overlap impossibly and transit time participates in feasibility;
- opening hours and provider constraints are respected when reliable data exists;
- replanning minimizes unnecessary disruption and invalidates affected downstream decisions;
- meaningful changes have an accurate explanation;
- uncertain provider data is not represented as certainty or a successful booking;
- failures degrade gracefully instead of fabricating travel facts;
- mobile does not query Postgres or receive database/auth/storage/AI secrets;
- reconstruction remains asynchronous, staged, idempotent, and evidence-bound.

When current implementation or a task contract differs, inspect and document the
actual source of truth before changing an invariant.

## Completion gate

`CODE WRITTEN != TASK COMPLETE`. The manager must pass every applicable gate:

### A. Implementation completeness

Inspect the relevant diff and execution path. Search only task-relevant paths for
TODO/FIXME, placeholders, mocked production behavior, unimplemented branches,
commented-out intended behavior, temporary hardcoding, and silent fallbacks.

### B. Static verification

Discover commands from package scripts, CI, and local docs. Run the relevant
formatter, lint, typecheck, build, schema, and generated-client checks. Do not invent
commands or call a skipped formatter a full pass. The repository-wide gate is:

```sh
UV_CACHE_DIR="$PWD/.uv-cache" sh tools/check-ci.sh all
```

It requires a dedicated local Postgres `TEST_DATABASE_URL`; use the exact CI shape
from `.github/workflows/ci.yml`. `sh tools/check-ci.sh workspace` covers the
TypeScript workspace. The Python service gate is `sh tools/check-ci.sh agent` from
the repository root with the required local database.

### C. Automated tests

Run focused unit and integration tests first, then relevant regression tests. Add a
small regression test for meaningful behavior changes when practical. Keep evals
separate from production execution.

### D. Behavioral evaluation

For itinerary, AI, agent, or decision behavior, test representative scenarios beyond
unit assertions. At minimum test fixed reservations, time windows, transit, hard
constraints, changed context, disruption minimization, explanations, uncertainty,
and impossible-overlap rejection where relevant. Prefer reusable fixtures under
`services/vayca-agent/evals` and `tests/evals` over one-off reasoning.

The deterministic mock runner is:

```sh
cd services/vayca-agent
UV_CACHE_DIR=../../.uv-cache UV_PYTHON=3.12 uv run --python 3.12 python scripts/run_traveler_eval.py --mode mock --json
```

### E. Actual product inspection

For user-facing changes, run the relevant dev server or browser smoke path when
available. Exercise the affected journey, including loading/error/empty states,
desktop and mobile layouts when relevant, and console/runtime errors. Expo web is a
mobile preview; native/mobile changes should use the repository's screenshot or
device inspection path when available. A passing unit test does not prove UI work.

### F. Independent evaluation

Have `evals` attempt to falsify the completion claim. Ask what evidence would show
the feature is incomplete, then execute those checks. It must return concrete,
reproducible findings or an explicit `PASS`; it must not simply repeat the implementer
summary.

### G. Independent review

Have `reviewer` inspect the actual diff and surrounding architecture. It must return
exactly `PASS` or `FAIL` with concrete blocking findings, including regressions,
coupling, state/race issues, authorization/privacy risks, hardcoded behavior, and
test gaps where relevant.

### H. Regression

After every repair, rerun the affected checks and the relevant combined gate. Do not
assume a fix preserved behavior. Only after all applicable gates pass may the manager
report `VERIFIED`.

## Failure and blocker policy

Use this loop rather than stopping at the first failure:

```text
implement → verify → diagnose → fix → re-run verification
          → independent eval → repair → verify → independent review
          → repair if needed → regression verification
```

Do not retry blindly. A legitimate blocker must be concrete and verified: missing
credential, unavailable external service, required human authorization, destructive
decision with no safe default, or unavailable infrastructure. Before returning,
try reasonable alternatives, complete unaffected work, give exact evidence, and state
the smallest user action required.

Use these status words precisely:

- `VERIFIED`: behavior was observed successfully through applicable gates.
- `IMPLEMENTED BUT UNVERIFIED`: code exists but an applicable gate could not run.
- `BLOCKED`: verified external condition prevents continuation.
- `FAILED`: verification found an unresolved defect.

Do not use “should work”, “appears to work”, or “implementation is complete” for
behavior that was not actually verified.

## Worktrees and integration

Independent implementation uses isolated Git worktrees. The current named lanes are
listed by `scripts/codex/worktrees.sh`; they are `codex/replan-planner`,
`codex/itinerary-ui`, `codex/evals-reliability`, and `codex/integrations`. A worker
stays in its lane, never edits another worktree, merges, rebases a shared branch, or
switches another worktree. The manager integrates deliberately from the chosen
baseline and verifies the combined result. Existing active worktrees are not silently
refreshed or rewritten.

Shared-contract changes must be reported with the changed files, compatibility
impact, and dependent workstreams. If multiple lanes need a new contract, stabilize
and integrate that contract first, then branch downstream work from the new baseline.

## Final report

Keep the final report concise and evidence-based:

```text
## Completed
What changed and the final status.

## Verified
- exact command/eval/browser action → result

## Review
- independent eval: PASS/FAIL
- independent review: PASS/FAIL

## Remaining
Only real follow-up work or a concrete blocker.
```

Also summarize changed files, architectural decisions, shared contracts changed,
and dependencies/follow-up work. Never hide a failed or unrun gate behind a success
summary.
