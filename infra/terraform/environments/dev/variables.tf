variable "project_id" {
  type = string
}

variable "region" {
  type    = string
  default = "us-central1"
}

variable "api_image" {
  type    = string
  default = "us-central1-docker.pkg.dev/example/vayca/api:dev"
}

variable "worker_image" {
  type    = string
  default = "us-central1-docker.pkg.dev/example/vayca/worker:dev"
}

variable "enable_cloud_sql" {
  type    = bool
  default = false
}
