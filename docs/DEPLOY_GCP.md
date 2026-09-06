# VAYCA sandbox deployment

The deployable boundary for the WhatsApp/weather/flight agent is
`services/vayca-agent`. It contains the FastAPI webhook/API, Postgres-backed
runtime, migration job, and a separate monitor process. The Expo app and
`apps/api` remain the mobile demo boundary: `apps/api` is still an in-memory
local API, so it is not presented as a persistent cloud API by this sandbox.

## Local Docker

```sh
cp .env.example .env
docker compose up --build
curl http://127.0.0.1:8000/health
curl http://127.0.0.1:8000/ready
```

The compose migration runs once before the agent. The monitor is opt-in and
requires a tenant UUID that already has monitoring subscriptions:

```sh
MONITOR_TENANT_ID=00000000-0000-0000-0000-000000000000 \
  docker compose --profile monitor up --build
```

The existing Fastify mobile demo can be started separately when needed:

```sh
docker compose --profile mobile up --build mobile-api
```

It remains an in-memory demo boundary and is intentionally not mixed into the
public Python agent service.

Use `docker compose down` to stop it. Postgres and MinIO use named local
volumes; remove them only when you intentionally want a clean database.

## GCP prerequisites

Install Docker, `gcloud`, Terraform 1.6+, `kubectl`, and `envsubst`. Authenticate
and select a project:

```sh
gcloud auth login
gcloud auth application-default login
gcloud config set project YOUR_PROJECT_ID
make gcp-bootstrap PROJECT_ID=YOUR_PROJECT_ID
```

`gcp-bootstrap` selects the project, configures Artifact Registry
authentication, and initializes the sandbox state locally. Terraform enables
the required APIs during plan/apply. The target does not apply infrastructure.

## Provision the sandbox

The Terraform root at `infra/terraform/environments/sandbox` creates:

- a low-footprint regional GKE Autopilot cluster (default `us-west1`),
- a VPC-native subnet and secondary Pod/Service ranges,
- an Artifact Registry Docker repository,
- Secret Manager containers (no secret values),
- two runtime service accounts with GKE Workload Identity bindings.

Review the plan before applying:

```sh
make terraform-plan PROJECT_ID=YOUR_PROJECT_ID
make terraform-apply PROJECT_ID=YOUR_PROJECT_ID ALLOW_APPLY=1
```

No Cloud SQL instance is created by default. Put a managed Postgres URL in the
database secret instead; this keeps the sandbox bill and Terraform state small.

## Add secret versions

Terraform only creates secret containers. Add values out of band, never to
Terraform variables, YAML, or git:

```sh
printf %s "$DATABASE_URL" | gcloud secrets versions add vk-database-url --data-file=-
printf %s "$OPENAI_API_KEY" | gcloud secrets versions add vk-openai-api-key --data-file=-
printf %s "$WEATHERAPI_API_KEY" | gcloud secrets versions add vk-weatherapi-api-key --data-file=-
printf %s "$AERODATABOX_API_KEY" | gcloud secrets versions add vk-aerodatabox-api-key --data-file=-
printf %s "$WHATSAPP_ACCESS_TOKEN" | gcloud secrets versions add vk-whatsapp-access-token --data-file=-
printf %s "$WHATSAPP_PHONE_NUMBER_ID" | gcloud secrets versions add vk-whatsapp-phone-number-id --data-file=-
printf %s "$WHATSAPP_APP_SECRET" | gcloud secrets versions add vk-whatsapp-app-secret --data-file=-
printf %s "$WHATSAPP_VERIFY_TOKEN" | gcloud secrets versions add vk-whatsapp-verify-token --data-file=-
```

The Kubernetes SecretProviderClass mounts these values through the GKE Secret
Manager CSI integration. The image entrypoint reads mounted files into process
environment variables; no Kubernetes Secret or plaintext manifest is needed.

## Build, push, and deploy

