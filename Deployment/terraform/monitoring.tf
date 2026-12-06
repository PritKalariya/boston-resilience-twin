# The Cloud Monitoring dashboard and alert policies (#171, ADR-008), in project 1. They read the custom metrics
# the monitor workflow writes (docs/contracts/metric-names.md, #169, ADR-045) and project 2's Cloud Run metrics,
# which project 1 sees once project 2 is in its metrics scope. The steps, the alerts' runbook sections and how
# each alert was fired once: docs/runbook/monitoring.md, "Alert policies and dashboard (#171)".
#
# Cost: dashboards, metric descriptors, notification channels and a metrics scope are free. Alerting is not
# charged before September 1, 2027 (ADR-008; Google's pricing page, checked 2026-12-06); from then it is $0.35 a
# month per metric reference (one per condition: 8 here, about $2.80 a month) plus $0.50 per million points
# returned. The custom metrics are a few points a day, far inside the free
# allotment. Teardown: `terraform destroy -target=<address>` for one resource; deleting a metric descriptor
# deletes the points written under it.

locals {
  metric_contract = jsondecode(file("${path.module}/../../docs/contracts/fixtures/metrics/metric-names.json"))
  metrics         = { for m in local.metric_contract.metrics : m.name => m }
  metric_type     = { for name, m in local.metrics : name => "${local.metric_contract.prefix}${name}" }

  # A metric of the contract: one gauge point per monitor run, on the global resource of project 1 (ADR-045).
  metric_filter = { for name, type in local.metric_type : name => "metric.type=\"${type}\" AND resource.type=\"global\"" }

  # The monitor runs once a day at 20:30 Boston (monitor.yml), and GitHub can start it late. A daily point
  # stays current for 25 hours, the longest alignment period an alert policy allows, so a run up to an hour
  # late still finds the previous point. ALIGN_NEXT_OLDER keeps the newest point, so a good point closes an
  # incident the day it arrives.
  daily_point = {
    alignment_period   = "90000s"
    per_series_aligner = "ALIGN_NEXT_OLDER"
  }

  # A missed evening writes no forecast file, so the 20:30 run measures from the evening before: about 26.5
  # hours, against about 2.5 on a normal day. 24 is derived from that schedule, not calibrated (#171).
  freshness_alert_hours = 24

  cloud_run_requests = "metric.type=\"run.googleapis.com/request_count\" AND resource.type=\"cloud_run_revision\" AND resource.label.project_id=\"${var.project_2_id}\""

  runbook_url = "https://github.com/PritKalariya/boston-resilience-twin/blob/main/docs/runbook/monitoring.md"

  alert_channels = concat(
    [for c in google_monitoring_notification_channel.email : c.id],
    [for c in google_monitoring_notification_channel.slack : c.id],
  )
}

# --- Metric descriptors ------------------------------------------------------

# One per metric of the contract, from its descriptors file, so the names, kinds, units and labels cannot drift
# from what the monitor writes (metric-names.md: "#171 creates the metric descriptors from them"). The alert
# policies below filter on these types, so they wait for the descriptors.
resource "google_monitoring_metric_descriptor" "brt" {
  for_each = local.metrics

  project      = var.project_id
  type         = local.metric_type[each.key]
  metric_kind  = each.value.metric_kind
  value_type   = each.value.value_type
  unit         = each.value.unit
  display_name = "brt/${each.key}"
  description  = "Written ${each.value.written_when} (${each.value.producer}, docs/contracts/metric-names.md)."

  dynamic "labels" {
    for_each = each.value.labels
    content {
      key         = labels.value.key
      value_type  = "STRING"
      description = "One of: ${join(", ", labels.value.allowed_values)}."
    }
  }

  depends_on = [google_project_service.project_1]
}

# --- Metrics scope -----------------------------------------------------------

# Project 2's Cloud Run metrics in project 1's dashboard and alert policies (ADR-008, "Consequences"). The
# person who applies needs monitoring.metricsScopes.link in both projects: in project 1 Prit holds it; in
# project 2 the project admins get roles/monitoring.metricsScopesAdmin (Deployment/terraform-project2, #222),
# which Kirtan applies before this.
resource "google_monitoring_monitored_project" "project_2" {
  metrics_scope = var.project_id
  name          = var.project_2_id

  depends_on = [google_project_service.project_1]
}

