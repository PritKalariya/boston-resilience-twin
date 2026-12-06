# Model Development

The models for Boston Resilience Twin, and the tools they train and log with. This page starts with the submission: what the model does and how well, how to run it without our cloud, the evidence, and where each item of the assignment is met. Each component then has its own section; the operating steps are in [docs/runbook/](../docs/runbook/README.md).

- [The model and its results](#the-model-and-its-results)
- [Run it without our cloud](#run-it-without-our-cloud)
- [Evidence](#evidence)
- [Assignment criteria](#assignment-criteria)
- [Component sections](#component-sections)

## The model and its results

Each evening the model forecasts, for each of Boston's 24 neighborhoods (ADR-004), whether the next day brings a surge of storm-related 311 requests: snow and ice, or fallen trees (the frozen label rule `sd_k2_m5`, ADR-005 and ADR-027). Its inputs are the columns of the Data Pipeline's `features.parquet` that are known by 18:00 the evening before: self-relative 311 lags, the day-before weather forecast, NWS alerts, predicted tides, the calendar and fixed neighborhood attributes.

- **Splits by time, never shuffled** (ADR-003): train 2015 to 2023, validation 2024, test 2025-01-01 to 2026-06-30. The candidates tune themselves on inner folds of the train years; 2024 picks only each model's alarm threshold and the winner; the test window is scored once.
- **Four models:** a seasonal baseline (the share of surge days around the same date in the 3 years before) and three candidates, logistic regression, XGBoost and LightGBM.
- **Selected: LightGBM.** Validation F1 0.3435, against 0.3317 for XGBoost, 0.2888 for logistic regression and 0.1219 for the baseline. It wins because it has the best validation F1, it reaches the gate (the baseline plus 0.05, 0.1719, ADR-026), and its recall gap between the two ACS poverty groups is 0.043, under the 0.15 limit.
- **On the hold-out test window** LightGBM's F1 is 0.4534 against the baseline's 0.1549, a gain of +0.30 with a 95% interval over whole days of +0.23 to +0.37. It catches 71% of the surges (recall 0.7085), and one alarm in three is right (precision 0.3333).
- **Tuning** (Optuna, 80 trials per candidate on the train years) found nothing that beat the starting values on 2024, so they stay active (M6).
- **On main** every change to the model code or its data retrains in a pinned Docker image, applies the performance and fairness gates, registers the winner in Vertex AI Model Registry and changes the champion only when the gates say `promote` (M8, M9).

These numbers are on data version `a719afeb` (the sha256 of `Data-Pipeline/dvc.lock`) and are the locked selection's, `Model-Development/reports/` (`dvc pull Model-Development/reports`).

## Run it without our cloud

Training, evaluation and the bias checks need only Docker and the two data files the Data Pipeline writes. Nothing here calls Google Cloud; the registry steps see no credentials and skip.

**1. The data.** Build it with the Data Pipeline README's [Run it in Airflow](../Data-Pipeline/README.md#run-it-in-airflow), with your own free NOAA token and NWS user agent ([API keys](../Data-Pipeline/README.md#api-keys)). It writes `Data-Pipeline/data/processed/labels.parquet` and `features.parquet`. Use the full build, not the one-year slice: a label compares a day with the 3 years before it, and training needs the train years 2015 to 2023. The first build downloads about 1.7 GB of 311 files, and the alert history fetches 1,134 first bulletins, about 20 minutes. With access to the team's bucket, `dvc pull Data-Pipeline/data/processed/labels.parquet Data-Pipeline/data/processed/features.parquet` fetches the same two files instead (about 5 MB).

**2. Train, evaluate and check bias** in the training image, from the root of a git clone (the block reads the commit with `git rev-parse`, so a ZIP download of the repo does not work):

```bash
docker build -f Model-Development/Dockerfile -t brt-train:local .
(
  set -eu
  GITHUB_SHA=$(git rev-parse HEAD)
  export IMAGE=brt-train:local ARTIFACTS_DIR=$(mktemp -d) GITHUB_SHA
  echo "artifacts in $ARTIFACTS_DIR"
  run() { bash .github/scripts/in_image.sh python "$@"; }
  for s in pull_data train evaluate rescore_champion; do run Model-Development/scripts/steps/step_$s.py --artifacts artifacts; done
  run Model-Development/scripts/gates.py --metrics artifacts/metrics.json --out artifacts/gate_report.json
  for s in reload_check registry_push set_champion; do run Model-Development/scripts/steps/step_$s.py --artifacts artifacts; done
  winner=$(run -c "import json; print(json.load(open('artifacts/evaluation.json'))['winner_run'])")
  run Model-Development/scripts/bias.py --run "Model-Development/runs/$winner"
  run Model-Development/scripts/selection.py
  run Model-Development/scripts/sensitivity.py
)
```

After the image build, the block prints its artifacts folder, since `ARTIFACTS_DIR` ends with the subshell. It runs in a subshell, so a step that fails stops it with that step's exit code and your shell stays open; so does a failed gate (`gates.py` exit 1), as on main. Outside a git clone it stops at once with git's message (exit 128). The block reads the winner's run folder from `evaluation.json` (`winner_run`; here `ci-lightgbm`) and passes it to `bias.py`.

- **The chain** (the two loops and `gates.py`) is what `model.yml` runs on main, about 85 s: it checks the data and records its version, trains the baseline and the three candidates, picks the winner after the bias check, applies the gates and reloads the saved model. `gates.py` writes the decision to `gate_report.json` in the artifacts folder and exits 0 (promote or keep the champion), 1 (a gate failed) or 2; here it is `promote`, with `margin 0.221623 >= threshold 0.05` and `gap 0.043454 <= threshold 0.15`. The reload check prints `reload check ok: lightgbm, 8304 validation rows, largest probability difference 0`.
- **The registry steps skip:** `champion re-score skipped`, `registry push skipped` and `set champion skipped`, each with `no project 2 access`, and each exits 0. `in_image.sh` mounts Google credentials only with `MOUNT_GCP_CREDENTIALS=1`, which only main's workflow sets (ADR-035).
- **`bias.py`** writes the winner's validation and test bias report into its run folder (about 5 s); **`selection.py`** writes the comparison plots and test slices to `reports/` in the artifacts folder (about 55 s); **`sensitivity.py`** writes the SHAP and tuning charts to `reports/sensitivity/` (about 7 s).
- **Everything lands in the artifacts folder the block printed:** `metrics.json`, `evaluation.json`, `gate_report.json`, `bias/`, `runs/ci-<model>/` with each model's predictions, metrics and `model.joblib`, `reports/`, and `mlruns/`, the MLflow store of these runs (`mlflow.db` and the artifacts; M4's "Tracking" shows how to browse a store with `mlflow ui`).

**What to expect.** This block was run as written on 2026-11-26 in a fresh clone of this branch with no `.env` and no Google credentials, on the two files of data version `a719afeb`. Every number matched the locked selection exactly: the winner, every model's validation F1, precision, recall and PR-AUC, and `test_slices.csv` byte for byte. Only timings and run ids differ. A build of the data on a later date reads newer 311 records and forecasts, so its numbers can differ from these; how much was not measured.

The image is the one CI uses and the one the locked selection was made in, and on an arm64 Mac it gave the locked numbers. Outside the image, on a laptop's Python, every model gives the same numbers except XGBoost: its Windows and macOS builds grow a slightly different model (validation F1 0.3318 on Windows and 0.3367 on macOS, against 0.3317 in the image; M4, "Platforms"). The winner does not change.

## Evidence

**Experiment tracking (MLflow).** Every training run logs its parameters, metrics, tags and model to MLflow (M1, M4). The selection is one parent run with each model nested in it; here it was logged to the compose MLflow server (`docker compose up -d --wait mlflow`, then `selection.py` with `MLFLOW_TRACKING_URI` set):

![MLflow chart view: the selection run and its four nested model runs, with charts of the baseline F1, the gate, inner log loss, saved model size and scoring time](../docs/images/model/mlflow_runs.png)

The winner's run: 38 metrics, 21 parameters and the tags that tie it to the data and the checks (data version, split days, bias gate, reopen conditions). Its `git_commit` is `None` because this run was made in the training image, which has no git; on main the registry version records the commit.

![MLflow run page of the LightGBM model: validation metrics, run details and tags](../docs/images/model/mlflow_run.png)

**Model comparison and selection** (`selection.py`). Validation F1 against the gate, with each model's training time, scoring time for one evening's 24 rows and saved size:

![Validation F1 of the four models, the gate at 0.1719, and each model's costs](../docs/images/model/comparison.png)

The winner on validation 2024 at its threshold:

![Confusion matrix of LightGBM on validation 2024: 146 surges caught, 233 missed, 325 false alarms](../docs/images/model/confusion_matrix.png)

**Bias report** (`bias.py`, ADR-033). Validation recall by group; the gated poverty groups are dark, and the line is the best gated recall minus the 0.15 limit:

![Validation recall by group for LightGBM](../docs/images/model/bias_recall.png)

| Group (validation 2024) | Surge days | Caught | Recall |
|---|---|---|---|
| ACS poverty, lower (gated) | 197 | 80 | 0.406 |
| ACS poverty, higher (gated) | 182 | 66 | 0.363 |
| People of color, higher | 212 | 89 | 0.420 |
| People of color, lower | 167 | 57 | 0.341 |
| Limited English, higher | 227 | 96 | 0.423 |
| Limited English, lower | 152 | 50 | 0.329 |
| In a flood zone | 148 | 58 | 0.392 |
| Not in a flood zone | 231 | 88 | 0.381 |
| Higher poverty, student areas (#126) | 45 | 12 | 0.267 |
| Higher poverty, other | 137 | 54 | 0.394 |

The gated gap is 0.043. On the test window the poverty groups' recall is 0.701 (lower) and 0.718 (higher). The full report, with each neighborhood, is `bias_report.md` in the run folder.

**Sensitivity analysis** (`sensitivity.py`, M10). SHAP values of LightGBM on the 13,104 scored test rows, in log-odds; population, day of week, the forecast high and the snow and ice requests two days before move the forecast most. These are associations in the test data, not causes.

![SHAP beeswarm of LightGBM on the test window](../docs/images/model/shap_beeswarm.png)

How fold F1 varied with LightGBM's two most important tuning settings across the 80 trials:

![LightGBM fold F1 against colsample_bytree and learning_rate](../docs/images/model/hp_slice_lightgbm.png)

**CI/CD runs** (`.github/workflows/model.yml`):

- [43749795990](https://github.com/PritKalariya/boston-resilience-twin/actions/runs/43749795990) (attempt 2): the first run on main with the registry steps. Gates `promote`; LightGBM registered as version 1 and made `production`.
- [43758289814](https://github.com/PritKalariya/boston-resilience-twin/actions/runs/43758289814): the champion re-scored on the same rows, gates `keep_champion` (F1 0.3435 does not beat the champion's 0.3435); version 2 registered as `candidate`, version 1 stays `production`.
- [43794864158](https://github.com/PritKalariya/boston-resilience-twin/actions/runs/43794864158): the latest run on main as this was written, green.
- [42273687048](https://github.com/PritKalariya/boston-resilience-twin/actions/runs/42273687048): a deliberately failing gate (2026-11-06, while the steps were still stubs): the push steps skipped and Slack said "gate failed". [42273498532](https://github.com/PritKalariya/boston-resilience-twin/actions/runs/42273498532) and [42274281564](https://github.com/PritKalariya/boston-resilience-twin/actions/runs/42274281564) sent "training complete" and "pipeline failed".

## Assignment criteria

Each item of sections 2 to 8 of the Model Development guidelines, with where it is met. A path is in `Model-Development/` unless it starts with another top-level folder ([`.github/`](../.github), [`Data-Pipeline/`](../Data-Pipeline)).

**2. Model development and ML code**

| Item | Where |
|---|---|
| 2.1 Loading data from the data pipeline | [`scripts/training_data.py`](scripts/training_data.py) (`load_table`): the DVC-versioned `labels.parquet` and `features.parquet`, joined on unit and date, with the inputs [`feature_catalog.csv`](../Data-Pipeline/config/feature_catalog.csv) marks for the model and the data version (sha256 of [`Data-Pipeline/dvc.lock`](../Data-Pipeline/dvc.lock), or of the data manifest a run is given, #167) recorded in every run. [`scripts/steps/step_pull_data.py`](scripts/steps/step_pull_data.py) checks the files in CI. [M4](#training-core-candidate-models-tracking-selection-hold-out-results-m4) |
| 2.2 Training and selecting the best model | [`scripts/train.py`](scripts/train.py), [`scripts/models.py`](scripts/models.py) (four models behind one interface), [`scripts/inner_folds.py`](scripts/inner_folds.py) (each candidate's own settings on the train years), [`scripts/selection.py`](scripts/selection.py) (highest validation F1 that reaches the gate). [M4](#training-core-candidate-models-tracking-selection-hold-out-results-m4) |
| 2.3 Model validation on a hold-out set | [`scripts/threshold.py`](scripts/threshold.py) (F1, precision, recall, AUC, PR-AUC, log loss, Brier skill), [`scripts/evaluate.py`](scripts/evaluate.py); validation 2024 picks threshold and winner, the 2025 to 2026 test window is scored once, with storm, freeze and heat slices and bootstrap intervals ([`scripts/slices.py`](scripts/slices.py)). [Results](#the-model-and-its-results) |
| 2.4 Bias detection with slicing (Fairlearn) | [`scripts/bias.py`](scripts/bias.py): Fairlearn `MetricFrame` over ACS poverty (gated), people of color, limited English, flood zone, student areas and each neighborhood, on validation and test. [M7](#model-bias-check-m7), [Bias report](#evidence) |
| 2.5 Code to check bias, reports, mitigation | [`scripts/bias.py`](scripts/bias.py) writes `bias_report.md`, `bias_slices.csv`, `bias.json` and `bias_recall.png`; [`scripts/gates.py`](scripts/gates.py) applies ADR-026's fairness gate. Mitigation: see 6.3 below |
| 2.6 Pushing the model to a registry | [`scripts/registry.py push`](scripts/registry.py) and [`scripts/steps/step_registry_push.py`](scripts/steps/step_registry_push.py): Vertex AI Model Registry in project 2, the files in its model bucket; the training image goes to Artifact Registry (`brt-images`). [M8](#model-registry-push-champion-and-rollback-m8) |

**3. Hyperparameter tuning**

| Item | Where |
|---|---|
| Technique, search space and process | [`scripts/tune.py`](scripts/tune.py): Optuna's TPE (Bayesian optimization), 80 trials per candidate, scored on the inner folds of the train years only, then confirmed on fresh seeds; the search space is `SPACES` in `tune.py`, tabled in [M6](#hyperparameter-tuning-with-optuna-m6); settings in [`config/tuning.csv`](config/tuning.csv); every study in `tuning/<model>.json`. Result: no gain beyond the noise on 2024 ([`tuning/comparison.json`](tuning/comparison.json)), so the starting values stay active |

**4. Experiment tracking and results**

| Item | Where |
|---|---|
| Tracking tool: parameters, metrics, model versions | MLflow ([`scripts/tracking.py`](scripts/tracking.py), [`scripts/mlflow_runs.py`](scripts/mlflow_runs.py)): every run logs its parameters, metrics, tags (data version, commit, split days) and model; a registered run is tagged with its Vertex AI version (`registry_version`, set by [`scripts/registry.py`](scripts/registry.py) `push`). [M1](#mlflow-tracking-server-m1), [screenshots](#evidence) |
| Visualizations and how the model was selected | `comparison.png` and `confusion_matrix.png` from [`scripts/selection.py`](scripts/selection.py), and the selection rule above. [Evidence](#evidence) |

**5. Model sensitivity analysis**

| Item | Where |
|---|---|
| Feature importance (SHAP) | [`scripts/sensitivity.py`](scripts/sensitivity.py): TreeExplainer on every scored test row, the importance table, beeswarm and three example days. [M10](#sensitivity-analysis-shap-and-hyperparameter-importance-m10) |
| Hyperparameter sensitivity | [`scripts/sensitivity.py`](scripts/sensitivity.py): seeded fANOVA importance of each setting in M6's studies, with slice plots of the top two. [M10](#sensitivity-analysis-shap-and-hyperparameter-importance-m10) |

**6. Model bias detection (slicing)**

| Item | Where |
|---|---|
| 6.1 Perform slicing | [`scripts/bias.py`](scripts/bias.py) with the groups in [`config/poverty_groups.csv`](config/poverty_groups.csv) and [`config/slice_groups.csv`](config/slice_groups.csv) (written from #32's slicing by [`Data-Pipeline/scripts/model_groups.py`](../Data-Pipeline/scripts/model_groups.py)). [M7](#model-bias-check-m7) |
| 6.2 Track metrics across slices | Recall, precision and F1 per group on validation and test, in `bias_slices.csv` and in the winner's MLflow run (`validation_worst_group_recall_gap`, tags `bias_gate`, `bias_reopen_*`). [Bias report](#evidence) |
| 6.3 Bias mitigation | Applied at the inputs: the 311 lags are self-relative (each neighborhood's requests against its own baseline, ADR-025), because raw counts carry a reporting gap between poorer and richer neighborhoods (#32, #33). The comparison below kept them. No model-level mitigation (reweighting, per-group thresholds) was applied, since every candidate passes the gate (ADR-033, decision 8); if one fails, ADR-033 applies those with before and after numbers |
| 6.4 Document mitigation and trade-offs | [ADR-025](../docs/decisions/ADR-025-bias-mitigation.md), [ADR-033](../docs/decisions/ADR-033-model-bias-check.md) and the table below |

Raw against self-relative 311 lags, validation 2024 (#136; rerun for this README in the training image, 2026-11-16, same numbers):

| Inputs | Model | Val F1 | Val PR-AUC | Recall, lower / higher poverty | Gap | Test F1 |
|---|---|---|---|---|---|---|
| self-relative (kept) | LightGBM | 0.3435 | 0.3368 | 0.406 / 0.363 | 0.043 | 0.4534 |
| self-relative (kept) | XGBoost | 0.3317 | 0.3214 | 0.376 / 0.330 | 0.046 | 0.4391 |
| raw | LightGBM | 0.3473 | 0.2952 | 0.376 / 0.324 | 0.051 | 0.4470 |
| raw | XGBoost | 0.3250 | 0.2842 | 0.320 / 0.297 | 0.023 | 0.4440 |

The trade-off: raw lags tie on F1 (LightGBM +0.004 with raw, XGBoost +0.007 with self-relative), but self-relative ranks clearly better (PR-AUC about +0.04 for both) and every gap is far under 0.15, so ADR-025's default stays. What remains is in the labels: higher-poverty neighborhoods file fewer storm requests per resident (15.72 against 25.04 per 1,000 a year in 2024), so they reach the surge floor less often; `bias_report.md` reports it with every run.

**7. CI/CD pipeline automation**

| Item | Where |
|---|---|
| 7.1 Training on every model change | [`.github/workflows/model.yml`](../.github/workflows/model.yml): a pull request or push that touches `Model-Development/` (other than its Markdown files, #175), the workflow, [`in_image.sh`](../.github/scripts/in_image.sh), [`pull_training_data.py`](../.github/scripts/pull_training_data.py), [`Data-Pipeline/dvc.lock`](../Data-Pipeline/dvc.lock) or the feature catalog trains in the image on GitHub Actions. [M9](#model-cicd-pipeline-and-training-image) |
| 7.2 Automated validation with a threshold | [`scripts/gates.py`](scripts/gates.py): validation F1 at least the baseline's plus 0.05 ([`config/gates.csv`](config/gates.csv), ADR-026); a failure blocks the push on main |
| 7.3 Automated bias detection | [`scripts/steps/step_evaluate.py`](scripts/steps/step_evaluate.py) runs the bias check on every candidate and the fairness gate (recall gap at most 0.15) blocks on main; the report is uploaded with the run's artifacts |
| 7.4 Registry push | [`scripts/steps/step_registry_push.py`](scripts/steps/step_registry_push.py) on main, after the gates and the reload check; runs [43749795990](https://github.com/PritKalariya/boston-resilience-twin/actions/runs/43749795990) and [43758289814](https://github.com/PritKalariya/boston-resilience-twin/actions/runs/43758289814) |
| 7.5 Notifications | [`scripts/steps/step_notify.py`](scripts/steps/step_notify.py): Slack for training complete, gate failed and pipeline failed (runs listed under [Evidence](#evidence)) |
| 7.6 Rollback | [`scripts/registry.py`](scripts/registry.py): the champion (`production`) changes only on `promote`, after the old champion is re-scored on the same rows; `registry.py rollback` moves it back, exercised live on 2026-11-16. [M8](#model-registry-push-champion-and-rollback-m8) |

**8. Code implementation**

| Item | Where |
|---|---|
| 8.1 Docker | [`Dockerfile`](Dockerfile) (Python 3.12, base pinned by digest, packages from [`requirements.lock`](requirements.lock)), [`.github/scripts/in_image.sh`](../.github/scripts/in_image.sh) runs every step in it |
| 8.2 Loading data | [`scripts/training_data.py`](scripts/training_data.py), [`scripts/steps/step_pull_data.py`](scripts/steps/step_pull_data.py) (2.1) |
| 8.3 Training and selecting | [`scripts/train.py`](scripts/train.py), [`scripts/selection.py`](scripts/selection.py) (2.2) |
| 8.4 Validation | [`scripts/threshold.py`](scripts/threshold.py), [`scripts/evaluate.py`](scripts/evaluate.py) (2.3) |
| 8.5 Bias checking with reports and visualizations | [`scripts/bias.py`](scripts/bias.py) (2.4, 2.5) |
| 8.6 Selection after bias checking | [`scripts/steps/step_evaluate.py`](scripts/steps/step_evaluate.py): ranks the candidates by validation F1 and picks the first whose fairness gate passes (ADR-033) |
| 8.7 Push to a registry | [`scripts/registry.py`](scripts/registry.py), [`scripts/steps/step_registry_push.py`](scripts/steps/step_registry_push.py) (2.6) |

## Component sections

1. [MLflow tracking server (M1)](#mlflow-tracking-server-m1)
2. [Project 2 infrastructure: registry, image repository, CI identities (M2)](#project-2-infrastructure-registry-image-repository-ci-identities-m2)
3. [Training core: candidate models, tracking, selection, hold-out results (M4)](#training-core-candidate-models-tracking-selection-hold-out-results-m4)
4. [Rolling split for retrains (D14)](#rolling-split-for-retrains-d14)
5. [Hyperparameter tuning with Optuna (M6)](#hyperparameter-tuning-with-optuna-m6)
6. [Model bias check (M7)](#model-bias-check-m7)
7. [Model registry: push, champion and rollback (M8)](#model-registry-push-champion-and-rollback-m8)
8. [Model CI/CD pipeline and training image (M9)](#model-cicd-pipeline-and-training-image)
9. [Sensitivity analysis: SHAP and hyperparameter importance (M10)](#sensitivity-analysis-shap-and-hyperparameter-importance-m10)

## MLflow tracking server (M1)

An MLflow server in Docker Compose (#104) that keeps every training run in one place: its parameters, metrics, tags and files, with a web UI to compare runs. MLflow tracks runs only; the one model registry is Vertex AI (ADR-006). Every command here was run on main on 2026-11-13 (macOS, Docker Desktop, Compose v5.0.1) with `MLFLOW_HOST_PORT=5050`.

**What it does**

- **One place for runs.** `train.py` and `selection.py` (#107) and the model workflow's steps (#112) log through `scripts/tracking.py`. When `MLFLOW_TRACKING_URI` names the server, their runs go there.
- **Nothing needs it.** With `MLFLOW_TRACKING_URI` unset or empty, runs go to a local store on disk instead, so a fresh clone, a GitHub Actions runner or the training image trains without the server. When the variable names a server that does not answer, a run stops within seconds and says how to start the server.
- **Off by default.** It starts only when asked for (compose profiles `mlflow` and `smoke`), so a plain `docker compose up`, which airflow-vm runs, never starts it (ADR-031).
- **Local only.** The UI binds `127.0.0.1` (ADR-016), on port 5000 or the port `MLFLOW_HOST_PORT` in `.env` names. macOS AirPlay Receiver often holds 5000; pick another, for example 5050.
- **Small.** One worker process and MLflow's job workers off: about 355 MiB of its own memory, under a 512 MiB limit.

**How to run it** (from the repo root; with `MLFLOW_HOST_PORT` set, use that port in place of 5000):

```bash
docker compose up -d --wait mlflow                  # start the server; UI at http://127.0.0.1:5000
docker compose run --rm --build mlflow-smoke        # log one test run from a container; starts mlflow if needed
export MLFLOW_TRACKING_URI=http://127.0.0.1:5000    # host runs (train.py, selection.py) now log to the server
python Model-Development/scripts/mlflow_smoke.py    # the same test run, from the host
docker compose stop mlflow && docker compose rm -f mlflow   # stop and remove mlflow only; the Airflow stack keeps running
```

The smoke check prints `mlflow smoke OK` and the run's link in the UI. Containers on the compose network reach the server at `http://mlflow:5000`. Unset `MLFLOW_TRACKING_URI` to log to the local store again. A plain `docker compose down` removes mlflow on Compose v5.5.1 and later but leaves it running on v5.0.1; `docker compose --profile mlflow down` stops it on both but also stops the Airflow stack.

**What it produces.** Runs, grouped in experiments: `smoke-test` (the smoke check), `model-training` (every `train.py` run, and each `selection.py` run with its models nested in it) and `model-tuning` (each `tune.py` study and each `compare_tuned.py` comparison, #109). A run holds its parameters, metrics, tags (model, data version, git commit) and files; the runbook's "MLflow tracking (#107)" lists what a training run logs.

**Where results live** (all gitignored):

- **The server's store:** `Model-Development/mlflow/`, with `mlflow.db` (SQLite: experiments, runs, parameters and metrics) and `artifacts/` (the files). Stopping the server keeps both.
- **The local store:** `Model-Development/mlruns/`, the same two parts. The runbook's "MLflow tracking (#107)" shows how to browse it with `mlflow ui`.
- **Which store a run used:** its `run.json` in `Model-Development/runs/<run id>/`, under `mlflow.where`.

**Code**

- `docker-compose.yaml`: the `mlflow` service (`ghcr.io/mlflow/mlflow:v3.17.2`, the version of the client in `requirements.txt`) and `mlflow-smoke`.
- `scripts/tracking.py`: where runs go.
- `scripts/mlflow_smoke.py`: the smoke check.
- `tests/test_tracking.py` and `tests/test_mlflow_service.py` (the second keeps the image tag equal to the client pin).

The operating steps, the port, memory and stopping are in the runbook's "MLflow tracking server (#104)".

## Project 2 infrastructure: registry, image repository, CI identities (M2)

The Google Cloud resources the model work runs on, in project 2 (`boston-resilience-twin-p2`, ADR-009), all from Terraform in [`Deployment/terraform-project2/`](../Deployment/terraform-project2/) (#105, ADR-030). Project 1 keeps the VM, the data and the DVC remote; project 2 holds what models and images need: a Docker repository for the training image (#112), a bucket for model files and the Vertex AI Model Registry they are registered in (#111, ADR-006), and the two keyless identities GitHub Actions uses. Every command here was run on main (`b9d69ce`) on 2026-11-14 (macOS, Terraform 1.16.4, google provider 8.10.0 from `.terraform.lock.hcl`); the plan again on `c87bffb` on 2026-11-15, after the Vertex AI service agent's grant (#153).

**What it does**

- **Keyless CI.** GitHub Actions trades its OIDC token for a short-lived token of a service account through Workload Identity Federation. No service account key exists (both accounts list 0 user-managed keys), and the provider accepts tokens from this repository only, matched on its numeric ids, which a renamed or recreated repository cannot reuse.
- **Two identities.** `ci-reader` for any run of the repository, pull requests included: no project 2 roles, only read access to project 1's DVC data, which project 1's Terraform grants (`Deployment/terraform/iam.tf`). `ci-writer` for runs on `refs/heads/main` only: it pushes the training image and registers models, with the narrowest roles that allow it (table below). A fork pull request gets no OIDC token, so it can use neither.
- **Least privilege for the registry.** No predefined Vertex AI role is limited to registering models (`roles/aiplatform.user` also deletes models, trains, deploys endpoints and calls Gemini), so a custom role, `modelRegistrar`, holds only `aiplatform.models.upload`, `.get`, `.list`, `.update` (aliases) and `aiplatform.operations.list`.
- **CI cannot overwrite model files.** `ci-writer` holds `storage.objectCreator` and `storage.objectViewer` on the model bucket and nothing that deletes, so a workflow run cannot overwrite or delete a registered version's files, which a rollback needs (ADR-006). People can: the project's Owner and the Editors in `project_admins` may overwrite or delete objects. The backstop is versioning: a replaced or deleted object stays as a noncurrent copy (no lifecycle rule removes them), restorable with `gcloud storage cp` from its generation. Public access prevention is enforced.
- **The Vertex AI service agent reads the image repository.** `models:upload` checks that project 2's Vertex AI service agent can read the version's container image, and its default role lacks a permission that check needs, so it has `artifactregistry.reader` on `brt-images` only (#153, ADR-030 note of 2026-11-15). Without it the first push on main failed with a 400.
- **A budget alert.** $50 (one member's credit), emailed to the billing account's Billing Account Administrators and Billing Account Users (the default recipients: the budget has no notification channel, so teammates in `project_admins` get none) at 25, 50 and 80 percent of spend before credits and at 80 percent of the month's forecast. Education credits bring net spend to about 0, so an alert on net spend would never fire.

**How to run it** (from `Deployment/terraform-project2/`, after `gcloud auth application-default login`; `terraform.tfvars` is copied from `terraform.tfvars.example`, holds the billing account and the teammates in `project_admins`, and is gitignored):

```bash
cd Deployment/terraform-project2
terraform init                                   # the GCS state backend and the google provider
terraform fmt -check && terraform validate       # no cloud calls; prints "Success! The configuration is valid."
terraform plan -var-file=terraform.tfvars        # read-only; on main (c87bffb): "No changes. Your infrastructure matches the configuration."
terraform output                                 # the six values below
```

`terraform apply` is human only and is never run by Claude Code; the runbook's "Project 2 infrastructure (Terraform)" has the apply, the costs and the teardown. The project and its state bucket were created by hand once (ADR-030 "Bootstrap"), because Terraform cannot create the bucket its own state lives in.

**What it produces**

| Resource | Name | Notes |
|---|---|---|
| APIs | Vertex AI, Artifact Registry, Billing Budgets, IAM, IAM Credentials, STS, Storage, Resource Manager, Service Usage | Cloud Run and Gemini are enabled with their services in Deployment |
| Docker repository | `us-east1-docker.pkg.dev/boston-resilience-twin-p2/brt-images` | The training image `brt-train`, tagged with the commit; every main run pushes one (#112). 7,035 MB on 2026-12-02. A cleanup policy (#176) deletes untagged images after 7 days but keeps every training image, tagged or not, so it still grows with every main run (runbook, [Cleanup policy on `brt-images`](../docs/runbook/project-2-terraform.md#cleanup-policy-on-brt-images-176)) |
| Model bucket | `gs://boston-resilience-twin-p2-models` | us-east1, versioned, uniform access, public access prevention enforced, `force_destroy` off; one folder per training run, `surge-forecast/<run id>/<MLflow run id>/` (#111). As of main run 43792327977 (2026-11-16): seven folders, one per version 1 to 6 and one with no version, left by the push that failed before #153; that folder was deleted on 2026-12-02 (#176) |
| Model registry | Vertex AI Model Registry, us-east1 | Nothing to create: the model `surge-forecast`, its versions and aliases are data that #111 writes through the API. No endpoint (endpoints bill by the hour). As of main run 43792327977 (2026-11-16): versions 1 to 6, version 1 `production`, version 6 `candidate`. Every main run that retrains adds a version, so `registry.py status` has the current list |
| Workload Identity | pool `github`, provider `github-oidc` | `ACTIVE`, condition `assertion.repository_id == '1404951557' && assertion.repository_owner_id == '71484962'` |
| Service accounts | `ci-reader`, `ci-writer` | Bound on `attribute.repository_id/1404951557` and `attribute.ref/refs/heads/main` |
| Custom role | `modelRegistrar` | The five permissions above |
| Budget | `boston-resilience-twin-p2 credit`, $50 | Four alert rules (above) |
| Vertex AI service agent grant | `artifactregistry.reader` on `brt-images` for `service-570429679915@gcp-sa-aiplatform.iam.gserviceaccount.com` | The image check at upload (#153) |
| Teammate access | `roles/editor`, `roles/resourcemanager.projectIamAdmin`, `roles/run.admin` and `roles/iam.serviceAccountAdmin` | For the members in `project_admins` (Prit), in place of `roles/owner`, which cannot be granted through the API to an account outside the project's organization; the last two set IAM on Cloud Run services and service accounts for Deployment (ADR-036) |

Who can do what in project 2:

| Identity | Used by | Roles |
|---|---|---|
| `ci-reader@boston-resilience-twin-p2.iam.gserviceaccount.com` | Any run of the repository (`model.yml` on pull requests and branches) | None in project 2; `storage.objectViewer` on project 1's `boston-resilience-twin-data` |
| `ci-writer@boston-resilience-twin-p2.iam.gserviceaccount.com` | Runs on main only (`model.yml` on main) | `modelRegistrar`; `artifactregistry.writer` on `brt-images` only; `storage.objectCreator` and `storage.objectViewer` on the model bucket; the same project 1 read |
| `service-570429679915@gcp-sa-aiplatform.iam.gserviceaccount.com` (Vertex AI service agent, created by Google) | Vertex AI itself, at `models:upload` | Its default role; `artifactregistry.reader` on `brt-images` only |
| Members of `project_admins` (Prit) | People who plan, apply and debug CI in project 2 | `roles/editor`, `roles/resourcemanager.projectIamAdmin`, `roles/run.admin`, `roles/iam.serviceAccountAdmin` (ADR-030, ADR-036); no billing account role |

**Where results live.** `terraform output` on main printed:

```
ci_reader_email = "ci-reader@boston-resilience-twin-p2.iam.gserviceaccount.com"
ci_writer_email = "ci-writer@boston-resilience-twin-p2.iam.gserviceaccount.com"
image_repository = "us-east1-docker.pkg.dev/boston-resilience-twin-p2/brt-images"
model_bucket = "boston-resilience-twin-p2-models"
project_number = "570429679915"
workload_identity_provider = "projects/570429679915/locations/global/workloadIdentityPools/github/providers/github-oidc"
```

These are public identifiers, not secrets; `.github/workflows/model.yml` writes the provider and both account emails in its auth steps. The state is in `gs://boston-resilience-twin-p2-tfstate` (prefix `project2`), outside Terraform. The billing account id is only in `terraform.tfvars` and the state, never in the repository.

**Code**

- `Deployment/terraform-project2/`: `apis.tf`, `artifact_registry.tf`, `storage.tf`, `ci_identity.tf` (the pool, the provider and both accounts), `iam.tf` (`modelRegistrar` and every grant), `budget.tf`, `outputs.tf`, `variables.tf`, `versions.tf` (the backend), `terraform.tfvars.example`.
- `Deployment/terraform/iam.tf`: project 1's read grant for both CI accounts on the data bucket (Prit, #112).
- [ADR-030](../docs/decisions/ADR-030-project-2-infrastructure.md) records the choices and the rejected options; [ADR-009](../docs/decisions/ADR-009-two-project-hosting.md) the two-project split.

The operating steps (cost, apply, checking the identities, a failed auth step, the budget, teardown) are in the runbook's "Project 2 infrastructure (Terraform)".

## Training core: candidate models, tracking, selection, hold-out results (M4)

The surge forecast itself (#107, on the training interface of #106). It trains a seasonal baseline and three candidate models, picks the best candidate on 2024, and scores it once on the hold-out window. Every command here was run on main on 2026-11-14 (Windows 11, Python 3.12.15, Docker Desktop), and the tables are the locked selection's, from the training image.

**What it does**

- **The question.** For each of the 24 neighborhoods (ADR-004) and each day: will the next day bring a surge of storm-related 311 requests? The labels are the frozen rule `sd_k2_m5` on the snow and ice and the tree groups (ADR-005, ADR-027), in the Data Pipeline's `labels.parquet`. The inputs are the columns of `features.parquet` that `Data-Pipeline/config/feature_catalog.csv` marks for the model, each known by 18:00 the evening before.
- **Time splits, never shuffled** (ADR-003): train 2015 to 2023, validation 2024, test 2025-01-01 to 2026-06-30. Rows from 2020 and 2021 weigh 0.5 in training. A retrain given a data manifest rolls these dates instead (`--manifest` below, ADR-043).
- **Four models** (`scripts/models.py`):
  - the seasonal baseline: the share of surge days within two weeks of the same date in the 3 years before (ADR-005);
  - logistic regression;
  - XGBoost;
  - LightGBM.
- **Each candidate tunes itself on the train years only.** It uses three inner folds, 2019, 2022 and 2023, each fit on every train day before it. On them logistic regression picks its C, and XGBoost and LightGBM pick their number of trees. 2024 then picks only each model's alarm threshold (the one with the highest F1) and the winner. The test window is scored once, at the end.
- **The winner** (`scripts/selection.py`, ADR-026) is the candidate with the highest validation F1, if that F1 is at least the baseline's plus 0.05. Otherwise nothing wins and the command exits 1.
- **Days with no forecast are not scored.** Validation and test take their weather from the forecast issued the day before (ADR-003). 2024-01-01 to 2024-01-20 have none, so those 480 rows get no prediction and no say in the threshold. They stay in the data as the baseline's history.
- **Tracked and versioned.** Every model run is an MLflow run in the experiment `model-training`. The selection is the DVC stage `select` (`Model-Development/dvc.yaml`), whose `dvc.lock` ties the reports to the data version and the code.

**How to run it** (from the repo root, in the Python 3.12 venv of the Data Pipeline README's [Environment setup](../Data-Pipeline/README.md#environment-setup)).

- **LightGBM needs the OpenMP runtime.** The Airflow and training images have it. A Linux host needs `libgomp1`. On macOS, LightGBM's install notes say `brew install libomp` (not tried here).
- **Training reads two data files.** With access to the DVC bucket, pull just those (about 5 MB). Without it, build the data with the Data Pipeline README's full build: a one-year slice holds no train years.

```bash
dvc pull Data-Pipeline/data/processed/labels.parquet Data-Pipeline/data/processed/features.parquet
python Model-Development/scripts/train.py --model lightgbm         # one model: trains, scores both windows, prints a table; about 8 s
python Model-Development/scripts/selection.py --reports-dir Model-Development/runs/selection   # the four models and the decision; about 30 s
python Model-Development/scripts/evaluate.py --run Model-Development/runs/<run id>   # recompute a run's metrics and check its prediction file
python Model-Development/scripts/model_params.py                  # the parameters each candidate trains with
cd Model-Development && dvc status select                         # is the locked selection current for this checkout?
```

- **`train.py`.** `--model` takes `seasonal`, `logreg`, `xgboost` or `lightgbm`. Each run takes 8 to 20 s on a laptop. It exits 0, or 2 with `error:` and the reason.
- **`selection.py`.** It exits 0 with a winner, 1 when no candidate reaches the baseline plus 0.05, and 2 on an error. Keep `--reports-dir` outside `Model-Development/reports/`: without it, `selection.py` rewrites the DVC stage's own output there (see "Keep both steps' files out of `Model-Development/reports/`" under M10 below).
- **`--manifest FILE`** (#168, ADR-043). `train.py`, `selection.py`, `bias.py` and `registry.py` also take a data manifest ([`docs/contracts/data-manifest.md`](../docs/contracts/data-manifest.md)). Give it the manifest whose labels and features are in place: its sha256 becomes the run's data version (#167). With `split_policy` `rolling` in `training.csv`, the windows then roll with the manifest's `last_final_label_date`: test is the last 30 days with final labels, validation the 365 days before, and train every day from `train_start` before that. Without a manifest a run keeps the fixed dates above, which is how the DVC stage runs. `train.py` and `selection.py` print a `windows (...)` line saying which they used. Give `bias.py` the manifest its run was trained with; it stops on other windows. [Rolling split for retrains (D14)](#rolling-split-for-retrains-d14) below has the commands and what they produce.
- **`dvc status select`** needs a checkout with LF line endings. `dvc.lock` hashes the scripts with LF endings, so a Windows checkout with `core.autocrlf` shows the stage as changed.
- **Locking a new selection.** After a new data version or promoted tuning, follow the runbook's "Run the training stage in the training image", so the lock holds CI's numbers.

**Tracking**

- **Where training runs:** on a laptop or in CI's training image (the model workflow, ADR-032), not on airflow-vm. No DAG trains a model there, no Airflow service mounts `Model-Development/`, and mlflow is not started there (ADR-031).
- **By default, no server.** With `MLFLOW_TRACKING_URI` unset or empty, runs go to the local store `Model-Development/mlruns/`. Browse it with `mlflow ui --backend-store-uri sqlite:///Model-Development/mlruns/mlflow.db` (http://localhost:5000).
- **The server.** Start it with `docker compose up -d --wait mlflow` ([MLflow tracking server (M1)](#mlflow-tracking-server-m1)), then run `export MLFLOW_TRACKING_URI=http://127.0.0.1:5000` before training. If the variable is set and the server is down, a run stops within seconds with "Start the server with `docker compose up -d --wait mlflow`, or unset MLFLOW_TRACKING_URI to log to the local store".

**What it produces**

- **A run folder per model run**, `Model-Development/runs/<run id>/`:
  - `predictions.parquet`: every scored row's probability and alarm, the contract in `scripts/predictions.py` that M6, M7, M9 and M10 build on;
  - `metrics.json`: per split, F1, precision and recall at the threshold, and AUC, PR-AUC, log loss and Brier skill, which do not depend on it;
  - `validation_counts.json`: validation tp, fp and fn with the data version, the gates' input (ADR-026);
  - `run.json`: the threshold, data version, git commit, settings, row counts, what the model chose on the inner folds, and where MLflow logged it;
  - `model.joblib`, for a candidate.
- **A selection's reports**, in `--reports-dir`:
  - `selection.json`: the decision, the rule and every model's numbers;
  - `comparison.csv` and `comparison.png`: validation F1 against the gate, with training time, scoring time for one evening's 24 rows and model size;
  - `confusion_matrix.png`: the winner's validation counts;
  - `test_slices.csv`: the winner against the baseline on the test window, overall and on storm, freeze and heat days.
- **MLflow runs** in `model-training`. Each model gets one run with its parameters, metrics, tags (model, data version, git commit) and files. A selection gets one parent run with its models nested in it.

**Where results live**

- **Run folders:** `Model-Development/runs/`, gitignored, only on the machine that ran them.
- **The locked selection:** `Model-Development/reports/`, the DVC stage's output, named by `Model-Development/dvc.lock`. `dvc pull Model-Development/reports` brings back its five files (about 140 KB). It comes from the training image, so the run folders it names are not on your machine.
- **MLflow:** the local store `Model-Development/mlruns/` or the server's store `Model-Development/mlflow/`, both gitignored. A run's `run.json` says which under `mlflow.where`.

**Hold-out results** (the locked selection `20261113T234855Z-selection`, from the training image; data version `a719afeb`)

Validation, 2024 (8,304 scored rows, 379 surges; each model at its own threshold):

| Model | Role | F1 | Precision | Recall | PR-AUC |
|---|---|---|---|---|---|
| LightGBM | selected | 0.3435 | 0.3100 | 0.3852 | 0.3368 |
| XGBoost | candidate | 0.3317 | 0.3124 | 0.3536 | 0.3214 |
| Logistic regression | candidate | 0.2888 | 0.4571 | 0.2111 | 0.2888 |
| Seasonal | baseline | 0.1219 | 0.0691 | 0.5198 | 0.0625 |

The gate is 0.1719, the baseline's F1 plus 0.05, and all three candidates reach it. A random ranking would have a PR-AUC of about 0.046, the surge rate.

Test, 2025-01-01 to 2026-06-30 (13,104 scored rows, 669 surges). LightGBM against the baseline, each at its validation threshold, with a 95% bootstrap interval over whole days for the F1 gain:

| Days | Count | Surges | LightGBM F1 | Baseline F1 | F1 gain (95% interval) |
|---|---|---|---|---|---|
| All | 546 | 669 | 0.4534 | 0.1549 | +0.2985 (+0.2257 to +0.3659) |
| Storm | 72 | 199 | 0.4790 | 0.2596 | +0.2194 (+0.0847 to +0.3315) |
| Freeze | 157 | 560 | 0.4954 | 0.2903 | +0.2051 (+0.1445 to +0.2597) |
| Heat | 9 | 3 | 0.0000 | 0.0385 | -0.0385 (-0.0870 to 0.0000) |

- **On the whole test window** LightGBM catches 71% of the surges (recall 0.7085), and one alarm in three is right (precision 0.3333). The baseline catches 76%, but fewer than one alarm in eleven is right (0.0862).
- **The kinds of day** are what the model knew by 18:00 the evening before (`config/slices.csv`):
  - storm: an alert in effect, an inch of forecast snow or rain, or a forecast gust of 46 mph;
  - freeze: a forecast low at or below 32 F;
  - heat: a forecast high of 90 F or more. Heat has only 3 surges in 9 days, so its numbers carry little weight.
- **Test F1 is higher than validation F1** partly because the test window has more surges: 5.1% of its rows, against 4.6% in 2024.
- **The other candidates on test.** The candidates are compared on validation only (ADR-003), but the locked `selection.json` holds every candidate's test numbers too:
  - logistic regression has the highest test F1: 0.5386, against 0.4534 for LightGBM and 0.4391 for XGBoost;
  - LightGBM and XGBoost keep the higher test PR-AUC, which does not depend on the threshold: 0.6072 and 0.5986, against 0.5654.

  So the gap is mostly in how well each model's 2024 threshold carries over to the test window.
- **Tuning (M6, #109)** found nothing better than these starting parameters, so `tuned_params.yaml` sets none.
- **Platforms.**
  - LightGBM, logistic regression and the baseline give the same numbers on Windows and in the images.
  - XGBoost does not. Its Windows build sums some values in a different order and grows a different model: 105 trees against 89 in the images, with its own threshold and confusion counts.
  - Its validation F1 happens to land close (0.3318 against 0.3317), but its test F1 does not (0.4793 against 0.4391).
  - These tables quote the images.

**Code**

- **Training and selection:**
  - `scripts/train.py`: trains one model by name and writes its run (#106; the interface ADR-027 fixes);
  - `scripts/selection.py`: the selection;
  - `scripts/slices.py`: the test results by kind of day;
  - `scripts/threshold.py`: the shared threshold rule and the surge metrics.
- **The models:**
  - `scripts/models.py`: the four models behind one interface;
  - `scripts/seasonal_baseline.py`: the baseline;
  - `scripts/inner_folds.py`: the inner folds;
  - `scripts/model_params.py`: each candidate's parameters (`config/model_params.yaml`, with M6's `config/tuned_params.yaml` over it).
- **Data and runs:**
  - `scripts/training_data.py`: the labels joined to the inputs, the splits and the unscored days;
  - `scripts/predictions.py`: the prediction file's contract;
  - `scripts/evaluate.py`: a run's check;
  - `scripts/mlflow_runs.py`: what a run logs to MLflow, through M1's `scripts/tracking.py`.
- **Settings:** `config/training.csv` (splits, weights, inner folds, forecast inputs, paths, candidates), `config/model_params.yaml` and `config/slices.csv`. The baseline and the 0.05 margin come from `config/gates.csv` (ADR-026).
- **The training stage:** `Model-Development/dvc.yaml` and `dvc.lock`.
- **Tests,** all in `tests/`, with `tests/training_helpers.py`: `test_train.py`, `test_selection.py`, `test_models.py`, `test_training_data.py`, `test_inner_folds.py`, `test_slices.py`, `test_threshold.py`, `test_seasonal_baseline.py`, `test_predictions.py`, `test_model_params.py`, `test_mlflow_runs.py`, and `test_dvc_stage.py`, which checks the stage's dependency list.

The operating steps are in the runbook's [Training interface (#106, ADR-027)](../docs/runbook/training.md#training-interface-106-adr-027) and the three sections after it: Model selection, Training stage (DVC) and MLflow tracking.

## Rolling split for retrains (D14)

A retrain learns from the newest data. Given an evening's data manifest, a run's train, validation and test windows roll forward with the manifest's `last_final_label_date`, the newest day whose labels are final (#168, ADR-043). A run without a manifest keeps the fixed dates of the [Training core (M4)](#training-core-candidate-models-tracking-selection-hold-out-results-m4): the reference backtest, the DVC stage `select` and the numbers in this README. Every command here was run on main at `06083bb` on 2026-12-06 (Windows 11 in Git Bash, Python 3.12.15), on the evening run's manifest of 2026-12-05.

**What it does**

- **The windows,** from the manifest's `last_final_label_date` L, with the lengths in `config/training.csv`:

  | Window | Days | Manifest of 2026-12-05 (L is 2026-12-02) |
  |---|---|---|
  | Train | every day from `train_start` up to validation | 2015-01-01 to 2025-11-02 |
  | Validation | the `rolling_validation_days` (365) days before test, so every season once | 2025-11-03 to 2026-11-02 |
  | Test | the `rolling_test_days` (30) days ending on L | 2026-11-03 to 2026-12-02 |
  | None | the days after L, whose labels are still provisional | 2026-12-03 on |

- **Which runs roll.** Only a run given `--manifest` while `split_policy` is `rolling`, its committed value. A run with no manifest keeps `training.csv`'s fixed dates, and so does every run when `split_policy` is `fixed`. The model workflow trains on the git `dvc.lock` until go-live (`DATA_SOURCE` in `model.yml`), so its runs on main stay fixed until then. A dispatch that names a manifest trains on it and rolls; until go-live only a branch dispatch can, since main refuses one (ADR-046 decision 2).
- **What stays as in the reference.**
  - The inner fold years 2019, 2022 and 2023. Every run checks that each is a whole year inside its train window and not down-weighted.
  - Tuning (M6) and the sensitivity analysis (M10) stay on the fixed split, and a retrain reuses the tuned parameters (ADR-043 decision 5).
  - The gates (ADR-026): the F1 margin of 0.05 over the seasonal baseline trained on the same windows, the fairness gap, and the champion rule. The champion is re-scored on the challenger's rolling validation rows, days neither model trained on, so the two are compared like with like.
- **Training weather.** A rolling train window holds the days from 2024 on, whose weather inputs are the forecasts issued the day before. So a retrain also learns from the kind of weather input it is scored on live (ADR-043 decision 4, which amends ADR-003 for retrains).
- **The test window is reported, never a gate.** Thirty days can hold no surge outside winter: on the manifest of 2026-12-05 it held none. It also moves with every retrain, so test results are not compared across retrains.
- **Every step reads the same windows.** `train.py`, `selection.py`, `bias.py` and `registry.py` take `--manifest`. A step that reads a trained run stops unless its windows are the ones the run recorded.

**How to run it** from the repo root, in the venv of the Training core, with the packages of `requirements-pull.txt` (DVC, dvc-gs and gcsfs) and read access to the data bucket through application default credentials, as the model workflow's pull has:

```bash
M=$(mktemp -d)/manifest.json
python .github/scripts/pull_training_data.py --source manifest --manifest gs://boston-resilience-twin-data/manifests/2026-12-05.json --out "$M"
python Model-Development/scripts/train.py --model seasonal --manifest "$M"   # one model on the rolling windows; about 9 s
python Model-Development/scripts/selection.py --manifest "$M" --reports-dir Model-Development/runs/selection-rolling   # the four models and the decision; about 30 s
python Model-Development/scripts/bias.py --run Model-Development/runs/<selection id>-<winner> --manifest "$M"
dvc pull --force Data-Pipeline/data/processed/labels.parquet Data-Pipeline/data/processed/features.parquet   # back to the git dvc.lock's pair
```

- **The pull** (#167, ADR-046) downloads the manifest's `labels.parquet` and `features.parquet` from the DVC remote, checks each file's md5 and size, and puts both in `Data-Pipeline/data/processed/`. It writes the manifest's bytes to `--out`. `--source manifest` alone takes `manifests/latest.json`; `--manifest` names one evening's `manifests/<as_of>.json`. On 2026-12-06 it printed `data: the manifest gs://boston-resilience-twin-data/manifests/2026-12-05.json, data version sha256:8d75704b4e309a6276d87fd44d2ce5dee63679ec06e9f23fdb86a2a66200c337`.
- **Give every command the same `--manifest`.** It sets both the windows and the data version, the manifest's sha256.
- **Exit codes** are the Training core's: `train.py` 0 or 2; `selection.py` 0 with a winner, 1 when no candidate beats the baseline by 0.05, 2 on an error; the pull 0 or 2.
- **Afterwards,** DVC sees the pulled pair as modified, so going back to the git `dvc.lock`'s pair needs `dvc pull --force`.

**What it produces**

- The run folders and reports of the Training core, on the rolling windows: `Model-Development/runs/<run id>/` for each model and the `--reports-dir` folder for the selection. `bias.py` adds its report to the run folder.
- **A `windows (...)` line** from `train.py` and `selection.py`, naming the windows a run used and where they came from. On 2026-12-06 the first came with `--manifest`, the second without it, after `dvc pull --force`:

  ```
  windows (rolling, from the manifest of 2026-12-05 (last final label day 2026-12-02)): train 2015-01-01 to 2025-11-02; validation 2025-11-03 to 2026-11-02; test 2026-11-03 to 2026-12-02
  windows (fixed, training.csv's dates): train 2015-01-01 to 2023-12-31; validation 2024-01-01 to 2024-12-31; test 2025-01-01 to 2026-06-30
  ```

- **`run.json`** records `settings.split_policy`, `settings.splits`, `settings.manifest` (its `as_of`, `last_final_label_date`, sha256 and the two files' md5 and size) and `data_version`, the manifest's sha256.
- **MLflow tags** on each run: `split_policy`, `train_days`, `validation_days`, `test_days` and `data_version`.
- **The registry** records the windows of a model the workflow pushes (ADR-043 decision 1).

**Where results live**

- On a laptop: `Model-Development/runs/` (gitignored), and the MLflow experiment `model-training` in the local store `Model-Development/mlruns/` or on the server.
- From the model workflow: the run's artifacts and, for a model pushed on main, the registry ([Model registry: push, champion and rollback (M8)](#model-registry-push-champion-and-rollback-m8)).

**The code:** `scripts/training_data.py` (`rolling_windows`, the checks in `load_settings` and `load_table`, `windows_note`, `check_run_windows`) and the settings `split_policy`, `rolling_test_days` and `rolling_validation_days` in `config/training.csv`. The tests are in `tests/test_training_data.py`, `test_steps.py`, `test_registry.py`, `test_selection.py`, `test_train.py` and `test_bias.py`.

The operating steps (which windows a run used, each stop and its fix, changing the windows) are in the runbook's [Rolling split for retrains (#168, ADR-043)](../docs/runbook/training.md#rolling-split-for-retrains-168-adr-043).

## Hyperparameter tuning with Optuna (M6)

`tune.py` searches the settings of the three candidate models (logistic regression, XGBoost and LightGBM) with Optuna, on the train years only. `compare_tuned.py` then compares what it found with the starting values on validation 2024 (#109). Neither script changes the model that training builds. Tuned values become active only through a reviewed step, and on the current data version they did not beat the starting values. So every candidate, LightGBM (the selected model) included, trains with its starting values in `Model-Development/config/model_params.yaml` (see "Why the starting values stay active" below). Every command here was run on main on 2026-11-13 (macOS arm64, an Apple M4 with 10 cores). The full studies, `--activate` and the comparison ran with copies of `tuning.csv` and `training.csv` that wrote outside the repo, and reproduced the committed files: only the timings, the creation time and the git commit differed.

**What it does**

1. **One Optuna study per candidate.** Each study uses the TPE sampler with a fixed seed and a fixed number of trials, from `Model-Development/config/tuning.csv`. Trial 0 is the starting values, so every study compares tuning with them. For logistic regression, trial 0's `C` is the one its starting `C_grid` picks on the inner folds.
2. **Scored on the train years only.** A trial fits the model on the train rows (2015 to 2023, ADR-003) and scores it on the inner fold years 2019, 2022 and 2023 (`inner_fold_years` in `Model-Development/config/training.csv`). Each fold year is refit on the train days before it and scored at the threshold the shared rule picks on that year. The trial's value is the mean of these fold F1s, averaged over the trial seeds 0, 1 and 2: the seed alone moves one fit's fold F1 by a standard deviation of 0.0048 (LightGBM) and 0.0039 (XGBoost). Logistic regression has no seed and is fitted once. Validation 2024 and the test window never reach a trial, so 2024 still only picks the threshold and the winner.
3. **Confirmed on fresh seeds.** Trial 0 and the 5 best other trials are fitted again on seeds 10 to 14, which no trial used.
   - A setting is eligible only if its mean inner-fold log loss is at most 1.005 times trial 0's.
   - The eligible setting with the highest mean fold F1 is the candidate.
   - The candidate is an improvement only if its mean gain over trial 0, paired by seed, is more than 2 standard errors. Otherwise the starting values are kept.
   - Logistic regression has no seed, so it pairs the three fold years instead and fits nothing new. That is a weaker check.
4. **Compared on validation 2024.** `compare_tuned.py` runs M4's `selection.py`, unchanged, twice on the same data version: once with the starting values alone, and once with the improvements in `best_params.yaml` over them. For each tuned model it records both runs' 2024 metrics, the share of rows on which both make the same surge call, and a paired bootstrap over whole days (1,000 draws, seed 0: `bootstrap_resamples` and `bootstrap_seed` in `training.csv`) of the F1 and log loss gains, with 95% intervals. The test window is not compared.

The search space is `SPACES` in `Model-Development/scripts/tune.py`. Each range holds the starting value. Everything else keeps its starting value, including the number of trees (each fit's early stopping on the inner folds picks it) and `down_weight` in `training.csv`.

| Model | Setting | Range searched | Starting value |
|---|---|---|---|
| Logistic regression | `C` | 0.001 to 100, log scale | picked from `C_grid` |
| | `year_parts` | 3 to 24 | 12 |
| XGBoost | `learning_rate` | 0.01 to 0.15, log scale | 0.05 |
| | `max_depth` | 2 to 8 | 4 |
| | `min_child_weight` | 0.5 to 50, log scale | 5.0 |
| | `reg_lambda` | 0.01 to 20, log scale | 5.0 |
| | `subsample` | 0.65 to 1 | 0.8 |
| | `colsample_bytree` | 0.6 to 1 | 0.8 |
| LightGBM | `learning_rate` | 0.01 to 0.15, log scale | 0.05 |
| | `num_leaves` | 4 to 63, log scale | 15 |
| | `min_child_samples` | 20 to 200, log scale | 100 |
| | `reg_lambda` | 0.01 to 20, log scale | 5.0 |
| | `subsample` | 0.65 to 1 | 0.8 |
| | `colsample_bytree` | 0.6 to 1 | 0.8 |

**Configuration.** Every tuning setting is in `Model-Development/config/tuning.csv`:

| Setting | Value | What it sets |
|---|---|---|
| `models` | `logreg;xgboost;lightgbm` | the candidates to tune, one study each |
| `trials` | 80 | trials per study; trial 0 is the starting values and the first 10 are TPE's random start |
| `seed` | 0 | the seed of the TPE sampler and of the fANOVA importance |
| `trial_seeds` | `0;1;2` | the model seeds every XGBoost and LightGBM trial is fitted with |
| `confirm_seeds` | `10;11;12;13;14` | the fresh seeds of the confirmation; none may be a trial seed |
| `confirm_top` | 5 | how many best trials, besides trial 0, the confirmation fits again |
| `guard_ratio` | 1.005 | the log loss guard: a confirmed setting is eligible only at or below this times trial 0's inner log loss |
| `stable_se` | 2 | an improvement needs a mean paired gain of more than this many standard errors |
| `study_dir` | `Model-Development/tuning` | where both scripts write their files |
| `mlflow_experiment` | `model-tuning` | the MLflow experiment of the studies and of the comparison |

The training settings (splits, inner folds, threshold rule, bootstrap) come from `training.csv`, and the starting values from `model_params.yaml`. Keep any changed copy of `tuning.csv` outside `Model-Development/config`: the training stage depends on that folder, so a change there makes `dvc repro` rerun the selection.

**How to run it** (from the repo root, in the Python 3.12 venv of the Data Pipeline README's [Environment setup](../Data-Pipeline/README.md#environment-setup), whose requirements include `optuna==5.0.0`). Training's two data files must be in place: `dvc pull` fetches them (needs `gcloud auth application-default login`), or the Data Pipeline README builds them.

```bash
dvc pull Data-Pipeline/data/processed/labels.parquet Data-Pipeline/data/processed/features.parquet
python Model-Development/scripts/tune.py            # the three studies: about 45 minutes on a laptop, most of it LightGBM's
python Model-Development/scripts/compare_tuned.py   # the 2024 comparison: about 30 seconds
python Model-Development/scripts/model_params.py    # check the parameter files and print every candidate's values, tuned ones marked
```

| Option | Script | What it does |
|---|---|---|
| `--models 'logreg;lightgbm'` | `tune.py` | tune only these models (default: `models` in `tuning.csv`); quote the value, since `;` ends a shell command |
| `--trials N` | `tune.py` | trials per study instead of `trials`, for a timing or smoke run |
| `--activate` | `tune.py` | also copy `best_params.yaml` into `tuned_params.yaml`, the file training reads; off by default (see "Promote tuned values" below) |
| `--candidate FILE` | `compare_tuned.py` | the tuned values to compare (default: `best_params.yaml` in `study_dir`) |
| `--id NAME` | `compare_tuned.py` | the comparison's name, also the prefix of its run folders (default: the UTC time) |
| `--config FILE`, `--tuning FILE` | both | another `training.csv` or `tuning.csv` |

Both scripts exit 0 when they finish, and 2 on a bad setting, missing data or a failed check, printing `error:` and the reason.

**Every run rewrites the committed files in `Model-Development/tuning/`.** A narrowed run (`--models`, `--trials`) writes only its own models into `summary.json`, `importance.csv` and `best_params.yaml`, and `compare_tuned.py` writes a new `comparison.json`. To try the scripts and keep the committed files as they are, give them a copy of `tuning.csv` that writes to the gitignored `Model-Development/runs/`:

```bash
mkdir -p Model-Development/runs/tuning-check
sed -e 's#^study_dir,[^,]*#study_dir,Model-Development/runs/tuning-check#' \
    -e 's#^mlflow_experiment,[^,]*#mlflow_experiment,model-tuning-check#' \
    Model-Development/config/tuning.csv > Model-Development/runs/tuning-check/tuning.csv
python Model-Development/scripts/tune.py --tuning Model-Development/runs/tuning-check/tuning.csv --models lightgbm --trials 2
python Model-Development/scripts/compare_tuned.py --tuning Model-Development/runs/tuning-check/tuning.csv \
    --candidate Model-Development/tuning/best_params.yaml
```

The comparison names the committed `best_params.yaml` because a 2-trial study rarely confirms an improvement, and `compare_tuned.py` stops on a file that tunes no model. Its MLflow runs go to the experiment `model-tuning-check`, apart from the real studies.

**What it produces**

| File | Written by | What it holds |
|---|---|---|
| `Model-Development/tuning/<model>.json` | `tune.py` | one study (`logreg`, `xgboost`, `lightgbm`): the method, the data version, the git commit, the search space, every trial's settings and scores, and the confirmation. `tune.load_study` rebuilds the study from it, as M10 (#113) does. |
| `Model-Development/tuning/importance.csv` | `tune.py` | each setting's importance (fANOVA, seeded) for the inner-fold log loss and for the fold F1 |
| `Model-Development/tuning/summary.json` | `tune.py` | for each model: trial 0, the best trial, the confirmed candidate with its gain and standard error, and the decision |
| `Model-Development/tuning/best_params.yaml` | `tune.py` | the improvements' values that differ from the starting ones, in the `tuned_params.yaml` format; not active, since no training run reads it |
| `Model-Development/tuning/comparison.json` | `compare_tuned.py` | both selections' 2024 metrics for every model and, for a tuned model, the same-call share and the paired bootstrap |
| `Model-Development/config/tuned_params.yaml` | `tune.py --activate` only | the tuned values training reads; today it holds comments only, so it sets nothing |
| `Model-Development/runs/` (gitignored) | `compare_tuned.py` | the run folder of every model both selections train, and each selection's reports in `<id>-default-reports/` and `<id>-tuned-reports/` |

MLflow runs, in the experiment `model-tuning`:

- `tune-<model>`: one run per study, tagged with the data version, the git commit and the method. It logs trial 0's and the candidate's scores, the importances, the decision (a tag) and the study file.
- `tune-<model>-trial-<n>`: a child run for each trial, with its settings and scores (80 per study).
- `tune-<model>-confirm-trial-<n>`: a child run for each confirmed setting, with its gain, its standard error, and whether it is eligible and an improvement (6 per study).
- `tune-summary`: `summary.json`, `importance.csv` and `best_params.yaml`.
- `<UTC time>-tune-compare`: one run per comparison, with both selections nested in it. It logs the F1 and log loss gains with their intervals, the same-call shares and `comparison.json`.

**Where results live**

- **In git:** `Model-Development/tuning/` (the studies and the comparison, small text files) and `Model-Development/config/tuned_params.yaml`.
- **Gitignored:** `Model-Development/runs/`, the comparison's run folders and reports. Neither script writes `Model-Development/reports/`, the training stage's output.
- **MLflow:** the server when `MLFLOW_TRACKING_URI` names it, else the local store `Model-Development/mlruns/`, as for training ([MLflow tracking server (M1)](#mlflow-tracking-server-m1)). To browse the local store, run `mlflow ui --backend-store-uri sqlite:///Model-Development/mlruns/mlflow.db` and open http://localhost:5000 (add `--port 5001` when 5000 is taken).

**Reproducibility**

- **Seeds.** The sampler, the trial seeds, the confirmation seeds and the fANOVA importance all take their seeds from `tuning.csv`. A rerun on the same data version and platform gives the same trials and the same `best_params.yaml`. Only the timings (`seconds`), the creation time and the git commit change.
- **Data version.** Every file and every MLflow run records the data version (the sha256 of `Data-Pipeline/dvc.lock`, with LF line endings) and the git commit. The studies belong to the data they ran on: on a new data version, run both scripts again.
- **Platforms.** The committed studies come from macOS (arm64). XGBoost's fits differ slightly between platforms, so its study repeats exactly only on the same platform (runbook, [Hyperparameter tuning (#109)](../docs/runbook/training.md#hyperparameter-tuning-109), "Platforms").

**Current results.** The committed files are for data version `a719afeb`: studies of 2026-11-12, with 80 trials per model on 70,008 train rows.

| Model | Trial 0 fold F1 | Candidate fold F1 | Gain (SE) | Decision |
|---|---|---|---|---|
| Logistic regression | 0.2345 | 0.2499 (trial 50) | +0.0154 (0.0097) | starting values kept |
| XGBoost | 0.2636 | 0.2676 (trial 62) | +0.0040 (0.0026) | starting values kept |
| LightGBM | 0.2635 | 0.2797 (trial 62) | +0.0162 (0.0017) | improvement, written to `best_params.yaml` |

The XGBoost and LightGBM rows are scored on the confirmation seeds 10 to 14, and the logistic regression row over the three fold years. The setting that mattered most for the fold F1 (`importance.csv`) was `year_parts` for logistic regression (0.98) and `max_depth` for XGBoost (0.42). For LightGBM it was `colsample_bytree` (0.27), then `learning_rate` (0.22).

LightGBM on validation 2024 (`comparison.json`: 346 scored days, 8,304 rows):

| Metric | Starting values | Tuned |
|---|---|---|
| F1 | 0.343529 | 0.343675 |
| Precision / recall | 0.3100 / 0.3852 | 0.3137 / 0.3799 |
| Log loss | 0.146544 | 0.147811 |
| PR-AUC | 0.3368 | 0.3248 |
| Brier skill | 0.1611 | 0.1518 |
| tp / fp / fn | 146 / 325 / 233 | 144 / 315 / 235 |
| Trees (picked by early stopping) | 88 | 265 |

The other models are not tuned, so both runs give them the same numbers. LightGBM wins both selections.

**Why the starting values stay active**

- **Nothing is activated.** `tuned_params.yaml` sets nothing, so every candidate trains with its starting values. The selected model is therefore the default LightGBM.
- **The gain did not carry over to 2024.** LightGBM's F1 gain is +0.000146. Its 95% interval, [-0.0161, +0.0148], holds zero, and the tuned version came out ahead in 49.6% of the draws. Its log loss is worse by 0.00127 (interval [+0.00005, +0.00274]). The two versions make the same call on 99.1% of the rows.
- **The gain fades in recent years.** On the train folds it is +0.0348 in 2019, +0.0188 in 2022 and -0.0050 in 2023, the fold closest to 2024.
- **Promotion is a reviewed step.** The tuned values stay in `best_params.yaml` as evidence.

**Promote tuned values**, only after a PR reviews a comparison that favors them:

1. `python Model-Development/scripts/tune.py --activate` runs the studies again and copies `best_params.yaml` into `tuned_params.yaml`.
2. `python Model-Development/scripts/model_params.py` checks the file and marks the tuned values.
3. Run the training stage in the training image, then commit `tuned_params.yaml` with `Model-Development/dvc.lock`.

**Code**

- `scripts/tune.py`: the studies, the confirmation, the search space (`SPACES`) and `load_study`.
- `scripts/compare_tuned.py`: the comparison on validation 2024.
- `scripts/model_params.py`: the check of `model_params.yaml` and `tuned_params.yaml`.
- `config/tuning.csv`, `config/model_params.yaml` (the starting values) and `config/tuned_params.yaml` (the tuned values training reads).
- `tests/test_tune.py` (the settings, the search spaces, the confirmation rule, a 2-trial run, that no validation or test row reaches a trial, and that the same seed gives the same studies) and `tests/test_compare_tuned.py` (the comparison), both in the full test suite.

The operating steps, with the exact commands of the promotion, are in the runbook's [Hyperparameter tuning (#109)](../docs/runbook/training.md#hyperparameter-tuning-109).

## Model bias check (M7)

The bias part of model selection (#110, ADR-033). It checks every candidate against ADR-026's fairness gate on validation, picks the winner after that check, and reports how the model does for the groups #32 found. Every command here was run on main at `2afe4bc` on 2026-11-14 (macOS arm64, Docker Desktop), on data `a719afeb`.

**What it does**

- **Gates on poverty.** The gate compares recall on validation surge days between the two ACS poverty groups of `config/poverty_groups.csv`. Groups with fewer than 5 surges are pooled, and the gap must be at most 0.15. All of it comes from `config/gates.csv` through `gates.evaluate()`, so the check and `gates.py` use one definition.
- **Picks the winner after bias.** In the model workflow, `step_evaluate.py` ranks the candidates by validation F1 and picks the first whose gate passes. `gates.py` still decides promotion.
- **Reports the other groups, not gated:** people of color, limited English, flood zone and each neighborhood, on validation and test, with Fairlearn's `MetricFrame`. It also shows the higher-poverty group in two parts, student areas and the rest (#126).
- **Checks ADR-026's reopen conditions,** and reports them for the gate's owner without blocking promotion.
- **States the residual reporting bias:** storm requests per 1,000 residents a year by poverty group, which the labels still carry.

**How to run it** (from the repo root, after the data pull; the runbook's "Model bias check (#110, ADR-033)" has the details):

```bash
docker build -f Model-Development/Dockerfile -t brt-train:local .
A=$(mktemp -d); export IMAGE=brt-train:local ARTIFACTS_DIR=$A
for s in pull_data train evaluate; do bash .github/scripts/in_image.sh python Model-Development/scripts/steps/step_$s.py --artifacts artifacts || break; done
bash .github/scripts/in_image.sh python Model-Development/scripts/bias.py --run Model-Development/runs/ci-lightgbm   # validation and test, for one run
```

After a change to #32's groups or the static layers, rewrite `config/slice_groups.csv` on the host (the runbook's "Regenerate `slice_groups.csv`" has the drift test and the `select` stage refresh):

```bash
python Data-Pipeline/scripts/model_groups.py
```

On this data version every candidate passes: LightGBM 0.043, XGBoost 0.046, logistic regression 0.015. LightGBM, the best validation F1 (0.3435), is selected, and `gates.py` gives `promote`. The neighborhood reopen condition holds for West End and Fenway on validation. ADR-026's owner decided not to reopen (ADR-026, note of 2026-11-12).

**What it produces**

- `bias.json` (the gate, every group's numbers, the reopen conditions and the reporting bias), `bias_slices.csv`, `bias_report.md` and `bias_recall.png` (validation recall by group, the gated groups dark, with a line at the best gated recall minus the limit).
- In the workflow: the winner's validation report in `artifacts/bias/`, and `evaluation.json` with each candidate's gap and how the winner was chosen.
- In MLflow: the same files in the winner's run under `bias/`, the tags `bias_gate`, `bias_reopen_neighborhoods` and `bias_reopen_two_parts`, and the metric `validation_worst_group_recall_gap`.

**Where results live**

- **Workflow runs:** the `model-artifacts` upload of each model workflow run (`bias/`, `evaluation.json`, `metrics.json`).
- **A `bias.py` run:** the run folder `Model-Development/runs/<run id>/` (gitignored), or `--out-dir`.
- **MLflow:** the `model-training` experiment, in the winner's run.
- **The per-group numbers on this data version** are in ADR-033's "Results".

**Code**

- `scripts/bias.py`: the check, the slicing, the report and the CLI.
- `scripts/steps/step_evaluate.py`: selection after bias in the workflow.
- `scripts/gates.py`: `gates.evaluate()` and `gates.poverty_groups()`, the one reader of `poverty_groups.csv`.
- `config/slice_groups.csv`: the reported groups, written by `Data-Pipeline/scripts/model_groups.py` from #32's code, since the image has neither geopandas nor the static layers.
- `tests/test_bias.py` and `tests/test_steps.py`. In Data-Pipeline, `tests/test_bias_slicing.py` has the drift test for `slice_groups.csv`, which skips without the static layers, as in CI.

## Model registry: push, champion and rollback (M8)

The last steps of the model workflow on main (#111, ADR-006). They register each winning model as a version in project 2's Vertex AI Model Registry, compare it with the current champion, and promote it only when ADR-026's gates say so. A person can roll the champion back with one command. Vertex AI is the only registry; MLflow tracks runs only. Every command here was run on main at `c87bffb` on 2026-11-15 (macOS arm64, Docker Desktop), on data `a719afeb`, against the live registry, except `rollback`, which moves the live champion.

**What it does**

- **One model, many versions.** Every push is a new version of `surge-forecast`. Three aliases say what each version is: `candidate` (the newest push), `production` (the champion) and `previous` (what a rollback restores). Vertex's own `default` alias is never used.
- **Re-scores the champion first.** `rescore` downloads the `production` version's files, checks `model.joblib` against the sha256 in its `metadata.json`, and scores it on this data version's validation rows with the shared threshold rule. The result is the `champion` block of the gates input, so `gates.py` compares both models on the same rows.
- **Pushes the winner.** `push` uploads the winner's files and a `metadata.json` (metrics, data version, git commit, MLflow run id, training image digest, the train, validation and test windows, the `gates.csv` sha256 and every file's sha256) to a new folder in the model bucket, registers the version with the alias `candidate`, and tags the MLflow run with the version. It pushes only on the gate decisions `promote` and `keep_champion`, and refuses a run trained on a tree with uncommitted changes.
- **Promotes by the rollback rule.** `promote` moves `production` to the pushed version, and `previous` to the old champion, only on `promote`. If moving `production` fails, it puts `previous` back.
- **Never overwrites.** The bucket folder is `<run id>/<MLflow run id>/`, new for every training run, and `ci-writer` can create objects but not delete them, so every version's files stay in place for a rollback.
- **Fails loudly on main, skips elsewhere.** Without project 2 access the steps log `skipped` and exit 0, so a pull request or a laptop run stays green. On main they pass `--require-access`: no access, or a 401 or 403 after the first call, exits 2 and Slack names the step.

**How to run it**

In the workflow, on every push to main (`.github/workflows/model.yml`): `step_rescore_champion.py`, then `gates.py`, `step_reload_check.py`, `step_registry_push.py` and `step_set_champion.py`. Only these three registry steps get `ci-writer`'s credentials (ADR-035).

Before them, the workflow builds the training image and checks it against `Model-Development/requirements.lock` (#155): every package of the image that version 1 was trained in, transitive ones included, which the Dockerfile installs with `-c`. The step "Check the image against the lock" diffs the built image's `pip freeze` against the lock, so the champion is re-scored with the libraries it was trained with until the lock changes; a lock change is where re-scoring an old model can fail (runbook, "The champion loads with today's libraries"). On main the image is then pushed to `brt-images` (main only), and the push writes the registry digest to `artifacts/image_digest.txt`, which `step_registry_push.py` records as the version's container image. The runbook's "Training image package lock (#111)" has the check and how to change a package.

On a laptop, the local chain in CLAUDE.md runs the same steps in the training image. Without `MOUNT_GCP_CREDENTIALS=1` it has no credentials, so the registry steps skip and nothing is written to project 2. Run this way, LightGBM won with validation F1 0.3435 (seasonal baseline 0.1219), the reload check passed (8,304 validation rows, largest probability difference 0), and each registry step logged `skipped: no project 2 access`. Before its skip line the push step also prints `::warning::artifacts/image_digest.txt holds no registry digest of us-east1-docker.pkg.dev/boston-resilience-twin-p2/brt-images/brt-train: None; the version names the image without a digest`: the local chain builds no registry image, so there is no digest (on main a missing digest is an error instead). With no champion block, `gates.py` gives `promote`.

From the repo root, after `gcloud auth application-default login` (the runbook's "Model registry (#111, ADR-006)" has every option and failure case). Two things to know when running them on the local chain's output (`$A` is its `ARTIFACTS_DIR`):

- `push` reads the winner's run folder from `training.csv`'s `runs_dir`, `Model-Development/runs/`, but the chain writes its runs to `$A/runs/`. Copy them first, `cp -R "$A/runs/." Model-Development/runs/` (gitignored), or the dry run stops with `cannot read the run record .../Model-Development/runs/ci-lightgbm/run.json` and exit 2. With the copy and `GITHUB_SHA` set, `push --gate-report "$A/gate_report.json" --evaluation "$A/evaluation.json" --dry-run` printed the plan and exited 0 (2026-11-16).
- `rescore` writes the champion into its `--metrics` file in place. Run it on a copy of `$A/metrics.json` if the chain's own gates input should stay as the chain left it.

```bash
python Model-Development/scripts/registry.py status                           # every version and its aliases
python Model-Development/scripts/registry.py rescore --metrics <gates input>  # the champion on this data version
python Model-Development/scripts/registry.py push --gate-report <gate report> --evaluation <evaluation.json> --dry-run   # the plan, no calls
python Model-Development/scripts/registry.py rollback [--to <version>]        # a person only
python Model-Development/scripts/lock_check.py                                # the code each dvc.lock recorded
```

Before the first push, `status` printed `no registry model named 'surge-forecast' yet` and `rescore` wrote `"champion": null` with the reason `no version holds production`; both exit 0. The dry run prints the version it would register (labels `model: lightgbm`, `gate_decision: promote`, `data_version: a719afeb...`, the git commit, and the folder `gs://boston-resilience-twin-p2-models/surge-forecast/ci-lightgbm/<MLflow run id>/`) and exits 0. `lock_check.py` prints `159 tracked dependencies match`.

The first two runs on main:

| Run | Champion before | Gates | Registry |
|---|---|---|---|
| 43749795990, attempt 2 (`b42316c`) | none | `promote`: F1 0.3435 against the seasonal baseline's 0.1219 (margin 0.22, at least 0.05), recall gap between the poverty groups 0.043 (at most 0.15) | version 1, then `production` |
| 43758289814 (`c87bffb`) | version 1, re-scored: tp 146, fp 325, fn 233 at threshold 0.0960 | `keep_champion`: both gates pass, but F1 0.3435 does not beat the champion's 0.3435 | version 2 `candidate`; version 1 stays `production` |

`status` with a laptop login, a snapshot after the second run (`c87bffb`, 2026-11-15):

```text
$ python Model-Development/scripts/registry.py status
version    2  candidate                    lightgbm  data a719afeb9695 commit c87bffbbf58c gates keep_champion 2026-11-15T20:31:49.826747Z
version    1  default,production           lightgbm  data a719afeb9695 commit b42316cc985a gates promote       2026-11-15T20:18:10.470870Z
```

Before #175, every later merge that touches `Model-Development/` retrained and pushed again, so `status` grew by a version each time: the merges of #151, #155, #150 and #148 added versions 3 to 6, each `keep_champion` against version 1 with the same re-scored numbers (main run 43792327977 registered version 6). Since #175 a retrain whose `model.joblib` equals the champion's registers nothing (runbook, [Model registry (#111, ADR-006)](../docs/runbook/training.md#model-registry-111-adr-006)).

**Rollback, exercised live** (2026-11-16, a laptop login, on versions 1 to 5). Versions 1 and 2 held the same `model.joblib`, and nothing served from the registry then (deploys have followed the `production` alias since ADR-042), so only aliases moved, and the second command put `production` back on version 1:

```text
$ python Model-Development/scripts/registry.py status
version    5  candidate                    lightgbm  data a719afeb9695 commit 19802e00d942 gates keep_champion 2026-11-16T01:10:11.182272Z
version    4  -                            lightgbm  data a719afeb9695 commit d7001731c288 gates keep_champion 2026-11-16T00:36:33.476433Z
version    3  -                            lightgbm  data a719afeb9695 commit 23ce40934d80 gates keep_champion 2026-11-16T00:22:49.226929Z
version    2  -                            lightgbm  data a719afeb9695 commit c87bffbbf58c gates keep_champion 2026-11-15T20:31:49.826747Z
version    1  default,production           lightgbm  data a719afeb9695 commit b42316cc985a gates promote       2026-11-15T20:18:10.470870Z
$ python Model-Development/scripts/registry.py rollback --to 2
rolled back: production moved from version 1 to 2
$ python Model-Development/scripts/registry.py status
version    5  candidate                    lightgbm  data a719afeb9695 commit 19802e00d942 gates keep_champion 2026-11-16T01:10:11.182272Z
version    4  -                            lightgbm  data a719afeb9695 commit d7001731c288 gates keep_champion 2026-11-16T00:36:33.476433Z
version    3  -                            lightgbm  data a719afeb9695 commit 23ce40934d80 gates keep_champion 2026-11-16T00:22:49.226929Z
version    2  production                   lightgbm  data a719afeb9695 commit c87bffbbf58c gates keep_champion 2026-11-15T20:31:49.826747Z
version    1  default                      lightgbm  data a719afeb9695 commit b42316cc985a gates promote       2026-11-15T20:18:10.470870Z
$ python Model-Development/scripts/registry.py rollback --to 1
rolled back: production moved from version 2 to 1
$ python Model-Development/scripts/registry.py status
version    5  candidate                    lightgbm  data a719afeb9695 commit 19802e00d942 gates keep_champion 2026-11-16T01:10:11.182272Z
version    4  -                            lightgbm  data a719afeb9695 commit d7001731c288 gates keep_champion 2026-11-16T00:36:33.476433Z
version    3  -                            lightgbm  data a719afeb9695 commit 23ce40934d80 gates keep_champion 2026-11-16T00:22:49.226929Z
version    2  -                            lightgbm  data a719afeb9695 commit c87bffbbf58c gates keep_champion 2026-11-15T20:31:49.826747Z
version    1  default,production           lightgbm  data a719afeb9695 commit b42316cc985a gates promote       2026-11-15T20:18:10.470870Z
```

Both rollbacks exited 0. `rollback --to` moves only `production`: no version held `previous` before, and none did after.

`rescore` on the laptop chain's gates input gives the same champion numbers as the main run (`champion version 1 on sha256:a719afeb9695: tp 146 fp 325 fn 233 (threshold 0.0960)`), and `gates.py` then gives `keep_champion`. Vertex puts `default` on the first version by itself; nothing reads it.

**What it produces**

- **In the registry:** a version of `surge-forecast` whose container image is the training image by digest, with labels for the model, git commit, MLflow run id, gate decision and the first 32 hex characters of the data version, `gates.csv` and gate report sha256 values. The description has the validation F1 and where the files are.
- **In the model bucket:** `gs://boston-resilience-twin-p2-models/surge-forecast/<run id>/<MLflow run id>/` with `model.joblib`, `metrics.json`, `run.json`, `validation_counts.json`, `evaluation.json`, the gate report and `metadata.json`.
- **In the workflow artifacts:** `champion_rescore.json`, `gate_report.json`, `push.json` (the push record `promote` reads, or `{"skipped": ...}` without access), `registry.json` (the version as `<model resource>@<version id>`, null when skipped, with the image digest and stamps) and `promotion.json`.
- **In MLflow:** the tags `registry_model` and `registry_version` on the winner's run, when MLflow answers.

**Where results live**

- **What serves now:** `registry.py status`, or the Vertex AI Model Registry in the console for project 2 (`boston-resilience-twin-p2`, us-east1).
- **A version's files and full record:** the bucket folder its description names, `metadata.json` first.
- **Each workflow run:** the `model-artifacts` upload of the model workflow run.

**Code**

- `scripts/registry.py`: `push`, `promote`, `rollback`, `status` and `rescore`.
- `scripts/vertex_client.py`: the Vertex AI and Cloud Storage REST calls through google-auth, with the quota project for a user login only.
- `scripts/lock_check.py`: the git-tracked dependencies of both `dvc.lock` files against the tree (CI runs it after lint).
- `scripts/steps/step_rescore_champion.py`, `step_registry_push.py` and `step_set_champion.py`: the workflow's calls.
- `registry/registry.csv`: project, region, model name, bucket, serving image and aliases. It is outside `config/` so a registry setting does not retrain the model.
- `tests/test_registry.py`, `tests/test_vertex_client.py`, `tests/test_lock_check.py` and `tests/test_steps.py`.

## Model CI/CD pipeline and training image

Every change to the model code or its data inputs trains the baseline and the candidates in a pinned Docker image, picks the winner after the bias check, applies the promotion gates and checks that the saved model reloads (#112, #123). On main it also registers the winner in Vertex AI Model Registry and keeps or changes the champion (#111). The workflow is [`.github/workflows/model.yml`](../.github/workflows/model.yml); the image is built from [`Model-Development/Dockerfile`](Dockerfile), whose base `python:3.12.13-slim` is pinned by digest and whose packages are installed with `-c requirements.lock` (#155; the runbook's "Training image package lock (#111)"). One check, `model-ci`, must pass before a pull request merges. The local commands below were run on branch `123-m9-docs` at `32470df` (main at `d700173` merged in) on 2026-11-15 (Linux, Docker 29.9.3), in a fresh clone. The CI facts are from main's run 43781040573 (`d700173`, success, 5 minutes 26 seconds, gates: `keep_champion`).

| When | What runs | How it ends |
|---|---|---|
| Pull request that changes `Model-Development/`, `model.yml`, `.github/scripts/in_image.sh`, `.github/scripts/pull_training_data.py`, `Data-Pipeline/dvc.lock` or `Data-Pipeline/config/feature_catalog.csv` | Pull the data as `ci-reader`, build the image and check it against the package lock, train, evaluate, gates, reload check, upload the artifacts | A failed gate only warns and Slack says "gate failed"; `model-ci` still passes. An error fails it. Nothing is pushed and no registry step runs |
| Push to main with such a change (or a manual dispatch, which always runs) | The same, as `ci-writer`, plus: the image is pushed right after the build and its lock check; the champion re-score runs before the gates; after the gates and the reload check come the registry push and the champion step | A failed gate fails the run, so the reload check, the registry push and the champion step do not run; the image is already pushed and the re-score has run. A registry call that project 2 refuses fails the run. Slack says "training complete" or why not |
| Any change outside those paths | `changes` only; `pipeline` is skipped | `model-ci` passes |

**Which data it trains on** (#167, ADR-046). A dispatch's `manifest` (refused on main until go-live), else `DATA_SOURCE` in `model.yml`: `dvc_lock` until go-live, the files the git `Data-Pipeline/dvc.lock` names, as the block below pulls them; `manifest` after it, the latest data manifest the evening run wrote. There is no fallback between the two. [Training data: a manifest or the git dvc.lock (D13)](#training-data-a-manifest-or-the-git-dvclock-d13) below has the details and a local run on a manifest.

**Prerequisites.** Python 3.12 (ADR-013) with `uv`, Docker, DVC 3.67.1 with dvc-gs 3.1.0 (`requirements-pull.txt`, the versions `model.yml` installs) and `jq`. Reading CI also needs `gh` (2.46.0 here) logged in, and listing images needs `gcloud` with read access to project 2.

**Access.** The training data is in a private bucket (`gs://boston-resilience-twin-data/dvc`); the repo holds pointers only. `dvc pull` needs Google application default credentials of an account the bucket admits (the `gcloud auth application-default login` line below; the [Data-Pipeline README](../Data-Pipeline/README.md#dvc-and-reproducibility) has more on DVC access). With no usable credentials it prints `ERROR: failed to connect to gs ... Anonymous caller does not have storage.objects.get access ... 401` and exits 1. A reader without access can still build the image, validate the gates in it, and run the tests (698 passed in 134 s on a fresh clone with no data); they cannot run the chain, which reads the labels and features. Rebuilding the data from public sources is in the Data-Pipeline README.

**How to run it locally** (from the repo root; the block runs what a pull request runs, in about 90 s after the build):

```bash
uv venv --python 3.12 --seed .venv && source .venv/bin/activate
pip install -r Model-Development/requirements-pull.txt
gcloud auth application-default login   # opens a browser, once per machine
dvc pull Data-Pipeline/data/processed/labels.parquet Data-Pipeline/data/processed/features.parquet
docker build -f Model-Development/Dockerfile -t brt-train:local .
(   # a subshell: a failed step stops the block and names itself, and your shell stays open
  set -eu
  export IMAGE=${IMAGE:-brt-train:local} ARTIFACTS_DIR=$(mktemp -d)
  echo "artifacts in $ARTIFACTS_DIR"
  run() { bash .github/scripts/in_image.sh python "$@" || { echo "FAILED: $1 (exit $?)" >&2; exit 1; }; }
  for s in pull_data train evaluate; do
    run Model-Development/scripts/steps/step_$s.py --artifacts artifacts
  done
  run Model-Development/scripts/gates.py --metrics artifacts/metrics.json --out artifacts/gate_report.json
  echo "gates exit 0"
  run Model-Development/scripts/steps/step_reload_check.py --artifacts artifacts
  jq '.decision, .f1_gate.reason, .fairness_gate.reason' "$ARTIFACTS_DIR/gate_report.json"
)
```

Only the two parquet files are pulled (a bare `dvc pull` is about 2.26 GB). `in_image.sh` mounts them, the feature catalog, `dvc.lock` and `Model-Development/config` read-only, and `$ARTIFACTS_DIR` as `artifacts`. A step that exits non-zero prints `FAILED: <the script> (exit <code>)` and stops the block, so the gates never run after a failed step; a gate that fails (exit 1) stops it the same way, as it does on main. Good output ends with `gates exit 0`, `reload check ok: lightgbm, 8304 validation rows, largest probability difference 0 (tolerance 1e-09)` and `"promote"`, margin `0.221623` and gap `0.043454` on data version `a719afeb`; the margin and gap are the numbers CI printed on main (run 43781040573). The decision is `promote` here because nothing is re-scored locally, so the candidate is judged against the baseline alone; on main the re-score found the champion, version 1, and the decision was `keep_champion`.

The block leaves out the three main-only steps, `step_rescore_champion`, `step_registry_push` and `step_set_champion`. They run only in CI on main (run 43781040573), with `ci-writer`'s credentials. In the image on a laptop they have none: `in_image.sh` mounts a credentials file only when `MOUNT_GCP_CREDENTIALS=1`, and without it a Google credentials lookup in the image finds nothing, so those steps would skip or stop. Do not set the flag to try them; the runbook's [Model registry (#111, ADR-006)](../docs/runbook/training.md#model-registry-111-adr-006) says when it is right and why it must not be set for any other step. The tests:

```bash
pip install -r Data-Pipeline/requirements.txt
python -m pytest Model-Development/tests            # 698 passed in about 130 s
docker compose run --rm --build test                # the full suite with coverage: 1756 passed, 2 skipped, 5 min 6 s in CI
docker build -f Model-Development/Dockerfile -t brt-train:local . && docker run --rm brt-train:local python Model-Development/scripts/gates.py --validate-config
```

The `docker compose` line is the full suite, in the Airflow image with Python 3.12 and the DAG tests, and the same command the `Lint and test (Python 3.12)` check runs (`ci.yml`, run 43781040867 on `d700173`, success, with the numbers above). The `pytest` line runs the Model-Development tests alone.

**What it produces** (in `$ARTIFACTS_DIR`; CI uploads the same folder):

| File | Written by | Meaning |
|---|---|---|
| `manifest.json` | the workflow's pull | The data manifest the run trained on, its exact bytes; absent for a run from the git `dvc.lock` |
| `data_version.txt` | `step_pull_data` | The data version every later step checks: the sha256 of `manifest.json`, or without one of `Data-Pipeline/dvc.lock` |
| `runs/ci-<model>/` | `step_train` | Per model (`seasonal`, `logreg`, `xgboost`, `lightgbm`): `predictions.parquet`, `metrics.json`, `validation_counts.json`, `run.json`, and `model.joblib` for the three candidates |
| `mlruns/` | `step_train`, `step_evaluate` | MLflow's local store (`MLFLOW_TRACKING_URI` stays empty); the compose server is not used |
| `metrics.json`, `evaluation.json` | `step_evaluate` | The gates' input (validation counts, per-group counts); the winner, the ranking and why it was chosen. On main `step_rescore_champion` rewrites `metrics.json` with the `champion` block |
| `bias/` | `step_evaluate` | The winner's validation bias report: `bias_report.md`, `bias.json`, `bias_slices.csv`, `bias_recall.png` (ADR-033) |
| `gate_report.json` | `gates.py` | The decision (`promote`, `keep_champion`, `blocked`, `error`), both gates with their numbers, and the sha256 of the gate files |
| `reload_check.json` | `step_reload_check` | Rows compared and the largest probability difference after reloading the winner |
| `champion_rescore.json` | `step_rescore_champion` (main only) | What `registry.py rescore` did: the `champion` block (tp, fp, fn, data version, model version; null with no champion), the model name, the bucket folder of the champion's files, the data version it was trained on, the threshold and the number of rows scored |
| `push.json` | `step_registry_push` (main only) | The push record `registry.py push --out` writes: `model_name`, `version_id`, `version`, `alias` (`candidate`), `files_uri` and each file's `gs://` URI, `metadata` (the stamps stored with the model) and `mlflow_tagged`; `{"skipped": ...}` when the push skipped; `unchanged` (the champion's version id), `alias` `production`, `model_sha256`, `metadata` and `reason`, with no `version_id`, when the winner's `model.joblib` is the champion's and nothing was registered (#175) |
| `registry.json` | `step_registry_push` (main only) | The version stamps in one file: `model_version` (null when skipped or unchanged), `pushed`, `skipped` or `unchanged` when nothing was registered, `model` (name, path, sha256), `data_version`, `git_commit`, `mlflow_run_id`, `image_digest`, `gates_sha256`, `fairness_group_sha256`, `windows`, `decision`, `files_uri` |
| `promotion.json` | `step_set_champion` (main only) | The record `registry.py promote --out` writes: `challenger`, `champion_before`, `previous_before`, `decision` (`promote` or `keep_champion`), `champion` after the step, `decided_utc`, and `previous` when the champion changed; `{"skipped": ...}` when the push skipped; `decision` `keep_champion`, `champion` and `unchanged: true` when the push registered nothing because the winner is the champion's model file (#175) |
| `champion.json` | `step_set_champion` (main, decision `promote` only) | `action` ("set champion"), `model_name`, `model_version` and `previous`. Absent on `keep_champion` |
| `image_digest.txt` | the workflow | The registry digest on main; the local image ID on a pull request |

The four main-only files are not written by the local block. Run 43781040573 wrote `champion_rescore.json` (champion version 1, tp 146, fp 325, fn 233, 8304 rows, threshold 0.0959946834206164, the same data version `a719afeb`), `push.json` (version 4 of `projects/570429679915/locations/us-east1/models/586684011418484736`, alias `candidate`, files under `gs://boston-resilience-twin-p2-models/surge-forecast/ci-lightgbm/5458ee71773846bd9864982128a880d9/`, `mlflow_tagged: true`), `registry.json` (`pushed: true`, `model_version` ending `@4`, `git_commit` `d7001731c28802e4b33feaec0b77acb32a63375b`, `image_digest` `...brt-train@sha256:b2eb79f21a21936fde9e6e191e63bc9d819f191dc0f628c8864e4d402365fa82`, `decision` `keep_champion`) and `promotion.json` (`challenger` 4, `champion_before` 1, `champion` 1, `decision` `keep_champion`, `previous_before` null). It wrote no `champion.json`, so that file's fields come from `step_set_champion.py`, not from a run.

`reports/` in the folder stays empty: `selection.py` is not run here.

**Where results live:**

| Output | Location | How to find it | Kept |
|---|---|---|---|
| Artifacts above | GitHub artifact `model-artifacts` of the run | `gh run list --workflow model.yml --branch main --limit 5`, then `D=$(mktemp -d); gh run download <run id> -D "$D"` | 90 days (run 43781040573 expires 2027-02-14) |
| Image | `us-east1-docker.pkg.dev/boston-resilience-twin-p2/brt-images/brt-train:<git sha>` | `gcloud artifacts docker images list us-east1-docker.pkg.dev/boston-resilience-twin-p2/brt-images/brt-train --include-tags`. A run's image is the digest in its `image_digest.txt`: the tag points to the newest push of that commit, so a dispatch or rerun on the same commit moves it and leaves the earlier image untagged | Kept, tagged or not: the cleanup policy (#176) never deletes a `brt-train` image, since a deploy scores the fixture in the one its version records |
| Registered version (main only) | Vertex AI Model Registry, project 2, model `surge-forecast`; files in `gs://boston-resilience-twin-p2-models/surge-forecast/<run id>/<MLflow run id>/` | `gcloud ai models list-version 586684011418484736 --region=us-east1 --project=boston-resilience-twin-p2`; the runbook's "Find the image a run pushed" and "Model registry (#111, ADR-006)" | Until deleted; run 43781040573 registered version 4 |
| Run log, job summary | The run's page on GitHub | `gh run view <run id>` | 90 days |
| Slack message | The channel behind the `SLACK_ALERT_WEBHOOK` secret | Failures and main runs only | Slack's |

**Exit codes.** Steps exit 0 (ok) or 2 (pipeline failed); only `gates.py` exits 1 (a gate failed, decision `blocked`) and also 2 (it cannot evaluate, decision `error`).

| Code | On a pull request | On main |
|---|---|---|
| 0 | Reload check; `model-ci` passes | Reload check, then the registry push and the champion step |
| 1 | Warning in the log and job summary, Slack "gate failed", run stays green | The run fails, nothing after the gates runs (no reload check, registry push or champion step), Slack "gate failed". The image was already pushed and the champion re-score has run |
| 2 | The run and `model-ci` fail, Slack "pipeline failed" with the step | The same; also a registry step that project 2 refuses (below) |

Fixing a failed gate never means editing `gates.csv`: ADR-026 froze it.

**Registry steps (main only).** Three steps call `Model-Development/scripts/registry.py` (#111, ADR-006) with `ci-writer`'s credentials file, the only steps that get one (ADR-035). `step_rescore_champion.py` scores the version holding the `production` alias on this data version before the gates and writes it into `metrics.json` as `champion` (null with none). After the gates and the reload check, `step_registry_push.py` registers the winner as a new version of `surge-forecast` with the alias `candidate`, and `step_set_champion.py` moves `production` to it only on the decision `promote`. On main they run with `--require-access`: a refused project 2 call, a missing `GITHUB_SHA` or a missing registry digest of the image fails the run with exit 2, where off main the push skips with a log line. Run 43781040573 shows the whole path: the re-score found version 1, the gates decided `keep_champion` (the candidate's F1 0.343529 equals the champion's, so it did not beat it), version 4 was registered as `candidate`, and the champion stayed version 1. The procedures, aliases, rollback and failures of the registry are in the runbook's [Model registry (#111, ADR-006)](../docs/runbook/training.md#model-registry-111-adr-006) and are not repeated here.

**Links.** [ADR-026](../docs/decisions/ADR-026-promotion-gates.md) (gates), [ADR-028](../docs/decisions/ADR-028-model-pipeline-workflow.md) (workflow shape), [ADR-032](../docs/decisions/ADR-032-model-pipeline-real-steps.md) (real steps, image, identities), [ADR-033](../docs/decisions/ADR-033-model-bias-check.md) (bias check), [ADR-006](../docs/decisions/ADR-006-model-registry.md) (registry), [ADR-035](../docs/decisions/ADR-035-registry-step-credentials.md) (credentials of the registry steps), [ADR-046](../docs/decisions/ADR-046-live-data-versions.md) (live data versions, amending ADR-032's data pull); the operating steps are in the runbook's [Model CI/CD pipeline (#123)](../docs/runbook/model-ci.md#model-cicd-pipeline-123).

### Training data: a manifest or the git dvc.lock (D13)

**What it does** (#167, [ADR-046](../docs/decisions/ADR-046-live-data-versions.md)). The workflow's step "Pull the training data" runs [`.github/scripts/pull_training_data.py`](../.github/scripts/pull_training_data.py) on the runner, before the image is built. It picks the two files training reads and the run's data version:

| The run gets | It trains on | Its data version |
|---|---|---|
| A dispatch's `manifest` (on main only after go-live) | That manifest's `labels.parquet` and `features.parquet` | `sha256:` plus the sha256 of the manifest's bytes |
| `DATA_SOURCE: manifest`, after go-live | `manifests/latest.json`, which must be byte-identical to its dated file | The same |
| `DATA_SOURCE: dvc_lock`, until go-live | The two files the git `Data-Pipeline/dvc.lock` names, the reference backtest | The sha256 of `Data-Pipeline/dvc.lock`, as before #167 |

From a manifest, each file comes from the md5's object in the DVC remote and must have the manifest's md5 and size. Both are checked before either replaces its file in `Data-Pipeline/data/processed/`, so a failed download or check leaves the old pair. The replace itself is two renames: a failure between them can leave new labels beside old features until the next pull (runbook, below). With `split_policy` `rolling` in `training.csv`, the manifest also rolls the windows (ADR-043). A manifest's data version is the `data_version` of the forecasts that evening's run served, so a model trained on it can be traced to them.

**How to run it locally on a manifest.** The block above, with the manifest's pull in place of `dvc pull`, and `--manifest` for every step that records or reads the data version, as `model.yml` does. It needs the same prerequisites and access. The pull reads the bucket with the same application default credentials; `gcloud storage ls` uses gcloud's own login (`gcloud auth login`), whose account also needs read access to the project 1 data bucket:

```bash
source .venv/bin/activate && pip install -r Model-Development/requirements-pull.txt
gcloud storage ls gs://boston-resilience-twin-data/manifests/
export ARTIFACTS_DIR=$(mktemp -d)
python .github/scripts/pull_training_data.py --source manifest --out "$ARTIFACTS_DIR/manifest.json"
docker build -f Model-Development/Dockerfile -t brt-train:local .
(
  set -eu
  export IMAGE=${IMAGE:-brt-train:local}
  run() { bash .github/scripts/in_image.sh python "$@" || { echo "FAILED: $1 (exit $?)" >&2; exit 1; }; }
  for s in pull_data train evaluate; do
    run Model-Development/scripts/steps/step_$s.py --artifacts artifacts --manifest artifacts/manifest.json
  done
  run Model-Development/scripts/gates.py --metrics artifacts/metrics.json --out artifacts/gate_report.json
  echo "gates exit 0"
  run Model-Development/scripts/steps/step_reload_check.py --artifacts artifacts --manifest artifacts/manifest.json
  cat "$ARTIFACTS_DIR/data_version.txt"
)
```

`--source manifest` reads `latest.json`; add `--manifest gs://boston-resilience-twin-data/manifests/<as_of>.json` to train on another evening. Run on main at `8819a6b` on 2026-12-06 (macOS, Docker 29.8.2), the pull printed `data: the manifest gs://boston-resilience-twin-data/manifests/2026-12-05.json, data version sha256:8d75704b4e309a6276d87fd44d2ce5dee63679ec06e9f23fdb86a2a66200c337`, `step_pull_data` printed `labels and features match the manifest of 2026-12-05`, and every model printed `windows (rolling, from the manifest of 2026-12-05 (last final label day 2026-12-02))`. The block ended with `gates exit 0`, the reload check and the same data version. The forecasts for 2026-12-06 (`/forecasts/2026-12-06`, issued 2026-12-05 23:28:48 UTC) carry that `data_version`.

The pull leaves the manifest's pair in `Data-Pipeline/data/processed/`, which DVC sees as changed files. To go back to the git lock's pair, the block above's `dvc pull` needs `--force`; without it, it stops with `Can't remove the following unsaved files without confirmation`. `--force` overwrites, without a prompt, whatever is at those two paths and differs from `dvc.lock`, not only a manifest's pair, so check first whether they hold anything worth keeping: `dvc data status | grep -E 'modified: Data-Pipeline/data/processed/(labels|features)'` lists the ones `--force` would replace (after a manifest's pull, both):

```bash
dvc pull --force Data-Pipeline/data/processed/labels.parquet Data-Pipeline/data/processed/features.parquet
```

**What it produces:**
- `manifest.json` in the artifacts: the manifest's exact bytes; none for a run from the git lock.
- `data_version.txt`: the sha256 of `manifest.json`, or of `dvc.lock` without one. `run.json`, the gate report, the registry's `metadata.json` and the registry's `data_version` label (its first 32 hex characters, without `sha256:`) carry the same value.
- The job summary's "Training data" lines: which source the run used, and a warning when the manifest was built with a different `feature_catalog.csv` than the checkout's.

**Where results live:**

| Output | Location | Kept |
|---|---|---|
| Data manifests | `gs://boston-resilience-twin-data/manifests/<as_of>.json` and `latest.json` (project 1), written by the evening run (#162) | Until deleted; a replaced `latest.json` is kept 30 days as a noncurrent version (`Deployment/terraform/storage.tf`) |
| The manifest a run trained on | `manifest.json` in the run's `model-artifacts` | 90 days |
| A registered model's data version | `metadata.json` in its files folder, and the version's `data_version` label | Until deleted |

On main, `DATA_SOURCE` is still `dvc_lock`: run 47569444967 (2026-12-05, the push of `1b00fdf`) printed `data: the git dvc.lock (DATA_SOURCE dvc_lock)`. The rules, the go-live steps and every failure of the pull are in the runbook's [Training data: a manifest or the git dvc.lock](../docs/runbook/model-ci.md#training-data-a-manifest-or-the-git-dvclock-167-adr-046).

## Sensitivity analysis: SHAP and hyperparameter importance (M10)

`sensitivity.py` explains the selected model (#113) in two ways. Its SHAP values show which inputs move the model's surge forecasts on the test window, and the fANOVA importances of M6's studies (#109) show how much each tuning setting mattered. It only reads results and writes a report: it changes no model and no setting, and neither the training stage nor CI runs it. Run it by hand after a selection, on the machine or in the image run that made the selection. Every command in this section's code blocks, and the `docker build` before the image's, was run on main on 2026-11-14. The two Mac commands ran word for word in a copy of the checkout with its data files, in a new venv from `Data-Pipeline/requirements.txt` (macOS arm64, an Apple M4 with 10 cores). They only added gitignored files (`Model-Development/runs/`, `Model-Development/mlruns/` and Python's `__pycache__`), and every other file of the copy, `Model-Development/reports/` included, stayed byte for byte the same. The image block ran in the training image built from main. Both gave the SHAP results under "Current results" exactly. The DVC behavior in the warning below was checked in three throwaway DVC repos, each with a one-stage stand-in for the training stage: with a folder added to the output, `dvc status` and `dvc check-ignore` in one and `dvc status` and `dvc commit -f select` in another, and with an output file rewritten, `dvc status` and `dvc commit -f select` in the third. On the checkout, only the read-only `dvc status` and `dvc check-ignore` ran, so the training stage's output and lock stay as they are. `dvc pull`, which this section only mentions, was not run.

**What it does**

1. **Picks the model.** It explains the winner that `selection.json` names, or the best candidate when nothing won, marked as such. It loads that run's `model.joblib`, `run.json` and `predictions.parquet` from `Model-Development/runs/<run folder>/`.
2. **Checks that it explains the right thing.** It stops when `selection.json` comes from another data version than the checkout's, when the run folder has no `model.joblib`, or when the saved model no longer gives back its run's own test probabilities (to within 1e-9).
3. **Computes SHAP values on the test window** (2025-01-01 to 2026-06-30, ADR-003), in log-odds of the surge probability. LightGBM and XGBoost get shap's TreeExplainer, exact, on every scored test row, and a tree model's values plus the base value must give back each row's probability to within 1e-6. Any other model gets the permutation explainer on 500 test rows drawn with seed 0, against 100 train rows.
4. **Ranks the inputs and picks three example days.** For each input it reports the mean absolute SHAP value, its share of the total, its direction and its missing share. The direction is the rank correlation of the input's value with its SHAP value: 0.3 or more reads "higher value, higher forecast", -0.3 or less "higher value, lower forecast", anything between "mixed". The example days are the surest true alarm, the surest false alarm and the missed surge with the lowest probability.
5. **Measures the tuning settings.** It rebuilds each study in `Model-Development/tuning/` with `tune.load_study` and computes each setting's seeded fANOVA importance for the fold F1 and the inner log loss, as `tune.py` computes `importance.csv`. It compares the two: they match on the machine that ran the studies, and in the Linux training image they differ by up to 0.004, in the same order. A model without a study file is noted, not fatal.

**How to run it** (from the repo root, in the Python 3.12 venv of the Data Pipeline README's [Environment setup](../Data-Pipeline/README.md#environment-setup), whose requirements include `shap==0.54.1`). A venv set up before #113 needs `pip install -r Data-Pipeline/requirements.txt` again: without `shap`, the run stops at `import shap` with a traceback. It needs the two data files training reads, and a selection run on the same machine. `selection.py` writes `selection.json` and its other reports to `--reports-dir`, and the run folders it names to `Model-Development/runs/`; neither git nor DVC stores run folders. A `selection.json` from `dvc pull`, or one copied out of the training image, names run folders this machine does not have, and the run stops with "has no model.joblib; run selection.py again". So make the selection first and give its `selection.json` to `sensitivity.py`:

```bash
python Model-Development/scripts/selection.py --reports-dir Model-Development/runs/selection   # about 40 s: selection.json, its other reports and the run folders
python Model-Development/scripts/sensitivity.py --selection Model-Development/runs/selection/selection.json --out Model-Development/runs/sensitivity   # about 10 s
```

**Keep both steps' files out of `Model-Development/reports/`.** That folder is the output of the DVC training stage (`Model-Development/dvc.yaml`), and DVC does not ignore anything in it. Without `--reports-dir`, `selection.py` rewrites the stage's own five files there (`selection.json`, `comparison.csv`, `comparison.png`, `confusion_matrix.png`, `test_slices.csv`). Without `--out`, `sensitivity.py` writes to `Model-Development/reports/sensitivity/`. While such files are there, `dvc status` lists the stage's `reports` as modified, and `dvc commit -f select` would record them as the stage's output. `Model-Development/runs/` is gitignored and no stage's output.

| Option | What it does |
|---|---|
| `--out DIR` | where the files go (default `Model-Development/reports/sensitivity/`) |
| `--selection FILE` | the `selection.json` to explain (default: the one in `reports_dir`); its run folders must be in `runs_dir` |
| `--config FILE` | another `training.csv`: its `runs_dir` is where the run folders are read, its `reports_dir` gives the two defaults above, and its `mlflow_store` is where the MLflow run goes when `MLFLOW_TRACKING_URI` is unset |
| `--tuning FILE` | another `tuning.csv`, whose `models`, `seed` and `study_dir` pick the studies and the fANOVA seed (default: the committed studies in `Model-Development/tuning/`) |

It exits 0 when it finishes, and 2 when an input is wrong, printing `sensitivity:` and the reason.

**In the training image**, the selection and the analysis share one artifacts folder outside the checkout, so the defaults are safe there: `selection.py`'s reports and `sensitivity.py`'s files go to `$A/reports/`. After building the image (`docker build -f Model-Development/Dockerfile -t brt-train:local .`):

```bash
A=$(mktemp -d); export ARTIFACTS_DIR=$A IMAGE=brt-train:local
bash .github/scripts/in_image.sh python Model-Development/scripts/selection.py     # about a minute: the selection and its run folders, in $A
bash .github/scripts/in_image.sh python Model-Development/scripts/sensitivity.py   # about 6 s: $A/reports/sensitivity/ and one MLflow run in $A/mlruns/
```

**What it produces**

| File | What it holds |
|---|---|
| `shap_importance.csv` | per input: rank, mean absolute SHAP value, share of the total, direction (the rank correlation) and missing share |
| `shap_bar.png`, `shap_beeswarm.png` | the inputs with the largest shares; the beeswarm also shows every row's push against the input's value |
| `shap_examples.csv` | the three example days: unit, date, probability, prediction, outcome and the 5 largest pushes |
| `shap_example_true_alarm.png`, `shap_example_false_alarm.png`, `shap_example_missed_surge.png` | one waterfall chart per example day |
| `hp_importance.csv` | per model and setting: the rank and the fANOVA importance for the fold F1 and the inner log loss |
| `hp_importance_<model>.png` | each study's importances |
| `hp_slice_<model>.png` | every trial's fold F1 against the study's two most important settings |
| `sensitivity.json` | everything above, with the checks and the selection explained |
| `report.md` | one page: the checks, the top 10 inputs, the example days and the top tuning settings |

It also logs one MLflow run, `sensitivity-<model>`, in the experiment `model-sensitivity`:
- tags: the model, the selection, the data version, the model's run folder and MLflow run id, and the top input;
- params: the method, the rows explained, the inputs, the seed and the studies;
- metrics: both checks, every input's share and the top settings' importance;
- files: all 16 of the table's files.

**Where results live**

- **The `--out` folder:** `Model-Development/runs/sensitivity/` in the example above (gitignored), or `$A/reports/sensitivity/` in the image. The selection it explains is in `Model-Development/runs/selection/`, or `$A/reports/` in the image. Nothing is committed or stored in DVC, so run both again to remake them.
- **MLflow:** the server when `MLFLOW_TRACKING_URI` names it, else the local store `Model-Development/mlruns/` (`$A/mlruns/` in the image), as for training ([MLflow tracking server (M1)](#mlflow-tracking-server-m1)).

**Reading the results**

- **Associations, not causes.** A large share means the model leans on that input in the test data, not that the input causes 311 surges. Inputs that move together, like alert counts and forecast snowfall or the 311 lags of one storm group, share credit in ways the real world need not. `report.md` says so beside the numbers.
- **Pushes in log-odds.** A row's SHAP values plus the base value give its forecast's log-odds, so a push of +1 multiplies the odds of a surge by about 2.7.
- **Static inputs** (`static_*`) differ between neighborhoods, not between days, so they mostly tell the model which neighborhood a row belongs to.
- **It repeats.** On the same selection run, a rerun gives the same numbers and the same files byte for byte, except `shap_beeswarm.png`: shap draws its dots in a random order. Between the Mac and the training image (both on main):
  - **The SHAP numbers are identical:** `shap_importance.csv` and `shap_examples.csv` byte for byte, and the same SHAP and check blocks in `sensitivity.json`.
  - **The tuning importances depend on the platform:** up to 0.004 apart, in the same order. So `hp_importance.csv`, the LightGBM and XGBoost importance charts, and the tuning lines of `report.md` and `sensitivity.json` differ.
  - **The other charts, except the beeswarm, look the same but are different files:** they match pixel for pixel, and only their PNG compression differs.

**Current results** (data version `a719afeb`; the LightGBM winner of selection `20261114T045930Z-selection`, in the training image built from main; 13,104 scored test rows). The saved model gave back its run's test probabilities exactly, and the SHAP values added up to within 2.1e-15.

| Rank | Input | Share | Direction |
|---|---|---|---|
| 1 | `static_population` | 19.8% | higher value, higher forecast |
| 2 | `day_of_week` | 16.6% | higher value, lower forecast |
| 3 | `wx_tmax_c` | 11.9% | higher value, lower forecast |
| 4 | `snow_ice_rel_last` | 11.1% | higher value, higher forecast |
| 5 | `static_no_vehicle_share` | 7.8% | higher value, lower forecast |

- **True and false alarm:** the surest true alarm (North End, 2026-02-03, probability 0.891) and the surest false alarm (Back Bay, 2026-02-06, 0.860) were pushed up by the same inputs: `snow_ice_rel_last` first, then the cold (`wx_tmax_c`, `wx_tmin_c`).
- **Missed surge:** the one with the lowest probability (Longwood, 2025-04-28, 0.003) was pushed down mostly by `static_population` and `static_no_vehicle_share`.
- **Tuning settings:** the ones that mattered most for the fold F1 were `year_parts` for logistic regression (97.9% of its variation across trials), `max_depth` then `min_child_weight` for XGBoost (42.5%, 32.4%), and `colsample_bytree` then `learning_rate` for LightGBM (27.3%, 22.1%). These are the image's values, within 0.0037 of `importance.csv` and in the same order. On the Mac, where the studies ran, they equal `importance.csv`, with 42.4% and 32.5% for XGBoost.

**Code**

- `scripts/sensitivity.py`: the analysis.
- `tests/test_sensitivity.py` checks:
  - that the tree explainers' values add up, on LightGBM and XGBoost;
  - the permutation sample;
  - that the estimator is found inside a saved model;
  - the direction labels and the example days;
  - that it explains the winner, or else the best candidate;
  - the studies' importances, and a missing study;
  - the command end to end, with its MLflow run;
  - the stops on another data version and on a model that no longer gives back its probabilities.
- `shap==0.54.1`, pinned in `Data-Pipeline/requirements.txt` and `Model-Development/requirements.txt`.

The operating steps are in the runbook's [Sensitivity analysis (#113)](../docs/runbook/training.md#sensitivity-analysis-113).
