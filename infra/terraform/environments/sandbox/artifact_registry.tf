resource "google_artifact_registry_repository" "vayca" {
  project       = var.project_id
  location      = var.region
  repository_id = var.artifact_repository
  description   = "VAYCA sandbox container images"
  format        = "DOCKER"

  depends_on = [google_project_service.required]
}
