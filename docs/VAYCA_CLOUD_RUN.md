# VAYCA Cloud Run MVP

## Hosting

Project: `project-d7d262e6-00ab-4204-b27`, region: `us-west1`.

- Agent and durable inbox/reply worker: Cloud Run service `vayca-agent`, one warm instance, 1 CPU, 2 GiB RAM, instance-based billing.
- Stable WhatsApp callback: `https://vayca-agent-1040240521852.us-west1.run.app/webhooks/whatsapp`.
- Database: Cloud SQL PostgreSQL 16, `vayca-db`, database `vayca`, shared-core `db-f1-micro`, daily backups with seven retained, deletion protection. This is a small zonal test database, not a high-availability production database.
- Private media: `gs://vayca-private-1040240521852`, uniform bucket-level access and public-access prevention.
- Credentials: individual `vayca-*` Secret Manager secrets, accessible to the dedicated runtime identity. Deployment pins version 1; token rotation requires adding a version and updating the deployment reference.
- Container images: Artifact Registry repository `vayca`. Build source is staged separately in `gs://vayca-build-1040240521852`.

No trip state is stored on the Cloud Run container filesystem. Cloud Run replacements retain database records, conversation checkpoints and private media. The local database remains an offline pre-cutover copy; do not restart the local worker against it after cutover.

## Public boundary

The service is publicly invokable for Meta. Application routing allows only the WhatsApp webhook, token-protected itinerary editor/data routes, static editor assets, and payload-free `/health`. Other routes, including `/v1/*`, `/docs`, `/openapi.json` and `/ready`, return 404. WhatsApp POSTs require the configured Meta app signature. Itinerary data requires a bearer grant; loading the editor shell alone does not expose trip data.

The same Cloud Run hostname also serves the public static marketing page at `/` with `/styles.css`, `/script.js`, and `/assets/*`. Those files are bundled from the repository's `marketing/` directory; they do not expose trip data or private media.

Cloud Run probes restart an instance whose embedded worker has stopped. Database worker heartbeats retain their existing inbox/delivery health checks. This deployment does not start the separate paid flight-monitor polling loop or enable new paid reminder sends.

## Updates

`.github/workflows/deploy-agent.yml` runs after successful `VAYCA CI` on a push to `master` in the original repository. GitHub uses Workload Identity Federation restricted to repository ID `967852808`, owner ID `9027413` and `refs/heads/master`; no long-lived Google service-account key is stored in GitHub.

The workflow builds the exact tested commit, resolves its immutable image digest, runs a read-only database-schema check, deploys a tagged candidate, verifies health and the public route boundary, and then promotes traffic. Existing traffic is preserved until candidate verification. Inbox claims fence overlapping worker revisions. A failed candidate check does not promote traffic; inspect the candidate worker as it may already poll the shared durable inbox.

Application migrations and checkpoint setup are not run automatically on container startup. A source/schema mismatch fails the deployment check and requires a separately approved migration. Never seed, recreate, or restore over the live database as part of a normal deploy.

Manual deployment of an already-built digest:

```sh
PROJECT_ID=project-d7d262e6-00ab-4204-b27 \
IMAGE=us-west1-docker.pkg.dev/project-d7d262e6-00ab-4204-b27/vayca/agent@sha256:YOUR_VERIFIED_DIGEST \
WHATSAPP_TENANT_ID=YOUR_EXISTING_TENANT_UUID \
WHATSAPP_USER_ID=YOUR_EXISTING_BOOTSTRAP_USER_UUID \
sh infra/cloud-run/deploy.sh
```

`WHATSAPP_TENANT_ID` and `WHATSAPP_USER_ID` are server-owned configuration,
not credentials. They must identify records that already exist in the VAYCA
database; the deploy script passes them as Cloud Run environment variables so
the embedded inbox/reply worker cannot start against an implicit or fabricated
scope. The GitHub workflow reads the same two values from repository secrets
`VAYCA_WHATSAPP_TENANT_ID` and `VAYCA_WHATSAPP_USER_ID`. All tokens and keys
remain in the `vayca-*` Secret Manager entries above.

The script stages a candidate; verify it before promoting with `gcloud run services update-traffic`. Keep the same service hostname and database on subsequent updates. To roll back code, route traffic to a previous compatible revision; do not roll back the database blindly.

## Cost controls

The monthly budget is $100, measured before credits. Alerts are configured at 50%, 90%, 100%, and forecasted 100%, using the billing account's default recipients. This is an alert, not a hard spending cap. The service has a maximum of one instance; deployments can temporarily overlap revisions. Cloud SQL, build/storage usage and provider API costs are separate. Direct OpenAI/Meta/flight-provider charges are not covered by Google credits.

The warm instance and instance-based CPU billing are intentional: the same
`vayca-agent` process polls the durable inbox and drains the outbox. Switching
`min=1` to scale-to-zero or enabling CPU throttling before moving that worker
would trade cost for missed or delayed WhatsApp delivery. Before changing the
runtime shape, verify what is actually deployed; the repository also contains
optional TypeScript Cloud Run and GKE paths that may be dormant or duplicated:

```sh
gcloud run services describe vayca-agent \
  --project="$PROJECT_ID" --region=us-west1 \
  --format='yaml(spec.template.scaling,spec.template.maxInstanceRequestConcurrency,spec.template.containers[0].resources,spec.template.containers[0].resources.cpuIdle,status.traffic)'
gcloud run revisions list \
  --service=vayca-agent --project="$PROJECT_ID" --region=us-west1 \
  --format='table(metadata.name,spec.scaling.minInstanceCount,spec.scaling.maxInstanceCount,status.traffic)'
gcloud sql instances list --project="$PROJECT_ID" \
  --format='table(name,region,tier,state)'
gcloud container clusters list --project="$PROJECT_ID" \
  --format='table(name,location,status,autopilot)'
```

The low-risk savings order is: pause confirmed unused resources, then reduce
candidate/serving revision overlap during rollouts, and only then consider a
separate worker service or job. Live utilization, billing, and authenticated
resource inventory were not available from this checkout, so no production
scaling change is claimed here.

## Initial verification — September 7, 2026

- Source and restored database compared exactly: 557 rows across 32 tables, including checkpoints. Comparison is independent of operating-system collation.
- 29 private media objects uploaded and verified with SHA-256 readback.
- Local native database backup retained in the ignored, private `var/backups` directory. Google daily backups enabled; a live Cloud SQL backup-restore drill remains unverified.
- 395 Python tests passed; two existing Starlette deprecation warnings remain.
- Cloud image build and read-only schema job succeeded.
- Hosted health/editor requests passed; private routes returned 404; unauthenticated itinerary data returned 401.
- WhatsApp verification handshake and signed empty webhook passed; invalid signature rejected. No test message was sent to another recipient.
- Meta WABA callback switched to Cloud Run and read back successfully.
- Real phone-to-agent conversation and the first GitHub-triggered rollout require separate live verification; do not infer them from the checks above.

Operational logs are in Cloud Logging for `vayca-agent`; application logs omit payloads and raw exception text. Query cloud worker heartbeats and inbox/outbox statuses for delivery diagnosis without exporting message content.
