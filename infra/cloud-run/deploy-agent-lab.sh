#!/bin/sh
# Deploy the private, scale-to-zero Agent Lab and its one-shot worker job.
# This script never migrates or seeds the shared database.
set -eu

: "${PROJECT_ID:?}"
: "${IMAGE:?Use an immutable VAYCA image digest}"
: "${IAP_OPERATOR_EMAIL:?Set the one Google account allowed to use the lab}"

[ "$PROJECT_ID" = project-d7d262e6-00ab-4204-b27 ] || {
  echo "Wrong deployment project" >&2
  exit 1
}

REGION="${REGION:-us-west1}"
PROJECT_NUMBER="${PROJECT_NUMBER:-1040240521852}"
SERVICE=vayca-agent-lab
JOB=vayca-agent-lab-worker
RUNTIME="${RUNTIME_SERVICE_ACCOUNT:-vayca-agent-lab@$PROJECT_ID.iam.gserviceaccount.com}"
SQL="$PROJECT_ID:$REGION:vayca-db"
LAB_TENANT_ID=00000000-0000-0000-0000-00000000a001

case "$IMAGE" in
  "$REGION-docker.pkg.dev/$PROJECT_ID/vayca/agent@sha256:"*) ;;
  *) echo "Use an immutable VAYCA image digest" >&2; exit 1 ;;
esac

JOB_ENV="APP_ENV=production,AGENT_LAB_ENABLED=true,AGENT_LAB_ONLY=true,AGENT_LAB_DAILY_MODEL_BUDGET_USD=1,EMBEDDED_INBOX_WORKER=false,ATTACHMENT_ALLOWED_HOSTS=localhost,CHECKPOINT_AUTO_SETUP=false,FLIGHT_PROVIDER=fake,WEATHER_PROVIDER=fake,SEARCH_PROVIDER=fake,RECOMMENDATION_PROVIDER=web"
JOB_SECRETS="DATABASE_URL=vayca-database-url:1,INTERNAL_API_KEY=vayca-internal-api-key:1,INTERNAL_PRINCIPAL_SECRET=vayca-internal-principal-secret:1,OPENAI_API_KEY=vayca-openai-api-key:1"
SERVICE_ENV="APP_ENV=production,AGENT_LAB_ENABLED=true,AGENT_LAB_ONLY=true,AGENT_LAB_DAILY_MODEL_BUDGET_USD=1,EMBEDDED_INBOX_WORKER=false,PUBLIC_CHANNEL_ONLY=true,ATTACHMENT_ALLOWED_HOSTS=localhost,CHECKPOINT_AUTO_SETUP=false,FLIGHT_PROVIDER=fake,WEATHER_PROVIDER=fake,SEARCH_PROVIDER=fake,RECOMMENDATION_PROVIDER=web,AGENT_LAB_WORKER_PROJECT_ID=$PROJECT_ID,AGENT_LAB_WORKER_REGION=$REGION,AGENT_LAB_WORKER_JOB_NAME=$JOB"
SERVICE_SECRETS="DATABASE_URL=vayca-database-url:1,INTERNAL_API_KEY=vayca-internal-api-key:1,INTERNAL_PRINCIPAL_SECRET=vayca-internal-principal-secret:1,OPENAI_API_KEY=vayca-openai-api-key:1,ADMIN_USERNAME=vayca-admin-username:1,ADMIN_PASSWORD=vayca-admin-password:1"

gcloud run jobs deploy "$JOB" --project="$PROJECT_ID" --region="$REGION" \
  --image="$IMAGE" --service-account="$RUNTIME" --set-cloudsql-instances="$SQL" \
  --command=python --args=scripts/run_inbox_worker.py,--tenant-id,"$LAB_TENANT_ID",--once \
  --set-env-vars="$JOB_ENV" --set-secrets="$JOB_SECRETS" \
  --memory=2Gi --cpu=1 --max-retries=0 --task-timeout=120s --quiet

gcloud run deploy "$SERVICE" --project="$PROJECT_ID" --region="$REGION" \
  --image="$IMAGE" --service-account="$RUNTIME" --set-cloudsql-instances="$SQL" \
  --port=8000 --cpu=1 --memory=2Gi --min=0 --max=1 --concurrency=20 \
  --cpu-throttling --timeout=60 --no-allow-unauthenticated --iap \
  --startup-probe='httpGet.path=/health,initialDelaySeconds=0,timeoutSeconds=3,periodSeconds=10,failureThreshold=24' \
  --liveness-probe='httpGet.path=/health,initialDelaySeconds=30,timeoutSeconds=3,periodSeconds=30,failureThreshold=3' \
  --set-env-vars="$SERVICE_ENV" --set-secrets="$SERVICE_SECRETS" --quiet

# The API service identity is the only caller that can start this job.
gcloud run jobs add-iam-policy-binding "$JOB" --project="$PROJECT_ID" --region="$REGION" \
  --member="serviceAccount:$RUNTIME" --role=roles/run.invoker --quiet

# Cloud Run's direct IAP integration authenticates the browser before Basic Auth.
gcloud run services add-iam-policy-binding "$SERVICE" --project="$PROJECT_ID" --region="$REGION" \
  --member="serviceAccount:service-$PROJECT_NUMBER@gcp-sa-iap.iam.gserviceaccount.com" \
  --role=roles/run.invoker --quiet
gcloud iap web add-iam-policy-binding --project="$PROJECT_ID" --region="$REGION" \
  --resource-type=cloud-run --service="$SERVICE" \
  --member="user:$IAP_OPERATOR_EMAIL" --role=roles/iap.httpsResourceAccessor --quiet

echo "Agent Lab deployed with scale-to-zero API and one-shot worker job."
