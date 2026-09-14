# VAYCA

VAYCA turns photos from a trip someone actually took into a private, editable, shareable itinerary.

This first build is mobile-first. There is no separate web app yet. The Expo app can export a browser preview for verification, and the shared domain/contracts are kept portable so a future promo site or web mode can reuse the same IDs and API boundary.

## Start here / current traveler and operator

- Traveler itinerary: the Python service in `services/vayca-agent` is the canonical itinerary implementation today. Native integration is pending; the Expo surface below is the legacy/native photo-discovery preview.
- Operator workflow: use the private [Agent Lab](#local-agent-lab-operator-only) for synthetic sessions, evaluation evidence, and reviewed regression capture.
- Shared-context boundary: see [the implementation and privacy guide](docs/SHARED_CONTEXT.md) for the provider-independent context compiler beneath traveler recommendations.

## Run the legacy/native photo-discovery preview

Requirements: Node 24, pnpm 12, and (optionally) Docker for local Postgres/MinIO.

```bash
pnpm install
pnpm dev:demo
```

That starts the local Fastify API on `http://localhost:4000`, the local worker process, and the native Expo app. New accounts start with no trips or sample data.

If the root Expo command opens the wrong project, run the two app processes from their directories:

```bash
# terminal 1 — API
cd apps/api
PORT=4000 node_modules/.bin/tsx src/server.ts

# terminal 2 — native app; replace the IP with this computer's LAN IP
cd apps/mobile
EXPO_PUBLIC_API_URL=http://YOUR-LAN-IP:4000 node_modules/.bin/expo start --lan --port 8082
```

Creating an account and scanning a real camera roll require the API to be running. Discovery reads photo metadata on the phone; it does not upload the whole library during this local beta.

## Install a standalone iPhone build with EAS

Use the `preview` profile for a real iPhone. It installs as a normal VAYCA app and does not require Expo Go, Metro, or a development QR code.

```bash
cd /Users/neha/Documents/ChatGPT/vayca/apps/mobile
npx eas-cli@latest login
npx eas-cli@latest init
npx eas-cli@latest device:create
npx eas-cli@latest build --platform ios --profile preview
```

Open the install link from the completed EAS build on the iPhone. Keep the phone and Mac on the same Wi-Fi while using the current local API URL in `apps/mobile/eas.json`; replace `10.0.0.216` there if the Mac's LAN IP changes. `eas init` adds the real EAS project ID for your account—do not invent one by hand. Apple Developer account access is required for iPhone signing and device registration.

## Test on your iPhone for free with Xcode

If you do not have a paid Apple Developer membership, install Xcode from the Mac App Store, open it once, and sign in with your regular Apple ID under **Xcode → Settings → Accounts**. Connect the iPhone by USB, tap **Trust**, and enable **Settings → Privacy & Security → Developer Mode** on the phone.

Then run the local native build without `pnpm` or Expo Go:

```bash
cd /Users/neha/Documents/ChatGPT/vayca/apps/mobile
EXPO_PUBLIC_API_URL=http://10.0.0.216:4000 npx --no-install expo run:ios --device
```

If Xcode asks for a signing team, open the generated `ios/VAYCA.xcworkspace`, choose the VAYCA target, and select your **Personal Team** under **Signing & Capabilities**. Free Personal Team apps expire after 7 days and must be rebuilt/reinstalled.

## Checks

Use the shared local/CI gate before committing and pushing. Requirements: Node 24, pnpm
12.0.0, uv, Python 3.12 (uv can install it), PostgreSQL client tools, `envsubst`, and a
running **disposable local database named `vayca_test`**. Tests drop its tables; never use
real trip data. The gate uses an isolated `.venv-ci` and the frozen Python lockfile.

```bash
# Optional per-repository Node/pnpm installation (does not change global tools):
npm install --prefix .ci-tools node@24 pnpm@12.0.0
export TEST_DATABASE_URL='postgresql+psycopg://vayca_test:vayca_test@127.0.0.1:5432/vayca_test'
sh tools/check-ci.sh all
# Individual CI jobs: sh tools/check-ci.sh agent / workspace

# Once per clone (do not replace a custom hooksPath without reviewing its hooks):
chmod +x .githooks/pre-push
git config --local core.hooksPath .githooks
# Optional: save this disposable DB URL locally, never in a tracked env file:
git config --local vayca.testDatabaseUrl "$TEST_DATABASE_URL"
```

The pre-push hook runs both gates and blocks dirty checkouts, non-checked-out branch tips,
missing test DB configuration, or source changes during validation. Missing tools fail
explicitly. Start your local test Postgres before pushing. `pnpm verify` runs the same gate.
CI still runs the independent secret scan and the advisory Expo doctor check; a local pass
does not guarantee remote infrastructure or deployment success. Hooks are per clone and
can be bypassed by Git, so GitHub CI remains the merge/deployment gate.

The local API starts with an empty store. Test-only demo fixtures use stable IDs; real accounts, trips, and jobs use UUID-backed IDs. Private routes require both the authenticated `userId` and matching `tenantId`; the client never supplies the owner.

## Repository shape

- `apps/mobile` — Expo Router legacy/native photo-discovery preview; native integration with the Python canonical itinerary is pending.
- `apps/api` — Fastify `/v1` API with local demo repository and authorization boundary.
- `apps/worker` — bounded reconstruction worker entry point.
- `packages/domain` — framework-independent IDs, tenant-aware trip types, clustering, confidence, and cloning rules.
- `packages/contracts` — Zod request/response schemas and OpenAPI snapshot.
- `packages/db` — Drizzle PostgreSQL schema and initial migration, including tenant columns.
- `packages/ai`, `packages/queue`, `packages/object-storage`, `packages/auth` — provider-neutral seams with mock/local adapters.
- `infra/terraform` — portable GCP infrastructure composition; never contains secret values.

See [AGENTS.md](AGENTS.md) and [docs/runbooks/LOCAL_DEVELOPMENT.md](docs/runbooks/LOCAL_DEVELOPMENT.md) for lasting boundaries and operational commands.

## Docker and GKE sandbox

The production-shaped WhatsApp/weather/flight agent runs from
`services/vayca-agent` with an explicit migration job and opt-in monitor:

```bash
docker compose up --build
```

For the GKE Autopilot sandbox, follow [docs/DEPLOY_GCP.md](docs/DEPLOY_GCP.md).

## Local Agent Lab (operator-only)

The Agent Lab is a private browser tool for synthetic conversation testing and
regression evidence. It is not a traveler-facing web app and it does not verify
map or itinerary visuals; use the native Expo app for those checks.

Prepare the database explicitly, then let the launcher supervise only the API
and synthetic worker:

```bash
cd services/vayca-agent
uv sync --dev
cp .env.example .env
docker compose up -d postgres
uv run alembic upgrade head
uv run python -c 'import asyncio; from vayca_agent.db.checkpoints import setup_checkpoints; asyncio.run(setup_checkpoints())'
ADMIN_USERNAME=operator ADMIN_PASSWORD='local-only' uv run python scripts/run_lab.py
```

The launcher defaults to `127.0.0.1`, checks the Alembic and checkpoint schema,
and never migrates, seeds, restarts into a different mode, or prints secrets.
Open `http://127.0.0.1:8000/admin/lab` and complete the existing Basic Auth
prompt. The four tabs provide the Playground, persisted history from
`GET /v1/admin/lab/history?session_id=...`, evaluation modes and costs/failures,
reviewed calibration/comparison, and reviewed regression capture. Negative
feedback creates a draft with source references; review it in the Playground
and submit an expected JSON artifact before accepting a regression.

Calibration uses the active `VAYCA_EVAL_CALIBRATION_DATASET_VERSION` (default
`operator-reviewed-v1`) and the server requires a matching version plus a
dataset hash. Changing the dataset version requires a new calibration, just as
prompt, model, or rubric changes do. Run the local mock suite first. Cloud
evaluation remains disabled by default; enable it explicitly with the existing
server-side `OPENAI_API_KEY` only after that mock pass, never from browser code.

For the isolated, stdio-MCP travel-replanning experiment and its bounded
synthetic variations, see
[services/vayca-agent/docs/VAYCA_LAB.md](services/vayca-agent/docs/VAYCA_LAB.md).

## Places knowledge foundation

The travel agent now has an opt-in local-first Places API with FSQ Parquet ingestion,
canonical PostGIS places, provenance-aware facts, validated day drafts and budget replans.
See [architecture, API, demo and rollout notes](docs/places/README.md).
