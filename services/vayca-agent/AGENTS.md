# Canonical itinerary service instructions

`services/vayca-agent` owns the canonical travel itinerary and replanning runtime. It is
an independently deployable FastAPI service using SQLAlchemy/psycopg, Alembic application
migrations, PostgreSQL checkpoints, LangGraph orchestration, provider seams, and Python
evaluation infrastructure.

Trace the route, service, repository, and persistence path before editing. Keep tenant,
user, trip, revision, provenance, idempotency, and authorization boundaries explicit.
Keep provider-specific behavior behind `src/vayca_agent/providers` protocols/registry;
keep planning in services/domain code and presentation in static/API adapters. Do not
silently change the TypeScript API or invent a second planner.

Do not add or alter an Alembic migration unless the task explicitly owns the schema change,
its disposable-database verification, and deployment dependency. Never use real trip data
for tests. Do not call paid providers or model services from mock/evaluation gates.

Typical focused checks from this directory:

```sh
uv run ruff check src tests scripts evals
uv run ruff format --check src tests scripts evals
uv run pytest -q tests/services tests/evals
uv run python scripts/run_traveler_eval.py --mode mock --json
```

Database-backed tests require a dedicated local `TEST_DATABASE_URL` for `vayca_test`; report
that gate as blocked when the database/PostGIS prerequisite is unavailable.
