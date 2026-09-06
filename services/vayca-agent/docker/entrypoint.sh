#!/bin/sh
set -eu

secret_dir="${VAYCA_SECRET_DIR:-/var/secrets}"

load_secret() {
  name="$1"
  file="$2"
  if [ -f "$secret_dir/$file" ]; then
    value=$(cat "$secret_dir/$file")
    export "$name=$value"
  fi
}

# GKE Secret Manager CSI mounts files; local Compose can continue using env vars.
load_secret DATABASE_URL database-url
load_secret INTERNAL_API_KEY internal-api-key
load_secret OPENAI_API_KEY openai-api-key
load_secret WEATHERAPI_API_KEY weatherapi-api-key
load_secret AERODATABOX_API_KEY aerodatabox-api-key
load_secret WHATSAPP_ACCESS_TOKEN whatsapp-access-token
load_secret WHATSAPP_PHONE_NUMBER_ID whatsapp-phone-number-id
load_secret WHATSAPP_APP_SECRET whatsapp-app-secret
load_secret WHATSAPP_VERIFY_TOKEN whatsapp-verify-token

exec "$@"
