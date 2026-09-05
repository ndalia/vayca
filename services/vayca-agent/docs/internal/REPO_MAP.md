# Repository map

## Existing product

- `apps/mobile`: Expo Router mobile product; the only current user-facing app.
- `apps/api`: Fastify demo API with explicit `userId` and `tenantId` authorization.
- `apps/worker`: TypeScript reconstruction worker.
- `packages/domain`, `packages/contracts`, `packages/db`: shared TypeScript state, API contracts, and Drizzle schema.
- The existing tree is currently untracked on `master`; it is pre-existing user work and must remain untouched.

## Agent service boundary

`services/vayca-agent` is an independently deployable Python service. It owns its environment, migrations, API, worker, tests, and documentation. No existing app imports its Python internals. Later integration is REST/OpenAPI, with authenticated product identity mapped to the service's `tenant_id` and `user_id`.

## Local tools

- `uv 0.11.3`
- Python `3.14.6`; project supports Python 3.12+
- Docker `29.7.2`
- Native Codex worker `luna_worker`: `gpt-5.6-luna`, reasoning `max`

