variable "project_id" {
  type = string
}

variable "secret_names" {
  type = set(string)
}

variable "service_account_emails" {
  type = set(string)
}

resource "google_secret_manager_secret" "app" {
  for_each  = var.secret_names
  project   = var.project_id
  secret_id = each.value
  replication {
    auto {}
  }

  labels = {
    app = "vayca"
  }
}

resource "google_secret_manager_secret_iam_member" "runtime" {
  for_each  = { for pair in setproduct(var.secret_names, var.service_account_emails) : "${pair[0]}-${pair[1]}" => pair }
  project   = var.project_id
  secret_id = google_secret_manager_secret.app[each.value[0]].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${each.value[1]}"
}

output "secret_ids" {
  value = {
    for key, secret in google_secret_manager_secret.app : key => secret.secret_id
  }
}
