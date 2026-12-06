"""The Cloud Monitoring dashboard and alert policies (#171): Deployment/terraform/monitoring.tf and dashboard.json.tftpl.

`terraform validate` (ci.yml) checks that the HCL is well formed. These tests check what it cannot: that the
alerts are the issue's, that each says what missing data means (metric-names.md, "Rules"), that each one's
documentation names the cause and the first check and links a runbook section that exists, and that the
dashboard charts every metric of the contract. The HCL is read as text, block by balanced block, so no HCL
parser is needed.
"""

from __future__ import annotations

import json
import re

import pytest
from conftest import RUNBOOK, TERRAFORM

from monitoring.contracts import repo_file

MONITORING_TF = (TERRAFORM / "monitoring.tf").read_text(encoding="utf-8")
VARIABLES_TF = (TERRAFORM / "variables.tf").read_text(encoding="utf-8")
SECRETS_TF = (TERRAFORM / "secrets.tf").read_text(encoding="utf-8")
TEMPLATE = (TERRAFORM / "dashboard.json.tftpl").read_text(encoding="utf-8")
RUNBOOK_MD = (RUNBOOK / "monitoring.md").read_text(encoding="utf-8")
CONTRACT = json.loads(repo_file("metric-names.json").read_text(encoding="utf-8"))
METRICS = [m["name"] for m in CONTRACT["metrics"]]

RUNBOOK_URL = "https://github.com/PritKalariya/boston-resilience-twin/blob/main/docs/runbook/monitoring.md"
THRESHOLD_VARS = ("drift_share_alert_threshold", "f1_decay_alert_threshold", "f1_decay_min_positives",
                  "cloud_run_error_rate_alert_threshold", "cloud_run_min_requests")


