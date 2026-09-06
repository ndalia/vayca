variable "project_id" {
  description = "GCP project that owns the sandbox cluster and registry."
  type        = string
}

variable "region" {
  description = "GCP region for the Autopilot cluster and registry."
  type        = string
  default     = "us-west1"
}

variable "cluster_name" {
  type    = string
  default = "vk-sandbox"
}

variable "artifact_repository" {
  type    = string
  default = "vayca"
}

variable "secret_names" {
  description = "Secret Manager containers; values are added after Terraform creates them."
  type        = set(string)
  default = [
    "vk-database-url",
    "vk-internal-api-key",
    "vk-openai-api-key",
    "vk-weatherapi-api-key",
    "vk-aerodatabox-api-key",
    "vk-whatsapp-access-token",
    "vk-whatsapp-phone-number-id",
    "vk-whatsapp-app-secret",
    "vk-whatsapp-verify-token",
  ]
}
