# Release checks — 2026-09-06

## Implemented source

The root CI workflow now runs the Python agent as an independent blocking job.
It uses the existing frozen uv lock, Python 3.12, an isolated Postgres 16 service,
Ruff lint/format, all Python tests, and the existing Node editor-navigation tests.
No live provider credentials are supplied. Pytest refuses CI execution without
`TEST_DATABASE_URL`, preventing a green run that silently skips Postgres coverage.

Secret scanning is a separate blocking job with full checkout history. It keeps
the existing Gitleaks integration, pins the scanner to 8.24.3, uses its redacted
output, and disables PR comments, summaries and report-artifact uploads. The
workflow uses the Node-24-compatible action versions and installs the repository's
exact pnpm version directly. See the [Gitleaks action documentation](https://github.com/gitleaks/gitleaks-action)
and its [redacted scan invocation](https://github.com/gitleaks/gitleaks-action/blob/v3/src/gitleaks.js).

The only scan exception is one exact historical fingerprint in `.gitleaksignore`:
an empty `RESEND_WEBHOOK_SECRET` example matched the following `LANGSMITH_API_KEY`
variable name. Both assignments were inspected in the referenced initial commit
and contain no value. No file-wide, rule-wide or directory-wide exclusion was added.

Kubernetes monitor and migration manifests now set `args`, not `command`, so the
image's existing secret-loading entrypoint executes before Python or Alembic.
No manifest was applied and no migration/worker was started.

## Local evidence

- 258 Python tests pass with `APP_ENV=test CI=true` and the disposable database
  `vayca_intake_test_0904`; two existing HTTP-422 deprecation warnings remain.
- All Python lint/format checks pass for `src tests scripts evals`.
- Five Node editor-navigation tests pass (local Node 20; CI requests Node 24).
- Six release-contract cases verify the three manifest commands, actual entrypoint
  execution with dummy mounted secrets, environment fallback, child exit status,
  silent output, blocking CI configuration, and refusal to omit the CI database.
- The frozen uv sync dry-run would change no installed packages.
- Actionlint 1.7.7 validates the workflow; `kubectl kustomize` renders the base
  manifests without contacting a cluster. Changed YAML formatting passes.
- Gitleaks 8.24.3 passes the full local Git history with the single reviewed
  exception. A synthetic token supplied through stdin fails detection as expected.

No real secret values were printed or uploaded. The secret-loader tests supply a
minimal environment with dummy values, not the developer's configured API keys.
These tests prove process argument/environment forwarding, not cloud CSI mounting.

## Open rollout and operational gates

### Flight-monitor dependency follow-up

The flight monitor now reuses the API's selected-flight construction without creating
weather, local storage, search, maps, execution or channel providers. Its startup
requires the database, a valid monitor tenant and the selected flight provider key;
an unrelated WeatherAPI key, model/gateway key or writable media directory is not
required. The API still constructs and validates its full configured provider set.
Real-mode fake-flight rejection and missing/blank flight-key errors are preserved.

The monitor closes its owned flight HTTP client on success, poll failure and engine
startup/disposal failure. Invalid tenant configuration is rejected before provider or
engine construction. Tests cover all three real flight adapters without API requests,
the credential boundary and resource cleanup. A subprocess runs the real secret loader
and monitor entrypoint with only dummy database/AeroDataBox files while WeatherAPI is
selected in shared settings; fake polling plus forbidden HTTP/DB connection seams prove
that startup does not need weather or application authority. This is startup/resource
wiring proof, not live provider connectivity or an actual monitor poll.
The full Python suite passes 351 tests (two existing deprecation warnings), with
17 focused monitor-dependency/cleanup cases. Python lint/format and changed-document
formatting pass locally. No secret, IAM policy, running worker or provider was changed.

### Ordered deployment follow-up

The sandbox deploy script now applies labeled bootstrap resources, replaces and
waits for the migration Job, then applies workloads and waits for API/monitor rollout.
Failure in any phase prevents later phases. A mismatched namespace or unsupported
argument is rejected before invoking kubectl. `--render-only` performs local Kustomize
rendering with no authentication, apply, delete or wait operation.

Shell subprocess tests use a fake kubectl to verify success order and failure at
each of seven phases, render-only behavior and invalid-scope rejection. A manifest
inventory asserts that every resource has its intended stage. Actual local Kustomize
rendering verifies six bootstrap resources, one migration Job and three workload
resources in the sandbox namespace. No cluster was contacted by these checks.
The full Python suite passes 334 tests (two existing deprecation warnings); the
13 deployment cases were rerun after tightening exact wait/delete/rollout arguments.
Python lint/format, changed-file formatting, shell syntax and Actionlint pass locally.

This ordering is not rollback, and it does not stop an existing deployment's writers.
The approved maintenance/backup procedure still applies; bootstrap changes persist
if migration fails. Current missing inbox/delivery deployment and durable-media
configuration can correctly prevent the API rollout from becoming ready. Live rollout,
remaining secret parity and provider connectivity remain unverified.

### Local recovery follow-up

Native Postgres dump/restore plus private media recovery is now exercised on the
disposable database, including checkpoint state, negative owner checks and preservation
of uncertain delivery without a send. The local storage provider now persists
directory entries as well as bytes and creates new owner-only directories. See
[recovery verification and the operator gate](VAYCA_RECOVERY_VERIFICATION.md).
This does not make the current cloud filesystem persistent or authorize live recovery.

### Runtime configuration follow-up

Staging/production API and inbox startup now validates the explicit Postgres URL,
gateway key, and selected observation-provider keys before opening database
resources. Monitor and delivery entrypoints validate their narrower configuration
without requiring the private API key. Real provider registries reject fake
flight/weather selections and do not register fake search/maps, a simulated
executor, or a Console channel fallback. Partial/blank WhatsApp credentials raise
a configuration error; development/test fixture behavior is preserved.

The gateway key is now wired through the existing secret loader, agent CSI mount
and Terraform secret-container declaration. Monitor IAM/mounts do not gain that
authority. The deployment script rejects an implicit/fake flight provider and
exports its variables so `envsubst` can actually use the defaults it declares.
No external settings or Secret Manager values were changed.

Local follow-up proof: 291 Python tests pass, including 33 runtime-configuration
cases for redacted startup errors before resource creation, both real environments,
missing/blank channel credentials, supported DSN aliases, fixture compatibility and
deployment rejection before any cloud command. Existing dummy-secret loader tests
now check gateway-key mount coverage and its absence from monitor scope. Full Python
lint/format and changed-file formatting pass. Readiness was addressed in the following slice.

### Dependency readiness follow-up

`/health` remains dependency-free liveness. `/ready` now returns HTTP 503 unless
the database/current inbox-outbox columns can be read, a fresh temporary file can
be written/fsynced/read in the configured private-storage directory, and required
tenant/worker pairs have completed a poll within 120 seconds. Probe branches have
two-second deadlines; responses expose only component status, never SQL errors,
storage paths, tenant IDs or credentials. Missing configuration/schema fails closed.

Worker requirements include inbox/delivery for configured WhatsApp and stored
channel identities, pending/running inbox jobs, pending/retry/sending deliveries,
and monitor coverage for active subscriptions. An empty, unconfigured installation
has no worker requirement. One tenant or role cannot satisfy another's requirement.
The database clock timestamps completed polls; stale and future timestamps fail.
Both reply-worker entrypoints and the monitor write completion only after a poll
returns, including an empty poll. This proves poll progress, not provider availability
or successful message delivery. Slow batches or custom polling intervals exceeding
120 seconds intentionally make readiness unhealthy until a poll completes.

Migration `0009_worker_heartbeats` adds only operational tenant/role timestamps.
Its upgrade/downgrade was exercised against disposable test tables, not live data.
Local tests cover the real readiness query, missing/stale/future/other-tenant
heartbeats, monitor wiring, schema absence, successful and failed worker-entrypoint
polls with fake drains, storage preservation, redaction, liveness independence and
probe timeouts. No provider/model or recipient call was made by these tests.
The full disposable-Postgres suite passes 303 tests (two existing deprecation
warnings); all Python lint/format checks, including the new migration, pass.

Before an authorized rollout: apply pending migrations, provision inbox/delivery
workers for each served tenant and monitor workers for subscribed tenants, then
verify probes against the actual processes. Current GKE manifests do not yet deploy
the inbox/delivery worker. Do not roll the API alone and expect a green probe.
Local writable storage is not proof of shared/persistent media, restrictive filesystem
permissions, backups or recovery. Those remain separate release gates.

### Identifier-only runtime output follow-up

The API, inbox, delivery and monitor entrypoints now use the same structured JSON
logging path. Provider/cache events retain validated provider names, timings, booleans
and status codes; worker polls retain tenant UUID, role and bounded outcome counts.
Request events contain a declared endpoint name, status, duration and a UUID request
ID returned in `x-request-id`. Non-UUID caller IDs are replaced, never echoed to logs.
Raw request paths, query tokens, phone numbers, message content and arbitrary fields
are not emitted. Logs preserve UTC time, severity and a bounded component name.

The formatter omits free-form library messages and exception text, retaining error
type. This is an intentional diagnostic ceiling: add reviewed structured fields
when more context is needed, not raw tracebacks. Root and Uvicorn-owned handlers are
covered; the API's request event replaces Uvicorn access lines. The Docker command
now uses `scripts/run_api.py`, which configures logging before settings/application
loading and does not let Uvicorn replace that configuration. Worker crashes retain
nonzero exit status with redacted output. Migration jobs similarly use
`scripts/run_migrations.py`; Alembic no longer disables the failure logger or replaces
the formatter. The existing mounted-secret shell entrypoint is preserved.

Subprocess checks use synthetic private strings in URLs, headers, settings and
exceptions, exercise real HTTPX/ASGI requests, and inspect all emitted output.
Launcher success/failure forwarding is tested with fake server/migration operations;
those checks do not start a live API or apply migrations. An invalid migration DSN
also reaches Alembic's real URL validation and exits nonzero without exposing it.
Root/library, Uvicorn exception, request, provider and worker fields are checked.
The full disposable-Postgres suite passes 313 tests (two existing deprecation
warnings), including ten logging/launcher subprocess cases. Python lint/format,
changed Markdown/YAML formatting and local Kubernetes rendering pass.

Cloud logging drains, sidecars, native runtimes, manually invoked legacy CLI commands
and user-facing demo/telemetry scripts are not certified by these checks. No cloud
logging setting, running service, provider account or recipient was changed.

The workflow and manifests are local source changes only. GitHub execution and
branch protection are not verified; an authorized maintainer must require the
`checks`, `agent`, and `secrets` jobs before claiming that merges are blocked.
The existing Expo doctor step remains advisory; native device QA remains open.

Cloud deployment, image build/startup smoke, real-user provider validation,
complete process-secret coverage, live DB/worker/storage readiness, deployed
telemetry checks, backup/restore, media durability, and unknown-delivery
reconciliation remain open. The source changes do not authorize applying the
unapplied migrations, restarting live services, or sending to recipients.

Before deploying these changes, provision a version of `vk-internal-api-key` with
explicit authorization. Remaining secret coverage includes AirLabs/FlightAware choices:
the current GKE flight-key mount and worker IAM remain AeroDataBox-specific. The
monitor no longer needs WeatherAPI credentials; only the API consumes its selected
weather provider. Optional secret versions and a live mount/connectivity check still
require review before deployment.

Continue tasks 4–8 from [the unchanged roadmap](VAYCA_NEXT_ACTIONS.md); this is
release-check progress, not a production-readiness sign-off.