# The link returns before the metrics scope sees project 2: the first apply created cloud_run_errors seconds
# after it and failed ("'boston-resilience-twin-p2' does not match any project or resource container monitored
# by the account"); a retry 2 minutes later worked (Prit's apply on #171). A fresh setup waits that long once.
# The wait runs only when the link is created, not on later applies.
resource "time_sleep" "metrics_scope_link" {
  create_duration = "120s"

  depends_on = [google_monitoring_monitored_project.project_2]
}

# --- Notification channels ---------------------------------------------------

resource "google_monitoring_notification_channel" "email" {
  for_each = toset(var.alert_emails)

  project      = var.project_id
  display_name = "brt alerts (email ${index(var.alert_emails, each.value) + 1})"
  type         = "email"
  labels = {
    email_address = each.value
  }

  depends_on = [google_project_service.project_1]
}

# The token is the Bot User OAuth Token of a Slack app the team creates (scope chat:write), installed in the
# workspace and invited to the channel. `team` is the workspace's name: a channel made without it is accepted
# but delivers nothing (hashicorp/terraform-provider-google#11346).
resource "google_monitoring_notification_channel" "slack" {
  count = var.slack_channel_name == null ? 0 : 1

  project      = var.project_id
  display_name = "brt alerts (Slack ${var.slack_channel_name})"
  type         = "slack"
  labels = {
    channel_name = var.slack_channel_name
    team         = var.slack_team_name
  }

  # Write-only (ADR-015: the state holds no secret values). The applier exports the token from the
  # slack-monitoring-token secret as TF_VAR_slack_auth_token for the plan and the apply; Terraform sends it to
  # the API and keeps neither it nor a hash of it. A new token takes effect only when
  # slack_auth_token_version changes.
  sensitive_labels {
    auth_token_wo         = var.slack_auth_token
    auth_token_wo_version = tostring(var.slack_auth_token_version)
  }

  lifecycle {
    precondition {
      condition     = var.slack_team_name != null
      error_message = "Set slack_team_name, the Slack workspace's name, with slack_channel_name: without it the channel delivers nothing."
    }
  }
}

# --- Alert policies ----------------------------------------------------------

# Every policy notifies on open and on close, so the evidence that it fired and resolved is in Slack and email.
# Every metric-threshold condition says what missing data means (metric-names.md, "Rules"): a null metric
# writes no point, and the monitor writes once a day.

resource "google_monitoring_alert_policy" "forecast_missing" {
  project      = var.project_id
  display_name = "brt: no forecast for tomorrow"
  combiner     = "OR"
  severity     = "CRITICAL"

  conditions {
    display_name = "forecast_freshness_hours above ${local.freshness_alert_hours} at the monitor run"
    condition_threshold {
      filter          = local.metric_filter.forecast_freshness_hours
      comparison      = "COMPARISON_GT"
      threshold_value = local.freshness_alert_hours
      duration        = "60s"
      # No point means the monitor did not run: "brt: monitor stopped" says so. An open incident stays open.
      evaluation_missing_data = "EVALUATION_MISSING_DATA_NO_OP"

      aggregations {
        alignment_period   = local.daily_point.alignment_period
        per_series_aligner = local.daily_point.per_series_aligner
      }

      trigger {
        count = 1
      }
    }
  }

  notification_channels = local.alert_channels

  alert_strategy {
    notification_prompts = ["OPENED", "CLOSED"]
  }

  documentation {
    mime_type = "text/markdown"
    subject   = "brt: no forecast for tomorrow"
    content   = <<-EOT
      The newest forecast file is more than ${local.freshness_alert_hours} hours old at the 20:30 monitor run: tonight's evening run wrote no forecast for tomorrow.

      **Likely cause:** the evening run on the VM failed or did not run (the VM is stopped, Airflow is down, or a step such as `score_forecast` failed). The 20:00 `forecast_check` DAG has usually posted to Slack already.

      **First check:** is `forecasts/<tomorrow>.parquet` in `gs://boston-resilience-twin-data`, and what does tonight's `daily_pipeline` run show in Airflow on the VM?

      Runbook: ${local.runbook_url}#no-forecast-for-tomorrow
    EOT

    links {
      display_name = "Runbook: no forecast for tomorrow"
      url          = "${local.runbook_url}#no-forecast-for-tomorrow"
    }
  }

  depends_on = [google_monitoring_metric_descriptor.brt]
}

