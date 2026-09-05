output "cluster_name" {
  value = google_container_cluster.sandbox.name
}

output "cluster_region" {
  value = var.region
}

output "artifact_registry" {
  value = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.vayca.repository_id}"
}

output "namespace" {
  value = "vk-sandbox"
}

output "agent_service_account" {
  value = google_service_account.runtime["agent"].email
}

output "worker_service_account" {
  value = google_service_account.runtime["worker"].email
}

output "secret_names" {
  value = sort(tolist(var.secret_names))
}
