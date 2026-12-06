# --- CI writer: least privilege ---------------------------------------------

# No predefined role is limited to registering models: roles/aiplatform.user
# also deletes models and runs training, endpoints and Gemini. This role holds
# only what #111 needs: upload a version, read versions, move aliases
# (champion and challenger), and follow the upload operation.
resource "google_project_iam_custom_role" "model_registrar" {
  project     = var.project_id
  role_id     = "modelRegistrar"
  title       = "Model registrar"
  description = "Upload model versions to the Vertex AI Model Registry and move their aliases. No delete, no deploy (ADR-030)."
  permissions = [
    "aiplatform.models.get",
    "aiplatform.models.list",
    "aiplatform.models.update",
    "aiplatform.models.upload",
    "aiplatform.operations.list",
  ]

  depends_on = [google_project_service.project_2]
}

resource "google_project_iam_member" "ci_writer_registrar" {
  project = var.project_id
  role    = google_project_iam_custom_role.model_registrar.id
  member  = "serviceAccount:${google_service_account.ci_writer.email}"
}

# Push to the one repository, not project wide.
resource "google_artifact_registry_repository_iam_member" "ci_writer_images" {
  project    = google_artifact_registry_repository.images.project
  location   = google_artifact_registry_repository.images.location
  repository = google_artifact_registry_repository.images.name
  role       = "roles/artifactregistry.writer"
  member     = "serviceAccount:${google_service_account.ci_writer.email}"
}

# --- Vertex AI service agent ------------------------------------------------

# models:upload checks that the Vertex AI service agent can read the version's
# container image, and the agent's default role lacks a permission that check
# needs on brt-images: the first main run failed with 400 "does not have
# permission to access Artifact Registry repository" (#111). Read on the one
# repository, not project wide.
# Google creates the agent when the Vertex AI API is enabled; its email is
# fixed by the project number.
resource "google_artifact_registry_repository_iam_member" "vertex_agent_images" {
  project    = google_artifact_registry_repository.images.project
  location   = google_artifact_registry_repository.images.location
  repository = google_artifact_registry_repository.images.name
  role       = "roles/artifactregistry.reader"
  member     = "serviceAccount:service-${data.google_project.this.number}@gcp-sa-aiplatform.iam.gserviceaccount.com"

  depends_on = [google_project_service.project_2]
}

# Create and read model files. objectCreator cannot delete, so it cannot
# overwrite an existing object either: each version's files stay intact.
# Reading is for re-scoring the champion before a comparison (#111).
resource "google_storage_bucket_iam_member" "ci_writer_models_create" {
  bucket = google_storage_bucket.models.name
  role   = "roles/storage.objectCreator"
  member = "serviceAccount:${google_service_account.ci_writer.email}"
}

resource "google_storage_bucket_iam_member" "ci_writer_models_read" {
  bucket = google_storage_bucket.models.name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${google_service_account.ci_writer.email}"
}

# --- Teammates who plan, apply and debug CI ---------------------------------

# roles/owner cannot be granted through the API to an account outside the
# project's organization (it needs a console invitation, which is click-ops),
# so Terraform grants what this work needs instead: everything Editor allows,
# project IAM, and IAM on the two resource types Deployment grants on, which
# Editor cannot set: Cloud Run services (run.admin, for run.invoker) and
# service accounts (serviceAccountAdmin, for actAs on the runtime account).
# metricsScopesAdmin holds monitoring.metricsScopes.link, which Editor lacks:
# project 1's apply adds this project to project 1's metrics scope (#171), and
# the link needs the permission in both projects. ADR-036 records the first
# widening and ADR-049 this one, with its teardown order.
locals {
  admin_roles = [
    "roles/editor",
    "roles/resourcemanager.projectIamAdmin",
    "roles/run.admin",
    "roles/iam.serviceAccountAdmin",
    "roles/monitoring.metricsScopesAdmin",
  ]
  admin_grants = {
    for pair in setproduct(var.project_admins, local.admin_roles) :
    "${pair[0]}|${pair[1]}" => {
      member = pair[0]
      role   = pair[1]
    }
  }
}

resource "google_project_iam_member" "admins" {
  for_each = local.admin_grants

  project = var.project_id
  role    = each.value.role
  member  = each.value.member

  depends_on = [google_project_service.project_2]
}

# --- CI writer: deploy the model service (#161, ADR-038) ----------------------

# run.developer deploys revisions of the two services (and any other Cloud Run service in the project:
# a project role is the narrowest the deploy script's calls allow). It cannot set IAM policy or create
# a service account key. modelRegistrar is unchanged.
resource "google_project_iam_member" "ci_writer_run_developer" {
  project = var.project_id
  role    = "roles/run.developer"
  member  = "serviceAccount:${google_service_account.ci_writer.email}"

  depends_on = [google_project_service.run]
}

# A revision that runs as brt-serving can only be deployed by an identity that may act as it. On this
# one account only, never project wide.
resource "google_service_account_iam_member" "ci_writer_act_as_serving" {
  service_account_id = google_service_account.brt_serving.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.ci_writer.email}"
}

# --- CI writer: rollout reporting (ADR-042) ------------------------------------

# One Cloud Logging entry per rollout, written by `gcloud logging write brt-deploy` in the deploy workflow.
# roles/logging.logWriter holds logging.logEntries.create and nothing that reads or deletes logs. It is a
# project-level grant, because the role cannot be limited to one log. It amends ADR-030's list of
# ci-writer roles.
resource "google_project_iam_member" "ci_writer_log_writer" {
  project = var.project_id
  role    = "roles/logging.logWriter"
  member  = "serviceAccount:${google_service_account.ci_writer.email}"

  depends_on = [google_project_service.project_2]
}
