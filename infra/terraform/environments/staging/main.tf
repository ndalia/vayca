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

module "cloud_sql" {
  source        = "../../modules/cloud-sql"
  project_id    = var.project_id
  region        = var.region
  instance_name = "vayca-staging"
  enabled       = var.enable_cloud_sql
}

module "iam" {
  source           = "../../modules/iam"
  project_id       = var.project_id
  service_accounts = ["vayca-api-staging", "vayca-worker-staging"]
}

module "tasks" {
  source     = "../../modules/cloud-tasks"
  project_id = var.project_id
  location   = var.region
  queue_name = "vayca-reconstruction-staging"
}

variable "project_id" {
  type = string
}

variable "region" {
  type    = string
  default = "us-central1"
}

variable "enable_cloud_sql" {
  type    = bool
  default = false
}
