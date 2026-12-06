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
    version. With it set, every plan and apply needs TF_VAR_slack_auth_token
    (runbook, "Alert policies and dashboard (#171)").
  EOT
  type        = string
  default     = null
}

variable "slack_auth_token" {
  description = <<-EOT
    The Slack app's bot token for the Slack channel (#171), from the slack-monitoring-token secret. Ephemeral
    and sent only to a write-only argument, so it never reaches the plan file or the state (ADR-015). Set it
    with TF_VAR_slack_auth_token for each plan and apply with Slack on (runbook, "Apply the alerting"); never
    in a tfvars file.
  EOT
  type        = string
  sensitive   = true
  ephemeral   = true
  default     = null

  validation {
    condition     = var.slack_channel_name == null || var.slack_auth_token != null
    error_message = "slack_channel_name is set but the token is not: export TF_VAR_slack_auth_token from the slack-monitoring-token secret first (runbook, \"Apply the alerting\")."
  }
}

variable "slack_auth_token_version" {
  description = "Bump it by one after a new version of slack-monitoring-token, so the apply sends the new token: a write-only argument is sent only when this changes (#171)."
  type        = number
  default     = 1
}

variable "slack_team_name" {
  description = "The Slack workspace's name, the Slack channel's `team` label (#171). Set it with slack_channel_name: a Slack channel without it delivers nothing."
  type        = string
  default     = null
}

# drift_share_alert_threshold, f1_decay_alert_threshold and f1_decay_min_positives are #170's: it calibrates
# them on the replay and freezes them in Retraining-Controller/config/thresholds.yaml. The Cloud Run error
# rate and its minimum request count are not #170's: Prit, who owns serving, sets them on #218. None has a default on purpose (CLAUDE.md:
# never guess them); copy them into terraform.tfvars before the apply.

variable "drift_share_alert_threshold" {
  description = "The drift alert fires when drift_share (docs/contracts/metric-names.md) is above this. From #170's frozen thresholds file (alerts.drift_share)."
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

variable "f1_decay_min_positives" {
  description = "The decay alert fires only when the 30-day window has at least this many final positives (#170's rule counts no sparser window). From #170's frozen thresholds file, f1_decay.min_positives."
  type        = number

  validation {
    condition     = var.f1_decay_min_positives >= 1 && floor(var.f1_decay_min_positives) == var.f1_decay_min_positives
    error_message = "positives is a count: the minimum is a whole number, 1 or more."
  }
}

variable "cloud_run_error_rate_alert_threshold" {
  description = "The Cloud Run alert fires when the share of 5xx responses of a project 2 service over 5 minutes is above this. Not #170's: set by Prit, who owns serving (#218)."
  type        = number

  validation {
    condition     = var.cloud_run_error_rate_alert_threshold > 0 && var.cloud_run_error_rate_alert_threshold <= 1
    error_message = "The error rate is a share of requests: the threshold is in (0, 1]."
  }
}

variable "cloud_run_min_requests" {
  description = "The Cloud Run alert fires only when the service had at least this many requests in the 5-minute window, so one stray 5xx does not open an incident. Not #170's: set by Prit, who owns serving (#218)."
  type        = number

  validation {
    condition     = var.cloud_run_min_requests >= 1 && floor(var.cloud_run_min_requests) == var.cloud_run_min_requests
    error_message = "A request count: the minimum is a whole number, 1 or more."
  }
}
