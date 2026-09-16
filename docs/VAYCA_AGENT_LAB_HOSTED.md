# Hosted VAYCA Lab Run Center

Open [VAYCA Lab](https://vayca-agent-lab-ff36xert4q-uw.a.run.app/admin/lab).
The production traveler agent is the separate `vayca-agent` Cloud Run service.
Lab uses `vayca-agent-lab` and the existing `vayca-agent-lab-worker` job.
Traveler login, trip permissions, and itineraries are unchanged.

## Sign in and run

1. The configured owner, `withvayca@gmail.com`, chooses **Set up owner** on the
   login page, supplies the existing **Lab** admin password, and chooses a new
   account password. This bootstrap works once. Normal Lab use then requires
   the new account email/password, not shared Basic Auth.
2. Hosted status shows environment, deployed revision, allowlisted model,
   provider readiness, and daily budget. The header identifies the member/role.
3. **Plan a trip** uses the existing conversational runtime. **Repair a trip**
   uses the fixed synthetic MCP experiment or bounded seeded generator.
4. Live execution requires explicit confirmation showing model and limits.
   Offline verification makes no model calls. Missing provider configuration
   is a setup error, never a successful live run.
5. The saved run debugger shows messages, observed tools, proposals, evaluator
   findings, status, and downloads. Refresh resumes the durable run view.
   A proposed itinerary is not an executed booking change.
6. Runs default to personal. Their creator can share with the team. Members
   see their own and team-visible runs; the owner can inspect all workspace
   runs. `/admin/lab/replanning` remains a direct repair link.

Use fictional requests only. Agents operate in the synthetic Lab tenant and
cannot book, cancel, access traveler data, or send traveler messages. Account
invitations are separate explicit administrative emails, not agent tools.

## Accounts and email

Lab accounts are separate from traveler identities. Passwords use salted
scrypt. Random session tokens are stored as hashes. Cookies are HttpOnly,
Secure in production, SameSite=Lax, and expire in 12 hours. Mutating requests
require a session CSRF token and same-origin checks. Password setup links are
one-use and expire after an hour; tokens are hashed at rest and carried in a
URL fragment, removed by the login page, not HTTP access logs. Password changes
revoke old sessions; owners can revoke members. Login attempts are rate-limited
in the shared database. Secrets are not returned by status or run APIs.

Owner invitations and password reset use the existing Resend dependency.
Configure a server-side Secret Manager key and verified sender. Until then,
the UI/API reports unavailable email; owner setup does not require email.
Never put secret values in source, URLs, screenshots, or chat.

`AGENT_LAB_ACCOUNTS_ENABLED=true` requires `AGENT_LAB_ONLY=true`. Production
`/admin` Basic Auth and traveler authentication are unchanged. Cloud Run is
network-reachable; application accounts, not IAP, protect the Lab. Owners
select from the server's model allowlist. Keys and budget ceilings remain
deployment configuration.

On account-enabled hosting, `/admin/lab` serves the evidence workspace with
separate Overview, Playground, Scenarios, Runs, Tool bench, and Settings pages.
Runs open a chronology-first debugger for observable behavior, checks, and source
evidence; Replanning remains a dedicated page. The account session and CSRF
boundary protect the existing session/evaluation APIs, and the worker does not
drain legacy inbox work. The legacy CLI remains available locally with account
mode disabled.

## Durable execution and evidence

The API commits a `lab_runs` row before invoking the existing worker job.
Planning reuses `AgentLab` and its durable synthetic inbox. Replanning reuses
`run_case`/`run_batch`, actual stdio MCP, the real replanning adapter, generator,
and deterministic evaluator. Cloud SQL stores run ownership, visibility,
configuration, status, timestamps, and observable artifacts. CLI artifact
directories remain unchanged. Each replanning case has isolated temporary
SQLite state; generated fixtures and evaluator expectations remain separate
files in the artifact bundle and are not supplied to the agent.

Queue claims use row locks/leases. A lost worker is marked timeout on a subsequent
run read or worker recovery check, never automatically replayed into another paid call.
Queued runs can retry worker startup; completed/failed execution requires a
deliberate new run. There is no new service or always-running worker. Job
retries are disabled and the job has a 900-second limit.

Each case has 60-second, 20-model-call, and 20-tool-call limits; batches have at
most 10 cases and retain the harness batch limit. Live planning pins the chosen
model without escalation. The existing database-backed provider budget ledger
reserves before paid calls and records settled use. A separate conservative
admission allowance holds $0.10 per live case for the UTC day; it is not actual
cost and is not automatically refunded. Both default to
`AGENT_LAB_DAILY_MODEL_BUDGET_USD=1`. Unknown token/cost metadata stays unknown.
Cloud hosting cost is separate; this is not a cloud-billing ledger.

An agent can fail checks while the harness completes correctly. Skipped,
timeout, interrupted, malformed, invalid-fixture, and evaluator-error evidence
must not be reported as passes. Planning shows existing conversation telemetry,
not an invented equivalent of the replanning grader. Hidden reasoning is never
requested. Related synthetic variants are not independent generalization data.

## Deployment and verification

Before committing, run the complete gate against a disposable local database:

```sh
TEST_DATABASE_URL=postgresql+psycopg://vayca_test@127.0.0.1:55439/vayca_test \
  sh tools/check-ci.sh all
```

Migration `0027_lab_accounts_runs` creates only Lab-owned tables. Run
`uv run alembic upgrade head` using the approved Cloud SQL migration job before
deploying the tested image. Source deploys do not migrate or seed automatically;
the existing schema gate remains enabled.

The **Deploy VAYCA Agent Lab** workflow takes `image` (immutable digest),
`source_sha` (tested commit), and `owner_email`. Optional `resend_secret` is a
Secret Manager version reference, not a key; `resend_from_email` is a verified
sender. Equivalent script invocation:

```sh
PROJECT_ID=project-d7d262e6-00ab-4204-b27 \
AGENT_LAB_OWNER_EMAIL=withvayca@gmail.com \
SOURCE_SHA="$TESTED_COMMIT" IMAGE="$TESTED_IMAGE_DIGEST" \
  sh infra/cloud-run/deploy-agent-lab.sh
```

The workflow checks candidate health, login, anonymous access rejection, and
production-agent health before promoting Lab traffic. Existing IAM bindings
are preserved. Runtime IAM needs Cloud SQL, configured secrets, image access,
and permission to invoke the existing worker.

## Local checks and limitations

Existing local Basic Auth and CLI remain supported, with account mode disabled
by default. See [the replanning guide](../services/vayca-agent/docs/VAYCA_LAB.md)
for fixed runs, seeded batches, offline checks, and reports. For local accounts,
use a dedicated migrated database with checkpoints and configure
`AGENT_LAB_ACCOUNTS_ENABLED=true`, `AGENT_LAB_ONLY=true`,
`AGENT_LAB_ENABLED=true`, `APP_ENV=development`, `AGENT_LAB_OWNER_EMAIL`, and
`AGENT_LAB_BASE_URL=http://127.0.0.1:8000`. Start the API and existing
tenant-scoped worker; a manually drained queue does not need Cloud Run.

From `services/vayca-agent`:

```sh
uv run pytest tests/integration/test_lab_accounts.py tests/services/test_lab_runs.py
uv pip install --python .venv-ci/bin/python -r requirements-browser-smoke.txt
.venv-ci/bin/python -m playwright install chromium
ADMIN_USERNAME=ci-operator ADMIN_PASSWORD=ci-test-password \
  .venv-ci/bin/python scripts/ci_lab_center_smoke.py
LAB_PLAYWRIGHT_MODULE="$(.venv-ci/bin/python -c 'import pathlib,playwright; print(pathlib.Path(playwright.__file__).parent / "driver" / "package")')" \
  node scripts/check_lab_center.mjs
```

The account browser smoke uses the real local API, worker, database and offline
MCP harness. Additional browser tests use deterministic HTTP fixtures for error
and sharing states. Neither proves a paid provider call or
physical-device keyboard behavior. CI does not launch paid calls. Use run IDs
and artifact bundles, then Cloud Run service/job logs, for diagnostics. A
healthy endpoint alone does not prove worker, provider, or email delivery health.
