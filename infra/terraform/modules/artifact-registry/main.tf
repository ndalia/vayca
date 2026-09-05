variable "project_id" {
  type = string
}

variable "location" {
  type = string
}

variable "repository_id" {
  type = string
}

resource "google_artifact_registry_repository" "app" {
  project       = var.project_id
  location      = var.location
  repository_id = var.repository_id
  format        = "DOCKER"
  labels = {
    app = "vayca"
  }
}

output "repository" {
  value = google_artifact_registry_repository.app.name
}
