# Runbook: Monitor workflow

## Monitor workflow (#163)

`.github/workflows/monitor.yml` (ADR-037, decisions 4 and 5) runs each evening at 01:30 UTC, which is 20:30 in Boston through the winter: after the 18:05 evening run and the 20:00 missing-forecast check, on the same Boston date. It grades, checks drift, decides, and dispatches a retrain of `model.yml` when the decision says so. Its code is the `Monitoring/` component (`Monitoring/README.md`). It runs as `ci-writer` on main only (ADR-030), so it cannot run on a pull request. It first ran on main after #169 on 2026-12-05 (run `47503589007`, every step green, the metric write included). On a pull request, `Monitoring/tests/test_monitor_workflow.py` holds its shape and `Monitoring/tests/test_workflow_steps.py` runs the scripts of its download, fetch, upload, decision, metric-write, runs-list and dispatch steps against a fake `gcloud`, `gh` and `curl`.

**The steps.** Build the Monitoring image (before the Google auth, which writes a credentials file into the build context); authenticate as `ci-writer`; download every manifest and forecast file and every earlier `monitoring/<date>.json`; list and download the DVC files grading and drift read, and the served model with `Serving/scripts/deploy.py --dry-run --keep model`; grade, drift and write `monitoring/<date>.json` (#169, ADR-045); upload it with the graded rows and the drift report under `monitoring/`; decide (#170, `Retraining-Controller/README.md`: the rule writes `monitoring/decisions/<date>.json` and `latest.json`, or nothing when there is no monitoring output for today); upload today's decision, the dated file and then `latest.json`, and download every decision under `monitoring/decisions/`; build the metric points and write them to Cloud Monitoring in project 1 (these two also run after a failed step, once the forecasts are downloaded, and then write `forecast_freshness_hours` only, so a missed evening still shows; the run still fails); list `model.yml`'s recent runs on main; plan the dispatch; dispatch; write the job summary; upload the plan as the artifact `monitor-plan`; post to Slack. A file not in the bucket yet is fine (gcloud says `matched no objects`, which the step logs and passes); any other gcloud error fails the step. Before the first manifest and forecast file the monitor writes no output, no metric point and no decision. A `dry_run` uploads nothing (it plans with today's decision from the local copy), writes no metric and dispatches nothing.

**When it dispatches** (`Monitoring/src/monitoring/dispatch.py`, in this order):

1. A person's reason (the `retrain_reason` input) forces one retrain, whatever the decision, a run in progress or a cooldown says.
2. No decision file, or one dated another day than today (Boston): no dispatch. A stale `latest.json` is never acted on twice.
3. The decision says no retrain: no dispatch, and no Slack message.
4. This decision was already dispatched (a rerun of the same day): no dispatch, forced or not. A dispatched run is named `Model: retrain, decision <date>: <reasons>` (`model.yml`'s `run-name`), so the run list shows which decisions were dispatched. A run that succeeded, failed or has not finished counts; a cancelled one does not, since it never ran (a pending dispatch that a later push to main replaced), so that date is dispatched again. A name whose date does not parse is skipped.
5. Unless the decision is `forced`: a `model.yml` run on main in progress, or an earlier retrain's cooldown (the newest earlier dispatched decision's `cooldown_until` is after today), means no dispatch. A decision's own `cooldown_until` is the cooldown its retrain opens, so it never blocks itself.
6. Otherwise one dispatch, with `reason` (`decision <date>: <reasons>`) and `manifest` (`gs://boston-resilience-twin-data/manifests/<as_of>.json`, or empty before the first manifest).

`model.yml` records both inputs in its job summary ("Dispatched run") and in `artifacts/dispatch.json` (`reason`, `manifest`, `dispatched_by`), before any step that can fail. The run trains on that manifest's labels and features, checked by md5, and its sha256 is the run's data version; with `split_policy` `rolling` its windows roll too (ADR-043). Until the model workflow's go-live sets `DATA_SOURCE: manifest`, such a dispatch on main is refused and the retrain fails "Pull the training data" ([Training data: a manifest or the git dvc.lock](model-ci.md#training-data-a-manifest-or-the-git-dvclock-167-adr-046), ADR-046). A refused retrain is not retried: `dispatch.py` counts a failed run as dispatched (only a cancelled one is not), so it uses up that decision and opens its cooldown. `monitor.yml` stays green, and Slack gets a separate "pipeline failed" naming "Pull the training data", without the reason, which is in the run's log.

### Run it by hand

`workflow_dispatch` works only from main. With `gh` signed in:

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

The artifact holds the run's whole working folder: besides `plan.json`, `inputs.json` (the files and model version used), `grade.json` (with `skipped_forecasts`), `drift.json`, `timeseries.json` (the metric points sent) and the run's copies of the files it uploaded. `why` gives the reason in words, for example `the decision says no retrain`, `a model.yml run is in progress (<url>): retry tomorrow, or force it with a reason` or `inside the cooldown of an earlier retrain until <date>`. `runs.json` beside it is the run list the plan read.

### Read the results

What each output is, and who reads it, is in `Monitoring/README.md` ("What it produces and where it lives"). With read access to the data bucket (project 1), from any folder:

```bash
gcloud storage ls gs://boston-resilience-twin-data/monitoring/ gs://boston-resilience-twin-data/monitoring/drift/
gcloud storage cat gs://boston-resilience-twin-data/monitoring/<date>.json | jq '{date, model_version, f1_30d: .windows["30d"].f1, drift: .drift.share, drifted: .drift.drifted_features}'
D=$(mktemp -d); gcloud storage cp gs://boston-resilience-twin-data/monitoring/drift/<date>.html "$D/" && open "$D/<date>.html"
gcloud storage cat gs://boston-resilience-twin-data/monitoring/decisions/latest.json | jq .
```

- **The listing.** One `<date>.json` and one `drift/<date>.html` per evening that ran, the first `2026-12-05`. `graded/` and `decisions/` appear once there is something in them: graded rows from the first forecast that is due, a decision from the first run of the retraining rule (#170).
- **The output.** On 2026-12-06 the second command printed model version `1`, F1 null with `insufficient data` (no forecast was due yet) and a drift share of `0.1935`, with six inputs drifted. A null value always comes with its reason.
- **The drift report.** It is about 5 MB of HTML. `open` is macOS; elsewhere, open the file in a browser. `drift.json` in the run's artifact holds its results as numbers ([Read a run](#read-a-run)).
- **The decision.** Before the first decision, gcloud fails with `matched no objects` and jq with a parse error.
- **The metric points** are on the dashboard ([Alert policies and dashboard (#171)](#alert-policies-and-dashboard-171)), one point per metric per run.

### The retrain decision (#170, ADR-047)

The decide step writes one decision a monitored day; the rule and its thresholds are in [Retraining-Controller/README.md](../../Retraining-Controller/README.md#the-rule). [Read the results](#read-the-results) lists `decisions/` and prints the newest whole, and says what gcloud prints before the first one. The fields this section uses:

```bash
gcloud storage cat gs://boston-resilience-twin-data/monitoring/decisions/latest.json | jq '{date, retrain, reasons, cooldown_until, thresholds_sha256}'
```

On 2026-12-06 the bucket had no decision yet; the same step run locally on main at `5f0d02a`, with the bucket's outputs of 2026-12-05 and 2026-12-06 ([Run it locally](../../Retraining-Controller/README.md#the-decide-step)), wrote a `latest.json` that the filter prints as:

```json
{
  "date": "2026-12-06",
  "retrain": false,
  "reasons": [],
  "cooldown_until": null,
  "thresholds_sha256": "2645e2cc04002b31210451a23fd7b6ad45ea5d68043f6eed0bc2b105256bd3d2"
}
```

Check that it used the committed thresholds: the decision's `thresholds_sha256` is the sha256 of the file on main.

```bash
shasum -a 256 Retraining-Controller/config/thresholds.yaml
```

On 2026-12-06 it printed `2645e2cc04002b31210451a23fd7b6ad45ea5d68043f6eed0bc2b105256bd3d2`, the replay's `thresholds_sha256` in `Retraining-Controller/replay/summary.json`. Another value means the decision was made with other thresholds: find the commit that changed the file.

**When a decision says retrain,** the dispatch rule above decides whether `model.yml` runs, and Slack posts "Retraining triggered". What to look at, by reason:
- `f1_decay`: `windows.30d` in `monitoring/<date>.json` ([F1 decay](#f1-decay)).
- `drift_persistent`: the drifted columns in `monitoring/drift/<date>.html` ([Drift above its threshold](#drift-above-its-threshold)). The model can still be fine: the promotion gate keeps the champion if the retrain does not beat it.
- `fairness_gap`: `fairness` in `monitoring/<date>.json`, the recall of each poverty group and its positives.

Until the model workflow's go-live, the dispatched retrain is refused and still opens the cooldown (above). Do not force a second retrain to make up for it: wait for go-live, then force one with a reason if it is still needed.

**To change a threshold,** open a reviewed PR that edits `Retraining-Controller/config/thresholds.yaml` and commits a new replay run with it ([The replay](../../Retraining-Controller/README.md#the-replay)). Any byte changed, a comment included, changes `thresholds_sha256`. The alert policies hold copies: `drift_share_alert_threshold` (`alerts.drift_share`), `f1_decay_alert_threshold` (the champion's `validation.f1` minus `f1_decay.margin`) and `f1_decay_min_positives` (`f1_decay.min_positives`). A change to any of those, or a promotion that changes the champion's validation F1, also needs [Apply the alerting](#apply-the-alerting). Which values to use is the owner's decision, never a guess (`CLAUDE.md`, "Open").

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

### Grade on a laptop

The "Grade" step on a read-only copy of the real bucket, in the image with no network. It needs read access to the data bucket and copies about 5 MB (2026-12-06): the manifests, the forecasts and the four DVC files `monitoring.inputs` lists. Drift also needs the served model from project 2, so it runs only in the workflow. In zsh, `path` is the shell's `PATH`, so the loop reads into `file`:

```bash
docker build -f Monitoring/Dockerfile --target runtime -t brt-monitor:local .
B=$(mktemp -d); O=$(mktemp -d); mkdir -p "$B/manifests" "$B/forecasts"
gcloud storage cp 'gs://boston-resilience-twin-data/manifests/*.json' "$B/manifests/" && gcloud storage cp 'gs://boston-resilience-twin-data/forecasts/*.parquet' "$B/forecasts/"
docker run --rm --network none --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$B:/data:ro" -v "$O:/out" brt-monitor:local python -m monitoring.inputs --bucket /data --out /out/inputs.json
jq -r '.files[] | [.uri, .path] | @tsv' "$O/inputs.json" | while IFS=$'\t' read -r uri file; do mkdir -p "$B/$(dirname "$file")"; gcloud storage cp "$uri" "$B/$file"; done
docker run --rm --network none --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$B:/data:ro" -v "$O:/out" brt-monitor:local python -m monitoring.grade --bucket /data --today <date> --out /out
```

On 2026-12-06 the inputs step printed `inputs: 4 files, model version 1 (newest forecast 2026-12-06)`, and the grade printed `grade: 0 rows graded, labels final to 2026-12-02; 7d 2026-11-26 to 2026-12-02: 0 positives, 30d: 0 positives`, the same windows as that evening's `monitoring/2026-12-06.json`. `$O/grade.json` and `$O/graded/` hold what the step would upload. `--today` is the Boston date of the run to reproduce. The labels come from the copy's `manifests/latest.json`, so the result matches the run of the evening that manifest is from.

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

## Alert policies and dashboard (#171)

`Deployment/terraform/monitoring.tf` (ADR-008) puts these in project 1:
- the metric descriptors of `docs/contracts/metric-names.md`, read from its descriptors file;
- project 2 in project 1's metrics scope, so Cloud Run's metrics show beside the custom ones;
- the email and Slack notification channels;
- five alert policies;
- the dashboard `brt: model health, drift and serving (#171)`, laid out in `Deployment/terraform/dashboard.json.tftpl`.

Every policy notifies when it opens and when it closes. Its documentation field names the likely cause and the first thing to check, and links its section below. `Monitoring/tests/test_alerting.py` holds that shape.

The dashboard shows:
- the rolling F1, and precision and recall with their final positives, for both windows;
- the poverty groups' recall gap beside their false-positive-rate gap, and each group's false-positive rate;
- the drift share, the retrain decisions by source and the forecast freshness, each with its alert line;
- the deploys: project 2's Cloud Run admin activity, and requests by revision. The admin activity panel reads project 2's audit log, so it is empty for anyone without log access in project 2; the requests by revision tile shows each deploy to everyone;
- Cloud Run's requests, latency and 5xx rate.

### Apply the alerting

Prit applies, with the project 1 steps ([Apply](project-1-terraform.md#apply)). Alerting is not charged before September 1, 2027 (ADR-008; Google's pricing page, checked 2026-12-06), so the alerting costs nothing in the term; from then it is $0.35 a month per condition (8 here) plus $0.50 per million points returned. Before the plan:

1. **Thresholds.** Copy `drift_share_alert_threshold` (`alerts.drift_share`), `f1_decay_alert_threshold` (the champion's `validation.f1` minus `f1_decay.margin`) and `f1_decay_min_positives` (`f1_decay.min_positives`) from #170's `Retraining-Controller/config/thresholds.yaml` into `terraform.tfvars`. `cloud_run_error_rate_alert_threshold` and `cloud_run_min_requests` are not in that file: Prit, who owns serving, sets them (#218). None has a default, and the example's placeholders fail validation, so the plan stops until all are set. A changed threshold is a new apply.
2. **Email.** List the recipients in `alert_emails`.
3. **Slack, in two applies.** Cloud Monitoring cannot post through the incoming webhook `slack-alert-webhook`. It posts with a Slack app token kept in the `slack-monitoring-token` secret.
   - Leave `slack_channel_name = null` for the first apply, which creates the empty slot.
   - Create the token. Google's own Slack app, which the console connects through a sign-in, gives no token Terraform can use. The token comes from the team's own app instead: the one behind the incoming webhook ([Pipeline alerts (Slack)](local-stack.md#pipeline-alerts-slack)). Its owner, at <https://api.slack.com/apps>:
     - under OAuth & Permissions, adds the bot token scope `chat:write`;
     - reinstalls the app to the workspace when Slack asks (the change of scope needs it);
     - copies the Bot User OAuth Token (it starts `xoxb-`);
     - in the alert channel, runs `/invite @<app name>`: the webhook posts without the app being a member, the token does not;
     - sends one pipeline test alert to check the webhook still posts.
   - A named secret writer adds that token as a version of `slack-monitoring-token` ([Adding a secret value](project-1-terraform.md#adding-a-secret-value)). Paste it at the prompt; never put it in a file, a message or a commit.
   - Set `slack_channel_name` (for example `"#brt-alerts"`) and `slack_team_name` (the workspace's name, as Slack shows it at the top left) in `terraform.tfvars`. Without `team` the channel is created but delivers nothing (hashicorp/terraform-provider-google#11346), so the plan refuses a channel without it.
   - Apply again with the token in the environment. The channel takes it through a write-only argument, so neither the plan file nor the state holds it (ADR-015), and the token never goes in `terraform.tfvars`. From then on every plan and apply needs it, and the plan stops with a message if it is missing. Before each one:

     ```bash
     export TF_VAR_slack_auth_token="$(gcloud secrets versions access latest --secret=slack-monitoring-token --project=boston-resilience-twin)"
     ```

     Run the plan and the apply ([Apply](project-1-terraform.md#apply)), then:

     ```bash
     unset TF_VAR_slack_auth_token
     ```
   - Rotation: the app's owner makes a new token and a secret writer adds it as a new version. The applier then raises `slack_auth_token_version` by one in `terraform.tfvars` and applies with the export above; Terraform sends a write-only value only when its version changes.
   - Teardown: destroying the channel and the secret leaves the token valid in Slack. Revoke it in the Slack app.
   - Check delivery: in project 1's Cloud Monitoring, Alerting, Edit notification channels, the Slack channel's Send test notification. The message arrives in the channel.
4. **Metrics scope.** Linking project 2 needs `monitoring.metricsScopes.link` in both projects for the person who applies. Prit holds it in project 1. In project 2 it comes from `roles/monitoring.metricsScopesAdmin` for the project admins (`Deployment/terraform-project2/iam.tf`, #222); `roles/editor` does not have it. Order: #222 merges, Kirtan applies project 2, then Prit applies project 1. The scope sees project 2 only some time after the link returns, so the apply that creates the link waits 2 minutes (`time_sleep.metrics_scope_link`) before it creates the Cloud Run policy; later applies do not wait.
5. **Descriptors.** If a monitor run wrote the metrics before this apply, the descriptors already exist. If the apply then fails on one, bring it into the state instead of deleting it, because deleting a descriptor deletes its points: `terraform import 'google_monitoring_metric_descriptor.brt["<name>"]' projects/boston-resilience-twin/metricDescriptors/custom.googleapis.com/brt/<name>`. A descriptor the monitor created has a blank unit, where the contract says `1` or `h`, so after the imports run the plan again and stop if any descriptor says "must be replaced": a replace deletes its points.

After the apply, open the dashboard in project 1's Cloud Monitoring and take a dated screenshot for the PR.

### Read the alerting

Anyone with `roles/viewer` in project 1 can read the dashboard, the policies, the channels and the incidents. In the console: project 1's Cloud Monitoring, Dashboards, then Alerting. The `gcloud monitoring` commands also need `serviceusage.services.use`, which `roles/viewer` lacks, so from the command line read the API with your gcloud login instead:

```bash
T=$(gcloud auth print-access-token); P=https://monitoring.googleapis.com
curl -sS -H "Authorization: Bearer $T" "$P/v1/projects/boston-resilience-twin/dashboards" | jq -r '.dashboards[] | "\(.displayName)  \(.name)"'
curl -sS -H "Authorization: Bearer $T" "$P/v3/projects/boston-resilience-twin/alertPolicies" | jq -r '.alertPolicies[] | "\(.displayName) | enabled \(.enabled) | \(.conditions | length) conditions | \(.combiner)"'
curl -sS -H "Authorization: Bearer $T" "$P/v3/projects/boston-resilience-twin/notificationChannels" | jq -r '.notificationChannels[] | "\(.displayName) | \(.type) | enabled \(.enabled)"'
curl -sS -H "Authorization: Bearer $T" "$P/v3/projects/boston-resilience-twin/alerts" | jq -r '.alerts[] | select(.policy.displayName | startswith("brt: ")) | "\(.state) \(.openTime) \(.closeTime // "-") \(.policy.displayName)"' | sort -k2
unset T
```

Run on 2026-12-06 after #233 merged:
- **Dashboards:** one, `brt: model health, drift and serving (#171)`.
- **Policies:** five, each enabled. `brt: Cloud Run error rate` has two conditions joined with `AND_WITH_MATCHING_RESOURCE`, `brt: F1 decay` two with `AND`, `brt: monitor stopped` two with `OR`, and the other two one each.
- **Channels:** two, one `slack` and one `email`, both enabled. The channel names hide the addresses; a channel's `labels` hold them, so do not paste the raw response anywhere.
- **Incidents:** each `CLOSED`, the ones fired on 2026-12-06 ([Fire and resolve each alert once](#fire-and-resolve-each-alert-once)). `brt: Cloud Run error rate` and `brt: F1 decay` list two each, with the same times: one per condition, since both must hold. An open incident shows `OPEN` and `-` for its close time.

The access token lasts about an hour and is never printed. `unset T` drops it from the shell.

### Fire and resolve each alert once

The evidence for #171 is one open and one close notification per policy, in Slack and email. Each policy on a custom metric is fired with one point written to its real series, then resolved with a normal point. Points cannot be deleted, so the two points stay on the dashboard at that time.

- Pick a time well before the 20:30 run: a series takes its points in time order, and the monitor's own point comes later.
- Record the time and the values in the PR.
- Write the point as `ci-writer` does, with the body `monitoring.metrics` builds (ADR-045 decision 7), on the `global` resource of project 1.

| Policy | Fire with | Resolve with |
|---|---|---|
| no forecast for tomorrow | `forecast_freshness_hours` 30 | the last real value |
| drift above its threshold | `drift_share` just above the threshold | the last real value |
| F1 decay | `f1` with `window` `30d` just below the threshold | the last real value |
| Cloud Run error rate | 5xx responses from one service for 5 minutes (below) | the responses stop; the next 5-minute window has none |
| monitor stopped | fires on its own about 25 hours after the last run's points; not fired by hand | the next run's points |

The Cloud Run policy needs real 5xx responses, from a revision that takes no traffic. Removing its tag does not undo it: `Serving/scripts/deploy.py` builds every deploy from the service's current container with only the image changed, so an environment variable left on `brt-web`'s template would reach production at the next deploy, and the smoke test (`brt-web /health` only) would promote it. So the test runs in one sitting, before any deploy, with no merge touching `Serving/` or `Frontend/` until it ends:

1. Prit (project 2 run rights) creates a `brt-web` revision with no traffic, tagged `fault` (not `candidate`, which `deploy.py` owns), with `FORECASTS_ROOT` pointing at a bucket that exists but `brt-serving` cannot read. `/forecasts/{date}` then answers 502.
2. The tester sends requests to the `fault` tag URL's `/forecasts/<date>` for at least 5 minutes, well over `cloud_run_min_requests`, until the alert opens. The policy counts every revision in project 2, grouped by service. Then the requests stop, and the next 5-minute window closes it.
3. Straight after, Prit puts `FORECASTS_ROOT` back with `--no-traffic`, removes the `fault` tag, and checks that `brt-web`'s template matches the serving revision.

**Fired on 2026-12-06** (#229's comments and the Cloud Run console incident). Prit wrote the points from his account. Each opened and closed in email and `#resilience-twin`. The real values came from the 09:01 UTC monitor run. Times are UTC:

| Policy | Fire | Opened | Resolve | Closed |
|---|---|---|---|---|
| no forecast for tomorrow | `forecast_freshness_hours` 30 at 20:32:48 | 20:36 | 9.55 (real) at 20:38:45 | 20:41 |
| drift above its threshold | `drift_share` 0.36 at 20:42:38 | 20:46 | 0.1935 (real) at 20:47:15 | 20:49 |
| F1 decay | `positives` (`30d`) 20 at 20:51:28, then `f1` (`30d`) 0.24 at 20:51:29 | 20:55 | `positives` (`30d`) 0 (real) at 20:57:10 | 21:00 |
| Cloud Run error rate | 41 requests to the `fault` tag, all 502, 19:52:35 to 19:59:25 | 19:57:32 | the requests stopped | 20:08:43 |

All seven written points stay on the dashboard, since Cloud Monitoring cannot delete a point, at the times above: the four fire writes (`forecast_freshness_hours` 30, `drift_share` 0.36, `positives` (`30d`) 20 and `f1` (`30d`) 0.24) and the three resolve writes (`forecast_freshness_hours` 9.55 at 20:38:45, `drift_share` 0.1935 at 20:47:15 and `positives` (`30d`) 0 at 20:57:10). The 9.55 is the 09:01 UTC run's value, so the 20:38:45 point shows the forecast as 9.55 hours old when it was about 21 hours old at that time. Until the monitor writes a real 30-day F1, the only `f1` (`30d`) point is the synthetic 0.24 at 20:51:29 UTC. Do not read it as decay. It cannot fire the policy again: the AND needs 30-day positives of at least 20, the real value was 0 at the 09:01 UTC run on 2026-12-06, and the point leaves the 25-hour window at about 21:51 UTC on 2026-12-07.

### No forecast for tomorrow

Fires when the newest forecast file is more than 24 hours old at the 20:30 monitor run. A missed evening reads about 26.5 hours, a normal one about 2.5. The bound comes from the schedule, not from #170. It is Cloud Monitoring's copy of the VM's 20:00 `forecast_check`, and it still fires when the VM is down.

- Likely cause: the evening run failed or did not run (the VM is stopped, Airflow is down, or a step failed).
- First check: is `forecasts/<tomorrow>.parquet` in the bucket, and tonight's `daily_pipeline` run on the VM ([The evening run](airflow-vm.md#the-evening-run-162-adr-041)). A missed evening can be rerun only before midnight Boston.
- No point (the monitor did not run) keeps the incident as it is; "Monitor stopped" covers that.

### Monitor stopped

Fires when `positives` (30-day window) or `forecast_freshness_hours` has no point for about 25 hours: an absence of 23 hours over a 2-hour window. Cloud Monitoring caps that sum, the horizon, at 25 hours. The next run's points are due 24 hours after the last, so a run that GitHub starts up to about an hour late does not fire it.

- Likely cause: `monitor.yml` was not scheduled or was disabled, or it failed before its metric step. With freshness arriving and `positives` absent, grading or drift failed ([Read a run](#read-a-run)).
- First check: `gh run list --workflow monitor.yml --limit 5` and the Slack message `Monitor workflow failed at: <step>`.

### Cloud Run error rate

Fires when more than the threshold share of one project 2 service's responses over 5 minutes are 5xx, and that service had `cloud_run_min_requests` or more requests in the window. Both conditions must hold for the same service (`AND_WITH_MATCHING_RESOURCE`), so one stray 5xx, or a failed request on a quiet service while another is busy, does not fire it. The services are `brt-model`, `brt-web` and `brt-agent`. No request means no error.

- Likely cause: a revision that fails its model checks or its first requests, or a service that cannot read the data bucket.
- First check: the service's logs in the incident's window and which revision has the traffic. Roll back by moving the traffic ([Roll back](serving.md#roll-back)).

### Drift above its threshold

Fires when tonight's `drift_share` is above #170's threshold. One day over is a warning; #170's rule retrains only when drift lasts several days. A null share (no point) closes the incident.

- Likely cause: unusual weather or a storm, or a change in the 311 request mix (`docs/data/change-points.csv`).
- First check: which columns drifted, in `monitoring/drift/<date>.html` and the `drift` block of `monitoring/<date>.json`.

### F1 decay

Fires when the 30-day F1 is below #170's threshold, the champion's validation F1 minus its margin. It also needs `f1_decay_min_positives` (#170's `f1_decay.min_positives`) or more final positives in the window, a second condition joined with AND: #170's rule counts no sparser window, and in its replay the off-season windows (5 to 19 positives, F1 mostly 0) were below the floor on most days. Below 5 positives F1 is null and writes no point. Either way the incident closes. After a promotion the champion's validation F1 changes, so the threshold is updated from #170's file and applied again.

- Likely cause: the model has decayed, or a few late labels moved a window with few positives.
- First check: `windows.30d` in `monitoring/<date>.json` (precision, recall, positives) and whether the decision says `f1_decay`.
