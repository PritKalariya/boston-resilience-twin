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

  # Every brt-train image is kept, tagged or not. Each registry version records
  # the digest of its training image (step_registry_push.py), and every deploy
  # scores the fixture in that image (rollout.py expected, ADR-042 decision 4).
  # A rerun on the same commit moves the commit's tag to the new image, so a
  # version's image can be untagged and must still be kept.
  cleanup_policies {
    id     = "keep-training-images"
    action = "KEEP"
    condition {
      tag_state             = "ANY"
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
