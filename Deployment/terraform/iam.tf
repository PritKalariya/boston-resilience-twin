# --- VM service account -----------------------------------------------------

resource "google_storage_bucket_iam_member" "vm_sa_data_bucket" {
  bucket = google_storage_bucket.data.name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.airflow_vm.email}"
}

# Secret-level accessor on every slot, so the boot render in startup.sh can read
# the Airflow secrets and the API keys (#64, ADR-034). Never project-level.
resource "google_secret_manager_secret_iam_member" "vm_sa_secrets" {
  for_each = google_secret_manager_secret.project_1

  project   = var.project_id
  secret_id = each.value.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.airflow_vm.email}"
}

# secretAccessor cannot list versions. The boot render lists the versions of an
# optional slot to tell "no version yet" from a failed read (startup.sh), so
# airflow-vm-sa gets secret-level viewer on the optional slots only (ADR-034).
# The five required slots need no listing: any failed read there stops the render.
resource "google_secret_manager_secret_iam_member" "vm_sa_secret_viewer" {
  for_each = toset(local.optional_secret_ids)

  project   = var.project_id
  secret_id = google_secret_manager_secret.project_1[each.value].secret_id
  role      = "roles/secretmanager.viewer"
  member    = "serviceAccount:${google_service_account.airflow_vm.email}"
}

# --- Project 2 CI identities ------------------------------------------------

# #112, ADR-030: CI reads the DVC remote in this project. The identities live in
# project 2 (#131), so the grant is made here, on the bucket only, read-only.
# ci-writer is named once here: the reader grant below and the monitoring grant use it. The for_each keys
# of ci_data_bucket_reader stay the two emails.
locals {
  ci_writer_email = "ci-writer@boston-resilience-twin-p2.iam.gserviceaccount.com"

  ci_reader_emails = [
    "ci-reader@boston-resilience-twin-p2.iam.gserviceaccount.com",
    local.ci_writer_email,
  ]
}

resource "google_storage_bucket_iam_member" "ci_data_bucket_reader" {
  for_each = toset(local.ci_reader_emails)

  bucket = google_storage_bucket.data.name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${each.value}"
}

# #163, ADR-037 decisions 4 and 8: the monitor workflow (.github/workflows/monitor.yml) runs as ci-writer
# and writes the monitoring outputs and decisions under monitoring/ (#169, #170). objectUser, not
# objectCreator: monitoring/decisions/latest.json and a rerun of the same date replace objects, which
# create alone cannot. Conditioned to objects under monitoring/, so the grant reaches nothing else in the
# bucket (the DVC remote, forecasts, manifests). Reads and listing come from the objectViewer grant above.
# The condition needs uniform bucket-level access, which the data bucket has.
resource "google_storage_bucket_iam_member" "ci_writer_monitoring" {
  bucket = google_storage_bucket.data.name
  role   = "roles/storage.objectUser"
  member = "serviceAccount:${local.ci_writer_email}"

  condition {
    title       = "monitoring-prefix-only"
    description = "Create, replace and delete objects under monitoring/ only (#163, ADR-037)."
    expression  = "resource.name.startsWith(\"projects/_/buckets/${google_storage_bucket.data.name}/objects/monitoring/\")"
  }
}

# #169, ADR-037 decision 8: the monitor workflow writes the custom metrics of docs/contracts/metric-names.md
# (custom.googleapis.com/brt/*) to project 1 as ci-writer. metricWriter only writes time series (and creates a
# custom metric's descriptor on its first write); it reads nothing and changes no alert policy or dashboard.
resource "google_project_iam_member" "ci_writer_metric_writer" {
  project = var.project_id
  role    = "roles/monitoring.metricWriter"
  member  = "serviceAccount:${local.ci_writer_email}"
}

# --- Model service runtime account (#161, ADR-038) ---------------------------

# brt-serving (project 2) reads forecasts for the map. Objects under forecasts/ only: the service reads
# an object by name and never lists the bucket (Serving/src/serving/forecasts.py), so objects.get is all
# it needs. The condition needs uniform bucket-level access, which the data bucket has. Apply project 2
# first: the account must exist before it can be granted a role.
resource "google_storage_bucket_iam_member" "serving_forecasts_reader" {
  bucket = google_storage_bucket.data.name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${var.serving_runtime_email}"

  condition {
    title       = "forecasts-prefix-only"
    description = "Read objects under forecasts/ only (ADR-038)."
    expression  = "resource.name.startsWith(\"projects/_/buckets/${google_storage_bucket.data.name}/objects/forecasts/\")"
  }
}

# --- Agent service runtime account (#173, ADR-044) ---------------------------