```sh
make build PROJECT_ID=YOUR_PROJECT_ID IMAGE_TAG=dev
make push PROJECT_ID=YOUR_PROJECT_ID IMAGE_TAG=dev
make deploy PROJECT_ID=YOUR_PROJECT_ID IMAGE_TAG=dev \
  WHATSAPP_TENANT_ID=YOUR_TENANT_UUID WHATSAPP_USER_ID=YOUR_USER_UUID \
  MONITOR_TENANT_ID=YOUR_TENANT_UUID \
  FLIGHT_PROVIDER=aerodatabox WEATHER_PROVIDER=weatherapi
make status
```

After explicit deployment/migration approval, `make deploy` authenticates `kubectl`,
applies bootstrap resources, replaces the prior migration Job and waits for successful
migration completion before applying API/monitor workloads. It then waits for both
Deployment rollouts. Any failed phase exits nonzero without applying later phases.
The script supports only `vk-sandbox`, matching the manifests and Workload Identity
bindings; another namespace requires a separately reviewed deployment configuration.
Set `MONITOR_TENANT_ID` in
`infra/kubernetes/base/configmap.yaml` (or pass the values to `make deploy` as
shown above) before using the monitor deployment. The monitor has no Service
or public port.

The flight monitor consumes only its database and selected flight-provider key;
it does not need the API's weather, model, gateway or WhatsApp secrets. The current
worker CSI mount/IAM is AeroDataBox-specific. Choosing AirLabs or FlightAware also
requires a separately reviewed secret-loader/mount/IAM update; changing only the
provider environment variable is not sufficient.

To inspect the fully substituted manifests without authentication or cluster writes:

```sh
PROJECT_ID=YOUR_PROJECT_ID FLIGHT_PROVIDER=aerodatabox \
  infra/kubernetes/deploy.sh --render-only
```

Do not apply the complete overlay directly: that bypasses the migration/workload
ordering. Staging is not a maintenance-window or rollback system. Before migrating
existing data, approve and verify backup/restore and quiesce existing intake/workers.
Bootstrap resources and an old running image are not rolled back automatically if
migration fails. Inspect the redacted failure and use the approved recovery plan.
The current manifests still lack inbox/delivery workers and durable shared media;
readiness may remain unhealthy until those rollout gates are completed.

The agent Service is `ClusterIP`: it does not expose an internet address.
Use an explicitly route-restricted HTTPS gateway for WhatsApp callbacks; never
forward the whole private API. The gateway is not provisioned by this manifest.
Applying this change to an existing LoadBalancer removes its direct public endpoint,
so arrange the gateway and obtain deployment approval first.

Outside development/test, private routes return 503 if `INTERNAL_API_KEY` is
missing or blank, and 401 for a missing/wrong request key. This is a trusted
gateway credential, not a mobile credential. Independently authenticated webhooks
and itinerary grants continue working without this key.

Check the private origin locally with a port-forward (in a separate terminal):

```sh
kubectl -n vk-sandbox get service vk-agent
kubectl -n vk-sandbox port-forward service/vk-agent 8000:80
curl http://127.0.0.1:8000/health
curl http://127.0.0.1:8000/ready
```

Redeploy an immutable image tag with the same `make build`, `make push`, and
`make deploy` sequence. Roll back the API deployment if a new image fails:

```sh
kubectl -n vk-sandbox rollout undo deployment/vk-agent
kubectl -n vk-sandbox rollout status deployment/vk-agent
```

## Operations

```sh
make status
make logs
kubectl -n vk-sandbox logs deployment/vk-monitor --tail=200
make destroy PROJECT_ID=YOUR_PROJECT_ID ALLOW_DESTROY=1
```

The sandbox intentionally has one API replica, one monitor replica, small
resource requests, no Redis, and no always-on public worker. Add HPA, a managed
certificate, Cloud SQL, or a durable queue only after measured traffic or a
specific production requirement.

## Sandbox Cost Notes

Autopilot charges for requested pod resources while workloads run; the regional
cluster, external LoadBalancer, Artifact Registry storage, Secret Manager, and
any external Postgres provider are additional billable surfaces. The default
configuration deliberately avoids Cloud SQL, NAT, Redis, multiple replicas, and
extra public services. Run `make destroy-sandbox PROJECT_ID=YOUR_PROJECT_ID
ALLOW_DESTROY=1` when the sandbox is no longer needed. This does not delete an
external database referenced by `DATABASE_URL`.
