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
