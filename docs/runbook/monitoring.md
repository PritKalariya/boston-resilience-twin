# Runbook: Monitor workflow

## Monitor workflow (#163)

`.github/workflows/monitor.yml` (ADR-037, decisions 4 and 5) runs each evening at 01:30 UTC, which is 20:30 in Boston through the winter: after the 18:05 evening run and the 20:00 missing-forecast check, on the same Boston date. It grades, checks drift, decides, and dispatches a retrain of `model.yml` when the decision says so. Its code is the `Monitoring/` component (`Monitoring/README.md`). It runs as `ci-writer` on main only (ADR-030), so it cannot run on a pull request. Until it runs on main, `Monitoring/tests/test_monitor_workflow.py` holds its shape and `Monitoring/tests/test_workflow_steps.py` runs the scripts of its download, fetch, upload, metric-write, runs-list and dispatch steps against a fake `gcloud`, `gh` and `curl`.

**The steps.** Build the Monitoring image (before the Google auth, which writes a credentials file into the build context); authenticate as `ci-writer`; download every manifest and forecast file; list and download the DVC files grading and drift read, and the served model with `Serving/scripts/deploy.py --dry-run --keep model`; grade, drift and write `monitoring/<date>.json` (#169, ADR-045); upload it with the graded rows and the drift report under `monitoring/`; decide (a stub until #170, which writes nothing); download the decisions under `monitoring/decisions/`; build the metric points and write them to Cloud Monitoring in project 1 (these two also run after a failed step, once the forecasts are downloaded, and then write `forecast_freshness_hours` only, so a missed evening still shows; the run still fails); list `model.yml`'s recent runs on main; plan the dispatch; dispatch; write the job summary; upload the plan as the artifact `monitor-plan`; post to Slack. A file not in the bucket yet is fine (gcloud says `matched no objects`, which the step logs and passes); any other gcloud error fails the step. Before the first manifest and forecast file the monitor writes no output and no metric point; until #170 writes decisions, every run is a quiet day. A `dry_run` uploads nothing, writes no metric and dispatches nothing.

**When it dispatches** (`Monitoring/src/monitoring/dispatch.py`, in this order):

1. A person's reason (the `retrain_reason` input) forces one retrain, whatever the decision, a run in progress or a cooldown says.
2. No decision file, or one dated another day than today (Boston): no dispatch. A stale `latest.json` is never acted on twice.
3. The decision says no retrain: no dispatch, and no Slack message.
4. This decision was already dispatched (a rerun of the same day): no dispatch, forced or not. A dispatched run is named `Model: retrain, decision <date>: <reasons>` (`model.yml`'s `run-name`), so the run list shows which decisions were dispatched. A run that succeeded, failed or has not finished counts; a cancelled one does not, since it never ran (a pending dispatch that a later push to main replaced), so that date is dispatched again. A name whose date does not parse is skipped.
5. Unless the decision is `forced`: a `model.yml` run on main in progress, or an earlier retrain's cooldown (the newest earlier dispatched decision's `cooldown_until` is after today), means no dispatch. A decision's own `cooldown_until` is the cooldown its retrain opens, so it never blocks itself.
6. Otherwise one dispatch, with `reason` (`decision <date>: <reasons>`) and `manifest` (`gs://boston-resilience-twin-data/manifests/<as_of>.json`, or empty before the first manifest).

`model.yml` records both inputs in its job summary ("Dispatched run") and in `artifacts/dispatch.json` (`reason`, `manifest`, `dispatched_by`), before any step that can fail. The run trains on that manifest's labels and features, checked by md5, and its sha256 is the run's data version; with `split_policy` `rolling` its windows roll too (ADR-043). Until the model workflow's go-live sets `DATA_SOURCE: manifest`, such a dispatch on main is refused and the retrain fails "Pull the training data" ([Training data: a manifest or the git dvc.lock](model-ci.md#training-data-a-manifest-or-the-git-dvclock-167-adr-046), ADR-046). A refused retrain is not retried: `dispatch.py` counts a failed run as dispatched (only a cancelled one is not), so it uses up that decision and opens its cooldown. `monitor.yml` stays green, and Slack gets a separate "pipeline failed" naming "Pull the training data", without the reason, which is in the run's log.

### Run it by hand

After the merge (`workflow_dispatch` works only from main):

```bash
gh workflow run monitor.yml --ref main -f dry_run=true                                   # the plan and the job summary only: no dispatch, no Slack
gh workflow run monitor.yml --ref main                                                   # the daily check, now
gh workflow run monitor.yml --ref main -f retrain_reason="new labels after the storm"    # force one retrain
gh run list --workflow monitor.yml --limit 5
```

A forced retrain runs `model.yml` on main: it pushes an image, registers a version and may move the champion, so use it deliberately. The reason is one line of at most 200 characters; it becomes `manual <date>: <reason>`.

### Read a run

The job summary says `retraining triggered` (or `would dispatch a retrain` on a dry run) with the reason, whether it was forced, the manifest and the model run's link, or `no dispatch` with why. The plan is in the artifact:

```bash
D=$(mktemp -d); gh run download <run id> -D "$D"; jq . "$D/monitor-plan/plan.json"
```

`why` gives the reason in words, for example `the decision says no retrain`, `a model.yml run is in progress (<url>): retry tomorrow, or force it with a reason` or `inside the cooldown of an earlier retrain until <date>`. `runs.json` beside it is the run list the plan read.

### A forecast whose manifest was replaced

"Grade" warns `skipped the forecast for <date>: it carries data_version <a>, but manifests/<as_of>.json is <b>`, and `grade.json` lists it under `skipped_forecasts`. The evening of `<as_of>` was rerun: the rerun wrote a new manifest, which changes its `data_version`, and failed before it rewrote the forecast (for example at `score_forecast`), so the forecast still carries the first run's version (`docs/contracts/data-manifest.md`, "A rerun for the same `as_of`"). The 20:00 `forecast_check` does not catch it, since the forecast file exists. The rest are graded, so the run still writes its output, drift and decision; that evening's 24 rows are left out of the windows.

To confirm, compare the manifest's version with `<a>` from the message:

```bash
printf 'sha256:%s\n' "$(gcloud storage cat gs://boston-resilience-twin-data/manifests/<as_of>.json | sha256sum | cut -d' ' -f1)"
```

It prints `<b>`. The contract's fix is to rerun that whole evening, so the forecast is rewritten with the new version. That works only before midnight Boston on `<as_of>` ("A missed evening" in [The evening run](airflow-vm.md#the-evening-run-162-adr-041)), and the monitor finds the mismatch only once the forecast is due, two or more days later. So the rule that prevents it is the evening's: when a rerun's `score_forecast` fails and Slack alerts, rerun the whole evening again before midnight. Once the mismatch is found there is nothing to fix: the forecast stays skipped on every run.

### Slack

The same repository secret as `model.yml`, `SLACK_ALERT_WEBHOOK` ([A Slack alert did not arrive](model-ci.md#a-slack-alert-did-not-arrive)). A dispatch posts `Retraining triggered` with the reason, the model run's link, whether it was forced, the manifest and the monitor run. A quiet day or a successful dry run posts nothing. A failed run posts `Monitor workflow failed at: <step>` and whether a retrain was dispatched before it. The dispatch step records the dispatch the moment `model.yml` is dispatched, so a failure after it (listing the runs, for example) still says `Retraining was triggered before the failure`, with `do not dispatch again` when the run's link was not found: do not force a second retrain. When the model run is not found within a minute of the dispatch, the message says `not found yet` and the run is still in the `model.yml` list under its name.

To see the messages without sending them, from the repo root (Python 3 only):

```bash
printf '%s' '{"dispatch": true, "forced": false, "reason": "decision 2026-12-03: fairness_gap", "manifest": ""}' > /tmp/plan.json
env -u SLACK_ALERT_WEBHOOK PYTHONPATH=Monitoring/src python3 -m monitoring.notify --plan /tmp/plan.json --job-status success --model-run-url https://github.com/PritKalariya/boston-resilience-twin/actions/runs/1 --monitor-run-url https://github.com/PritKalariya/boston-resilience-twin/actions/runs/2
```

It prints the warning `SLACK_ALERT_WEBHOOK is empty` and the message it would have sent, starting `Retraining triggered`.

### The plan on a laptop

The plan the workflow makes, on a local copy of the bucket layout (here D5's fixtures, which mirror it), in the image with no network:

```bash
docker build -f Monitoring/Dockerfile --target runtime -t brt-monitor:local .
B=$(mktemp -d); mkdir -p "$B/monitoring/decisions" "$B/manifests"; cp docs/contracts/fixtures/monitoring/decisions/2026-12-03.json "$B/monitoring/decisions/latest.json"; cp docs/contracts/fixtures/manifests/latest.json "$B/manifests/"; echo '[]' > "$B/runs.json"
docker run --rm --network none --user "$(id -u):$(id -g)" -v "$B:/data" brt-monitor:local python -m monitoring.dispatch --bucket /data --today 2026-12-03 --runs /data/runs.json --out /data/plan.json
```

The last prints `dispatch (decision 2026-12-03: fairness_gap): the decision says retrain` and writes the plan to `$B/plan.json` (`--user` lets it write there on Linux). With `--today 2026-12-04` it prints `no dispatch: the decision is for 2026-12-03, not today (2026-12-04): a stale decision is never acted on`. The command exits 2, naming the file, when a contract file does not match its schema or `latest.json` holds a `replay` decision.

### Access

`ci-writer` reads the data bucket through its `roles/storage.objectViewer` grant (#112) and gets `roles/storage.objectUser` conditioned to objects under `monitoring/` (`Deployment/terraform/iam.tf`, `ci_writer_monitoring`; #163, ADR-037 decision 8): `latest.json` and a rerun of the same date replace objects, which create alone cannot. #169 adds `roles/monitoring.metricWriter` on project 1 (`ci_writer_metric_writer`), for the custom metrics of `docs/contracts/metric-names.md`; until it is applied the run fails at "Write the metrics to Cloud Monitoring" with a 403. Prit applies both with the project 1 Terraform ([Project 1 infrastructure (Terraform)](project-1-terraform.md#project-1-infrastructure-terraform)); the grants cost nothing, and removing a resource takes its grant away. The served model comes from project 2's registry, read as `deploy.yml` reads it. The job's GitHub token has `actions: write`, to list `model.yml`'s runs and dispatch it, and no other write.
