# Hosted VAYCA Agent Lab

The hosted lab is a private operator surface for testing synthetic conversations. It is separate from the WhatsApp service and uses the existing Cloud SQL database and durable inbox records.

## Runtime and cost

The API service is `vayca-agent-lab` with `min-instances=0`, request-based billing, and a maximum of one instance. A message creates an `InboundWork` row, then the API starts `vayca-agent-lab-worker` as a Cloud Run Job. The job runs `scripts/run_inbox_worker.py --once`, processes the durable row, drains only the synthetic tenant, and exits. There is no always-running lab worker.

Cloud SQL remains the fixed hosting cost. Mock conversations make no model calls. Live conversations use the configured router and existing `AgentRun`/`ModelCall` telemetry. New live messages are rejected once the synthetic tenant's recorded model estimate reaches `AGENT_LAB_DAILY_MODEL_BUDGET_USD` (default `$1.00`); this is an application admission guard, not a billing cap for a call already in progress.

References: [Cloud Run pricing](https://cloud.google.com/run/pricing), [Cloud SQL pricing](https://cloud.google.com/sql/pricing).

## Deploy manually

The deployment is intentionally not part of the WhatsApp workflow. Build and verify an immutable image with the normal CI pipeline, then run the manual `Deploy VAYCA Agent Lab` workflow with:

- the Artifact Registry image digest, for example `us-west1-docker.pkg.dev/project-d7d262e6-00ab-4204-b27/vayca/agent@sha256:...`;
- the one Google account that should access the lab.

The deploy script expects these existing Secret Manager entries:

- `vayca-database-url`
- `vayca-internal-api-key`
- `vayca-openai-api-key` (needed for live mode)
- `vayca-admin-username`
- `vayca-admin-password`

Before the first run, provision `vayca-agent-lab@PROJECT_ID.iam.gserviceaccount.com` with Cloud SQL Client, Secret Manager Secret Accessor, and permission to use the image. The deploy identity also needs permission to deploy Cloud Run services/jobs and grant IAM bindings. Direct Cloud Run IAP may require one initial console setup for the project's OAuth client; the script then enables IAP and grants the selected account `roles/iap.httpsResourceAccessor`. See [IAP for Cloud Run](https://cloud.google.com/run/docs/securing/identity-aware-proxy-cloud-run).

The script does not run migrations, seed records, or change the existing WhatsApp service.

## Test it

1. Open the private Cloud Run URL and complete IAP with the configured Google account.
2. Complete the existing Basic Auth prompt with the configured admin credentials.
3. Open `/admin/lab` and choose `Mock`.
4. Send `Plan my trip`, then `Paris`, then `October 1-7, 2026`.
5. The browser polls the durable job. The first reply asks for a destination, the next asks for dates, and the final state contains the trip. The run list should show zero model calls and the budget panel should remain at `$0`.
6. Create a fresh `Live` session only when a model provider is configured. The run metadata will show provider/model, tokens, latency, and estimated cost. Live cases are marked provider-dependent when exported.

If a worker start fails after the durable row is written, the response is still retained and the operator can retry the job with the lab's trigger endpoint; no message is sent to WhatsApp or email.

## Operations

The lab view is the first operator report: it shows transcript, durable job state, approvals, simulated execution outcomes, feedback, run metadata, and today's live-model estimate. Cloud Run and Cloud SQL logs remain the infrastructure source of truth.

Useful read-only queries:

```sh
gcloud logging read \
  'resource.type="cloud_run_job" AND resource.labels.job_name="vayca-agent-lab-worker"' \
  --project=project-d7d262e6-00ab-4204-b27 --limit=20

gcloud logging read \
  'resource.type="cloud_run_revision" AND resource.labels.service_name="vayca-agent-lab"' \
  --project=project-d7d262e6-00ab-4204-b27 --limit=50
```

Worker duration and failure counts come from Cloud Run Job executions. Model calls, token usage, latency, and estimated cost come from `ModelCall`/`AgentRun` records in the lab view and the authenticated admin cost report. Configure a Google Cloud budget alert separately; the `$1` guard only controls new live lab jobs.
