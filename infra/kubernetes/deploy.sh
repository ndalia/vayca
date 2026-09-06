#!/bin/sh
set -eu

case "${1:-}" in
  ""|--render-only) ;;
  *) echo "Usage: deploy.sh [--render-only]" >&2; exit 1 ;;
esac
[ "$#" -le 1 ] || { echo "Usage: deploy.sh [--render-only]" >&2; exit 1; }

: "${PROJECT_ID:?PROJECT_ID is required}"
: "${REGION:=us-west1}"
: "${ARTIFACT_REPOSITORY:=vayca}"
: "${IMAGE_TAG:=dev}"
: "${NAMESPACE:=vk-sandbox}"
: "${MONITOR_TENANT_ID:=}"
: "${WHATSAPP_TENANT_ID:=}"
: "${WHATSAPP_USER_ID:=}"
: "${FLIGHT_PROVIDER:?Choose a real FLIGHT_PROVIDER before deployment}"
: "${WEATHER_PROVIDER:=open-meteo}"
: "${WHATSAPP_API_VERSION:=v21.0}"

# The manifests and Workload Identity bindings are sandbox-scoped, not parameterized.
if [ "$NAMESPACE" != vk-sandbox ]; then
  echo "This deployment supports only NAMESPACE=vk-sandbox" >&2
  exit 1
fi

if [ "$FLIGHT_PROVIDER" = fake ] || [ "$WEATHER_PROVIDER" = fake ]; then
  echo "Fake flight/weather providers are not permitted in this deployment" >&2
  exit 1
fi
export PROJECT_ID REGION ARTIFACT_REPOSITORY IMAGE_TAG NAMESPACE MONITOR_TENANT_ID
export WHATSAPP_TENANT_ID WHATSAPP_USER_ID FLIGHT_PROVIDER WEATHER_PROVIDER WHATSAPP_API_VERSION

root_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
render_dir=$(mktemp -d "${TMPDIR:-/tmp}/vayca-k8s.XXXXXX")
trap 'rm -rf "$render_dir"' EXIT INT TERM

mkdir -p "$render_dir/base" "$render_dir/overlays/sandbox"
cp "$root_dir"/base/*.yaml "$render_dir/base/"
cp "$root_dir"/overlays/sandbox/*.yaml "$render_dir/overlays/sandbox/"

find "$render_dir" -type f -name '*.yaml' -exec sh -c '
  for file do
    envsubst < "$file" > "$file.rendered"
    mv "$file.rendered" "$file"
  done
' sh {} +

if [ "${1:-}" = --render-only ]; then
  kubectl kustomize "$render_dir/overlays/sandbox"
  exit 0
fi

# Never launch matching code before its migration has completed successfully.
kubectl apply -k "$render_dir/overlays/sandbox" -l vayca.io/deploy-stage=bootstrap
kubectl -n "$NAMESPACE" delete job vk-agent-migrate --ignore-not-found --wait=true
kubectl apply -k "$render_dir/overlays/sandbox" -l vayca.io/deploy-stage=migration
kubectl -n "$NAMESPACE" wait --for=condition=complete job/vk-agent-migrate --timeout=180s
kubectl apply -k "$render_dir/overlays/sandbox" -l vayca.io/deploy-stage=workload
kubectl -n "$NAMESPACE" rollout status deployment/vk-agent --timeout=180s
kubectl -n "$NAMESPACE" rollout status deployment/vk-monitor --timeout=180s
