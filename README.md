# Boston Resilience Twin

Forecasting where Boston's 311 service demand will rise next, and checking that the forecast works fairly across neighborhoods.

IE7374 MLOps, Northeastern University, Fall 2026.

## What it does

- Forecasts each evening which Boston neighborhoods will see a surge in storm-related 311 requests the next day.
- Grades every forecast against the next day's 311 reports, tracks fairness across neighborhoods, detects drift, and retrains automatically.
- Retrains on a rule calibrated on a replay of 18 months of history: a drop in 30-day F1, drift that lasts, or a recall gap between poverty groups ([ADR-047](docs/decisions/ADR-047-retraining-rule.md)). A retrained model replaces the served one only if it passes the gates, and every deploy is tested before it takes traffic.

**Data Pipeline submission:** [Data-Pipeline/README.md](Data-Pipeline/README.md) has the full pipeline documentation: setup, getting the data, running each step and the DAG, a one-year small run, code structure, DVC, and where each evaluation criterion is met.

**Model Development submission:** [Model-Development/README.md](Model-Development/README.md) has the model and its results, how to train, evaluate and check bias without our cloud, MLflow screenshots, the comparison, bias and SHAP plots, the CI runs, and [where each item of the assignment is met](Model-Development/README.md#assignment-criteria).

**Deployment submission:** the section below. It says what runs where, how to replicate it, how it is monitored and retrained, the known limitations, and [where each item of the guidelines is met](#deployment-criteria).

## Deployment

### What is deployed and where

Everything runs on Google Cloud, in two projects (ADR-009): project 1 (`boston-resilience-twin`) holds the Airflow VM, the data bucket and Cloud Monitoring; project 2 (`boston-resilience-twin-p2`) holds Cloud Run, Artifact Registry and the Vertex AI Model Registry.

| What | Where | Who can reach it |
|---|---|---|
| The model service `brt-model`: `POST /predict` | Cloud Run, project 2: `https://brt-model-fd5hb7c3ia-ue.a.run.app` | Private: only the Airflow VM's service account and project 2 admins, with an identity token. Anyone else gets 403 |
| The web service `brt-web`: `GET /forecasts/{date}`, `GET /briefs/{date}`, `GET /history` and the map page at `/` | Cloud Run, project 2: `https://brt-web-fd5hb7c3ia-ue.a.run.app` | Public. The [map page](https://brt-web-fd5hb7c3ia-ue.a.run.app/), Crestlo, opens on a home page that says what it is, then shows each neighborhood's chance of a surge tomorrow (today's until the evening run publishes), with tabs for the evening's brief, the history since 2016, the model's health from the briefs, and a research experiment ([Frontend/README.md](Frontend/README.md), #172, #239). Try [`/forecasts/2026-12-05`](https://brt-web-fd5hb7c3ia-ue.a.run.app/forecasts/2026-12-05), the first live evening's forecast |
| The agent service `brt-agent`: `POST /brief`, the evening's brief | Cloud Run, project 2: `https://brt-agent-fd5hb7c3ia-ue.a.run.app` | Private: only the Airflow VM's service account calls it, plus project 2 admins and `ci-writer`'s deploy smoke test. Anyone else gets 403 ([Agents/README.md](Agents/README.md), [ADR-044](docs/decisions/ADR-044-response-agent-brief.md)) |
| The model | Vertex AI Model Registry, project 2: model `surge-forecast`, the `production` alias, files in `gs://boston-resilience-twin-p2-models` | Project 2 roles |
| The serving and agent images | Artifact Registry `brt-images`, project 2: `brt-serving@sha256:<digest>` and `brt-agent@sha256:<digest>`, one per deploy | Project 2 roles |
| The evening run (18:05 Boston) | `daily_pipeline` in Airflow on `airflow-vm`, project 1 | Project 1 roles (an IAP tunnel) |
| Forecasts, data manifests, monitoring outputs, retrain decisions | `gs://boston-resilience-twin-data`, project 1: `forecasts/`, `manifests/`, `monitoring/` | Project 1 roles; `brt-web` reads `forecasts/` |
| The dashboard and alert policies | Cloud Monitoring, project 1: the dashboard "brt: model health, drift and serving (#171)" and five alert policies to Slack and email, from #218, #224 and #229, last applied from `main` at `a89d066` on 2026-12-06 ([Monitoring/README.md](Monitoring/README.md), [runbook](docs/runbook/monitoring.md#alert-policies-and-dashboard-171)) | Project 1 roles |
| CI/CD | GitHub Actions: `ci.yml`, `model.yml`, `deploy.yml`, `monitor.yml`, `agent-deploy.yml` | The Actions tab |

### How it fits together

1. **Each evening at 18:05 Boston**, `daily_pipeline` on the VM builds tomorrow's inputs, writes the data manifest (`manifests/<as_of>.json`), sends tomorrow's 24 rows to `brt-model`'s `/predict` and writes `forecasts/<date>.parquet`, which `brt-web` serves. Slack gets one summary. Then `evening_brief` asks `brt-agent` for the brief: Gemini writes the words, code puts in every number with its source, and a deterministic critic must pass it before it is stored as `forecasts/<date>.brief.json` and posted to Slack as "Daily brief". The VM caps Gemini at ten calls an evening ([ADR-044](docs/decisions/ADR-044-response-agent-brief.md); in the evening run since 2026-12-06, #227). Beside the scoring, `write_history` counts that evening's final labels into `forecasts/history.json`, the history behind the map page's History tab (#239). At 20:00 `forecast_check` alerts if the file is missing ([ADR-041](docs/decisions/ADR-041-evening-run.md)).
2. **At 20:30**, `monitor.yml` grades every stored forecast against final labels (7- and 30-day F1, precision, recall), computes the recall gap between poverty groups, checks drift with Evidently against the same calendar days of each year from 2024 on, writes `monitoring/<date>.json` and the Cloud Monitoring points, and decides whether to retrain ([ADR-045](docs/decisions/ADR-045-live-grading-and-drift.md), [ADR-047](docs/decisions/ADR-047-retraining-rule.md)).
3. **A retrain decision dispatches `model.yml`** with the evening's manifest. It trains on the files the manifest names (checked by md5, [ADR-046](docs/decisions/ADR-046-live-data-versions.md)) with the rolling split ([ADR-043](docs/decisions/ADR-043-rolling-split-for-retrains.md)), runs the gates, pushes a version to the registry and promotes it only if it beats the champion. Slack says "Retraining triggered", and then what the gates decided. Until go-live sets `DATA_SOURCE: manifest` in `model.yml`, main refuses such a dispatch (Known limitations, item 9).
4. **A new champion dispatches `deploy.yml`**, which builds the image from the registry's `production` model, deploys it with no traffic, smoke-tests it, and moves traffic only on a pass; a failure puts `production` back ([ADR-042](docs/decisions/ADR-042-rollout-safety.md)). A push to `main` that changes `Serving/` or `Frontend/` deploys the same way. Slack says which.

### Replicate it

There are three ways in, from no cloud at all to a project of your own.

**What to install.** Git, Docker (Docker Desktop, or Docker Engine 25+ with the Compose plugin: [install on Ubuntu](https://docs.docker.com/engine/install/ubuntu/)) and Python 3.12 with its `venv` module (on Ubuntu 24.04: `sudo apt install git python3 python3-venv`). The steps that use our projects also need the [Google Cloud CLI](https://cloud.google.com/sdk/docs/install) and the [GitHub CLI](https://cli.github.com), each logged in once on the machine: `gcloud auth application-default login` and `gh auth login`. In a terminal with no browser, such as a container or an SSH session, give the first `--no-launch-browser`: it prints a link to open in a browser elsewhere and asks for the code that page shows.

**Without any cloud (Docker only).** Train a model locally, build the serving image around it and call `/predict` on your machine: [Serving/README.md, "Run it locally without our cloud"](Serving/README.md#run-it-locally-without-our-cloud). It needs Docker and the two data files the Data Pipeline builds ([Model-Development/README.md, "Run it without our cloud"](Model-Development/README.md#run-it-without-our-cloud)). A team member can fetch the two files instead, with DVC alone in a venv:

```bash
python3 -m venv .venv && .venv/bin/pip install -r Model-Development/requirements-pull.txt   # DVC, dvc-gs and gcsfs
gcloud auth application-default login
.venv/bin/dvc pull Data-Pipeline/data/processed/labels.parquet Data-Pipeline/data/processed/features.parquet
```

**With our projects.** Dispatching the deploy needs only write access to this repository; the two calls to `brt-model` need the project 2 roles of ADR-036 and a `gcloud auth login` (anyone else gets 403):

```bash
gh workflow run deploy.yml --ref main                       # deploy the production model: no traffic, smoke test, then traffic
gh run list --workflow deploy.yml --limit 1                 # its outcome; the job summary names the version and revisions
curl -s https://brt-web-fd5hb7c3ia-ue.a.run.app/health      # {"status":"ok"}
curl -s -H "Authorization: Bearer $(gcloud auth print-identity-token)" https://brt-model-fd5hb7c3ia-ue.a.run.app/health
curl -s -X POST -H "Authorization: Bearer $(gcloud auth print-identity-token)" -H 'Content-Type: application/json' \
  --data @docs/contracts/fixtures/predict/request.json https://brt-model-fd5hb7c3ia-ue.a.run.app/predict
```

The deploy's smoke test makes the same `/predict` call on the new `brt-model` revision before it takes traffic; its result is `smoke.json` in the run's `rollout` artifact. The deploy script can also be run by hand: [docs/runbook/serving.md, "Deploy"](docs/runbook/serving.md#deploy). What each check and each refusal means is in the same runbook.

**Tested from a fresh clone (#178).** On 2026-12-06, in a new Ubuntu 24.04 container with its own Docker Engine and nothing else installed, on a laptop (24 CPUs, 16 GB for Docker), the first two ways ran with the steps written here. That run found the install line, the venv and the DVC block missing, and they were added after it. Wall-clock times:

| Step | Time |
|---|---|
| Install Git, Docker Engine with the Compose plugin, Python 3.12 | 1 min 9 s |
| `git clone` (`main` at `1a530f1`) | 2 s |
| Install the Google Cloud CLI and the GitHub CLI | 2 min 11 s |
| Log in to both, by hand | not timed |
| DVC in a venv from `requirements-pull.txt` | 35 s |
| `dvc pull` of the two files | 5 s |
| Build the training image | 2 min 17 s |
| Train LightGBM: validation F1 0.3435, test F1 0.4534, as the locked selection | 17 s |
| `local_model.py`, then build and start the `serve` profile | 66 s |
| `/health`, `/predict` (`predict/v1`, 24 predictions in the request's order), both forecast routes, the map page at `?date=2026-11-26` | seconds |
| `gh workflow run deploy.yml --ref main`: run [47727324043](https://github.com/PritKalariya/boston-resilience-twin/actions/runs/47727324043), version 1 | 2 min 55 s |
| `brt-web` `/health` (`{"status":"ok"}`), the live map page | seconds |

The run's smoke test passed: `/predict` gave the fixture's 24 probabilities within 1e-9 of the training image's scores, with a warm p95 of 143.58 ms against the 1000 ms limit. A forced retrain was not run: until go-live, main refuses it (Known limitations, item 9).

**In your own Google Cloud project.** Our projects' names are in a few committed settings, so a fresh project takes these steps:

1. Create the project, link billing, and create the Terraform state bucket (ADR-030, "Bootstrap").
2. Copy `Deployment/terraform-project2/terraform.tfvars.example` to `terraform.tfvars` with your project id, billing account, admins and GitHub repository ids. `data_bucket_name` and `airflow_vm_sa_email` default to our project 1: set them to a bucket and a service account of yours. Point the backend in `Deployment/terraform-project2/versions.tf` at your state bucket.
3. Put your project, model bucket and image repository in `Model-Development/registry/registry.csv` (`project`, `model_bucket`, `serving_image`).
4. `terraform init` and `terraform apply` in `Deployment/terraform-project2` ([docs/runbook/project-2-terraform.md, "Apply (human only)"](docs/runbook/project-2-terraform.md#apply-human-only)): Cloud Run, Artifact Registry, the model bucket, the CI identity and its roles.
5. Train and push a version, and promote it: [Model-Development/README.md, "Model registry: push, champion and rollback (M8)"](Model-Development/README.md#model-registry-push-champion-and-rollback-m8).
6. Deploy with `Serving/scripts/deploy.py` and verify with the `/health` and `/predict` calls above, against your services' URLs.
7. To run the workflows from your fork, replace the Workload Identity provider and service account in `.github/workflows/model.yml`, `deploy.yml` and `monitor.yml` with your Terraform outputs ([docs/runbook/project-2-terraform.md, "Read the outputs"](docs/runbook/project-2-terraform.md#read-the-outputs)).

### Serving commands

From the repo root. The rest are in [Serving/README.md](Serving/README.md) and [docs/runbook/serving.md](docs/runbook/serving.md).

| Task | Command |
|---|---|
| Tests, as CI runs them | `docker build --target test -f Serving/Dockerfile -t serving:test .` then `docker run --rm --network none serving:test python -m pytest tests --cov=serving --cov=/app/scripts --cov-fail-under=70` |
| Serve a local model on port 8081 | `SERVE_MODEL_DIR="$HOME/brt-serve-model" docker compose --profile serve up -d --build --wait serving` |
| Stop it | `docker compose --profile serve down serving` |
| Fetch and check the production model, deploy nothing | `python Serving/scripts/deploy.py --dry-run --keep ~/brt-prod-model` (project 2 read access) |
| Deploy from `main` | `gh workflow run deploy.yml --ref main` |
| Roll back | [docs/runbook/serving.md, "Roll back"](docs/runbook/serving.md#roll-back) |

### Monitoring and retraining

- **Model decay.** `Monitoring/src/monitoring/grade.py` grades every forecast once its labels are final (48 hours): F1, precision and recall over 7 and 30 days, and per poverty group the recall and false-positive rate (Fairlearn).
- **Data shift.** `Monitoring/src/monitoring/drift.py`: Evidently compares the last 14 days of model inputs, and the predicted probability, with the same calendar days of each year from 2024 on. The HTML report goes to `monitoring/drift/<date>.html`.
- **Where to see it.** The metrics are custom metrics in Cloud Monitoring, project 1 ([metric-names.md](docs/contracts/metric-names.md)), on the dashboard and alert policies of #171. The dashboard keeps the synthetic points written to fire the alerts on 2026-12-06, including the only 30-day F1 point so far, 0.24, which is not a decay ([runbook, "Fire and resolve each alert once"](docs/runbook/monitoring.md#fire-and-resolve-each-alert-once)).
- **The trigger.** `Retraining-Controller/src/retraining/rule.py`, with the thresholds in [`Retraining-Controller/config/thresholds.yaml`](Retraining-Controller/config/thresholds.yaml), calibrated on [the replay](Retraining-Controller/README.md#the-replay). `monitor.yml` dispatches `model.yml` at most once a decision, never while one runs, and not inside a 14-day cooldown.
- **Notifications.** Slack: the evening summary, a missing forecast, every failed task or workflow, "Retraining triggered", the gates' decision, and each rollout's outcome. Cloud Monitoring's five alert policies post to Slack `#resilience-twin` and email when they open and close (a missing forecast, a stopped monitor, drift, F1 decay, Cloud Run 5xx). Four were fired and resolved on 2026-12-06 ([runbook, "Fire and resolve each alert once"](docs/runbook/monitoring.md#fire-and-resolve-each-alert-once)); monitor stopped opens on its own after about 25 hours without points.

Live evidence: deploy runs [47201639272](https://github.com/PritKalariya/boston-resilience-twin/actions/runs/47201639272) (dispatched, 2026-12-03), [47406300889](https://github.com/PritKalariya/boston-resilience-twin/actions/runs/47406300889) (started by a push to `main`, 2026-12-04) and [47691303406](https://github.com/PritKalariya/boston-resilience-twin/actions/runs/47691303406) (the map page's merge, PR #210, 2026-12-06); agent deploy run [47692920582](https://github.com/PritKalariya/boston-resilience-twin/actions/runs/47692920582) (2026-12-06, PR #226: revision `brt-agent-00002-bs6`, `/health` with the critic, and a dry run of the brief for 2026-12-06 after one Gemini call); monitor runs [47503589007](https://github.com/PritKalariya/boston-resilience-twin/actions/runs/47503589007) (2026-12-05: graded, drift, metrics written to project 1) and [47630738613](https://github.com/PritKalariya/boston-resilience-twin/actions/runs/47630738613) (2026-12-06); `model.yml` runs [47469460264](https://github.com/PritKalariya/boston-resilience-twin/actions/runs/47469460264), trained on `manifests/2026-12-04.json`, and [47629568503](https://github.com/PritKalariya/boston-resilience-twin/actions/runs/47629568503) (2026-12-06, a branch run), trained on `manifests/2026-12-05.json`.

**Screenshots.**

The Cloud Monitoring dashboard after #171's apply, 2026-12-06 about 01:40 Boston, last 7 days. The serving tiles, the deploys log, drift share and forecast freshness show live data; the F1, precision and recall, fairness and retrain tiles were empty because their metrics had not been written yet (their descriptors came with that apply):

![Cloud Monitoring dashboard, 2026-12-06](https://github.com/user-attachments/assets/b6197f0d-8ea8-4036-ba63-dadac0b4b07f)

The drift alert in Slack `#resilience-twin`, fired by a synthetic `drift_share` of 0.36 on 2026-12-06: opened at 20:46 UTC and closed at 20:49 UTC after the real 0.1935 was written back ([#229](https://github.com/PritKalariya/boston-resilience-twin/pull/229#issuecomment-7464863310) has every alert's open and close, in Slack and email):

![Drift alert opened in Slack, 2026-12-06 20:46 UTC](https://github.com/user-attachments/assets/19575874-af48-407e-9b5c-49bf5534cf51)

![Drift alert closed in Slack, 2026-12-06 20:49 UTC](https://github.com/user-attachments/assets/772ed43e-bb7d-42d2-854a-4fe3c0387a86)

No retrain had been dispatched by 2026-12-06, so Slack has no live "Retraining triggered" yet. Without a webhook the notifier prints the message it would send ([runbook, "Slack"](docs/runbook/monitoring.md#slack)); run on 2026-12-06 with a sample plan, it printed:

```
::warning::SLACK_ALERT_WEBHOOK is empty: no Slack message sent. It would have said:
Retraining triggered
Reason: decision 2026-12-03: fairness_gap
Model run: https://github.com/PritKalariya/boston-resilience-twin/actions/runs/1
Forced: no
Manifest: none yet
Monitor run: https://github.com/PritKalariya/boston-resilience-twin/actions/runs/2
```

The rest of `#resilience-twin`, times in Boston ([#220](https://github.com/PritKalariya/boston-resilience-twin/pull/220#issuecomment-7469672522) has the full set):

The evening summary of 2026-12-05 at 18:28 (forecast for 2026-12-06, none flagged), below a `model.yml` gate message:

![Slack evening summary, 2026-12-05 18:28 Boston](https://github.com/user-attachments/assets/71e9ff83-a94a-4e42-a2d5-18fb08773c6f)

The gates' decision of `model.yml` run [47584515239](https://github.com/PritKalariya/boston-resilience-twin/actions/runs/47584515239), 2026-12-05 at 18:53: `keep_champion`, F1 margin 0.2216, worst-group recall gap 0.0435:

![Slack gates message, 2026-12-05 18:53 Boston](https://github.com/user-attachments/assets/8d43a1d8-f88e-48ab-b769-b7be42540c03)

A rollout's outcome, deploy run [47691303406](https://github.com/PritKalariya/boston-resilience-twin/actions/runs/47691303406), 2026-12-06 at 14:27, with the Cloud Run error rate alert opening below it:

![Slack rollout message, 2026-12-06 14:27 Boston](https://github.com/user-attachments/assets/30399790-4464-47f6-a11e-86f08dfe1aa0)

The evening summary and the first "Daily brief", 2026-12-06 at 18:26 (forecast for 2026-12-07, 12 of 24 flagged); the brief passed the critic and is stored as `forecasts/2026-12-07.brief.json`:

![Slack evening summary and Daily brief, 2026-12-06 18:26 Boston](https://github.com/user-attachments/assets/a66e2635-ebec-439e-a6c6-93913fe94f8d)

![Slack Daily brief, model health and link, 2026-12-06 18:26 Boston](https://github.com/user-attachments/assets/61773bf4-aff6-4aee-9e74-258d6f03064a)

### Known limitations

As of 2026-12-06, from the reviews of the Deployment work:

1. Live `snow_ice` counts miss the legacy-only snow categories if the legacy 311 export stops (ADR-005 puts them at about half of last winter's legacy snow requests).
2. The project 2 runbook's "Cost before you apply" and "Tear down (human only)" sections do not cover Cloud Run yet.
3. `deploy.py` derives its image repository from `registry.csv`'s `serving_image` row, whose note still says "the training image until the forecast API image exists".
4. One evening of eleven (2026-11-29) got its GFS day-1 hours from a different run than the archive keeps, over the 0.05 parity tolerance (ADR-039's first "Revisit when"). The fix is decided after Dec 6 if more evenings fail.
5. `sensitivity.py` and `compare_tuned.py` read the `dvc.lock` data version and take no `--manifest`, so a manifest-trained selection makes `sensitivity.py` raise `SensitivityError`.
6. If the registry push step fails after `upload_version`, `registry.json` is never written, so Slack says "Model not pushed" while a version may exist.
7. `registry.py rescore` gives a traceback instead of exit 2 when `files` in its input is a list or a string.
8. The rolling split's 30-day test window can hold no surge day. Run [47469460264](https://github.com/PritKalariya/boston-resilience-twin/actions/runs/47469460264) (2026-12-04, `manifests/2026-12-04.json`) had 720 test rows and no surge, so every test metric was n/a and promotion rested on validation alone (`gates.csv`: `f1_split,validation`, by design). There is no test-window overfit signal until a storm lands in the window.
9. `model.yml` still trains on the git `dvc.lock` (`DATA_SOURCE: dvc_lock`): go-live to `manifest` is one pull request ([ADR-046](docs/decisions/ADR-046-live-data-versions.md); runbook, "Go-live"), made after a branch run on a manifest passes, as run [47629568503](https://github.com/PritKalariya/boston-resilience-twin/actions/runs/47629568503) did on 2026-12-06. Until it merges, main refuses a retrain that `monitor.yml` dispatches with a manifest: the run fails "Pull the training data", and the decision counts as dispatched and opens its 14-day cooldown.

### Deployment criteria

Each item of sections 2, 3, 5, 6, 7 and 8 of the Deployment guidelines, with where it is met. Section 4 (edge deployment) does not apply.

**2. Cloud vs. edge**

| Item | Where |
|---|---|
| Cloud provider and service | Google Cloud. Cloud Run serves the model (`brt-model`) and the forecasts and map (`brt-web`); Vertex AI Model Registry versions the model; Artifact Registry holds the images. Why Cloud Run and not a Vertex AI endpoint: [ADR-037](docs/decisions/ADR-037-deployment-architecture.md), [ADR-038](docs/decisions/ADR-038-serving-on-cloud-run.md) |

**3. Cloud deployment**

| Item | Where |
|---|---|
| 3.1 Deployment service | Cloud Run, two services from one image ([`Serving/`](Serving), [`Deployment/terraform-project2/cloud_run.tf`](Deployment/terraform-project2/cloud_run.tf)); the model versions in Vertex AI Model Registry ([`Model-Development/scripts/registry.py`](Model-Development/scripts/registry.py)) |
| 3.2 Deployment automation: pull the latest model | [`Serving/scripts/deploy.py`](Serving/scripts/deploy.py) resolves the registry's `production` alias, downloads its files and checks every sha256 |
| 3.2 Deploy or update the service | `deploy.py` builds and pushes the image and points both services at its digest; [`deploy.yml`](.github/workflows/deploy.yml) deploys with no traffic, smoke-tests (`rollout.py smoke`, [`Serving/scripts/rollout.py`](Serving/scripts/rollout.py)) and moves traffic on a pass; infrastructure by Terraform ([`Deployment/terraform-project2/`](Deployment/terraform-project2)) |
| 3.2 Monitor and log the deployment | The job summary, the `rollout` artifact, one `brt-deploy` entry per run in Cloud Logging, the service's JSON logs, and Slack ([Serving/README.md, "Rollouts"](Serving/README.md#rollouts)) |
| 3.3 Connection to the repository | `deploy.yml` runs on a push to `main` that changes `Serving/` or `Frontend/`, and on a dispatch from `model.yml` after a new champion; GitHub reaches Google Cloud through Workload Identity Federation, no keys ([ADR-030](docs/decisions/ADR-030-project-2-infrastructure.md)) |
| 3.4 Replication: environment, deploy scripts, verification | [Replicate it](#replicate-it) |

**5. Model monitoring and triggering retraining**

| Item | Where |
|---|---|
| 5.1 Monitoring model decay | [`Monitoring/src/monitoring/grade.py`](Monitoring/src/monitoring/grade.py): 7- and 30-day F1, precision, recall; metric points in Cloud Monitoring ([`metrics.py`](Monitoring/src/monitoring/metrics.py)); [`monitor.yml`](.github/workflows/monitor.yml) each evening |
| 5.2 Detecting data shift | [`Monitoring/src/monitoring/drift.py`](Monitoring/src/monitoring/drift.py): Evidently, inputs and predicted probability against the same calendar days of each year from 2024 on ([ADR-045](docs/decisions/ADR-045-live-grading-and-drift.md)) |
| 5.3 Thresholds for retraining | [`Retraining-Controller/config/thresholds.yaml`](Retraining-Controller/config/thresholds.yaml), applied by [`rule.py`](Retraining-Controller/src/retraining/rule.py), calibrated on [the replay](Retraining-Controller/replay) ([ADR-047](docs/decisions/ADR-047-retraining-rule.md)) |
| 5.4 Automated retraining: new data, retrain, validate, deploy if better | `monitor.yml` dispatches [`model.yml`](.github/workflows/model.yml) with the evening's data manifest; it trains on that data ([ADR-046](docs/decisions/ADR-046-live-data-versions.md)), runs the gates and the bias check, promotes only a model that beats the champion, and then dispatches `deploy.yml`; otherwise the champion stays |
| 5.5 Notifications | Slack from every workflow: [`Monitoring/src/monitoring/notify.py`](Monitoring/src/monitoring/notify.py) ("Retraining triggered"), `model.yml`'s gate and push messages, `deploy.yml`'s rollout outcome; Cloud Monitoring's alert policies to Slack and email ([`Deployment/terraform/monitoring.tf`](Deployment/terraform/monitoring.tf)) |

**6. Code submission**

| Item | Where |
|---|---|
| 6.1 Deployment scripts | [`Serving/scripts/deploy.py`](Serving/scripts/deploy.py), [`rollout.py`](Serving/scripts/rollout.py) (smoke test, promote, abort); [`deploy.yml`](.github/workflows/deploy.yml) |
| 6.2 Connection to the repository | [`deploy.yml`](.github/workflows/deploy.yml), [`model.yml`](.github/workflows/model.yml), [`monitor.yml`](.github/workflows/monitor.yml); the CI identity in [`Deployment/terraform-project2/ci_identity.tf`](Deployment/terraform-project2/ci_identity.tf) |
| 6.3 Monitoring and triggering retraining | [`Monitoring/`](Monitoring), [`Retraining-Controller/`](Retraining-Controller) |
| 6.4 Environment configuration | [`docker-compose.yaml`](docker-compose.yaml), each component's `Dockerfile`, Terraform for both projects ([`Deployment/`](Deployment)), [`.env.example`](.env.example) |
| 6.5 Logs and monitoring | Cloud Logging (the services' JSON logs, the `brt-deploy` entries), Cloud Monitoring (the custom metrics and #171's dashboard and alert policies), Slack |

**7. Video**

| Item | Where |
|---|---|
| A fresh environment, setup, deploy, verify, 5 to 10 minutes | [youtube.com/watch?v=3W_vsFY4vrM](https://www.youtube.com/watch?v=3W_vsFY4vrM) |

**8. Evaluation criteria**

| Item | Where |
|---|---|
| 8.1 Correctness and completeness, automated | The chain in [How it fits together](#how-it-fits-together): no step between a retrain decision and a tested deploy needs a person |
| 8.2 Documentation and replication | [Replicate it](#replicate-it), the component READMEs and [docs/runbook/](docs/runbook) |
| 8.3 Edge optimization | Not applicable (cloud) |
| 8.4 CI/CD triggers deployment on new model versions | `model.yml` dispatches `deploy.yml` after a promotion; a push to `main` under `Serving/` or `Frontend/` deploys too |
| 8.5 Logs and monitoring | 6.5 above |
| 8.6 Monitoring and retraining | Section 5 above |
| 8.7 Video | Section 7 above |

## Repository structure

```
boston-resilience-twin/
├── Data-Pipeline/          Airflow DAGs, scripts, tests, DVC
├── Model-Development/      training, tuning, evaluation, bias checks, SHAP
├── Serving/                the model service on Cloud Run: /predict, /forecasts/{date}, /briefs/{date}, /history, the deploy script
├── Monitoring/             grading, fairness, drift (Evidently), metric points, the retrain dispatch
├── Retraining-Controller/  the retraining rule, its thresholds and the replay they came from
├── Agents/                 the daily brief agent and its critic
├── Deployment/             Terraform for project 1 (VM, data bucket) and project 2 (Cloud Run, registry)
├── Frontend/               Crestlo: Home, the forecast map, and the Brief, History, Model health and Research tabs
├── .github/workflows/      CI/CD pipelines
├── docs/                   project spec, contracts, decision records, runbook
├── docker-compose.yaml     shared Airflow stack for every component (ADR-017)
└── .env.example            local dev overrides only
```

## Setup

```bash
git clone https://github.com/PritKalariya/boston-resilience-twin.git
cd boston-resilience-twin
```

### Local Airflow stack

`docker-compose.yaml` runs Airflow 3.3.2 (LocalExecutor) with a Postgres 16 metadata database. The project uses Python 3.12 everywhere (ADR-013).

**Prerequisites**
- Docker Desktop (Windows uses the WSL 2 backend) or Docker Engine 25+ with the Compose plugin. Give Docker at least 4 GB of memory; 8 GB is better.
- Python 3.12 for running scripts and tests outside Docker (see `.python-version`).

**Start**

On Linux (the VM too), first save your user id in `.env` so the files Airflow writes to `Data-Pipeline/logs/` stay owned by you. macOS and Windows skip this step and need no `.env`:

```bash
cp -n .env.example .env
sed -i "s/^AIRFLOW_UID=.*/AIRFLOW_UID=$(id -u)/" .env
```

Then, on every system:

```bash
docker compose up -d --build --wait
```

The first start downloads the base images, builds the Airflow image and sets up the database. With the base image already pulled that took 1m37s on a laptop; allow a few minutes when Docker has to download it too. Later starts take under a minute. `docker compose ps -a` should show four services as `(healthy)` and `airflow-init` as `Exited (0)`.

**The Airflow image.** Every Airflow service runs `brt-airflow:local`, built from `airflow.Dockerfile`: the `apache/airflow:3.3.2-python3.12` base image (ADR-013) plus `Data-Pipeline/requirements.txt`, installed under Airflow's constraints for that image (ADR-022), and the system package `libgomp1`, which LightGBM needs to load (#107). The base image has none of the geo packages, so without it a task that imports geopandas, shapely, pyogrio or pyproj fails.

Rebuild it whenever `Data-Pipeline/requirements.txt` changes, including a change you pulled from `main`:

```bash
docker compose up -d --build --wait
```

DAG and script changes never need a rebuild: those files are bind-mounted, not copied into the image. A rebuild with the requirements unchanged is fully cached and takes about a second.

Open http://localhost:8080 and log in as `airflow` / `airflow`. These defaults are for your own machine only.

**Run the hello DAG.** It is a smoke test that also checks the image runs Python 3.12. New DAGs start paused, so unpause it first:

```bash
docker compose exec airflow-scheduler airflow dags unpause hello
docker compose exec airflow-scheduler airflow dags trigger hello
docker compose exec airflow-scheduler airflow dags list-runs hello
```

The run reaches `success` within a minute. You can also unpause and trigger it from the UI.

**Where things live**
- DAG files: `Data-Pipeline/dags/`. New files are picked up within 30 seconds.
- Task logs: `Data-Pipeline/logs/` (gitignored).
- Pipeline data: `Data-Pipeline/data/` (gitignored). The `daily_pipeline` DAG reads `raw/` and writes `interim/`, or `slices/<start>_<end>/` for a shorter date range. How to run it: the runbook, "Run the data pipeline DAG".

**Stop**

```bash
docker compose down      # stop; keeps the database and run history
docker compose down -v   # stop and delete the database (full reset)
```

The containers restart whenever Docker starts (for example after a reboot) until you run `docker compose down`.

**Optional overrides.** `.env` is for local development only. To change a dev default, such as the port, add the line to `.env` using the names in `.env.example`. Never commit `.env`. In Windows PowerShell 5.1, do not create `.env` with `>` or `Out-File`: they write UTF-16 and every compose command then fails.

**API keys.** Tasks that call NOAA, Census or NWS read `NOAA_CDO_TOKEN`, `CENSUS_API_KEY` and `NWS_USER_AGENT` from `.env`. Without your own keys the stack still runs, and only the tasks that need a missing key fail, naming it. How to get them: `docs/data-access.md`.

The VM gets its secrets from Secret Manager (ADR-015), set up in #20. The runbook (`docs/runbook/`, index in `docs/runbook/README.md`) has the operating steps and fixes for common problems.

**Tests**

```bash
docker compose run --rm --build test       # the full suite with coverage, on Python 3.12 in the Airflow image
pip install ruff==0.17.2 && ruff check .   # lint, as CI runs it
```

The test command needs Docker only, no Python on the host. It builds the Airflow image (`brt-airflow:local`; cached after the first build), prints the Python version and stops unless it is 3.12 (ADR-013), then runs every test in `Data-Pipeline/tests` and `Model-Development/tests`, the DAG tests included, in parallel (one worker per CPU, at most 8), and prints the line coverage of each module in `Data-Pipeline/scripts/` and `Model-Development/scripts/`. It fails when either folder is below 70 percent (`.coveragerc`). `BRT_TEST_SUITES` and `BRT_TEST_WORKERS` narrow a run (docs/runbook.md, "Tests"). The test container gets no `.env`, no keys and no network, and an empty folder hides `Data-Pipeline/data`, so a run on a laptop sees what CI sees. Arguments replace the full suite and go to pytest, for example `docker compose run --rm --build test Data-Pipeline/tests/test_dvc_push.py --no-cov`.

CI (`.github/workflows/ci.yml`) runs the same lint and test command for every pull request and every push to main, plus `terraform fmt -check` and `terraform validate` for both Terraform roots. On a pull request it tests only the component folders the changes reach, and every test after a change to a shared file; main always runs every test (docs/runbook.md, "CI"). Tests may not reach the network: `Data-Pipeline/tests/conftest.py` fails any test that tries, so use fixture files or fakes.

To run the tests on the host instead, use Python 3.12 (ADR-013): the pins come from the Airflow constraints for 3.12, and on other versions the install can fail or build packages from source. Make a venv first, even with a system 3.12 (Ubuntu 24.04's has no `pip`): with a system 3.12, `python3 -m venv .venv && source .venv/bin/activate`; without one, `uv venv --python 3.12 --seed .venv && source .venv/bin/activate` (`.venv/` is gitignored). Then `pip install -r Data-Pipeline/requirements.txt` and `python -m pytest Data-Pipeline/tests`. On macOS, LightGBM also needs the OpenMP runtime: `brew install libomp`. The DAG tests skip there, since Airflow comes only with the image.

### Versioned data (DVC)

DVC is installed by `Data-Pipeline/requirements.txt`, in the venv of the Tests above. For only the two files training reads, `Model-Development/requirements-pull.txt` (DVC, dvc-gs and gcsfs) is enough ([Replicate it](#replicate-it)). The remote is **`gs://boston-resilience-twin-data/dvc`**, a private bucket in project 1 (`.dvc/config`).

The pipeline's stages are in `Data-Pipeline/dvc.yaml` (ADR-024): the same steps the `daily_pipeline` DAG runs, for the full build, from the raw downloads to `processed/labels.parquet` and `processed/features.parquet`. Run DVC from `Data-Pipeline/`.

**Team members** have read and write access. Log in once per machine, then pull and check:

```bash
gcloud auth application-default login
cd Data-Pipeline
dvc pull
dvc repro      # "Data and pipelines are up to date." when the pull matches dvc.lock
```

**Without access**, for example a grader, skip `dvc pull`. `dvc repro` then rebuilds every stage from the public sources, about 2 GB of downloads. It needs Python 3.12 with `Data-Pipeline/requirements.txt` (Tests, above), a free NOAA CDO token in `NOAA_CDO_TOKEN` (`docs/data-access.md`), and the as-of date every stage reads in `BRT_AS_OF` (ADR-039; a stage that runs stops without it):

```bash
cd Data-Pipeline
export NOAA_CDO_TOKEN='...'
export BRT_AS_OF=$(TZ=America/New_York date +%F)
dvc repro
```

If `ingest_static_layers` stops with `... could not be read as a vector layer`, the open data portal sent a short reply instead of the file. Delete that file in `Data-Pipeline/data/raw/static/` and run `dvc repro` again; it resumes from that stage.

Pushing is skipped without access: `python Data-Pipeline/scripts/dvc_push.py` logs `dvc push skipped: ...` and exits 0, and the data stays in the local DVC cache.

`Data-Pipeline/dvc.yaml` is generated from the DAG's step table (`pipeline_steps.step_plan`), so a step is defined once. After changing a step, run `python Data-Pipeline/scripts/dvc_stages.py`; a test fails while the file is stale.

**Data versions (#40).** Each commit that changes `Data-Pipeline/dvc.lock` is a data version: the lock names the exact files, and the remote holds them. The first two are `a86e6e5` (#18) and `0812b8b` (#94); the runbook lists what changed. From `Data-Pipeline/`:

```bash
git log --oneline -- dvc.lock          # the data versions, newest first
dvc diff <older> <newer>               # which outputs changed between two of them
git checkout <older> -- dvc.lock       # point at the previous version
dvc pull                               # fetch it (or `dvc checkout` when it is in the local cache)
git checkout HEAD -- dvc.lock          # back to the current version
dvc pull
```

`git checkout <older>` of the whole repo works too: the code and the data then match that commit. Run `dvc pull` after it, and again after switching back.

The runbook ("Versioned data (DVC)") has the checks and fixes.

### Pipeline alerts

When a pipeline task fails for good, its failure callback sends one alert naming the DAG, the task, the run and the error. For a failed validation (`validate_raw`, `validate_processed`) the error lists each failing check. The alert always goes to the task log; with `SLACK_ALERT_WEBHOOK` set in `.env` it is also posted to the team's Slack channel. Setup and a test alert: runbook, "Pipeline alerts (Slack)".

A slice run with an injected bad file (`2025.csv` without its `open_dt` column) fails `validate_raw` and sends exactly one alert, here after the test alert:

![Slack: the test alert, then one pipeline alert naming daily_pipeline.validate_raw, run alert-demo-slack, and the failing check expect_column_to_exist(open_dt)](docs/images/slack-alert.png)

## Pipeline performance (#37)

Full builds of `daily_pipeline` (2015 to 2026) on a laptop, 2026-10-24: Docker Desktop with 16 GB, the `brt-airflow:local` image, `map_311.py` after #68, and the raw 311 files of 2026-10-19.

**Before** (2026-10-24). One `parse_legacy_311` task parsed the 12 yearly legacy files one after another, 95 of the run's 124 seconds:

![Gantt chart before: one long parse_legacy_311 bar](docs/images/gantt-before.jpeg)

**After** (2026-10-24). `parse_legacy_311` runs once per year, at most 4 at a time (`LEGACY_PARALLEL`, 4 unless `.env` sets it, the same as Airflow's parallelism; see the runbook), and a new `merge_legacy_311` task joins the years with the rule `legacy_311.read_years` uses for case ids repeated across years. `legacy_311.py` itself is unchanged.

![Gantt chart after: the years side by side, then merge_legacy_311](docs/images/gantt-after.jpeg)

| | before | after |
|---|---|---|
| whole run | 124 s | 73 s |
| legacy 311 | 95.1 s (`parse_legacy_311`) | 45.1 s: 12 years in 40.1 s (8.1 to 16.8 s each), then `merge_legacy_311` 5.0 s |
| `ingest_static_layers` | 12.1 s | 10.4 s |
| `combine_311` | 9.4 s | 8.4 s |
| `parse_new_311` | 2.4 s | 2.8 s, after waiting about 10 s for a free slot while 4 years ran |
| peak memory, `docker stats`, scheduler | 1.93 GiB | 2.49 GiB |
| peak memory, `docker stats`, whole stack | 2.52 GiB | 3.11 GiB |

The slowest tasks were `parse_legacy_311` (95.1 s), `ingest_static_layers` (12.1 s) and `combine_311` (9.4 s) before, and the year tasks (up to 16.8 s each), `ingest_static_layers` (10.4 s) and `combine_311` (8.4 s) after.

The outputs did not change: `legacy_311.parquet` (3,039,046 rows), `new_311.parquet` (72,373) and `311_combined.parquet` (3,110,129) are identical in the two runs (pandas `assert_frame_equal`).

**Memory.** Both runs stay under the 4 GB this README asks Docker to have (Setup). `docker stats` was sampled about every 2.5 s. The scheduler cgroup's `memory.peak`, which records the true peak, was 2.52 GiB after the first run and 2.59 GiB after both, so the whole stack stayed under 3.3 GiB. At the peak, 1.95 GiB of the scheduler's memory was the tasks' own and 0.1 GiB was file cache. More years at once would raise the peak, which is why `LEGACY_PARALLEL` caps it. On the 2-vCPU VM the gain will be smaller; #61 measures memory there.

## Data quality

Every pipeline run checks the raw and processed data (#17) and writes a schema and summary statistics of the processed tables (#35): `Data-Pipeline/data/processed/stats/`, with Great Expectations data docs at `Data-Pipeline/data/processed/stats/data_docs/index.html` and the shifts from the previous run in `drift.json`. How to read them and change the thresholds: [Schema and statistics](docs/runbook/data-pipeline.md#schema-and-statistics-every-run) in the runbook.

## Data and licenses

Boston 311 data is published on Analyze Boston under the PDDL. NWS, NOAA, and Census data are U.S. government works. Weather data by [Open-Meteo.com](https://open-meteo.com) (CC BY 4.0).

The [data card](docs/data/data-card.md) lists every source with its URL, license and attribution, vintage, update frequency, coverage of the training years and known issues.
