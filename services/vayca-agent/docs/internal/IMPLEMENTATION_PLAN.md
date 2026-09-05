# Implementation plan

## Acceptance path

The Chicago fixture creates Neha, a flight, dinner, rental car, hotel, and dependency edges. A UA218 delay to 21:05 deterministically marks dinner impossible and rental pickup risky while leaving the hotel valid. The graph proposes repair actions, records and interrupts for approval, resumes on approval, executes once in simulation, verifies and updates state, then sends through Console. Restarting against the same PostgreSQL database preserves the pending checkpoint.

## Controlled waves

1. Foundation: service metadata, settings, base domain and channel/provider contracts. Verify imports, Ruff, and type checks.
2. Parallel core:
   - Persistence owns `db/` and `migrations/`.
   - Graph owns `graph/` and `agents/`.
   - Adapters own `channels/`, `providers/`, and their focused tests.
3. Parallel integration:
   - API owns `api/`, `main.py`, and lifecycle wiring.
   - Domain services/monitor own `services/` and `workers/`.
   - Quality owns `scripts/`, `evals/`, cross-cutting tests, and public docs after core contracts settle.
4. Sol review: resolve only contract mismatches, run Postgres migrations/checkpointer setup, demo, API health, tests, Ruff, type checks, OpenAPI export, and existing TypeScript checks.

## Dependency order

`domain contracts -> persistence/providers/channels -> services/graph -> API/worker -> demo/evals/docs`

## Explicit simplifications

- Deterministic fake disruption analysis is the shipped MVP path; live LLM inventory research is an optional configured extension.
- Local filesystem storage only; add Supabase Storage when attachment persistence is exercised with credentials.
- No real flight provider; fake observations prove the monitoring and event boundary.
- Webhooks acknowledge after durable idempotent acceptance; a production queue can own deferred processing when webhook volume warrants it.

