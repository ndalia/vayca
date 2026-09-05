variable "project_id" {
  type = string
}

variable "region" {
  type = string
}

variable "instance_name" {
  type = string
}

variable "database_version" {
  type    = string
  default = "POSTGRES_16"
}

variable "enabled" {
  type    = bool
  default = false
}

resource "google_sql_database_instance" "postgres" {
  count            = var.enabled ? 1 : 0
  project          = var.project_id
  name             = var.instance_name
  region           = var.region
  database_version = var.database_version
  settings {
    tier              = "db-custom-1-3840"
    availability_type = "ZONAL"
    disk_type         = "PD_SSD"
    disk_size         = 20
  }

  deletion_protection = true
}

output "connection_name" {
  value = try(google_sql_database_instance.postgres[0].connection_name, null)
}
