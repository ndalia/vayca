# Hosted VAYCA Agent Lab

The hosted lab is a private operator surface for testing synthetic
conversations. It is separate from the WhatsApp service and uses the existing
Cloud SQL database and durable inbox records. It is not the traveler-facing
web product and it is not a map or itinerary visual-verification tool.

## Actual authentication boundary

The existing Cloud Run service is reachable at the network layer, while the
application protects `/admin`, `/admin/lab`, and all Agent Lab API routes with
HTTPS HTTP Basic Auth using the configured admin credentials. The source deploy
script preserves those existing access bindings and does not mutate Cloud Run
IAM policy.

The deployment workflow currently asks for `operator_email`, but the current
deployment script does not use it to configure IAP. Do not describe that input
as access control. If Google IAP or an allowlist is required later, the deploy
script and its IAM/OAuth setup must change together; this document intentionally
describes the deployed behavior today.

The service's existing Secret Manager names are:

- `vayca-database-url`
- `vayca-internal-api-key`
- `vayca-internal-principal-secret`
- `vayca-openai-api-key`
- `vayca-agent-lab-admin-username`
- `vayca-agent-lab-admin-password`

Use the HTTPS Cloud Run URL and the Basic Auth prompt. Never put any of these
values in browser code, a URL, or a checked-in file. The runtime service account
also needs Cloud SQL Client, Secret Manager Secret Accessor, image access, and
permission to invoke the one-shot worker job. The deployment script does not
run migrations, seed records, or change the existing WhatsApp service.

## Runtime and cost

The API service is `vayca-agent-lab` with `min-instances=0`, request-based
billing, and a maximum of one instance. A message creates an `InboundWork` row,
then the API starts `vayca-agent-lab-worker` as a Cloud Run Job. The job runs
`scripts/run_inbox_worker.py --once`, processes the durable row, drains only the
synthetic tenant, and exits. There is no always-running lab worker.

Cloud SQL remains the fixed hosting cost. Mock conversations make no model
calls. Live conversations use the configured router and existing
`AgentRun`/`ModelCall` telemetry. New live messages are rejected once the
synthetic tenant's recorded model estimate reaches
`AGENT_LAB_DAILY_MODEL_BUDGET_USD` (default `$1.00`); this is an application
admission guard, not a billing cap for a call already in progress.

Paid evaluation calls use a separate bounded ledger. The Lab displays its
`used`, `reserved`, `remaining`, and `limit` values; do not interpret that
ledger as the run telemetry cost total. A run with unknown provider pricing or
usage is shown as `Unavailable`, not as zero.

References: [Cloud Run pricing](https://cloud.google.com/run/pricing),
[Cloud SQL pricing](https://cloud.google.com/sql/pricing).

## Deploy manually

Build and verify an immutable image with the normal CI pipeline, then run the
manual `Deploy VAYCA Agent Lab` workflow with the Artifact Registry image
digest, for example:

```text
us-west1-docker.pkg.dev/project-d7d262e6-00ab-4204-b27/vayca/agent@sha256:…
```

Provision the service account named by `RUNTIME_SERVICE_ACCOUNT` (or the
existing runtime account `vayca-agent@PROJECT_ID.iam.gserviceaccount.com`) before
deployment.
The deploy account requires non-destructive permission to create, inspect, and
update Cloud Run services/jobs. Public service access and the worker invoker
binding are bootstrapped separately and preserved by source deploys. The deploy
script does not grant a Google-user invoker role, configure IAP, or migrate the
database.

Run the application and checkpoint migrations separately, using the same
Cloud SQL target, before sending traffic to the service. Check the deployment
logs and `/ready` after deployment; a successful Cloud Run revision does not
prove that schema or worker readiness gates passed.

## Test it

1. Open the HTTPS Cloud Run service URL.
2. Complete the existing Basic Auth prompt with the lab admin credentials.
3. Open `/admin/lab` and choose `Mock`.
4. Send `Plan my trip`, then `Paris`, then `October 1-7, 2026`.
5. The browser polls the durable job. The first reply asks for a destination,
   the next asks for dates, and the final state contains the trip. The run list
   should show zero model calls and the model budget should remain at `$0`.
6. Run a regression only after the mock path passes. Evaluation rows are
   persisted per completed case and the Overview history endpoint is refreshed
   while the POST is pending; the UI does not claim the evaluation finished
   until that POST resolves.
7. Use a fresh `Live` session only when a model provider is configured. Run
   Ollama locally when possible. The hosted deploy enables bounded cloud
   evaluation with the existing server-side `OPENAI_API_KEY`; local defaults
   remain disabled. Select `Live` execution plus `OpenAI judge` only after the
   mock evidence passes.

Calibration uses the active
`VAYCA_EVAL_CALIBRATION_DATASET_VERSION`, defaulting to
`operator-reviewed-v1`. Acceptance requires the submitted dataset version to
match the configured active version, a dataset hash, and matching prompt,
model, rubric, and policy evidence. Changing the dataset version requires a
new calibration, as do prompt, model, or rubric changes. Comparison requires
explicit baseline and candidate evaluation IDs plus an accepted calibration ID.

Negative feedback is review input. It can create a draft regression candidate
with source session/run references and no copied raw feedback text. A draft
cannot be approved blindly: open **Review in Playground**, inspect the source
conversation, enter the expected JSON case artifact, mark it reviewed, and use
the regression endpoint. The resulting case still needs deliberate Git review.

If a worker start fails after the durable row is written, the response is still
retained and the operator can retry the job with the authenticated lab trigger
endpoint; no message is sent to WhatsApp or email.

## Operations

The Lab view is the first operator report: it shows transcript, durable job
state, approvals, simulated execution outcomes, feedback, persisted evaluation
history, candidate source/artifact fields, failures, and today's live-model
estimate. Cloud Run and Cloud SQL logs remain the infrastructure source of
truth.

Useful read-only queries:

```sh
gcloud logging read \
  'resource.type="cloud_run_job" AND resource.labels.job_name="vayca-agent-lab-worker"' \
  --project=project-d7d262e6-00ab-4204-b27 --limit=20

gcloud logging read \
  'resource.type="cloud_run_revision" AND resource.labels.service_name="vayca-agent-lab"' \
  --project=project-d7d262e6-00ab-4204-b27 --limit=50
```

Worker duration and failure counts come from Cloud Run Job executions. Model
calls, token usage, latency, and estimated cost come from `ModelCall`/`AgentRun`
records in the Lab view and authenticated admin cost report. Configure a Google
Cloud budget alert separately; the `$1` guard only controls new live lab jobs.

Candidate release controls only record operator-attested evidence through
`POST /v1/admin/lab/candidates/{id}/release`. They require the approved → merged
→ deployed sequence and the same evaluated 40-character commit. The evidence
records `operator_attested=true` and `synthetic_smoke=unverified`; it requires
HTTPS review/deployment URLs and a rollback commit for deployed status. No Git
operation or deployment is invoked by the UI or API.
