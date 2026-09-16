SHELL := /bin/sh

PROJECT_ID ?=
REGION ?= us-west1
CLUSTER_NAME ?= vk-sandbox
ARTIFACT_REPOSITORY ?= vayca
IMAGE_TAG ?= $(shell git rev-parse --short HEAD 2>/dev/null || printf dev)
REGISTRY := $(REGION)-docker.pkg.dev/$(PROJECT_ID)/$(ARTIFACT_REPOSITORY)
TF_DIR := infra/terraform/environments/sandbox

.PHONY: help dev dev-down flight-change-demo docker-build build push gcp-bootstrap gcp-auth terraform-init terraform-plan terraform-apply gke-auth deploy status logs destroy destroy-sandbox k8s-validate test

help:
	@printf '%s\n' \
		'make dev             start Postgres, migrations, and the agent locally' \
		'make flight-change-demo  run the synthetic monitor/outbox environment' \
		'make docker-build    build the local agent image' \
		'make build           build the tagged GCP image' \
		'make push            push the tagged image to Artifact Registry' \
		'make terraform-plan  plan the GKE sandbox (PROJECT_ID required)' \
		'make terraform-apply apply Terraform only with ALLOW_APPLY=1' \
		'make deploy           authenticate to GKE and apply rendered manifests' \
		'make status           show sandbox pods, jobs, and services' \
		'make logs             tail the agent deployment' \
		'make destroy          destroy Terraform only with ALLOW_DESTROY=1'

dev:
	docker compose up --build

dev-down:
	docker compose down

flight-change-demo:
	docker compose -f docker-compose.flight-test.yml up --build --abort-on-container-exit --exit-code-from flight-change-demo

docker-build:
	docker compose build agent

build:
	@test -n "$(PROJECT_ID)" || (echo 'PROJECT_ID is required' >&2; exit 1)
	docker build -t $(REGISTRY)/vayca-agent:$(IMAGE_TAG) services/vayca-agent

push: build
	docker push $(REGISTRY)/vayca-agent:$(IMAGE_TAG)

gcp-bootstrap:
	@test -n "$(PROJECT_ID)" || (echo 'PROJECT_ID is required' >&2; exit 1)
	gcloud config set project "$(PROJECT_ID)"
	gcloud auth configure-docker "$(REGION)-docker.pkg.dev"
	terraform -chdir=$(TF_DIR) init

gcp-auth:
	gcloud auth application-default print-access-token >/dev/null
	gcloud auth configure-docker "$(REGION)-docker.pkg.dev"

terraform-init:
	terraform -chdir=$(TF_DIR) init

terraform-plan: terraform-init
	@test -n "$(PROJECT_ID)" || (echo 'PROJECT_ID is required' >&2; exit 1)
	terraform -chdir=$(TF_DIR) plan -var="project_id=$(PROJECT_ID)" -var="region=$(REGION)"

terraform-apply: terraform-init
	@test "$(ALLOW_APPLY)" = "1" || (echo 'Refusing apply; rerun with ALLOW_APPLY=1' >&2; exit 1)
	@test -n "$(PROJECT_ID)" || (echo 'PROJECT_ID is required' >&2; exit 1)
	terraform -chdir=$(TF_DIR) apply -var="project_id=$(PROJECT_ID)" -var="region=$(REGION)"

gke-auth:
	@test -n "$(PROJECT_ID)" || (echo 'PROJECT_ID is required' >&2; exit 1)
	gcloud container clusters get-credentials "$(CLUSTER_NAME)" --region "$(REGION)" --project "$(PROJECT_ID)"

deploy: gke-auth
	@test -n "$(PROJECT_ID)" || (echo 'PROJECT_ID is required' >&2; exit 1)
	PROJECT_ID="$(PROJECT_ID)" REGION="$(REGION)" ARTIFACT_REPOSITORY="$(ARTIFACT_REPOSITORY)" IMAGE_TAG="$(IMAGE_TAG)" MONITOR_TENANT_ID="$(MONITOR_TENANT_ID)" WHATSAPP_TENANT_ID="$(WHATSAPP_TENANT_ID)" WHATSAPP_USER_ID="$(WHATSAPP_USER_ID)" FLIGHT_PROVIDER="$(FLIGHT_PROVIDER)" WEATHER_PROVIDER="$(WEATHER_PROVIDER)" WHATSAPP_API_VERSION="$(WHATSAPP_API_VERSION)" infra/kubernetes/deploy.sh

status:
	kubectl -n vk-sandbox get pods,job,svc -o wide

logs:
	kubectl -n vk-sandbox logs deployment/vk-agent --all-containers --tail=200 -f

destroy:
	@test "$(ALLOW_DESTROY)" = "1" || (echo 'Refusing destroy; rerun with ALLOW_DESTROY=1' >&2; exit 1)
	@test -n "$(PROJECT_ID)" || (echo 'PROJECT_ID is required' >&2; exit 1)
	terraform -chdir=$(TF_DIR) destroy -var="project_id=$(PROJECT_ID)" -var="region=$(REGION)"

destroy-sandbox: destroy

k8s-validate:
	kubectl kustomize infra/kubernetes/overlays/sandbox >/dev/null

test:
	cd services/vayca-agent && .venv/bin/pytest -q
