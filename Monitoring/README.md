# Monitoring (#163, #169, #171, ADR-037, ADR-045)

The code of the monitor workflow, `.github/workflows/monitor.yml`. Each evening at 20:30 Boston (01:30 UTC) the workflow grades the forecasts, checks drift, decides whether to retrain and, when the decision says so, dispatches a retrain of `model.yml`. This component holds the part that makes the call; the workflow does the downloads, the GitHub calls and the Slack post around it. It first ran on main after #169 on 2026-12-05 (run `47503589007`). The operating steps are in [docs/runbook/monitoring.md](../docs/runbook/monitoring.md#monitor-workflow-163).

## What it does

| Step | Module | What it does |
|---|---|---|
| Inputs | `monitoring.inputs` | lists the DVC files grading and drift read and the model version that issued the newest forecast |
| Grade | `monitoring.grade` | grades every stored forecast against the latest manifest's final labels: the 7- and 30-day windows, the poverty-group fairness, `graded/<forecast_date>.parquet`; skips, lists in `skipped_forecasts` and warns about a forecast that carries another `data_version` than its evening's manifest (runbook, "A forecast whose manifest was replaced") |
| Drift | `monitoring.drift` | Evidently drift of the last 14 forecast dates against the same dates from 2024 on, the day-level inputs on one value per date; and of the probability, which the served model scores on the reference days after its train window; `drift.html` |
| Output | `monitoring.output` | `monitoring/<date>.json` (monitoring/v1), checked against its schema and rules |
| Metrics | `monitoring.metrics` | the Cloud Monitoring points of metric-names/v1, which the workflow posts to project 1; after a failed step, `forecast_freshness_hours` only (`--freshness-only`) |
| Decide | `retraining.decide` (#170, `Retraining-Controller/`, copied into this image) | the retraining rule on today's `monitoring/<date>.json` and the earlier ones: `monitoring/decisions/<date>.json` and `latest.json` |
| Plan the dispatch | `monitoring.dispatch` | dispatch or not, and why (below) |
| Slack | `monitoring.notify` | "Retraining triggered" on a dispatch, nothing on a quiet day, the failed step on a failure |

Every module but `notify` reads a local copy of the data bucket's layout (`docs/contracts/README.md`, "Where files live") and checks each contract file it reads against its JSON Schema in `docs/contracts/schemas/`. They call no service, so the image runs them with no network; the workflow does the downloads, the uploads and the metric write on the runner. `monitoring.notify` runs on the runner, not in the image, reads only the plan, and posts to Slack. The choices behind grading and drift are in [ADR-045](../docs/decisions/ADR-045-live-grading-and-drift.md), and the retraining rule in ADR-047 (`Retraining-Controller/README.md`).

## What it produces and where it lives

Each run writes for its Boston date `<date>`. A rerun of the same date replaces that date's files.

| Output | Where | Read by |
|---|---|---|
| The monitoring output: both windows, fairness, drift (monitoring/v1, `docs/contracts/monitoring-output.md`) | `gs://boston-resilience-twin-data/monitoring/<date>.json` | the decide step, the evening brief (`Agents/`), the metric points |
| The graded rows: the forecast's columns plus `label`, `outcome` and `labels_manifest`, one file per forecast date | `monitoring/graded/<forecast_date>.parquet` | people; nothing reads them in code |
| The Evidently drift report | `monitoring/drift/<date>.html` | people (download it and open it in a browser) |
| The retrain decision (retrain-decision/v1) | `monitoring/decisions/<date>.json` and `latest.json` | the dispatch rule, the `retrain_decision` metric |
| The metric points (metric-names/v1) | Cloud Monitoring, project 1, `custom.googleapis.com/brt/*` | the dashboard and alert policies (below) |
| The run's working folder: `inputs.json`, `grade.json`, `drift.json`, `timeseries.json`, `runs.json`, `plan.json` and the run's copies of the files above | the run's artifact `monitor-plan` | people: why the run did what it did |
| A summary: dispatch or not and why, F1, the two gaps, the drift share | the run's job summary; Slack on a dispatch or a failure | people |

All bucket paths are under `gs://boston-resilience-twin-data/`, in project 1. Until a forecast is due (labels final through its date), both windows count 0 and every metric is null with `insufficient data`: the first forecast is for 2026-12-05, and the 2026-12-06 output still graded nothing. The runbook's [Read the results](../docs/runbook/monitoring.md#read-the-results) shows how to read each one.

## Dashboard and alert policies (#171)

The metric points are read by a dashboard and five alert policies in project 1's Cloud Monitoring (ADR-008). They are not code in this folder: they are Terraform, in `Deployment/terraform/monitoring.tf` and `dashboard.json.tftpl`, applied by Prit with the rest of project 1. This image's tests read that Terraform (`tests/test_alerting.py`).

**What it does.** Each policy watches one or two series and notifies Slack `#resilience-twin` and email when it opens and when it closes. Its notification names the likely cause and the first thing to check, and links its runbook section.

| Policy | Opens when | Runbook |
|---|---|---|
| `brt: no forecast for tomorrow` | the newest forecast is more than 24 hours old at the 20:30 run | [No forecast for tomorrow](../docs/runbook/monitoring.md#no-forecast-for-tomorrow) |
| `brt: monitor stopped` | the monitor wrote no point for about 25 hours | [Monitor stopped](../docs/runbook/monitoring.md#monitor-stopped) |
| `brt: drift above its threshold` | `drift_share` is above #170's alert line | [Drift above its threshold](../docs/runbook/monitoring.md#drift-above-its-threshold) |
| `brt: F1 decay` | the 30-day F1 is below #170's line, with enough positives in the window | [F1 decay](../docs/runbook/monitoring.md#f1-decay) |
| `brt: Cloud Run error rate` | over 5 minutes, more than the threshold share of one project 2 service's responses are 5xx, with enough requests | [Cloud Run error rate](../docs/runbook/monitoring.md#cloud-run-error-rate) |

The thresholds are Terraform variables with no default, copied from `Retraining-Controller/config/thresholds.yaml` (#170), except the Cloud Run ones, which Prit sets (#218).

**How to run it.** Nothing to run each evening: the policies read each point as it is written. Changing the alerting means editing the Terraform in a PR and asking Prit to apply it ([Apply the alerting](../docs/runbook/monitoring.md#apply-the-alerting)). Four of the five were fired and resolved once on 2026-12-06; `brt: monitor stopped` is not fired by hand, since it opens on its own after about 25 hours without points ([Fire and resolve each alert once](../docs/runbook/monitoring.md#fire-and-resolve-each-alert-once)).

**What it produces and where it lives.**

| Output | Where |
|---|---|
| The dashboard `brt: model health, drift and serving (#171)`: model health, fairness, drift, retrain decisions, deploys, freshness, Cloud Run | project 1's Cloud Monitoring, Dashboards |
| The incidents: one per policy each time it opens, with its open and close times | project 1's Cloud Monitoring, Alerting |
| The notifications | Slack `#resilience-twin` and the `alert_emails` list |

The runbook's [Read the alerting](../docs/runbook/monitoring.md#read-the-alerting) lists each from the command line.

## The dispatch rule

`monitoring.dispatch` reads `monitoring/decisions/latest.json` (retrain-decision/v1), `manifests/latest.json` (manifest/v1) and `model.yml`'s recent runs on main as `gh run list --branch main --json status,conclusion,displayTitle,event,url,createdAt` prints them, and writes a plan:

1. A person's reason forces one retrain, whatever else holds.
2. No decision file, or one dated another day than today (Boston): no dispatch.
3. The decision says no retrain: no dispatch.
4. The decision was already dispatched (a dispatched run is named `Model: retrain, decision <date>: <reasons>`): no dispatch, forced or not. A run that succeeded, failed or has not finished counts; a cancelled one does not, since it never ran. A name whose date does not parse is skipped.
5. Unless the decision is `forced`: a `model.yml` run on main in progress, or the cooldown of the newest earlier dispatched decision running past today: no dispatch.
6. Otherwise one dispatch, with `reason` and `manifest` for `model.yml`.

The plan:

```json
{"dispatch": true, "forced": false, "reason": "decision 2026-12-03: fairness_gap",
 "title": "Model: retrain, decision 2026-12-03: fairness_gap",
 "manifest": "gs://boston-resilience-twin-data/manifests/2026-11-25.json",
 "decision_date": "2026-12-03", "why": "the decision says retrain"}
```

Exit codes: 0 the plan was written, 2 a contract file that does not match its schema, a `replay` decision in the live folder, or a bad argument.

## Layout

```
Dockerfile                runtime stage (ships: packages, schemas, metric-names.json, the feature catalog and poverty groups, src/,
                          and #170's src/retraining and thresholds.yaml for the decide step)
                          and test stage (adds jq, fixtures, the three workflow files, the alerting Terraform and
                          runbook that test_alerting.py reads, tests/)
Dockerfile.dockerignore   the build context is the repo root, minus what the Dockerfile does not copy
requirements.txt          Evidently, Fairlearn, scikit-learn, LightGBM, jsonschema and what they need, pinned; installed
                          with -c Model-Development/requirements.lock
requirements-test.txt     pytest, pytest-cov, PyYAML
src/monitoring/           contracts.py, data.py, inputs.py, grade.py, model.py, drift.py, output.py, metrics.py,
                          dispatch.py, notify.py
tests/                    each module (builders.py makes a synthetic bucket and model), checks on monitor.yml and
                          model.yml, and monitor.yml's step scripts run against a fake gcloud, gh and curl
                          (test_workflow_steps.py)
```

`notify.py` imports the standard library only: the workflow runs it on the runner, where the webhook is.

## Run it locally

From the repo root (Docker only), the two commands CI's `monitoring` job runs:

```bash
docker build --target test -f Monitoring/Dockerfile -t brt-monitor:test .
docker run --rm --network none brt-monitor:test python -m pytest tests --cov=monitoring --cov-fail-under=70 --cov-report=term-missing
```

The runbook runs two steps on a laptop: [Grade on a laptop](../docs/runbook/monitoring.md#grade-on-a-laptop), on a read-only copy of the real bucket, and [The plan on a laptop](../docs/runbook/monitoring.md#the-plan-on-a-laptop), on D5's fixtures. On main the workflow runs every step each evening, or by hand ([Run it by hand](../docs/runbook/monitoring.md#run-it-by-hand)).