# metric-names.md: positives is always written by a run that graded, forecast_freshness_hours by every run once
# a forecast exists, so their absence means the monitor stopped. The API caps the horizon, the absence duration
# plus the alignment period, at 25 hours ("Horizons (duration + alignment period) longer than 25h are not
# supported", Prit's apply of #224 on #171). 23 hours over a 2-hour window is that 25: it fires about 25 hours
# after the last point, so a run that GitHub starts up to about an hour late does not fire it.
resource "google_monitoring_alert_policy" "monitor_stopped" {
  project      = var.project_id
  display_name = "brt: monitor stopped"
  combiner     = "OR"
  severity     = "ERROR"

  conditions {
    display_name = "no 30-day positives point for 25 hours"
    condition_absent {
      filter   = "${local.metric_filter.positives} AND metric.label.window=\"30d\""
      duration = "82800s" # 23h: with the 2-hour window, the API's 25-hour horizon

      aggregations {
        alignment_period   = "7200s"
        per_series_aligner = "ALIGN_MAX"
      }

      trigger {
        count = 1
      }
    }
  }

  conditions {
    display_name = "no forecast_freshness_hours point for 25 hours"
    condition_absent {
      filter   = local.metric_filter.forecast_freshness_hours
      duration = "82800s" # 23h: with the 2-hour window, the API's 25-hour horizon

      aggregations {
        alignment_period   = "7200s"
        per_series_aligner = "ALIGN_MAX"
      }

      trigger {
        count = 1
      }
    }
  }

  notification_channels = local.alert_channels

  alert_strategy {
    notification_prompts = ["OPENED", "CLOSED"]
  }

  documentation {
    mime_type = "text/markdown"
    subject   = "brt: monitor stopped"
    content   = <<-EOT
      The monitor workflow wrote no point for about 25 hours: no grading, drift, decision or freshness tonight.

      **Likely cause:** `monitor.yml` did not run (GitHub skipped the schedule, or the workflow was disabled) or it failed before its metric step. With `forecast_freshness_hours` still arriving and `positives` absent, grading or drift failed.

      **First check:** the last runs of the Monitor workflow on main (`gh run list --workflow monitor.yml --limit 5`) and the Slack message `Monitor workflow failed at: <step>`.

      Runbook: ${local.runbook_url}#monitor-stopped
    EOT

    links {
      display_name = "Runbook: monitor stopped"
      url          = "${local.runbook_url}#monitor-stopped"
    }
  }

  depends_on = [google_monitoring_metric_descriptor.brt]
}

