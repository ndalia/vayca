variable "project_id" {
  type = string
}

variable "location" {
  type = string
}

variable "queue_name" {
  type = string
}

variable "max_concurrent_dispatches" {
  type    = number
  default = 4
}

resource "google_cloud_tasks_queue" "reconstruction" {
  project  = var.project_id
  location = var.location
  name     = var.queue_name
  rate_limits {
    max_concurrent_dispatches = var.max_concurrent_dispatches
  }

  retry_config {
    max_attempts       = 5
    max_retry_duration = "3600s"
    max_backoff        = "300s"
  }
}

output "queue_name" {
  value = google_cloud_tasks_queue.reconstruction.name
}
