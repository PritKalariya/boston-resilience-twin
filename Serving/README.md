# Serving

The model service of Boston Resilience Twin: the surge forecast as a web service. This page is for a teammate or grader who has the repository and may have no access to our Google Cloud project 2. Every command below can be run without it except those in "Run it locally with project 2 read access". The operating steps for the deployed services (who may deploy, how to check a deploy, how to read the logs) are in the [runbook](../docs/runbook/serving.md).

- [What it does](#what-it-does)
- [Endpoints](#endpoints)
- [Run it locally without our cloud](#run-it-locally-without-our-cloud)
- [Run it locally with project 2 read access](#run-it-locally-with-project-2-read-access)
- [Tests](#tests)
- [What it produces and where results live](#what-it-produces-and-where-results-live)
- [Deploying](#deploying)
- [Rollouts](#rollouts)

## What it does

One image runs as two Cloud Run services in project 2, and the environment variable `SERVING_ROUTES` picks which routes a process serves. The process refuses to start with it unset or unknown.

- **`brt-model`** (`SERVING_ROUTES=model`) is private. It answers `/predict` for the evening run, which sends one request with a row of inputs per neighborhood and gets back a probability, a 0 or 1 flag and the model's version for each.
- **`brt-web`** (`SERVING_ROUTES=web`) is public. It serves `/forecasts/{date}`, the day's forecast rows read from the data bucket; `/briefs/{date}`, that forecast's daily brief, and `/history`, the history file the evening run writes, both as they are stored (#239); and the forecast map page at `/` ([Frontend README](../Frontend/README.md)).
- **The model is baked into the image.** It enters only as a build context, every file its `metadata.json` lists is hashed before the model is loaded, and the threshold in `metadata.json` must equal the one inside the model. If either check fails the model stays unloaded, `/health` answers 503 and Cloud Run never sends the revision traffic.

Why two services, why the model is in the image, and why Terraform creates the services while a script deploys them: [ADR-037](../docs/decisions/ADR-037-deployment-architecture.md) and [ADR-038](../docs/decisions/ADR-038-serving-on-cloud-run.md).

## Endpoints

Request and response shapes of `/predict` are in the [predict contract](../docs/contracts/predict.md); the forecast file `/forecasts/{date}` reads is in the [forecast file contract](../docs/contracts/forecast-file.md), the brief `/briefs/{date}` returns in the [agent brief contract](../docs/contracts/agent-brief.md), and the file `/history` returns in the [history file contract](../docs/contracts/history-file.md). The routes are fixed per service in `src/serving/config.py`.

| Route | Served by | Who may call it | Status codes |
|---|---|---|---|
| `GET /health` | both | `brt-model`: a caller with `roles/run.invoker` or `roles/run.admin` (below) and its identity token. `brt-web`: anyone | `brt-web`: 200 `{"status":"ok"}`. `brt-model`: 200 with `model_version` and `model_run_id`, or 503 with the reason when the model is not loaded |
| `POST /predict` | `brt-model` | A caller with `roles/run.invoker` or `roles/run.admin` (below) and its identity token. On `brt-web` the route does not exist (404) | 200 the predictions; 422 for a body that is not JSON, breaks the request schema, repeats a unit, mixes dates, or whose inputs differ from the served model's; 503 when no model is loaded |
| `GET /forecasts/{date}` | `brt-web` | Anyone. On `brt-model` the route does not exist (404) | 200 the day's rows as JSON; 404 when there is no forecast for the date; 422 when the date is not `YYYY-MM-DD`; 500 when the file is not a readable `forecast/v1` file; 502 when the bucket cannot be read |
| `GET /briefs/{date}` | `brt-web` | Anyone. On `brt-model` the route does not exist (404) | 200 the brief of that forecast date, `forecasts/<date>.brief.json` as stored; 404 when there is no brief for the date; 422 when the date is not `YYYY-MM-DD`; 500 when the file is not JSON whose `contract` is `brief/v1`; 502 when the bucket cannot be read |
| `GET /history` | `brt-web` | Anyone. On `brt-model` the route does not exist (404) | 200 `forecasts/history.json` as stored; 404 before the first evening run writes it; 500 when the file is not JSON whose `contract` is `history/v1`; 502 when the bucket cannot be read |
| `GET /` | `brt-web` | Anyone | 200 the forecast map page, and its other files from `Frontend/` at their own paths ([Frontend README](../Frontend/README.md)); 404 for a path with no file |

Who may call `brt-model` is a caller with `roles/run.invoker` on the service (held by `airflow-vm-sa`, the Airflow VM's service account) or `roles/run.admin` in project 2, sending its identity token. Any other caller gets 403, with or without a token: Cloud Run answers it before the service's code runs. A local run (below) serves every route on one port with no token.

## Run it locally without our cloud

This needs Docker and the two data files the Data Pipeline writes. Nothing here calls Google Cloud. A model trained here is not in the registry, so it serves as `model_version` `0`.

**1. Make a model folder** from a local training run. Build the data first, as in the Model Development README's [Run it without our cloud](../Model-Development/README.md#run-it-without-our-cloud), then train LightGBM in the training image and turn its run folder into the two files the service needs, from the repo root:

```bash
docker build -f Model-Development/Dockerfile -t brt-train:local .
export IMAGE=brt-train:local ARTIFACTS_DIR=$(mktemp -d) GITHUB_SHA=$(git rev-parse HEAD)
bash .github/scripts/in_image.sh python Model-Development/scripts/train.py --model lightgbm --run-id ci-lightgbm
python3 Serving/scripts/local_model.py "$ARTIFACTS_DIR/runs/ci-lightgbm" "$HOME/brt-serve-model"
```

The training prints the metrics and ends with `wrote /app/Model-Development/runs/ci-lightgbm`. `local_model.py` prints one `sha256:<64 hex>  <path>` line each for `model.joblib` and `metadata.json` in `$HOME/brt-serve-model`. It refuses a folder inside the repository, because a model is data and is never committed.

**2. Build and serve it** with the compose `serve` profile, which builds the runtime image with that folder as the `model` build context and runs every route on port 8081:

```bash
SERVE_MODEL_DIR="$HOME/brt-serve-model" docker compose --profile serve up -d --build --wait serving
```

It ends with the container `Healthy`. Without `SERVE_MODEL_DIR` only this service's build fails, with `failed to get build context model: stat .../Serving/set-SERVE_MODEL_DIR-to-a-model-folder: no such file or directory`.

**3. Call it:**

```bash
curl -s http://127.0.0.1:8081/health
curl -s -X POST -H 'Content-Type: application/json' --data @docs/contracts/fixtures/predict/request.json http://127.0.0.1:8081/predict | python3 -m json.tool | head -14
curl -s -w ' %{http_code}\n' http://127.0.0.1:8081/forecasts/1999-01-01
curl -s -o /dev/null -w 'forecast 2026-11-26: %{http_code}\n' http://127.0.0.1:8081/forecasts/2026-11-26
curl -s -o /dev/null -w 'brief 2026-11-26: %{http_code}\n' http://127.0.0.1:8081/briefs/2026-11-26
curl -s -o /dev/null -w 'history: %{http_code}\n' http://127.0.0.1:8081/history
```

Expected:

- `/health` prints `{"status":"ok","model_version":"0","model_run_id":"<32 hex>"}`.
- `/predict` prints `"contract": "predict/v1"` and then the first prediction: `unit` `Allston`, `date` `2026-11-26`, a `probability`, a `prediction` of 0 or 1, the model's `threshold`, `"model_version": "0"`, the `model_run_id` and the request's `data_version`. The response holds 24 predictions in the request's order. The values depend on your training run; the contract's [response fixture](../docs/contracts/fixtures/predict/response.json) is an illustration of the shape, not this model's output.
- The third prints `{"detail":"no forecast for 1999-01-01"} 404`.
- The fourth prints `forecast 2026-11-26: 200`: the compose service reads the synthetic forecast fixtures in `docs/contracts/fixtures/forecasts`, not the bucket.
- The last two print `brief 2026-11-26: 200` and `history: 200`, from the brief and history fixtures in the same folder.

Stop it with `docker compose --profile serve down serving`. Name the service: without it, `down` also stops every other service of this compose project, such as a running Airflow stack.

## Run it locally with project 2 read access

With read access to project 2's model registry and model bucket (`gcloud auth application-default login`, a human step), the deploy script's dry run fetches the production model, checks every hash and keeps the folder, and the same build and serve then run that model. The script needs only `google-auth` and `requests` (`requirements-deploy.txt`), so it has its own venv. From the repo root:

```bash
python3 -m venv ~/brt-deploy-venv && ~/brt-deploy-venv/bin/pip install -q -r Serving/requirements-deploy.txt -c Model-Development/requirements.lock
~/brt-deploy-venv/bin/python Serving/scripts/deploy.py --dry-run --keep ~/brt-prod-model
SERVE_MODEL_DIR="$HOME/brt-prod-model" SERVE_MODEL_VERSION=<the version the dry run printed> docker compose --profile serve up -d --build --wait serving
```

The dry run prints `version <id>, files gs://boston-resilience-twin-p2-models/<folder>/, commit <12 hex>`, the model folder, one line per file ending `(verified)` (`metadata.json` itself ends `(carries the list, not on it)`) and `dry run: nothing built, pushed or deployed`. It does not stop a dirty tree or a checkout that is not the tip of `origin/main`: it prints a warning and goes on. Then call the service as in step 3 above; `/health` now reports the registry's version and run id instead of `0`.

## Tests

The tests run in the `test` stage of the image, on the packages that ship, with no network, exactly as the Serving job of [`component-ci.yml`](../.github/workflows/component-ci.yml) runs them (the job is `serving` in [`ci.yml`](../.github/workflows/ci.yml)). From the repo root:

```bash
docker build --target test -f Serving/Dockerfile -t serving:test .
docker run --rm --network none serving:test python -m pytest tests --cov=serving --cov=/app/scripts --cov-fail-under=70 --cov-report=term-missing
```

The second command exits non-zero below 70 percent line coverage of the service and its three scripts together. Run on 2026-12-07 with the brief and history routes (#239), every test passed and the run ended with `Required test coverage of 70% reached`.

## What it produces and where results live

- **Images** go to Artifact Registry `brt-images` in project 2 (`us-east1-docker.pkg.dev/boston-resilience-twin-p2/brt-images`) as `brt-serving:v<registry version id>-<first 12 characters of the commit>`. A service never runs a tag: the deploy script reads the pushed digest and points both services at `brt-serving@sha256:<digest>`. An image also carries the label `brt.model_version`.
- **Revisions** carry the template labels `model-version` (the registry version id) and `git-commit` (12 characters), so a revision says which model and which commit it holds.
- **It reads** `gs://boston-resilience-twin-data/forecasts/<date>.parquet`, `<date>.brief.json` and `history.json` from `brt-web`, by name, as the service account `brt-serving`, which may read objects under `forecasts/` and nothing else. The deploy script, not the services, reads the Vertex AI Model Registry and `gs://boston-resilience-twin-p2-models`, and only at build time.
- **It writes** no bucket object. Its only outputs are the images, the revisions and the logs.
- **Logs** are JSON lines on stdout, which Cloud Run sends to Cloud Logging in project 2: `predict` (status, rows, model version, latency), `model_loaded`, `model_not_loaded`, and `forecast_error`, `brief_error` and `history_error` (an unexpected error in that route, with its type). The runbook's [Read the logs](../docs/runbook/serving.md#read-the-logs) has the commands. A local run's logs are `docker compose logs serving`.

## Deploying

A person with the project 2 admin roles, or the `Deploy` workflow run from `main`, runs `Serving/scripts/deploy.py`, which builds the image from the production model and points both services at it by digest. The workflow deploys with no traffic and tests first ([Rollouts](#rollouts)). The steps, the checks and what each refusal means are in the runbook's [Serving on Cloud Run](../docs/runbook/serving.md).

## Rollouts

The `Deploy` workflow ([`deploy.yml`](../.github/workflows/deploy.yml)) puts a model on Cloud Run without sending it traffic until it has passed a test. It has three triggers: a push to `main` that changes `Serving/` or `Frontend/` (run `47200042944`, started by the merge that added it, failed its smoke test with a 401 because the Terraform apply came after the merge; as of 2026-12-03, no push-started run had passed), a dispatch by hand (run `47201639272`), and a dispatch from `model.yml` after a new champion (`model.yml` run `47200042936` dispatched nothing, because the gates kept the champion; as of 2026-12-03, a dispatch after a real new champion had not run live). All were run on main on 2026-12-03.

- **Deploy:** both services get a new revision with no traffic and the tag `candidate`, which gives each a URL of its own.
- **Smoke test:** four checks on the candidate URLs, stopping at the first failure: `/health` of `brt-model`, the fixture request to `/predict` against the probabilities the version's own training image gives, the p95 of twenty more `/predict` calls (at most 1000 ms by default), and `/health` of `brt-web`.
- **Pass:** both services move to 100 percent on their candidates.
- **Fail:** the traffic does not move and `rollout.py abort` puts the registry's `production` alias back on the version that serves.
- **The rule:** after every rollout, pass or fail, `production` equals the `model-version` label of the `brt-model` revision that holds 100 percent of its traffic.

**Run it by hand.** From the Actions tab, pick `Deploy`, run it on `main`, and leave `version` empty for the production alias or give a registry version id (run `47201639272`). It cannot run on a pull request or from another branch: `ci-writer` is usable from `main` only.

**What it produces and where it lives:**

- **The job summary** of the run: outcome, model version, both revisions, the commit, the first `/predict` after the deploy, the warm p95 against its limit, each check's result and, on a failure, the traffic and Registry lines.
- **The workflow artifact `rollout`:** `smoke.json`, `expected.json` and `log_entry.json`.
- **Cloud Logging, project 2:** one `brt-deploy` entry per run, with the outcome, version, revisions and commit. The runbook's [The rollout log entry](../docs/runbook/serving.md#the-rollout-log-entry) has the command that reads it.
- **Slack:** "Serving rollout: new model deployed" on a pass, "Serving rollout: failed" with the failed check on a fail.

Run `47201639272` wrote the job summary, the Cloud Logging entry (2026-12-03T21:02:24Z) and the Slack message.

The commands to undo a rollout, to check what serves, to rehearse a failing rollout and what a failed run leaves are in the runbook: [Roll back](../docs/runbook/serving.md#roll-back), [A failing rollout by hand](../docs/runbook/serving.md#a-failing-rollout-by-hand) and [What a failed run leaves](../docs/runbook/serving.md#what-a-failed-run-leaves). Why it is built this way: [ADR-042](../docs/decisions/ADR-042-rollout-safety.md).