def block(text: str, header: str) -> str:
    """The body of the block that opens with `header {`, up to its matching brace."""
    start = text.index(header)
    opening = text.index("{", start + len(header) - 1)
    depth = 0
    for i in range(opening, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[opening + 1 : i]
    raise ValueError(f"unbalanced block {header}")


def blocks(text: str, header: str) -> list[str]:
    """Every block opening with `header {` directly inside `text` (nested repeats included)."""
    found, at = [], 0
    while (at := text.find(header, at)) != -1:
        found.append(block(text[at:], header))
        at += len(header)
    return found


def policies() -> dict[str, str]:
    names = re.findall(r'resource "google_monitoring_alert_policy" "(\w+)"', MONITORING_TF)
    return {n: block(MONITORING_TF, f'resource "google_monitoring_alert_policy" "{n}" {{') for n in names}


def local(name: str) -> str:
    match = re.search(rf"^\s*{name}\s*=\s*(.+)$", block(MONITORING_TF, "locals {"), re.M)
    assert match, name
    return match.group(1).strip()


def github_anchor(heading: str) -> str:
    slug = re.sub(r"[^\w\- ]", "", heading.strip().lower())
    return slug.replace(" ", "-")


RUNBOOK_ANCHORS = {github_anchor(h) for h in re.findall(r"^#{2,4} (.+)$", RUNBOOK_MD, re.M)}


def render(**values) -> dict:
    """templatefile() for the dashboard: ${name} is a variable, $${ a literal ${."""
    literal = "\x00"
    text = TEMPLATE.replace("$${", literal)
    used = set(re.findall(r"\$\{(\w+)\}", text))
    assert used == set(values), f"the template's variables are {sorted(used)}"
    text = re.sub(r"\$\{(\w+)\}", lambda m: str(values[m.group(1)]), text)
    return json.loads(text.replace(literal, "${"))


DASHBOARD = render(
    prefix=CONTRACT["prefix"], project_2_id="boston-resilience-twin-p2", freshness_alert_hours=24,
    drift_threshold=0.31, f1_decay_threshold=0.42, error_rate_threshold=0.05,
)
TILES = DASHBOARD["mosaicLayout"]["tiles"]


def filters(widget: dict) -> list[str]:
    found = []

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "filter" and isinstance(value, str):
                    found.append(value)
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(widget)
    return found


def tile_showing(metric: str) -> dict:
    wanted = f'metric.type="{CONTRACT["prefix"]}{metric}"'
    matches = [t for t in TILES if any(wanted in f for f in filters(t["widget"]))]
    assert matches, f"no dashboard tile shows {metric}"
    return matches[0]


# ---- metric descriptors, scope, channels ----

def test_descriptors_are_read_from_the_contract_file():
    assert 'jsondecode(file("${path.module}/../../docs/contracts/fixtures/metrics/metric-names.json"))' in MONITORING_TF
    descriptor = " ".join(block(MONITORING_TF, 'resource "google_monitoring_metric_descriptor" "brt" {').split())
    for field in ("metric_kind = each.value.metric_kind", "value_type = each.value.value_type",
                  "unit = each.value.unit", "for_each = each.value.labels"):
        assert field in descriptor, field
    assert "for_each = local.metrics" in descriptor


def test_project_2_joins_project_1s_metrics_scope():
    scope = block(MONITORING_TF, 'resource "google_monitoring_monitored_project" "project_2" {')
    assert "metrics_scope = var.project_id" in scope
    assert "name          = var.project_2_id" in scope
    assert re.search(r'variable "project_2_id" \{[^}]*default\s+=\s+"boston-resilience-twin-p2"', VARIABLES_TF)


def test_alerts_go_to_email_and_slack():
    assert 'type         = "email"' in block(MONITORING_TF, 'resource "google_monitoring_notification_channel" "email" {')
    slack = block(MONITORING_TF, 'resource "google_monitoring_notification_channel" "slack" {')
    assert 'type         = "slack"' in slack
    assert "auth_token_wo         = var.slack_auth_token" in slack
    assert "auth_token_wo_version = tostring(var.slack_auth_token_version)" in slack
    # Without `team` the channel is created but delivers nothing (hashicorp/terraform-provider-google#11346).
    assert re.search(r"^\s*team\s+= var\.slack_team_name$", slack, re.M)
    assert "condition     = var.slack_team_name != null" in block(slack, "precondition {")
    locals_block = block(MONITORING_TF, "locals {")
    assert "[for c in google_monitoring_notification_channel.email : c.id]" in locals_block
    assert "[for c in google_monitoring_notification_channel.slack : c.id]" in locals_block


def test_the_slack_token_never_reaches_the_state():
    # ADR-015: the state holds no secret values. The token goes only to a write-only argument, from an
    # ephemeral variable, and no data source reads the secret into the state.
    code = re.sub(r"(?m)^\s*#.*$", "", MONITORING_TF)
    assert 'data "google_secret_manager_secret_version"' not in code
    assert not re.search(r"^\s*auth_token\s*=", code, re.M)
    token = block(VARIABLES_TF, 'variable "slack_auth_token" {')
    assert "ephemeral   = true" in token and "sensitive   = true" in token
    assert "var.slack_channel_name == null || var.slack_auth_token != null" in block(token, "validation {")


def test_the_slack_token_is_not_a_slot_the_vm_reads():
    # Every slot of google_secret_manager_secret.project_1 is readable by airflow-vm-sa (iam.tf, vm_sa_secrets).
    slots = block(SECRETS_TF, "locals {")
    assert "slack-monitoring-token" not in slots
    assert 'secret_id = "slack-monitoring-token"' in block(
        SECRETS_TF, 'resource "google_secret_manager_secret" "slack_monitoring_token" {')


# ---- alert policies ----

def test_the_issues_alerts_are_there():
    p = policies()
    assert set(p) == {"forecast_missing", "monitor_stopped", "cloud_run_errors", "drift", "f1_decay"}

    freshness = p["forecast_missing"]
    assert "local.metric_filter.forecast_freshness_hours" in freshness
    assert "COMPARISON_GT" in freshness and "threshold_value = local.freshness_alert_hours" in freshness
    assert local("freshness_alert_hours") == "24"

    errors = p["cloud_run_errors"]
    assert 'metric.label.response_code_class=\\"5xx\\"' in errors
    assert "denominator_filter      = local.cloud_run_requests" in errors
    assert "var.cloud_run_error_rate_alert_threshold" in errors
    assert "run.googleapis.com/request_count" in local("cloud_run_requests")
    assert "var.project_2_id" in local("cloud_run_requests")

    drift = p["drift"]
    assert "local.metric_filter.drift_share" in drift
    assert "COMPARISON_GT" in drift and "threshold_value         = var.drift_share_alert_threshold" in drift

    decay = p["f1_decay"]
    assert 'local.metric_filter.f1} AND metric.label.window=\\"30d\\"' in decay
    assert "COMPARISON_LT" in decay and "threshold_value         = var.f1_decay_alert_threshold" in decay


def test_f1_decay_fires_only_on_a_window_with_enough_positives():
    # #170's rule counts a 30-day window only with f1_decay.min_positives or more positives; without this
    # condition the off-season windows fire most of the summer.
    decay = policies()["f1_decay"]
    assert 'combiner     = "AND"' in decay
    conditions = blocks(decay, "condition_threshold {")
    assert len(conditions) == 2
    positives = next(c for c in conditions if "local.metric_filter.positives" in c)
    assert 'metric.label.window=\\"30d\\"' in positives
    assert 'comparison              = "COMPARISON_GT"' in positives
    assert "threshold_value         = var.f1_decay_min_positives - 1" in positives  # a count: above n - 1 is n or more


def test_the_cloud_run_policy_waits_for_the_metrics_scope_to_see_project_2():
    # The first apply created the policy seconds after the link and failed; a retry 2 minutes later worked
    # (Prit's apply on #171). A fresh setup must wait for the link and then for the scope.
    wait = block(MONITORING_TF, 'resource "time_sleep" "metrics_scope_link" {')
    assert "depends_on = [google_monitoring_monitored_project.project_2]" in wait
    assert int(re.search(r'create_duration = "(\d+)s"', wait).group(1)) >= 120
    errors = re.sub(r"\s+", " ", block(MONITORING_TF, 'resource "google_monitoring_alert_policy" "cloud_run_errors" {'))
    assert "depends_on = [google_monitoring_monitored_project.project_2, time_sleep.metrics_scope_link]" in errors


def test_cloud_run_errors_fire_only_on_a_service_with_enough_requests():
    # At our traffic one stray 5xx is a 50 to 100 percent share (Prit, #218). Both conditions must hold on
    # the same service, so a busy service cannot complete a single failed request on a quiet one.
    errors = policies()["cloud_run_errors"]
    assert 'combiner     = "AND_WITH_MATCHING_RESOURCE"' in errors
    conditions = blocks(errors, "condition_threshold {")
    assert len(conditions) == 2
    volume = next(c for c in conditions if "denominator_filter" not in c)
    assert "filter                  = local.cloud_run_requests" in volume
    assert 'comparison              = "COMPARISON_GT"' in volume
    assert "threshold_value         = var.cloud_run_min_requests - 1" in volume  # a count: above n - 1 is n or more
    for condition in conditions:  # the same window and the same grouping, so the services match
        assert 'alignment_period     = "300s"' in condition
        assert 'group_by_fields      = ["resource.label.service_name"]' in condition


def test_a_stopped_monitor_is_caught_by_absence_on_positives_and_freshness():
    absent = blocks(policies()["monitor_stopped"], "condition_absent {")
    assert len(absent) == 2
    joined = "\n".join(absent)
    assert "local.metric_filter.positives" in joined and "local.metric_filter.forecast_freshness_hours" in joined
    for condition in absent:
        duration = int(re.search(r'duration\s*=\s*"(\d+)s"', condition).group(1))
        alignment = int(re.search(r'alignment_period\s*=\s*"(\d+)s"', condition).group(1))
        # The API's limits, both found at Prit's applies on #171: an absence of 2 minutes to 23h30m, and a
        # horizon (duration plus alignment period) of at most 25 hours.
        assert 120 <= duration <= 84600
        assert duration + alignment <= 90000


@pytest.mark.parametrize("name", ["forecast_missing", "cloud_run_errors", "drift", "f1_decay"])
def test_every_threshold_condition_says_what_missing_data_means(name):
    conditions = blocks(policies()[name], "condition_threshold {")
    assert conditions
    for condition in conditions:
        assert re.search(r'evaluation_missing_data = "EVALUATION_MISSING_DATA_(INACTIVE|ACTIVE|NO_OP)"', condition)
        # evaluationMissingData is honoured only with a duration of at least 60 seconds.
        assert int(re.search(r'duration\s*=\s*"(\d+)s"', condition).group(1)) >= 60


def test_a_daily_point_stays_current_for_25_hours():
    daily = block(MONITORING_TF, "daily_point = {")
    assert 'alignment_period   = "90000s"' in daily  # the longest an alert policy allows
    assert 'per_series_aligner = "ALIGN_NEXT_OLDER"' in daily


@pytest.mark.parametrize("name", ["forecast_missing", "monitor_stopped", "cloud_run_errors", "drift", "f1_decay"])
def test_every_policy_notifies_on_open_and_close(name):
    policy = policies()[name]
    assert "notification_channels = local.alert_channels" in policy
    assert 'notification_prompts = ["OPENED", "CLOSED"]' in policy


@pytest.mark.parametrize("name", ["forecast_missing", "monitor_stopped", "cloud_run_errors", "drift", "f1_decay"])
def test_every_policys_documentation_names_cause_and_check_and_links_its_runbook_section(name):
    documentation = block(policies()[name], "documentation {")
    assert "**Likely cause:**" in documentation
    assert "**First check:**" in documentation
    assert 'mime_type = "text/markdown"' in documentation
    anchors = set(re.findall(r"\$\{local\.runbook_url\}#([\w-]+)", documentation))
    assert len(anchors) == 1, anchors  # the same section in the text and in the link
    anchor = anchors.pop()
    assert anchor in RUNBOOK_ANCHORS, f"docs/runbook/monitoring.md has no section #{anchor}"
    link = block(documentation, "links {")
    assert f'url          = "${{local.runbook_url}}#{anchor}"' in link
    assert local("runbook_url") == f'"{RUNBOOK_URL}"'


def test_the_thresholds_are_required_variables():
    for name in THRESHOLD_VARS:
        body = block(VARIABLES_TF, f'variable "{name}" {{')
        assert "type        = number" in body
        assert not re.search(r"^\s*default\s*=", body, re.M), f"{name} must have no default: #170 sets it"
    assert not re.search(r"^\s*default\s*=", block(VARIABLES_TF, 'variable "alert_emails" {'), re.M)


# ---- dashboard ----

def test_the_dashboard_charts_every_metric_of_the_contract():
    for metric in METRICS:
        tile_showing(metric)


def test_precision_and_recall_show_their_positives():
    for window in ("7d", "30d"):
        tiles = [t for t in TILES if any(f'window="{window}"' in f and "precision" in f for f in filters(t["widget"]))]
        assert len(tiles) == 1
        text = "\n".join(filters(tiles[0]["widget"]))
        assert f'{CONTRACT["prefix"]}recall"' in text and f'{CONTRACT["prefix"]}positives"' in text


def test_the_fpr_gap_sits_beside_the_recall_gap():
    gaps = tile_showing("fairness_gap")
    assert gaps is tile_showing("fpr_gap")  # one chart holds both
    groups = tile_showing("group_fpr")
    assert groups["yPos"] == gaps["yPos"] and groups["xPos"] == gaps["xPos"] + gaps["width"]


def test_alert_lines_use_the_thresholds():
    def lines(metric):
        return [t["value"] for t in tile_showing(metric)["widget"]["xyChart"].get("thresholds", [])]

    assert lines("drift_share") == [0.31]
    assert lines("f1") == [0.42]
    assert lines("forecast_freshness_hours") == [24]


def test_cloud_run_requests_latency_errors_and_deploys_from_project_2():
    text = "\n".join(f for t in TILES for f in filters(t["widget"]))
    assert 'metric.type="run.googleapis.com/request_count"' in text
    assert 'metric.type="run.googleapis.com/request_latencies"' in text
    assert 'resource.label.project_id="boston-resilience-twin-p2"' in text
    ratio = [t for t in TILES if "timeSeriesFilterRatio" in json.dumps(t)]
    assert len(ratio) == 1 and ratio[0]["widget"]["xyChart"]["thresholds"][0]["value"] == 0.05
    logs = [t["widget"]["logsPanel"] for t in TILES if "logsPanel" in t["widget"]]
    assert logs and logs[0]["resourceNames"] == ["projects/boston-resilience-twin-p2"]
    assert 'protoPayload.serviceName="run.googleapis.com"' in logs[0]["filter"]


def test_tiles_fit_the_grid_without_overlapping():
    columns = DASHBOARD["mosaicLayout"]["columns"]
    cells = set()
    for t in TILES:
        assert t["xPos"] + t["width"] <= columns
        tile_cells = {(x, y) for x in range(t["xPos"], t["xPos"] + t["width"])
                      for y in range(t["yPos"], t["yPos"] + t["height"])}
        assert not cells & tile_cells, t["widget"]["title"]
        cells |= tile_cells


def test_the_dashboard_is_rendered_from_the_template_with_every_variable():
    dashboard = block(MONITORING_TF, 'resource "google_monitoring_dashboard" "brt" {')
    assert 'templatefile("${path.module}/dashboard.json.tftpl"' in dashboard
    for name in ("prefix", "project_2_id", "freshness_alert_hours", "drift_threshold", "f1_decay_threshold",
                 "error_rate_threshold"):
        assert re.search(rf"^\s*{name}\s+=", dashboard, re.M), name
