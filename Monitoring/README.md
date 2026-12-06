# Monitoring (#163, #169, ADR-037, ADR-045)

The code of the monitor workflow, `.github/workflows/monitor.yml`. Each evening at 20:30 Boston (01:30 UTC) the workflow grades the forecasts, checks drift, decides whether to retrain and, when the decision says so, dispatches a retrain of `model.yml`. This component holds the part that makes the call; the workflow does the downloads, the GitHub calls and the Slack post around it. The operating steps are in [docs/runbook/monitoring.md](../docs/runbook/monitoring.md#monitor-workflow-163).

## What it does today

| Step | Module | Now | Replaced by |
|---|---|---|---|
| Inputs | `monitoring.inputs` | lists the DVC files grading and drift read and the model version that issued the newest forecast | stays |
| Grade | `monitoring.grade` | grades every stored forecast against the latest manifest's final labels: the 7- and 30-day windows, the poverty-group fairness, `graded/<forecast_date>.parquet`; skips, lists in `skipped_forecasts` and warns about a forecast that carries another `data_version` than its evening's manifest (runbook, "A forecast whose manifest was replaced") | stays |
| Drift | `monitoring.drift` | Evidently drift of the last 14 forecast dates against the same dates from 2024 on, the day-level inputs on one value per date; and of the probability, which the served model scores on the reference days after its train window; `drift.html` | stays |
| Output | `monitoring.output` | `monitoring/<date>.json` (monitoring/v1), checked against its schema and rules | stays |
| Metrics | `monitoring.metrics` | the Cloud Monitoring points of metric-names/v1, which the workflow posts to project 1; after a failed step, `forecast_freshness_hours` only (`--freshness-only`) | stays |
| Decide | `retraining.decide` (#170, `Retraining-Controller/`, copied into this image) | the retraining rule on today's `monitoring/<date>.json` and the earlier ones: `monitoring/decisions/<date>.json` and `latest.json` | stays |
| Plan the dispatch | `monitoring.dispatch` | dispatch or not, and why (below) | stays |
| Slack | `monitoring.notify` | "Retraining triggered" on a dispatch, nothing on a quiet day, the failed step on a failure | stays |

Every module but `notify` reads a local copy of the data bucket's layout (`docs/contracts/README.md`, "Where files live") and checks each contract file it reads against its JSON Schema in `docs/contracts/schemas/`. They call no service, so the image runs them with no network; the workflow does the downloads, the uploads and the metric write on the runner. `monitoring.notify` runs on the runner, not in the image, reads only the plan, and posts to Slack. The choices behind grading and drift are in [ADR-045](../docs/decisions/ADR-045-live-grading-and-drift.md); #188 documents the steps.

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
                          and test stage (adds jq, fixtures, the three workflow files, tests/)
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

The runbook's [The plan on a laptop](../docs/runbook/monitoring.md#the-plan-on-a-laptop) runs the plan on D5's fixtures.
