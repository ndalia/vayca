#!/bin/sh
# Deploy one immutable image. Database migrations are deliberately not automatic.
set -eu
: "${PROJECT_ID:?}"
: "${IMAGE:?}"
: "${WHATSAPP_TENANT_ID:?Set the existing VAYCA tenant UUID for the embedded worker}"
: "${WHATSAPP_USER_ID:?Set the existing VAYCA bootstrap user UUID}"
[ "$PROJECT_ID" = project-d7d262e6-00ab-4204-b27 ] || { echo "Wrong deployment project" >&2; exit 1; }
REGION=us-west1
SERVICE=vayca-agent
RUNTIME="vayca-agent@$PROJECT_ID.iam.gserviceaccount.com"
SQL="$PROJECT_ID:$REGION:vayca-db"
ADMIN_SECRET_VERSION="${ADMIN_SECRET_VERSION:-1}"
ADMIN_USERNAME_SECRET="${ADMIN_USERNAME_SECRET:-vayca-admin-username}"
ADMIN_PASSWORD_SECRET="${ADMIN_PASSWORD_SECRET:-vayca-admin-password}"
FAILURE_GITHUB_SECRET_NAME="${FAILURE_GITHUB_SECRET_NAME:-vayca-failure-github-installation-token}"
FAILURE_ISSUE_SYNC_ENABLED="${FAILURE_ISSUE_SYNC_ENABLED:-false}"
FAILURE_ISSUE_SYNC_DRY_RUN="${FAILURE_ISSUE_SYNC_DRY_RUN:-true}"
set -- --no-traffic
if [ "${INITIAL_DEPLOY:-0}" = 1 ]; then
  # A new service cannot have zero traffic; keep it IAM-private during verification.
  set -- --no-allow-unauthenticated
fi

case "$IMAGE" in
  "$REGION-docker.pkg.dev/$PROJECT_ID/vayca/agent@sha256:"*) ;;
  *) echo "Use an immutable VAYCA image digest" >&2; exit 1 ;;
esac

gcloud run jobs deploy vayca-schema-check --project="$PROJECT_ID" --region="$REGION" \
  --image="$IMAGE" --service-account="$RUNTIME" --set-cloudsql-instances="$SQL" \
  --command=python --args=scripts/check_schema.py \
  --set-env-vars=APP_ENV=production \
  --set-secrets=DATABASE_URL=vayca-database-url:1 \
  --memory=512Mi --cpu=1 --max-retries=0 --task-timeout=120s --quiet
gcloud run jobs execute vayca-schema-check --project="$PROJECT_ID" --region="$REGION" --wait --quiet

# ponytail: one warm instance handles this MVP; durable row claims fence rollout overlap.
# Split HTTP and worker services when traffic requires independent scaling.
if [ "${INITIAL_DEPLOY:-0}" != 1 ]; then
  gcloud run services update "$SERVICE" --project="$PROJECT_ID" --region="$REGION" \
    --remove-secrets=WHATSAPP_TENANT_ID,WHATSAPP_USER_ID,FAILURE_GITHUB_INSTALLATION_TOKEN \
    --no-traffic --quiet
fi
SERVICE_SECRETS="DATABASE_URL=vayca-database-url:1,INTERNAL_API_KEY=vayca-internal-api-key:1,INTERNAL_PRINCIPAL_SECRET=vayca-internal-principal-secret:1,OPENAI_API_KEY=vayca-openai-api-key:1,AERODATABOX_API_KEY=vayca-aerodatabox-api-key:1,WEATHERAPI_API_KEY=vayca-weatherapi-api-key:1,GOOGLE_PLACES_API_KEY=vayca-google-places-api-key:1,GOOGLE_MAPS_EMBED_API_KEY=vayca-google-places-api-key:1,WHATSAPP_ACCESS_TOKEN=vayca-whatsapp-access-token:1,WHATSAPP_PHONE_NUMBER_ID=vayca-whatsapp-phone-number-id:1,WHATSAPP_APP_SECRET=vayca-whatsapp-app-secret:1,WHATSAPP_VERIFY_TOKEN=vayca-whatsapp-verify-token:1,ADMIN_USERNAME=$ADMIN_USERNAME_SECRET:$ADMIN_SECRET_VERSION,ADMIN_PASSWORD=$ADMIN_PASSWORD_SECRET:$ADMIN_SECRET_VERSION"
if [ "$FAILURE_ISSUE_SYNC_ENABLED" = true ] && [ "$FAILURE_ISSUE_SYNC_DRY_RUN" = false ]; then
  SERVICE_SECRETS="$SERVICE_SECRETS,FAILURE_GITHUB_INSTALLATION_TOKEN=$FAILURE_GITHUB_SECRET_NAME:1"
elif [ "${INITIAL_DEPLOY:-0}" != 1 ]; then
  set -- "$@" --remove-secrets=FAILURE_GITHUB_INSTALLATION_TOKEN
fi
gcloud run deploy "$SERVICE" --project="$PROJECT_ID" --region="$REGION" \
  --image="$IMAGE" --service-account="$RUNTIME" --set-cloudsql-instances="$SQL" \
  --port=8080 --cpu=1 --memory=2Gi --min=1 --max=1 --concurrency=20 \
  --no-cpu-throttling --timeout=60 \
  --startup-probe='httpGet.path=/health,initialDelaySeconds=0,timeoutSeconds=3,periodSeconds=10,failureThreshold=24' \
  --liveness-probe='httpGet.path=/health,initialDelaySeconds=30,timeoutSeconds=3,periodSeconds=30,failureThreshold=3' \
  --set-env-vars="APP_ENV=production,STORAGE_PROVIDER=gcs,GCS_BUCKET=vayca-private-1040240521852,EMBEDDED_INBOX_WORKER=true,PUBLIC_CHANNEL_ONLY=true,ATTACHMENT_ALLOWED_HOSTS=localhost,VAYCA_REQUEST_MAX_IN_FLIGHT=20,CHECKPOINT_AUTO_SETUP=false,FLIGHT_PROVIDER=aerodatabox,WEATHER_PROVIDER=weatherapi,RECOMMENDATION_PROVIDER=google_places,RECOMMENDATION_POLICY=PROVEN_ONLY,RECOMMENDATION_PROVIDER_CALL_BUDGET=10,GOOGLE_ROUTES_ENABLED=false,FAILURE_ISSUE_SYNC_ENABLED=$FAILURE_ISSUE_SYNC_ENABLED,FAILURE_ISSUE_SYNC_DRY_RUN=$FAILURE_ISSUE_SYNC_DRY_RUN,WHATSAPP_API_VERSION=v25.0,WHATSAPP_TENANT_ID=$WHATSAPP_TENANT_ID,WHATSAPP_USER_ID=$WHATSAPP_USER_ID,ITINERARY_BASE_URL=https://vayca-agent-1040240521852.us-west1.run.app" \
  --update-secrets="$SERVICE_SECRETS" \
  "$@" --tag=candidate --quiet

# Candidate testing and traffic promotion occur only after deployment succeeds.
echo "Candidate deployed; verify /health and the WhatsApp handshake before promoting traffic."
