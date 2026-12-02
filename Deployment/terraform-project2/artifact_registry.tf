# One Docker repository: the training image now (#112), the Cloud Run images
# in Deployment (ADR-009, ADR-022).
resource "google_artifact_registry_repository" "images" {
  project       = var.project_id
  location      = var.region
  repository_id = "brt-images"
  format        = "DOCKER"
  description   = "Boston Resilience Twin images: model training, later Cloud Run services."

  # Cleanup (#176). Artifact Registry deletes what a DELETE rule matches unless a
  # KEEP rule also matches it, about once a day.
  #
  # An image loses its tag when the same tag is pushed again: a rerun of a main
  # model run on the same commit (brt-train), or a second deploy of the same
  # model version and commit (brt-serving).
  cleanup_policy_dry_run = false

  cleanup_policies {
    id     = "delete-untagged-after-7-days"
    action = "DELETE"
    condition {
      tag_state  = "UNTAGGED"
      older_than = "604800s" # 7 days
    }
  }

  # Every registry version records the digest of a training image tagged with
  # its commit (model.yml, step_registry_push.py), so every tagged brt-train
  # image is kept.
  cleanup_policies {
    id     = "keep-tagged-training-images"
    action = "KEEP"
    condition {
      tag_state             = "TAGGED"
      package_name_prefixes = ["brt-train"]
    }
  }

  # Cloud Run revisions run brt-serving by digest (Serving/scripts/deploy.py),
  # and a revision's image can be untagged, so the newest serving images are
  # kept whatever their tags: the live revisions and earlier ones to roll back to.
  cleanup_policies {
    id     = "keep-recent-serving-images"
    action = "KEEP"
    most_recent_versions {
      package_name_prefixes = ["brt-serving"]
      keep_count            = 10
    }
  }

  depends_on = [google_project_service.project_2]
}
