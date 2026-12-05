variable "project_id" {
  description = "Project 1 (ADR-009): VM, Cloud Storage, monitoring, Secret Manager."
  type        = string
  default     = "boston-resilience-twin"
}

variable "region" {
  description = "Region for every project 1 resource."
  type        = string
  default     = "us-east1"
}

variable "zone" {
  description = "Zone for the Airflow VM."
  type        = string
  default     = "us-east1-b"
}

variable "team_members" {
  description = <<-EOT
    IAM member strings for the six team members, for example
    ["user:name@northeastern.edu"]. No default on purpose: the real
    addresses are supplied through a tfvars file that is never committed.
  EOT
  type        = list(string)
}

variable "secret_writers" {
  description = <<-EOT
    IAM member strings for the members who may add new versions to the
    project 1 secrets, for example ["user:name@northeastern.edu"]. They get
    roles/secretmanager.secretVersionAdder on those secrets only, never
    project wide. No default on purpose: the real addresses are supplied
    through a tfvars file that is never committed.
  EOT
  type        = list(string)
}

variable "vm_admins" {
  description = <<-EOT
    IAM member strings for the members who get sudo on the Airflow VM, for
    example ["user:name@northeastern.edu"]. They get
    roles/compute.osAdminLogin on the airflow-vm instance only, never project
    wide. No default on purpose: the real addresses are supplied through a
    tfvars file that is never committed.
  EOT
  type        = list(string)
}

variable "serving_runtime_email" {
  description = "The runtime service account of the model service in project 2 (Deployment/terraform-project2 cloud_run.tf, output serving_runtime_email). It gets roles/storage.objectViewer on the data bucket, limited to forecasts/ (ADR-038). Apply project 2 first: the account must exist."
  type        = string
  default     = "brt-serving@boston-resilience-twin-p2.iam.gserviceaccount.com"
}

variable "agent_runtime_email" {
  description = "The runtime service account of the agent service in project 2 (Deployment/terraform-project2 agent.tf, output agent_runtime_email). It gets roles/storage.objectViewer on the data bucket and roles/storage.objectUser limited to forecasts/*.brief.json (ADR-044). Apply project 2 first: the account must exist."
  type        = string
  default     = "brt-agent@boston-resilience-twin-p2.iam.gserviceaccount.com"
}

# --- Dashboard and alert policies (#171) -------------------------------------

variable "project_2_id" {
  description = "Project 2 (ADR-009), added to project 1's metrics scope so the dashboard and the alert policies see its Cloud Run metrics (ADR-008)."
  type        = string
  default     = "boston-resilience-twin-p2"
}

variable "alert_emails" {
  description = <<-EOT
    Email addresses that receive the alert policies' notifications (#171), for
    example ["name@northeastern.edu"]. No default on purpose: the real
    addresses are supplied through a tfvars file that is never committed.
  EOT
  type        = list(string)
}

variable "slack_channel_name" {
  description = <<-EOT
    The Slack channel the alert policies post to, for example "#brt-alerts"
    (#171). Leave it null until the slack-monitoring-token secret holds a
    version: the Slack notification channel reads it at plan time
    (runbook, "Alert policies and dashboard (#171)").
  EOT
  type        = string
  default     = null
}

# The three thresholds below are #170's: it calibrates them on the replay and freezes them in its config
# file. They have no default on purpose (CLAUDE.md: never guess them); copy them from that file into
# terraform.tfvars before the apply.

variable "drift_share_alert_threshold" {
  description = "The drift alert fires when drift_share (docs/contracts/metric-names.md) is above this. From #170's frozen thresholds file."
  type        = number

  validation {
    condition     = var.drift_share_alert_threshold > 0 && var.drift_share_alert_threshold <= 1
    error_message = "drift_share is a share of the model inputs: the threshold is in (0, 1]."
  }
}

variable "f1_decay_alert_threshold" {
  description = "The decay alert fires when the 30-day f1 is below this: the champion's validation F1 minus #170's margin. From #170's frozen thresholds file."
  type        = number

  validation {
    condition     = var.f1_decay_alert_threshold > 0 && var.f1_decay_alert_threshold < 1
    error_message = "f1 is in [0, 1]: the threshold is in (0, 1)."
  }
}

variable "cloud_run_error_rate_alert_threshold" {
  description = "The Cloud Run alert fires when the share of 5xx responses of a project 2 service over 5 minutes is above this."
  type        = number

  validation {
    condition     = var.cloud_run_error_rate_alert_threshold > 0 && var.cloud_run_error_rate_alert_threshold <= 1
    error_message = "The error rate is a share of requests: the threshold is in (0, 1]."
  }
}
