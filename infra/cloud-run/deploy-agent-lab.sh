#!/bin/sh
# Deploy the private, scale-to-zero Agent Lab and its one-shot worker job.
# This script never migrates or seeds the shared database.
set -eu

: "${PROJECT_ID:?}"
: "${IMAGE:?Use an immutable VAYCA image digest}"
: "${AGENT_LAB_OWNER_EMAIL:?Set the initial Lab owner email (not traveler authentication)}"

[ "$PROJECT_ID" = project-d7d262e6-00ab-4204-b27 ] || {
  echo "Wrong deployment project" >&2
  exit 1
}

REGION="${REGION:-us-west1}"
SERVICE=vayca-agent-lab
JOB=vayca-agent-lab-worker
RUNTIME="${RUNTIME_SERVICE_ACCOUNT:-vayca-agent@$PROJECT_ID.iam.gserviceaccount.com}"
SQL="$PROJECT_ID:$REGION:vayca-db"
LAB_TENANT_ID=00000000-0000-0000-0000-00000000a001
LAB_URL=https://vayca-agent-lab-ff36xert4q-uw.a.run.app

case "$AGENT_LAB_OWNER_EMAIL" in
  *[!a-zA-Z0-9.@_+-]*|*@*@*|'' ) echo "Invalid Lab owner email" >&2; exit 1 ;;
esac

case "$IMAGE" in
  "$REGION-docker.pkg.dev/$PROJECT_ID/vayca/agent@sha256:"*) ;;
  *) echo "Use an immutable VAYCA image digest" >&2; exit 1 ;;
esac

JOB_ENV="APP_ENV=production,AGENT_LAB_ENABLED=true,AGENT_LAB_ONLY=true,AGENT_LAB_DAILY_MODEL_BUDGET_USD=1,VAYCA_MODEL_FAST=openai:gpt-4o-mini,EMBEDDED_INBOX_WORKER=false,ATTACHMENT_ALLOWED_HOSTS=localhost,CHECKPOINT_AUTO_SETUP=false,FLIGHT_PROVIDER=fake,WEATHER_PROVIDER=fake,SEARCH_PROVIDER=fake,RECOMMENDATION_PROVIDER=web"
JOB_ENV="$JOB_ENV,AGENT_LAB_ACCOUNTS_ENABLED=true,VAYCA_RELEASE_COMMIT=${SOURCE_SHA:-unverified}"
JOB_SECRETS="DATABASE_URL=vayca-database-url:1,INTERNAL_API_KEY=vayca-internal-api-key:1,INTERNAL_PRINCIPAL_SECRET=vayca-internal-principal-secret:1,OPENAI_API_KEY=vayca-openai-api-key:1"
SERVICE_ENV="APP_ENV=production,AGENT_LAB_ENABLED=true,AGENT_LAB_ONLY=true,AGENT_LAB_DAILY_MODEL_BUDGET_USD=1,VAYCA_MODEL_FAST=openai:gpt-4o-mini,VAYCA_EVAL_CLOUD_ENABLED=true,VAYCA_EVAL_JUDGE_MODEL=openai:gpt-5.6-luna,VAYCA_EVAL_COMPARATOR_MODEL=openai:gpt-5.6-luna,VAYCA_EVAL_DAILY_CLOUD_BUDGET_USD=1,EMBEDDED_INBOX_WORKER=false,PUBLIC_CHANNEL_ONLY=true,ATTACHMENT_ALLOWED_HOSTS=localhost,CHECKPOINT_AUTO_SETUP=false,FLIGHT_PROVIDER=fake,WEATHER_PROVIDER=fake,SEARCH_PROVIDER=fake,RECOMMENDATION_PROVIDER=web,AGENT_LAB_WORKER_PROJECT_ID=$PROJECT_ID,AGENT_LAB_WORKER_REGION=$REGION,AGENT_LAB_WORKER_JOB_NAME=$JOB"
SERVICE_SECRETS="DATABASE_URL=vayca-database-url:1,INTERNAL_API_KEY=vayca-internal-api-key:1,INTERNAL_PRINCIPAL_SECRET=vayca-internal-principal-secret:1,OPENAI_API_KEY=vayca-openai-api-key:1,ADMIN_USERNAME=vayca-agent-lab-admin-username:1,ADMIN_PASSWORD=vayca-agent-lab-admin-password:1"
SERVICE_ENV="$SERVICE_ENV,AGENT_LAB_ACCOUNTS_ENABLED=true,AGENT_LAB_OWNER_EMAIL=$AGENT_LAB_OWNER_EMAIL,AGENT_LAB_BASE_URL=$LAB_URL,VAYCA_RELEASE_COMMIT=${SOURCE_SHA:-unverified}"

# Email credentials are server-side and optional; the UI reports unavailable
# invites/resets until both are configured. Never reuse traveler login secrets.
if [ -n "${LAB_RESEND_SECRET:-}" ]; then
  : "${LAB_RESEND_FROM_EMAIL:?Set a verified sender for Lab account emails}"
  SERVICE_SECRETS="$SERVICE_SECRETS,RESEND_API_KEY=$LAB_RESEND_SECRET"
  SERVICE_ENV="$SERVICE_ENV,RESEND_FROM_EMAIL=$LAB_RESEND_FROM_EMAIL"
fi

gcloud run jobs deploy "$JOB" --project="$PROJECT_ID" --region="$REGION" \
  --image="$IMAGE" --service-account="$RUNTIME" --set-cloudsql-instances="$SQL" \
  --command=python --args=scripts/run_inbox_worker.py,--tenant-id,"$LAB_TENANT_ID",--once \
  --set-env-vars="$JOB_ENV" --set-secrets="$JOB_SECRETS" \
  --memory=2Gi --cpu=1 --max-retries=0 --task-timeout=900s --quiet

gcloud run deploy "$SERVICE" --project="$PROJECT_ID" --region="$REGION" \
  --image="$IMAGE" --service-account="$RUNTIME" --set-cloudsql-instances="$SQL" \
  --port=8000 --cpu=1 --memory=2Gi --min=0 --max=1 --concurrency=20 \
  --cpu-throttling --timeout=60 \
  --startup-probe='httpGet.path=/health,initialDelaySeconds=0,timeoutSeconds=3,periodSeconds=10,failureThreshold=24' \
  --liveness-probe='httpGet.path=/health,initialDelaySeconds=30,timeoutSeconds=3,periodSeconds=30,failureThreshold=3' \
  --set-env-vars="$SERVICE_ENV" --set-secrets="$SERVICE_SECRETS" \
  --no-traffic --tag=candidate --quiet

# IAM bindings are bootstrapped separately. This deploy account intentionally does
# not mutate public access or worker invocation policy during a source deploy.

echo "Agent Lab candidate deployed with Lab accounts, durable runs, and the existing one-shot worker job."
