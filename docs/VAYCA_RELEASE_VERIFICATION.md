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
lint/format and changed-file formatting pass. Readiness itself is not yet fixed.

The workflow and manifests are local source changes only. GitHub execution and
branch protection are not verified; an authorized maintainer must require the
`checks`, `agent`, and `secrets` jobs before claiming that merges are blocked.
The existing Expo doctor step remains advisory; native device QA remains open.

Cloud deployment, image build/startup smoke, real-user provider validation,
complete process-secret coverage, DB/worker/storage readiness, identifier-only
telemetry checks, backup/restore, media durability, and unknown-delivery
reconciliation remain open. The source changes do not authorize applying the
unapplied migrations, restarting live services, or sending to recipients.

Before deploying these changes, provision a version of `vk-internal-api-key` with
explicit authorization. Remaining secret coverage includes optional provider choices
outside the current AeroDataBox/Open-Meteo monitor combination; the shared monitor
registry currently needs WeatherAPI credentials if that provider is selected.

Continue tasks 4–8 from [the unchanged roadmap](VAYCA_NEXT_ACTIONS.md); this is
release-check progress, not a production-readiness sign-off.
