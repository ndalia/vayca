# VAYCA agent service

FastAPI + PostgreSQL + one resumable LangGraph for evidence-bound travel
disruption handling. The local MVP is credential-free: fake providers,
simulated execution, and Console output.

## Setup

From this directory:

```sh
uv sync --dev
cp .env.example .env
docker compose up -d postgres
uv run alembic upgrade head
uv run python -c 'import asyncio; from vayca_agent.db.checkpoints import setup_checkpoints; asyncio.run(setup_checkpoints())'
```

`DATABASE_URL` may be supplied in `.env` or on each command. The service
Compose file exposes PostgreSQL at `localhost:54329` and uses the default URL
`postgresql+psycopg://vayca:vayca@localhost:54329/vayca`.

## Chicago demo

Seed the stable tenant/Neha/Chicago fixture, then run the complete graph:

```sh
uv run python scripts/seed_demo.py
uv run python scripts/demo_disruption.py
```

The demo injects UA218's 21:05 Chicago arrival, traverses the real
`ImpactAnalysisService`, and prints the observed result: dinner is impossible,
rental pickup is risky/high risk, and the hotel is unaffected. It persists two
proposals and approvals, stops at the LangGraph interrupt, resumes with `YES`,
executes through the simulated provider once per action, verifies canonical
item metadata, marks the event processed, writes audit state, replays the same
thread, and sends the response through `ConsoleChannelAdapter`.

For an explicit no-database check (not durability proof):

```sh
uv run python scripts/demo_disruption.py --memory
```

Do not treat `--memory` output as PostgreSQL or production-provider evidence.

## API and OpenAPI

Run FastAPI after the database and checkpoint setup:

```sh
HOST=127.0.0.1 PORT=8000 uv run python scripts/run_api.py
```

Use this launcher for phone tests: it sets up payload-free JSON logging before
loading application settings. Responses include a UUID `x-request-id` that matches
the request log. Runtime logs omit raw URLs, message text and exception messages;
provider status/timing and worker outcome counts remain visible. Use the approved
deployment migration launcher (`scripts/run_migrations.py`) only after migration
authorization; it upgrades to head and reports failures without raw tracebacks.

The FastAPI lifespan opens the SQLAlchemy session factory and PostgreSQL
checkpointer, compiles the graph, and closes owned resources on shutdown.

Routes are `GET /health`, `POST /v1/messages`, `GET /v1/message-jobs/{work_id}`, `POST /v1/events`,
`GET /v1/trips/{trip_id}`, `GET /v1/weather`, `GET /v1/flights/status`,
`POST /v1/approvals/{approval_id}/respond`,
`GET|POST /webhooks/whatsapp`, `POST /webhooks/loopmessage`, and
`POST /webhooks/resend`. Private routes use
`X-Tenant-ID` + `X-User-ID`; when configured they also use
`X-Internal-API-Key`. Development/test settings provide stable fixture headers
when identity headers are omitted.

Private message and event intake returns `202` with a `work_id` and `status_url`; the inbox
worker processes it. Poll the status URL with the same authenticated scope to
retrieve the private response, options, or pending approval previews. Neither caller
phone/provider fields nor private reply processing trigger external sends.
Attachments must reference already-owned `attachment_id` values. Retry events
with the same `external_event_id` and source provider to retrieve the same job;
use a new ID for a new observation. Event trip references must be owned. See
[private intake verification](../../docs/VAYCA_PRIVATE_INTAKE_VERIFICATION.md)
for the contract and unshipped rollout gates.

Approval responses also return `202` and a private job URL. Identical decisions
share a job; conflicting answers return `409`. The worker resumes the owner's
persisted graph checkpoint, and uncertain execution is surfaced for review rather
than retried. See [approval recovery verification](../../docs/VAYCA_APPROVAL_VERIFICATION.md).

With the live selectors and server-side keys configured, exercise the provider
seams with:

```sh
curl -H 'X-Tenant-ID: 00000000-0000-0000-0000-000000000001' \
  -H 'X-User-ID: 00000000-0000-0000-0000-000000000002' \
  'http://127.0.0.1:8000/v1/weather?location=Barcelona&date=2026-09-04'
curl -H 'X-Tenant-ID: 00000000-0000-0000-0000-000000000001' \
  -H 'X-User-ID: 00000000-0000-0000-0000-000000000002' \
  'http://127.0.0.1:8000/v1/flights/status?airline=DL&flightNumber=435&date=2026-09-04'
```

Add `-H 'X-Internal-API-Key: ...'` when `INTERNAL_API_KEY` is set. The
`/api/weather` and `/api/flights/status` aliases are available for local tool
clients.

Export the FastAPI document without starting a server:

```sh
uv run python scripts/export_openapi.py --output /tmp/vayca-agent-openapi.json
```

Without `--output`, JSON is written to stdout. The exporter imports
`vayca_agent.main:app` (and supports the `vayca_agent.api:app` compatibility
location); it does not invent a document when the app cannot be imported.

## Agent Lab

