# The agent service (#173, ADR-044): the daily brief. One Cloud Run service with its own runtime account,
# a custom role holding the one permission a Gemini call needs, and the grants the evening run and the
# deploy use. Terraform creates the service with the public placeholder image (cloud_run.tf) and owns its
# scaling, environment and identity; the deploy puts the real image on it by digest (ADR-044 decision 11).
# lifecycle.ignore_changes lists exactly what that deploy changes, as for the model service, so a later
# apply never rolls a deployed revision back. The two bucket grants are in project 1
# (Deployment/terraform/iam.tf): apply this project first, because they name this account.

resource "google_service_account" "brt_agent" {
  project      = var.project_id
  account_id   = "brt-agent"
  display_name = "Agent service runtime (Cloud Run)"
  description  = "Runs brt-agent. Calls Gemini on Vertex AI, reads the project 1 data bucket and writes forecasts/*.brief.json there (ADR-044)."

  depends_on = [google_project_service.project_2]
}

# No predefined role is limited to calling Gemini: roles/aiplatform.user also deletes models, trains and
# deploys endpoints (ADR-030). The generateContent REST reference names the one permission a call needs
# (ADR-044 decision 10). If the first call is refused anyway, its 403 names the missing permission, which
# then joins this list in a reviewed PR. Creating the role needs iam.roles.create and changing it
# iam.roles.update, which no role of the project 2 admins holds (ADR-036 left roles/iam.roleAdmin out),
# so the project 2 owner applies this file (runbook, "The agent service (#173)").
resource "google_project_iam_custom_role" "gemini_caller" {
  project     = var.project_id
  role_id     = "geminiCaller"
  title       = "Gemini caller"
  description = "Call Gemini models on Vertex AI (generateContent). Nothing else (ADR-044)."
  permissions = ["aiplatform.endpoints.predict"]

  depends_on = [google_project_service.project_2]
}

resource "google_project_iam_member" "agent_gemini" {
  project = var.project_id
  role    = google_project_iam_custom_role.gemini_caller.id
  member  = "serviceAccount:${google_service_account.brt_agent.email}"
}

resource "google_cloud_run_v2_service" "agent" {
  project  = var.project_id
  location = var.region
  name     = "brt-agent"

  # The teardown must work (runbook): a service is recreated by the deploy.
  deletion_protection = false
  ingress             = "INGRESS_TRAFFIC_ALL"
  # A fixed string, so the deploy workflow can mint its ID token for the smoke test before it calls the
  # service, as for the model service (ADR-042 decision 3). The default URL audience stays valid beside it,
  # which the evening run's calls use (part 3 of #173).
  custom_audiences = ["brt-agent-deploy"]

  template {
    service_account = google_service_account.brt_agent.email
    # Three Gemini calls of up to 60 s, the 5 and 10 s waits between them, and the reads (ADR-044
    # decision 11).
    timeout = "300s"
    # A request holds the instance's one shared session, and the evening run sends one request at a time.
    max_instance_request_concurrency = 1

    scaling {
      min_instance_count = 0
      max_instance_count = 1
    }

    containers {
      image = local.placeholder_image

      resources {
        limits = {
          cpu    = "1"
          memory = "512Mi"
        }
        cpu_idle          = true # CPU is billed only while a request is served
        startup_cpu_boost = true
      }

      # Where Vertex AI is called. The service refuses to start without it (Agents/README.md).
      env {
        name  = "GEMINI_PROJECT"
        value = var.project_id
      }

      # A revision whose settings fail validation exits before it listens, so it never becomes ready and
      # never gets traffic.
      startup_probe {
        http_get {
          path = "/health"
        }
        period_seconds    = 5
        timeout_seconds   = 4
        failure_threshold = 12
      }
    }
  }

  traffic {
    type    = "TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST"
    percent = 100
  }

  # Exactly what the deploy changes: the image, the template labels, the revision name, plus the client
  # fields the Admin API sets. The traffic stays Terraform's: the deploy uses neither --no-traffic nor a
  # tag, so each new revision serves at once, and a rollback redeploys the previous image. A deploy that
  # tags revisions or splits traffic, as brt-model's rollout does (ADR-042), adds traffic to
  # ignore_changes in the same PR.
  lifecycle {
    ignore_changes = [
      template[0].containers[0].image,
      template[0].labels,
      template[0].revision,
      client,
      client_version,
    ]
  }

  depends_on = [google_project_service.run]
}

# brt-agent is not public. The Airflow VM's service account (project 1) is its only invoker, for the
# evening run's POST /brief (ADR-036, ADR-044 decision 1). Project admins (roles/run.admin) and ci-writer
# (project-level roles/run.developer, which holds run.routes.invoke) can call it too: the deploy's dry_run
# smoke test is ci-writer's call.
resource "google_cloud_run_v2_service_iam_member" "agent_invoker" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.agent.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${var.airflow_vm_sa_email}"
}

# A revision that runs as brt-agent can only be deployed by an identity that may act as it. On this one
# account only, never project wide.
resource "google_service_account_iam_member" "ci_writer_act_as_agent" {
  service_account_id = google_service_account.brt_agent.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.ci_writer.email}"
}
