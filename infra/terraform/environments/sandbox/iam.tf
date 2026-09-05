resource "google_service_account" "runtime" {
  for_each     = toset(["agent", "worker"])
  project      = var.project_id
  account_id   = "${var.cluster_name}-${each.key}"
  display_name = "VAYCA ${each.key} runtime"
}

resource "google_secret_manager_secret" "runtime" {
  for_each  = var.secret_names
  project   = var.project_id
  secret_id = each.value

  replication {
    auto {}
  }

  labels = {
    app         = "vayca"
    environment = "sandbox"
  }

  depends_on = [google_project_service.required]
}

locals {
  service_secret_names = {
    agent  = var.secret_names
    worker = setintersection(var.secret_names, toset(["vk-database-url", "vk-aerodatabox-api-key"]))
  }
  secret_access = {
    for binding in flatten([
      for account, secret_names in local.service_secret_names : [
        for secret_name in secret_names : {
          account     = account
          secret_name = secret_name
        }
      ]
    ]) : "${binding.secret_name}-${binding.account}" => binding
  }
}

resource "google_secret_manager_secret_iam_member" "runtime" {
  for_each  = local.secret_access
  project   = var.project_id
  secret_id = google_secret_manager_secret.runtime[each.value.secret_name].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.runtime[each.value.account].email}"
}

resource "google_service_account_iam_member" "agent_workload_identity" {
  service_account_id = google_service_account.runtime["agent"].name
  role               = "roles/iam.workloadIdentityUser"
  member             = "serviceAccount:${var.project_id}.svc.id.goog[vk-sandbox/vk-agent]"
}

resource "google_service_account_iam_member" "worker_workload_identity" {
  service_account_id = google_service_account.runtime["worker"].name
  role               = "roles/iam.workloadIdentityUser"
  member             = "serviceAccount:${var.project_id}.svc.id.goog[vk-sandbox/vk-worker]"
}