The private operator Agent Lab exercises the same durable private inbox without
WhatsApp or email. Enable it alongside the existing admin credentials:

```sh
AGENT_LAB_ENABLED=true ADMIN_USERNAME=operator ADMIN_PASSWORD='local-only' \
  uv run python scripts/run_api.py
uv run python scripts/run_inbox_worker.py --tenant-id 00000000-0000-0000-0000-00000000a001
```

Open `/admin/lab`, choose deterministic mock mode, and start with `Plan my trip`.
The lab creates server-owned synthetic identities, polls the durable job, keeps
actions approval-gated, and exports reviewed JSONL cases. Mock mode skips model
calls; live mode is available only when the existing model router is configured.
Replay an exported case with:

```sh
uv run python scripts/replay_agent_lab.py --cases ./agent-lab-case.jsonl --json
```

Run the protected traveler suite directly against the same durable harness:

```sh
VAYCA_EVAL_JUDGE_MODEL=ollama:llama3.2 \
uv run python scripts/run_traveler_eval.py --mode mock --json
uv run python scripts/run_traveler_eval.py --mode ollama --calibration-ok --json
```

Mock mode is the pull-request gate and makes zero model calls. Ollama mode is
local and reports `blocked` when Ollama is unavailable; semantic results remain
`unverified` until the operator calibration set is accepted. OpenAI comparison
requires `VAYCA_EVAL_CLOUD_ENABLED=true`, is capped at three cases, and is never
an automatic fallback. Set `VAYCA_EVAL_DAILY_CLOUD_BUDGET_USD` to its hard daily
estimate cap.

Feedback is review input, not truth. The lab does not auto-promote corrections,
modify prompts, send external messages, or create new persistence tables.

For the scale-to-zero Cloud Run service and one-shot worker deployment, see
[`docs/VAYCA_AGENT_LAB_HOSTED.md`](../../docs/VAYCA_AGENT_LAB_HOSTED.md).

## Checks

```sh
PYTHONPATH=src:. uv run ruff check src tests scripts evals
PYTHONPATH=src:. uv run pytest -q
PYTHONPATH=src:. uv run python evals/run.py --json
```

The Postgres integration tests additionally require `TEST_DATABASE_URL`.
CI refuses to run without it; use a disposable database because the fixtures
create and drop application tables. The root workflow runs the full Python suite
and `node --test tests/editor_navigation.test.cjs` as blocking agent checks.
`docker compose up -d postgres` is the local prerequisite; a blocked Docker
socket or unavailable database is an environment gate, not a passing test.

## Environment

Required for the durable local path: `DATABASE_URL` (or the Compose default).
Optional settings include `INTERNAL_API_KEY`, `LOOPMESSAGE_*`, `WHATSAPP_*`, `RESEND_*`,
`OPENAI_API_KEY`, `LANGSMITH_*`, `LANGGRAPH_AES_KEY`, provider selectors, and
`LOCAL_STORAGE_PATH`. Fake/local/simulated defaults require no credentials.
Those defaults are development/test-only. Staging/production runtimes require an
explicit PostgreSQL URL and real flight/weather providers with their selected keys;
API/inbox processes also require `INTERNAL_API_KEY`. Partial WhatsApp configuration
fails startup instead of silently falling back to Console. Production does not
register fake search/maps or a simulated action executor; unsupported actions fail
rather than report simulated success. Source-checked research remains separate.
Keep every secret server-side. See [architecture](docs/architecture.md),
[graph](docs/graph.md), [data model](docs/data-model.md),
[channels](docs/channels.md), [providers](docs/providers.md), and
[MVP limits](docs/mvp-scope.md).

## Providers, channels, and models

Local execution uses a fake flight provider, Open-Meteo weather, fake search, local storage, a
simulated action executor, and Console output. Set `FLIGHT_PROVIDER=aerodatabox` plus
`AERODATABOX_API_KEY` for RapidAPI flight lookups, or `FLIGHT_PROVIDER=airlabs`/`flightaware`
for the existing alternatives. Set `WEATHER_PROVIDER=weatherapi` plus
`WEATHERAPI_API_KEY` for human-readable location lookups, or keep
`WEATHER_PROVIDER=open-meteo` for no-key global weather. LoopMessage, Meta WhatsApp, and Resend adapters are enabled only when their server-side credentials are supplied. Planner,
fast, extraction, and research model IDs are independently configurable with
`VAYCA_*_MODEL`; tests and the disruption demo make no paid model calls.

The sandbox gateway secret is `vk-internal-api-key`, mounted as `internal-api-key`.
Terraform declares its container only; provision a value explicitly before deploying.
The deployment script requires an explicit non-fake `FLIGHT_PROVIDER` and exports
its chosen/default values to manifest rendering. No deployment is implied by editing
these settings.

PostgreSQL is canonical application state. LangGraph checkpoint tables store
bounded workflow state and stable thread IDs for restart-safe approval resume.
The current limitations are real booking/payment actions, production identity
middleware, distributed worker leasing, and deployed-provider verification.