# brt-agent (project 2) reads the evening's forecast, the data manifest, the forecast rows file the manifest
# points to in the DVC remote, and the newest monitoring file, which it finds by listing monitoring/. So it
# reads the whole bucket, as #173 and ADR-037 decision 8 give it. Apply project 2 first: the account must
# exist before it can be granted a role.
resource "google_storage_bucket_iam_member" "agent_reader" {
  bucket = google_storage_bucket.data.name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${var.agent_runtime_email}"
}

# It writes the brief beside its forecast and replaces it on a rerun, which needs delete as well as create:
# objectUser, conditioned to forecasts/*.brief.json, so the grant reaches no other object (the forecasts,
# the manifests, the DVC remote). The condition needs uniform bucket-level access, which the data bucket has.
resource "google_storage_bucket_iam_member" "agent_brief_writer" {
  bucket = google_storage_bucket.data.name
  role   = "roles/storage.objectUser"
  member = "serviceAccount:${var.agent_runtime_email}"

  condition {
    title       = "brief-files-only"
    description = "Create, replace and delete forecasts/*.brief.json only (#173, ADR-044)."
    expression  = "resource.name.startsWith(\"projects/_/buckets/${google_storage_bucket.data.name}/objects/forecasts/\") && resource.name.endsWith(\".brief.json\")"
  }
}

# --- Team members -----------------------------------------------------------

locals {
  team = toset(var.team_members)
  team_project_roles = [
    "roles/viewer",
    "roles/compute.instanceAdmin.v1", # start, stop, SSH, reconfigure the VM
    "roles/compute.osLogin",          # SSH through OS Login
  ]
  team_project_grants = {
    for pair in setproduct(var.team_members, local.team_project_roles) :
    "${pair[0]}|${pair[1]}" => {
      member = pair[0]
      role   = pair[1]
    }
  }
  team_secret_grants = {
    for pair in setproduct(var.team_members, local.secret_ids) :
    "${pair[0]}|${pair[1]}" => {
      member    = pair[0]
      secret_id = pair[1]
    }
  }
}

resource "google_project_iam_member" "team" {
  for_each = local.team_project_grants

  project = var.project_id
  role    = each.value.role
  member  = each.value.member
}

resource "google_storage_bucket_iam_member" "team_data_bucket" {
  for_each = local.team

  bucket = google_storage_bucket.data.name
  role   = "roles/storage.objectAdmin"
  member = each.value
}

resource "google_secret_manager_secret_iam_member" "team_secrets" {
  for_each = local.team_secret_grants

  project   = var.project_id
  secret_id = google_secret_manager_secret.project_1[each.value.secret_id].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = each.value.member
}

# SSH via OS Login to a VM that has a service account attached also requires permission to act as that service account.
resource "google_service_account_iam_member" "team_act_as_vm_sa" {
  for_each = toset(var.team_members)

  service_account_id = google_service_account.airflow_vm.name
  role               = "roles/iam.serviceAccountUser"
  member             = each.value
}

# --- VM admins (sudo) -------------------------------------------------------

# roles/compute.osLogin above is SSH without sudo. osAdminLogin is SSH with
# sudo, and it is bound to the airflow-vm instance rather than the project, so
# a future VM in project 1 does not inherit it.
resource "google_compute_instance_iam_member" "vm_admins" {
  for_each = toset(var.vm_admins)

  project       = google_compute_instance.airflow.project
  zone          = google_compute_instance.airflow.zone
  instance_name = google_compute_instance.airflow.name
  role          = "roles/compute.osAdminLogin"
  member        = each.value

  # Deleting an instance deletes its instance-level grants, but state still
  # lists them. instance_id is the numeric id and changes only when the VM is
  # recreated, so in-place updates such as metadata leave the grants alone.
  lifecycle {
    replace_triggered_by = [google_compute_instance.airflow.instance_id]
  }
}

# --- Secret writers ---------------------------------------------------------

# Adding a secret value needs more than accessor. The grant is per secret, so a
# writer can add versions to these slots and to nothing else in the project.
# The list is the API keys and the Slack webhook. It does not include
# local.airflow_secret_ids: a writer holds no grant on those five (ADR-034).
locals {
  writer_secret_ids = local.optional_secret_ids
  secret_writer_grants = {
    for pair in setproduct(var.secret_writers, local.writer_secret_ids) :
    "${pair[0]}|${pair[1]}" => {
      member    = pair[0]
      secret_id = pair[1]
    }
  }
}

resource "google_secret_manager_secret_iam_member" "secret_writers" {
  for_each = local.secret_writer_grants

  project   = var.project_id
  secret_id = google_secret_manager_secret.project_1[each.value.secret_id].secret_id
  role      = "roles/secretmanager.secretVersionAdder"
  member    = each.value.member
}
