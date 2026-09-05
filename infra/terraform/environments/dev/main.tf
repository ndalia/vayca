terraform {
  required_version = ">= 1.6.0"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}

module "services" {
  source     = "../../modules/project-services"
  project_id = var.project_id
  services = [
    "artifactregistry.googleapis.com",
    "run.googleapis.com",
    "cloudtasks.googleapis.com",
    "secretmanager.googleapis.com",
    "iamcredentials.googleapis.com",
    "logging.googleapis.com",
    "monitoring.googleapis.com",
  ]
}

module "registry" {
  source        = "../../modules/artifact-registry"
  project_id    = var.project_id
  location      = var.region
  repository_id = "vayca"
}

module "iam" {
  source           = "../../modules/iam"
  project_id       = var.project_id
  service_accounts = ["vayca-api", "vayca-worker"]
}

module "secrets" {
  source                 = "../../modules/secret-manager"
  project_id             = var.project_id
  secret_names           = ["vayca-database-url", "vayca-auth-secret", "vayca-openai-api-key", "vayca-s3-secret"]
  service_account_emails = values(module.iam.emails)
}

module "tasks" {
  source     = "../../modules/cloud-tasks"
  project_id = var.project_id
  location   = var.region
  queue_name = "vayca-reconstruction"
}

module "cloud_sql" {
  source        = "../../modules/cloud-sql"
  project_id    = var.project_id
  region        = var.region
  instance_name = "vayca-dev"
  enabled       = var.enable_cloud_sql
}

module "api" {
  source                = "../../modules/cloud-run-service"
  project_id            = var.project_id
  region                = var.region
  service_name          = "vayca-api-dev"
  image                 = var.api_image
  service_account_email = module.iam.emails["vayca-api"]
  container_port        = 4000
  env_vars = {
    APP_ENV      = "development"
    AI_PROVIDER  = "mock"
    QUEUE_DRIVER = "cloud_tasks"
  }
  secret_env_vars = {
    DATABASE_URL       = module.secrets.secret_ids["vayca-database-url"]
    BETTER_AUTH_SECRET = module.secrets.secret_ids["vayca-auth-secret"]
  }
}

module "worker" {
  source                = "../../modules/cloud-run-service"
  project_id            = var.project_id
  region                = var.region
  service_name          = "vayca-worker-dev"
  image                 = var.worker_image
  service_account_email = module.iam.emails["vayca-worker"]
  container_port        = 8080
  max_instances         = 2
  env_vars = {
    APP_ENV     = "development"
    AI_PROVIDER = "mock"
  }
  secret_env_vars = {
    DATABASE_URL   = module.secrets.secret_ids["vayca-database-url"]
    OPENAI_API_KEY = module.secrets.secret_ids["vayca-openai-api-key"]
  }
}

output "api_url" {
  value = module.api.uri
}

output "worker_url" {
  value = module.worker.uri
}