# The share of 5xx responses per project 2 service (brt-model, brt-web, brt-agent) over 5 minutes. No request
# means no error: missing data is inactive. At our traffic one stray 5xx is a 50 to 100 percent share, so a
# second condition needs cloud_run_min_requests or more requests in the same window (Prit, #218: the signal is
# most of a service's requests failing). AND_WITH_MATCHING_RESOURCE, not AND: both conditions must hold for
# the same service, so a busy brt-model cannot complete a single failed brt-web request. A request count is a
# count, so "min or more" is "above min - 1".
resource "google_monitoring_alert_policy" "cloud_run_errors" {
  project      = var.project_id
  display_name = "brt: Cloud Run error rate"
  combiner     = "AND_WITH_MATCHING_RESOURCE"
  severity     = "ERROR"

  conditions {
    display_name = "5xx share of a project 2 service above ${var.cloud_run_error_rate_alert_threshold}"
    condition_threshold {
      filter                  = "${local.cloud_run_requests} AND metric.label.response_code_class=\"5xx\""
      denominator_filter      = local.cloud_run_requests
      comparison              = "COMPARISON_GT"
      threshold_value         = var.cloud_run_error_rate_alert_threshold
      duration                = "60s"
      evaluation_missing_data = "EVALUATION_MISSING_DATA_INACTIVE"

      aggregations {
        alignment_period     = "300s"
        per_series_aligner   = "ALIGN_DELTA"
        cross_series_reducer = "REDUCE_SUM"
        group_by_fields      = ["resource.label.service_name"]
      }

      denominator_aggregations {
        alignment_period     = "300s"
        per_series_aligner   = "ALIGN_DELTA"
        cross_series_reducer = "REDUCE_SUM"
        group_by_fields      = ["resource.label.service_name"]
      }

      trigger {
        count = 1
      }
    }
  }

  conditions {
    display_name = "a project 2 service with at least ${var.cloud_run_min_requests} requests"
    condition_threshold {
      filter                  = local.cloud_run_requests
      comparison              = "COMPARISON_GT"
      threshold_value         = var.cloud_run_min_requests - 1
      duration                = "60s"
      evaluation_missing_data = "EVALUATION_MISSING_DATA_INACTIVE"

      aggregations {
        alignment_period     = "300s"
        per_series_aligner   = "ALIGN_DELTA"
        cross_series_reducer = "REDUCE_SUM"
        group_by_fields      = ["resource.label.service_name"]
      }

      trigger {
        count = 1
      }
    }
  }

  notification_channels = local.alert_channels

  alert_strategy {
    notification_prompts = ["OPENED", "CLOSED"]
  }

  documentation {
    mime_type = "text/markdown"
    subject   = "brt: Cloud Run error rate"
    content   = <<-EOT
      The share of 5xx responses of a project 2 Cloud Run service over 5 minutes is above ${var.cloud_run_error_rate_alert_threshold}, with ${var.cloud_run_min_requests} or more requests in that window. The incident names the service.

      **Likely cause:** a new revision that fails at startup or on its first requests (a model hash or threshold check failing, a missing environment variable), or the service cannot read the data bucket.

      **First check:** the service's logs for the incident's window, and which revision holds the traffic (`gcloud run services describe <service> --project boston-resilience-twin-p2 --region us-east1`). A bad revision is rolled back by moving the traffic (serving runbook, "Roll back").

      Runbook: ${local.runbook_url}#cloud-run-error-rate
    EOT

    links {
      display_name = "Runbook: Cloud Run error rate"
      url          = "${local.runbook_url}#cloud-run-error-rate"
    }
  }

  # The link, then the wait for the scope to see project 2.
  depends_on = [google_monitoring_monitored_project.project_2, time_sleep.metrics_scope_link]
}

# drift_share is null with `no data` (no point): missing data is inactive, so a day with nothing to test
# closes the incident rather than holding it open (monitoring-output.md: a null is no decision on the metric).
resource "google_monitoring_alert_policy" "drift" {
  project      = var.project_id
  display_name = "brt: drift above its threshold"
  combiner     = "OR"
  severity     = "WARNING"

  conditions {
    display_name = "drift_share above ${var.drift_share_alert_threshold}"
    condition_threshold {
      filter                  = local.metric_filter.drift_share
      comparison              = "COMPARISON_GT"
      threshold_value         = var.drift_share_alert_threshold
      duration                = "60s"
      evaluation_missing_data = "EVALUATION_MISSING_DATA_INACTIVE"

      aggregations {
        alignment_period   = local.daily_point.alignment_period
        per_series_aligner = local.daily_point.per_series_aligner
      }

      trigger {
        count = 1
      }
    }
  }

  notification_channels = local.alert_channels

  alert_strategy {
    notification_prompts = ["OPENED", "CLOSED"]
  }

  documentation {
    mime_type = "text/markdown"
    subject   = "brt: drift above its threshold"
    content   = <<-EOT
      Tonight's `drift_share`, the share of model inputs whose last 14 forecast dates drifted from the same dates of earlier years, is above ${var.drift_share_alert_threshold}. One day over the line is a warning; #170's rule retrains only when drift lasts several days.

      **Likely cause:** unusual weather or a storm (the five weather inputs and the alerts drift together), or a change in the 311 request mix, such as the system switch in `docs/data/change-points.csv`.

      **First check:** which columns drifted, in tonight's `monitoring/drift/<date>.html` and the `drift` block of `monitoring/<date>.json`; then whether tomorrow's decision file says retrain.

      Runbook: ${local.runbook_url}#drift-above-its-threshold
    EOT

    links {
      display_name = "Runbook: drift above its threshold"
      url          = "${local.runbook_url}#drift-above-its-threshold"
    }
  }

  depends_on = [google_monitoring_metric_descriptor.brt]
}

