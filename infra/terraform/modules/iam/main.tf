variable "project_id" {
  type = string
}

variable "service_accounts" {
  type = set(string)
}

resource "google_service_account" "app" {
  for_each     = var.service_accounts
  project      = var.project_id
  account_id   = each.value
  display_name = "VAYCA ${each.value}"
}

output "emails" {
  value = {
    for key, account in google_service_account.app : key => account.email
  }
}