# f1 is null below 5 final positives in the window (monitoring-output.md): no point, and missing data is
# inactive. #170's rule counts a window only with f1_decay.min_positives or more positives, so a second
# condition on the 30-day positives, joined with AND, keeps the off-season windows (5 to 19 positives in
# #170's replay, where F1 is mostly 0) from firing. A threshold compares only above or below, and positives
# is a count, so "min_positives or more" is "above min_positives - 1".
resource "google_monitoring_alert_policy" "f1_decay" {
  project      = var.project_id
  display_name = "brt: F1 decay"
  combiner     = "AND"
  severity     = "WARNING"

  conditions {
    display_name = "30-day f1 below ${var.f1_decay_alert_threshold}"
    condition_threshold {
      filter                  = "${local.metric_filter.f1} AND metric.label.window=\"30d\""
      comparison              = "COMPARISON_LT"
      threshold_value         = var.f1_decay_alert_threshold
      duration                = "60s"
      evaluation_missing_data = "EVALUATION_MISSING_DATA_INACTIVE"

      aggregations {
        alignment_period   = local.daily_point.alignment_period
        per_series_aligner = local.daily_point.per_series_aligner
      }

      trigger {
        count = 1
      }
    }
  }

  conditions {
    display_name = "30-day positives at least ${var.f1_decay_min_positives}"
    condition_threshold {
      filter                  = "${local.metric_filter.positives} AND metric.label.window=\"30d\""
      comparison              = "COMPARISON_GT"
      threshold_value         = var.f1_decay_min_positives - 1
      duration                = "60s"
      evaluation_missing_data = "EVALUATION_MISSING_DATA_INACTIVE"

      aggregations {
        alignment_period   = local.daily_point.alignment_period
        per_series_aligner = local.daily_point.per_series_aligner
      }

      trigger {
        count = 1
      }
    }
  }

  notification_channels = local.alert_channels

  alert_strategy {
    notification_prompts = ["OPENED", "CLOSED"]
  }

  documentation {
    mime_type = "text/markdown"
    subject   = "brt: F1 decay"
    content   = <<-EOT
      The 30-day F1 of the graded forecasts is below ${var.f1_decay_alert_threshold}, the champion's validation F1 minus #170's margin, in a window with ${var.f1_decay_min_positives} or more final positives.

      **Likely cause:** the model has decayed (a season or a request mix it was not trained on), or a few late labels changed the window; with few positives one miss moves F1 a lot.

      **First check:** the `windows.30d` block of tonight's `monitoring/<date>.json` (precision, recall and positives), and whether tonight's decision file says retrain with `f1_decay`.

      Runbook: ${local.runbook_url}#f1-decay
    EOT

    links {
      display_name = "Runbook: F1 decay"
      url          = "${local.runbook_url}#f1-decay"
    }
  }

  depends_on = [google_monitoring_metric_descriptor.brt]
}

# --- Dashboard ---------------------------------------------------------------

# The layout is dashboard.json.tftpl, so its JSON can be read and tested as it is (Monitoring/tests).
resource "google_monitoring_dashboard" "brt" {
  project = var.project_id
  dashboard_json = templatefile("${path.module}/dashboard.json.tftpl", {
    prefix                = local.metric_contract.prefix
    project_2_id          = var.project_2_id
    freshness_alert_hours = local.freshness_alert_hours
    drift_threshold       = var.drift_share_alert_threshold
    f1_decay_threshold    = var.f1_decay_alert_threshold
    error_rate_threshold  = var.cloud_run_error_rate_alert_threshold
  })

  depends_on = [
    google_monitoring_metric_descriptor.brt,
    google_monitoring_monitored_project.project_2,
  ]
}
