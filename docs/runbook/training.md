# Runbook: Training, tuning, bias check, sensitivity and registry

## Training interface (#106, ADR-027)

Every model trains and is scored through `Model-Development/scripts/train.py`, on the frozen labels (`sd_k2_m5`, snow_ice and tree) and the ADR-003 splits in `Model-Development/config/training.csv`. From the repo root, first get the two data files training reads (about 5 MB; a bare `dvc pull` fetches all of the pipeline's outputs, about 2.3 GB), then train:

```bash
dvc pull Data-Pipeline/data/processed/labels.parquet Data-Pipeline/data/processed/features.parquet
python Model-Development/scripts/train.py --model seasonal                          # about 8 s; prints the metrics
python Model-Development/scripts/train.py --model logreg                            # about 20 s; also prints the C it chose
python Model-Development/scripts/train.py --model xgboost                           # about 10 s; also prints the trees it chose
python Model-Development/scripts/train.py --model lightgbm                          # about 8 s; also prints the trees it chose
python Model-Development/scripts/model_params.py                                    # check the parameter files; print every value, tuned ones marked
python Model-Development/scripts/evaluate.py --run Model-Development/runs/<run id>   # recompute and check
python Model-Development/scripts/evaluate.py --run Model-Development/runs/<run id> --gates-block
```

- **Writes** `Model-Development/runs/<UTC time>-<model>/` (gitignored): `predictions.parquet` (the contract in `predictions.py`), `metrics.json` (per split), `validation_counts.json` (validation tp, fp and fn with the data version, for the gates) and `run.json` (threshold, data version, git commit, inputs, settings, row counts, and in `model_details` what a candidate chose on the inner folds).
- **The threshold** is picked on validation with the shared rule (highest F1, the higher one on a tie) and reused on test.
- **Days with no forecast are not scored** (#107 review).
  - Validation and test take their weather from the day-before forecast. A day of theirs missing any input in `forecast_inputs` (`training.csv`: the five `wx_` inputs) has no forecast, and the evening run could not forecast it either.
  - Its rows get no prediction, no metric and no say in the threshold. They stay in the table as labels, since the seasonal baseline reads them as history.
  - `train.py` prints them, for example `validation: 20 days not scored (480 rows, no day-before forecast), 2024-01-01 to 2024-01-20` on data version `a719afeb` (2026-11-11, #107). `run.json` counts them under `rows`.
- **Reading the metrics** (`metrics.json`, per split; #107):
  - F1, precision and recall depend on the threshold.
  - AUC, PR-AUC, log loss, Brier score and Brier skill do not, so they show ranking and probability quality apart from the threshold.
  - Read PR-AUC against `surge_rate`, since a random ranking scores about the surge rate, not 0.5.
  - Brier skill is 1 for a perfect forecast, 0 for always forecasting the split's surge rate, and below 0 for worse.
  - A value that cannot be computed is `null`, never 0, and the counts beside it show why.
- **Inner folds (#107).** A candidate picks its own settings on the train years only, never on 2024.
  - Each fold year in `inner_fold_years` (2019, 2022, 2023) is checked by a fit on every train day before it. The 2020 and 2021 rows are fit on, never checked on.
  - Logistic regression takes the C with the lowest mean log loss over the folds, then refits on every train day.
  - XGBoost and LightGBM each grow one model per fold a tree at a time and keep the tree count with the lowest mean log loss, stopping 100 trees after the best (`stopping_rounds`). The final model grows that many trees on every train day. If the search reaches `max_rounds` first, `train.py` says so: raise `max_rounds` in `model_params.yaml`.
  - 2024 then picks only the threshold and the winner.
- **A candidate run stops** on the scored rows in either of two cases. The message names the input; check that input's source in the feature table before anything else. The seasonal baseline reads no input and still runs.
  - An input never missing in train is missing on a scored validation or test row. No model has learned what a missing value means there: LightGBM would read it as 0, XGBoost would take a branch no row trained, and logistic regression would take the median with no flag. Fill the gap at its source. If those days have no forecast at all, name the input in `forecast_inputs`.
  - An input's missing share in validation or test is more than `missing_gap_max_points` (10) percentage points from train.
- **Settings** live in config files, never in code.
  - `training.csv` covers the split dates, the 2020 and 2021 weight, the inner fold years, the forecast inputs, the missing-share limit, the threshold rule and the seasonal window.
  - `model_params.yaml` holds the candidates' starting parameters (#107). It is checked on load: write decimals with a point (`0.001`, not `1e-3`, which YAML reads as text).
  - `tuned_params.yaml` (M6, #109) has the same format but names only what was tuned; each value replaces its starting one when the file exists. The number of trees is not a parameter, since the inner-fold search always picks it. A run prints which values were tuned, and `run.json` records them under `parameters` with the file's sha256. Check a new tuned file with `model_params.py` before committing it.
- **On Windows** with `core.autocrlf`, run DVC itself (`dvc status`, `dvc repro`) from a checkout with LF line endings or in the Airflow image: `dvc.lock` hashes the scripts and configs with LF endings, so a CRLF checkout shows every stage as changed. `train.py` and `evaluate.py` are not affected, and the data version they record ignores line endings.

### Model selection (#107)

```bash
python Model-Development/scripts/selection.py   # about 40 s; trains the baseline and the 3 candidates, then decides
```

- **What it does.**
  - Trains the baseline (`f1_baseline` in `gates.csv`, the seasonal model) and every model in `candidates` (`training.csv`), each a child of one MLflow selection run.
  - Ranks the candidates by validation F1, compared as exact fractions like the gates; a tie goes to the lower validation log loss.
  - The best one wins only if its F1 is at least the baseline's plus `f1_min_margin` (0.05, inclusive; ADR-026).
- **Exit codes.** 0 with a winner, 1 when no candidate beats the baseline by the margin, 2 on an error (an undefined baseline F1 is an error, ADR-026 `on_undefined = fail`).
- **By hand, write the reports elsewhere:** `python Model-Development/scripts/selection.py --reports-dir Model-Development/runs/selection` (about 30 s on a laptop). Without `--reports-dir` it rewrites `Model-Development/reports/`, the training stage's output, and `dvc status` then lists the stage's `reports` as modified.
- **Writes** `Model-Development/reports/` (`reports_dir`, gitignored; also logged to the selection run):
  - `selection.json`: the decision, the rule and every model's numbers, run folder and MLflow ids.
  - `comparison.csv` and `comparison.png`: validation F1 against the gate, with each model's training time, scoring time for one evening's rows and saved model size beside it.
  - `confusion_matrix.png`: the winner's validation counts at its threshold.
  - `test_slices.csv`, also in `selection.json`: the winner against the baseline on the test window, overall and on storm, freeze and heat days.
- **Test results by kind of day** (`slices.py`, rules in `Model-Development/config/slices.csv`).
  - The rules read the inputs known at the 18:00 cutoff, so a kind of day is what the model saw the evening before:
    - storm: an alert in effect and known by then, 1 inch of forecast snow or rain, or a 46 mph gust;
    - freeze: a forecast low at or below 32 F;
    - heat: a forecast high of 90 F or more.
  - The F1 gain over the baseline has a 95% bootstrap interval that resamples whole days (`bootstrap_resamples`, `bootstrap_seed`).
  - A kind of day with no surge has no recall, and with no surge and no alarm no F1 either. Those are reported as `null`, never 0.
  - On data version `a719afeb` the test window has 72 storm, 157 freeze and 9 heat days (3 heat-day surges), so the heat numbers carry little weight.
- **Each model's run folder** is `Model-Development/runs/<selection id>-<model>/`, as `train.py` writes it.

### Training stage (DVC, #107)

The selection is also a DVC stage, `select` in `Model-Development/dvc.yaml`. It has its own `Model-Development/dvc.lock`, so it never rewrites `Data-Pipeline/dvc.lock`, whose sha256 is the data version.

- **Its dependencies:**
  - `Data-Pipeline/config/feature_catalog.csv`;
  - the labels and features;
  - `Data-Pipeline/dvc.lock` (a new data version reruns it);
  - the `Model-Development/config` folder (a new `tuned_params.yaml` reruns it too);
  - every script `selection.py` loads (`tests/test_dvc_stage.py` checks the list).
- **Its output** is `Model-Development/reports/`.
- **Check it and get its reports** from an LF checkout, since the lock hashes the scripts with LF endings. From the repo root:

  ```bash
  dvc pull Data-Pipeline/data/processed/labels.parquet Data-Pipeline/data/processed/features.parquet   # the data version's labels and features, about 5 MB
  dvc pull Model-Development/reports          # the locked reports, about 140 KB; a bare `dvc pull` also fetches the pipeline's 2.3 GB
  cd Model-Development && dvc status select   # "Data and pipelines are up to date." when the lock matches the checkout
  ```

- **Lock a new result in the training image**, as CI runs it: "Run the training stage in the training image" under "Hyperparameter tuning (#109)" below. That is how the locks on main are made (#140, #139). Their `selection.json` records no commit, since the image has no git; the lock ties the reports to the code. Then commit `Model-Development/dvc.lock`.
- **The stage can also run under DVC,** from an LF checkout or the Airflow image:
  - `cd Model-Development && dvc repro --single-item select` (about a minute; `--single-item` leaves the data stages alone), then `python ../Data-Pipeline/scripts/dvc_push.py` to store the reports.
  - Its record names the commit. A `dvc.lock` that an earlier run rewrote counts as an uncommitted change, so run it once per clean checkout.
- **It fails and records nothing** when no candidate beats the baseline by the margin (`selection.py` exits 1).
- **XGBoost's numbers depend on the platform.**
  - The Linux `xgboost-cpu` build and the Windows build sum some floating-point values in a different order, so they grow a different XGBoost model. On data `a719afeb`, it has 89 trees in the images and 105 on a Windows laptop, each with its own threshold and confusion counts.
  - Validation F1 happens to land close (0.3317 against 0.3318), but test F1 does not (0.4391 against 0.4793).
  - Each platform repeats itself exactly. Logistic regression and LightGBM match across platforms, and the Airflow image and the training image gave the same numbers for every model.
  - Quote the locked reports' numbers.

### MLflow tracking (#107)

Every `train.py` run is also an MLflow run in the experiment `model-training` (`mlflow_experiment` in `training.csv`).

- **Where runs go** is M1's `tracking.setup` (#104).
  - When `MLFLOW_TRACKING_URI` names a server, runs go there, once it answers `/health`. From the host that is `http://127.0.0.1:5000` after `docker compose up -d --wait mlflow`.
  - If the server does not answer, the run stops within seconds, before training, with exit 2: `error: MLFLOW_TRACKING_URI is http://127.0.0.1:5000, but http://127.0.0.1:5000/health did not answer (...). Start the server with docker compose up -d --wait mlflow, or unset MLFLOW_TRACKING_URI to log to the local store`.
  - Otherwise they go to the local store `Model-Development/mlruns/` (gitignored): `mlflow.db` (SQLite) with the artifacts beside it.
  - `run.json` says which under `mlflow.where`. It never writes a server's address, which can hold a token.
  - What a run logs is `Model-Development/scripts/mlflow_runs.py`.
- **Where training runs:** on a laptop or in CI's training image (ADR-032), not on airflow-vm. No DAG trains a model there, no Airflow service mounts `Model-Development/`, and mlflow is not started there ([MLflow tracking server (#104)](mlflow.md#mlflow-tracking-server-104)).
- **On Windows with output sent to a file or a pipe**, set `PYTHONUTF8=1` before logging to the server.
  - At the end of a server run, MLflow 3.17.2 writes a "View run ... at" line that starts with an emoji. Windows' default cp1252 encoding for files and pipes cannot encode it.
  - The run then exits 2 after all its work is written, and stays `RUNNING` on the server.
  - A Command Prompt or PowerShell window is not affected, and neither is the local store.
- **What a run logs.**
  - Tags: model, data version, git commit, split days.
  - Params: the threshold, what the model chose on the inner folds, every parameter used and the training settings.
  - Metrics: both splits, the inner-fold log loss, and the costs (training time, scoring time for one evening's rows, the saved model's size).
  - Files: the run folder's files and `inputs.json` (the feature list).
  - For a candidate, the model with its threshold.
  - A run that fails partway stays in MLflow as `FAILED`. A metric that cannot be computed is left out and named in the tag `undefined_metrics`.
- **Browse the runs.** Runs on the server show in its UI at http://127.0.0.1:5000. To browse the local store, run this from the repo root, with `mlflow` from `requirements.txt` (3.17.2, the server's version) installed:

  ```bash
  mlflow ui --backend-store-uri sqlite:///Model-Development/mlruns/mlflow.db   # http://localhost:5000
  ```

  When the compose server already holds port 5000, or on macOS, where AirPlay Receiver may hold it, add `--port 5001`.
- **Load a saved model.** Use `mlflow.sklearn.load_model("models:/<id>")` (the id is in `run.json` under `mlflow.model_uri`), or `joblib.load("Model-Development/runs/<run id>/model.joblib")`. `predict` gives the surge flag at the run's threshold and `predict_proba` the probability. Both need scikit-learn and the model's own library, not this repo's code. Load models only from this project's own store: cloudpickle and joblib can run code while loading.

### Rolling split for retrains (#168, ADR-043)

A retrain on an evening's data manifest rolls its windows with the manifest's `last_final_label_date` L: test is the 30 days ending on L, validation the 365 days before, and train every day from `train_start` before that. Without a manifest a run keeps the fixed dates. What it does and produces is in the Model-Development README's [Rolling split for retrains (D14)](../../Model-Development/README.md#rolling-split-for-retrains-d14). Every command here was run on main at `06083bb` on 2026-12-06.

- **Run a retrain on an evening's manifest, on a laptop.** It needs read access to the data bucket and the packages of `Model-Development/requirements-pull.txt`. Give every command the same `--manifest`: it sets the windows and the data version.

  ```bash
  M=$(mktemp -d)/manifest.json
  python .github/scripts/pull_training_data.py --source manifest --manifest gs://boston-resilience-twin-data/manifests/2026-12-05.json --out "$M"
  python Model-Development/scripts/train.py --model seasonal --manifest "$M"   # one model on the rolling windows; about 9 s
  python Model-Development/scripts/selection.py --manifest "$M" --reports-dir Model-Development/runs/selection-rolling   # the four models and the decision; about 30 s
  python Model-Development/scripts/bias.py --run Model-Development/runs/<selection id>-<winner> --manifest "$M"
  dvc pull --force Data-Pipeline/data/processed/labels.parquet Data-Pipeline/data/processed/features.parquet   # back to the git dvc.lock's pair
  ```

  In the model workflow, a dispatch's manifest rolls a run the same way, on a branch until go-live: see [Training data: a manifest or the git dvc.lock (#167, ADR-046)](model-ci.md#training-data-a-manifest-or-the-git-dvclock-167-adr-046).
- **See which windows a run used.** `train.py` and `selection.py` print a `windows (...)` line. For a run folder:

  ```bash
  python -c "import json, sys; r = json.load(open(sys.argv[1])); print(r['settings']['split_policy'], r['settings']['splits'], r['data_version'])" Model-Development/runs/<run id>/run.json
  ```

  For a run on the manifest of 2026-12-05 it printed `rolling {'test': ['2026-11-03', '2026-12-02'], 'train': ['2015-01-01', '2025-11-02'], 'validation': ['2025-11-03', '2026-11-02']} sha256:8d75704b4e309a6276d87fd44d2ce5dee63679ec06e9f23fdb86a2a66200c337`.
- **When a run stops** (exit 2), its message names the cause:

  | It says | Why | Fix |
  |---|---|---|
  | `the labels' newest labeled day is 2026-11-24, before 2026-12-02, the last final label day of the manifest of 2026-12-05: test would end early` | The files in `Data-Pipeline/data/processed/` are not the manifest's. On 2026-12-06 it came from the git `dvc.lock`'s pair, after `dvc pull --force`, run with `--manifest` | Pull the manifest's files (the block above), or run without `--manifest` |
  | `the run '<run id>' was trained on the windows {...}, not these {...} (fixed): pass the --manifest it was trained with, or none` | A step read a rolling run without its manifest. On 2026-12-06 it came from `bias.py` | Give the step the manifest the run was trained with |
  | `the rolling windows leave no train day: ...` | `rolling_test_days` and `rolling_validation_days` reach back past `train_start` | Shorten them, in a reviewed pull request (below) |
  | `inner_fold_years: <year> is not a whole year inside the train window, ...` | A fold year no longer fits the train window | ADR-043's "Revisit when": the fold years are chosen again |
- **A test window with no surge.** Thirty days outside winter can hold none. The manifest of 2026-12-05's test window, 2026-11-03 to 2026-12-02, held none, so its test F1 is 0 or undefined. It is reported, never a gate (ADR-043 decision 7). If it keeps holding none once winter is in its 30 days, ADR-043's "Revisit when" applies: lengthen the window, or drop it for retrains.
- **Back to the reference data.** The pull replaced `labels.parquet` and `features.parquet`. `dvc pull --force` puts back the git `dvc.lock`'s pair; on 2026-12-06 it printed `2 files modified`, or `2 files fetched and 2 files modified` when the local DVC cache did not hold the pair yet. A run without `--manifest` then prints `windows (fixed, training.csv's dates): train 2015-01-01 to 2023-12-31; validation 2024-01-01 to 2024-12-31; test 2025-01-01 to 2026-06-30`, with the lock's data version.
- **Change the windows or the policy** only in a reviewed pull request to `Model-Development/config/training.csv` (`split_policy`, `rolling_test_days`, `rolling_validation_days`). ADR-043 decisions 1 and 2 set them, so a change to them changes that decision. With `fixed`, every run keeps the reference dates, with a manifest or without.

### Hyperparameter tuning (#109)

`tune.py` searches each candidate's settings with Optuna on the train years, and `compare_tuned.py` compares what it found with the starting values on validation 2024. Neither changes what the training stage trains: `tuned_params.yaml` changes only through the reviewed promotion below. From the repo root:

```bash
python Model-Development/scripts/tune.py                                # about 45 minutes for the three studies (macOS arm64, 10 cores)
python Model-Development/scripts/compare_tuned.py                       # about 30 seconds; the starting values against best_params.yaml on 2024
```

- **Every run rewrites the committed files in `Model-Development/tuning/`**, a short one included: `--models` and `--trials` leave only that run's models in `summary.json`, `importance.csv` and `best_params.yaml`, and `compare_tuned.py` writes a new `comparison.json`. For a smoke check or a timing run, give both scripts a copy of `tuning.csv` whose `study_dir` is in the gitignored `Model-Development/runs/` ([Model-Development README](../../Model-Development/README.md#hyperparameter-tuning-with-optuna-m6), "How to run it").
- **A study** takes its settings from `Model-Development/config/tuning.csv` and its search space from `tune.SPACES`.
  - Trial 0 is the starting values of `model_params.yaml`, so every study compares tuning with them.
  - A trial fits on the train years only, once per seed in `trial_seeds`; logistic regression has no seed and is fitted once. Its value is the mean fold F1: each inner fold year (2019, 2022, 2023) is scored at the threshold the shared rule picks on that year. Validation 2024 and test are never read.
- **The confirmation** refits trial 0 and the `confirm_top` best other trials on `confirm_seeds`, seeds no trial used.
  - A setting whose mean inner-fold log loss is more than `guard_ratio` times trial 0's is not eligible.
  - The eligible setting with the highest mean fold F1 is the candidate. It is an improvement only when its mean gain over trial 0, paired by seed, is more than `stable_se` standard errors. Otherwise the starting values are kept.
  - Logistic regression pairs the three fold years instead and fits nothing new: a weaker check, which keeps the study's luck in ranking its trials.
- **Writes** `Model-Development/tuning/` (committed):
  - `<model>.json`: every trial's settings and scores, and the confirmation. `tune.load_study` rebuilds the study for M10 (#113).
  - `importance.csv`: each setting's importance for the log loss and for the fold F1 (fANOVA, seeded).
  - `summary.json`: what each confirmation decided.
  - `best_params.yaml`: the improvements, in the `tuned_params.yaml` format. No training run reads it.
  - `comparison.json`, from `compare_tuned.py`: every model's 2024 numbers in both runs and, for a tuned model, the share of rows with the same call and a paired bootstrap over whole days of the F1 and log loss gains. Its run folders go to `Model-Development/runs/`, never `reports/`.
- **MLflow** (`model-tuning`): a `tune-<model>` run per study, with a child run per trial and per confirmed setting and the decision as a tag; a `tune-summary` run with the files; and a run per comparison with both selections nested.
- **Promote tuned values** only after the comparison is reviewed in a PR:
  1. `python Model-Development/scripts/tune.py --activate` runs the studies again and writes `best_params.yaml`'s values into `tuned_params.yaml` (the same seed, platform and data version give the same studies).
  2. `python Model-Development/scripts/model_params.py` checks the file and marks the tuned values.
  3. Run the training stage in the training image (next bullet). Commit `tuned_params.yaml` with `Model-Development/dvc.lock`.
- **Run the training stage in the training image**, as CI does, so the locked reports are CI's numbers. The image has no DVC and no git (ADR-032): it runs the stage's command, and DVC on the host records the result. From the repo root, after the data pull:

  ```bash
  docker build -f Model-Development/Dockerfile -t brt-train:local .
  A=$(mktemp -d); ARTIFACTS_DIR=$A IMAGE=brt-train:local bash .github/scripts/in_image.sh python Model-Development/scripts/selection.py
  rsync -a --delete "$A/reports/" Model-Development/reports/
  cd Model-Development && dvc commit -f select && dvc status select   # writes dvc.lock; then "Data and pipelines are up to date."
  python ../Data-Pipeline/scripts/dvc_push.py                         # store the reports
  ```

  `-f` skips DVC's question about the changed inputs. The image's `selection.json` records no commit, as in CI; the lock ties the reports to the code.
- **Current state** (data `a719afeb`, 2026-11-12): `tuned_params.yaml` sets nothing, so every candidate trains with its starting values. Only LightGBM's confirmation found an improvement on the train years, and on 2024 it tied the starting values: F1 0.343675 against 0.343529, with the gain's 95% interval [-0.0161, +0.0148] (`comparison.json`). The studies belong to that data version: run both scripts again on a new one.
- **Platforms.** The committed studies come from macOS (arm64). XGBoost's fits differ slightly between platforms ("Training stage" above), so its study repeats exactly only on the same platform. LightGBM and logistic regression match across platforms in the selection; their studies were not rerun in the Airflow image. The locked reports come from the training image: XGBoost's 2024 F1 is 0.331683 there and 0.336735 on macOS, and LightGBM's is 0.343529 on both. `compare_tuned.py` runs on the host, where git can record the commit, so the XGBoost rows of `comparison.json` are the macOS value.
- **The model bias check** follows in its own section: "Model bias check (#110, ADR-033)".

### Model bias check (#110, ADR-033)

The bias check of the model: ADR-026's fairness gate on validation, the groups #32 found reported on validation and test, and selection after bias. It runs in the model workflow's `step_evaluate` and, for one run, from `bias.py`. Every command here was run on main at `2afe4bc` on 2026-11-14 (macOS arm64, Docker Desktop), on data `a719afeb`.

**In the workflow.** `step_evaluate.py` runs the check on every candidate. Nothing extra is needed: the model workflow runs it, and so does the local real chain. To run the chain up to the evaluate step, as a pull request does, from the repo root:

```bash
dvc pull Data-Pipeline/data/processed/labels.parquet Data-Pipeline/data/processed/features.parquet
docker build -f Model-Development/Dockerfile -t brt-train:local .
A=$(mktemp -d); export IMAGE=brt-train:local ARTIFACTS_DIR=$A
for s in pull_data train evaluate; do bash .github/scripts/in_image.sh python Model-Development/scripts/steps/step_$s.py --artifacts artifacts || break; done
bash .github/scripts/in_image.sh python Model-Development/scripts/gates.py --metrics artifacts/metrics.json --out artifacts/gate_report.json
```

`step_evaluate` prints:

```
winner lightgbm: best validation F1 and its fairness gate passes; validation F1 0.3435; baseline seasonal 0.1219
bias lightgbm: gap 0.043 (pass)
bias xgboost: gap 0.046 (pass)
bias logreg: gap 0.015 (pass)
group lower: 80 of 197 surge days caught
group higher: 66 of 182 surge days caught
excluded Harbor Islands: 0 of 0 (ungrouped)
ADR-026 neighborhood condition holds for Fenway, West End; two-part condition does not hold
```

- **Selection after bias.** The candidates are ranked by validation F1, then log loss, then name, and the winner is the first whose fairness gate passes. If none passes, the best F1 is kept so that `gates.py` blocks it and says why. `selection.py`'s margin is not applied here; `gates.py` alone decides promotion.
- **Writes** to `$A` (the workflow's `model-artifacts` upload):
  - `metrics.json`: the gates' input, with the winner's per-group counts.
  - `evaluation.json`: the winner (`winner`, `winner_run`), the ranking with each candidate's fairness gate (`ranking`), why the winner was picked (`selected`), the rule (`rule`), the reopen conditions (`reopen_conditions`) and the path of the winner's report (`bias_report`).
  - `bias/`: the winner's report on validation only (the four files below). No test number enters the step.
- **MLflow.** The four files go to the winner's run under `bias/`, with the tags `bias_gate` (`pass` or `fail`), `bias_reopen_neighborhoods` (`Fenway;West End`, or `none`) and `bias_reopen_two_parts`, and the metric `validation_worst_group_recall_gap` (0.043454).
- **Exit 2** (pipeline failed) when the check cannot run: a missing or bad `slice_groups.csv`, counts that disagree with `validation_counts.json`, or an MLflow error.

**One run, validation and test.** `bias.py` writes the same report for both splits, for the selected run or any `train.py` run:

```bash
bash .github/scripts/in_image.sh python Model-Development/scripts/bias.py --run Model-Development/runs/ci-lightgbm   # about 7 s; same $A and IMAGE as above
bash .github/scripts/in_image.sh python Model-Development/scripts/bias.py --run Model-Development/runs/ci-lightgbm --out-dir artifacts/bias-cli --no-mlflow
```

The first prints `lightgbm: fairness gate pass, gap 0.043 (lower against higher), limit 0.15; ADR-026 neighborhood condition holds for Fenway, West End; two-part condition does not hold; wrote Model-Development/runs/ci-lightgbm`. The second prints the same line ending `wrote artifacts/bias-cli`.

- **Writes** `bias.json`, `bias_slices.csv`, `bias_report.md` and `bias_recall.png` to the run folder, or to `--out-dir`.
- **Logs** them to the run's MLflow run under `bias/`, with the same tags and metric, unless `--no-mlflow`. On a run `step_evaluate` already logged, the files replace the validation-only ones.
- **Exits** 0 when the gate passes, 1 when it fails, 2 when it cannot evaluate (a bad run folder or config, or an MLflow error), as `gates.py` does.
- **On the host** it runs too, for example `python Model-Development/scripts/bias.py --run "$A/runs/ci-lightgbm" --out-dir <dir> --no-mlflow`, with the same result. It reads `predictions.parquet` and never loads the model, so LightGBM's `libomp` isn't needed on macOS. A `train.py` run on the host works the same way: `--run Model-Development/runs/<run id>`.

**Reading the report** (`bias_report.md`):
- **Gated:** the two ACS poverty groups of `poverty_groups.csv`. The gap, the floor of 5 surges with pooling and the 0.15 limit come from `gates.csv` through `gates.evaluate()`, so the report and `gates.py` cannot disagree.
- **Reported, not gated:** people of color, limited English, flood zone and each neighborhood, from Fairlearn's `MetricFrame`. A group under the floor is merged with its family's other small groups.
- **Diagnostic:** the higher-poverty group in two parts, its student areas and the rest (#126).
- **ADR-026 reopen conditions:** a neighborhood with at least 5 validation surges whose recall is more than 0.15 below its own poverty group's, and the two parts differing by more than 0.15. They're checked only while the gate passes. A condition holding doesn't block promotion: tell ADR-026's owner (Prit) on the PR. West End and Fenway hold on data version `a719afeb`, and ADR-026's note of 2026-11-12 says not to reopen for them.
- **Residual reporting bias:** storm requests per 1,000 residents a year by poverty group, from `features.parquet` (0.63 higher against lower on validation). It says how much less the higher-poverty group reports, which the labels still carry.

**When the gate fails.** `gates.py` exits 1. On main that fails the workflow; on a pull request it only warns. ADR-033 ("Revisit when") then asks for #110's mitigation (reweighting, per-group thresholds or resampling), with before and after numbers, in a reviewed PR.

**Regenerate `slice_groups.csv`** (host only). The training image has neither geopandas nor the static layers, so the reported groups are frozen in `Model-Development/config/slice_groups.csv`. Rewrite it after a change to the ACS groups, the student-area rule (`student_area_factor` in `Data-Pipeline/config/bias_slicing.csv`) or the static layers. It needs the static layers in `Data-Pipeline/data/interim/static/` ([Static layers](data-pipeline.md#static-layers), or `dvc pull Data-Pipeline/data/interim/static`, the output of the `ingest_static_layers` stage, instead of a bare `dvc pull` of all the data, about 2.26 GB):

```bash
python Data-Pipeline/scripts/model_groups.py                                                    # about 6 s: "wrote 24 neighborhoods to Model-Development/config/slice_groups.csv"
python -m pytest Data-Pipeline/tests/test_bias_slicing.py -k "model_groups or model_bias" -v    # 3 passed on 2026-11-14
```

- **The drift test** is `test_the_model_bias_groups_file_matches_this_code`. It rebuilds the file from #32's code and the static layers, and fails if the committed copy differs. It skips without the static layers, so it skips in CI and in the compose test service: run it on a host that has them before committing a change to the groups.
- **It's not a DVC stage,** so neither `Data-Pipeline/dvc.lock` nor the data version changes. `Model-Development/config` is a dep of the `select` stage, though: after changing `slice_groups.csv`, refresh that stage in the training image ("Hyperparameter tuning (#109)", "Run the training stage in the training image") until `dvc status select` is clean, and commit the file with `Model-Development/dvc.lock`, as #109 does for `tuned_params.yaml`.
- **Poverty** isn't in this file. The gate's groups are `poverty_groups.csv`, checked by sha256 in `gates.csv`, and change only by ADR-026.

### Sensitivity analysis (#113)

`sensitivity.py` explains the selected model: SHAP values on the test window, and the tuning settings' fANOVA importance in M6's studies. It changes no model or setting, and neither the training stage nor CI runs it. What each file holds is in the Model-Development README's [Sensitivity analysis (M10)](../../Model-Development/README.md#sensitivity-analysis-shap-and-hyperparameter-importance-m10). From the repo root:

```bash
python Model-Development/scripts/selection.py --reports-dir Model-Development/runs/selection   # about 40 s; skip it when this machine already has the selection's run folders
python Model-Development/scripts/sensitivity.py --selection Model-Development/runs/selection/selection.json --out Model-Development/runs/sensitivity   # about 10 s
```

- **Run it where the selection ran.** It loads `model.joblib` from the run folder that `selection.json` names, and run folders exist only on the machine that ran `selection.py`: neither git nor DVC stores them.
  - The locked `reports/selection.json` (`dvc pull`) comes from the training image, so on a laptop the run stops with "has no model.joblib; run selection.py again".
  - `--selection FILE` explains another selection whose run folders are on this machine.
- **The venv needs `shap`.** `shap==0.54.1` came with #113, so in a venv set up before it, run `pip install -r Data-Pipeline/requirements.txt` again. Without it, the run stops at `import shap` with a traceback (exit 1). Its MLflow run has already started by then, and stays `FAILED`.
- **Keep both steps' files out of `reports/`.** `Model-Development/reports/` is the training stage's DVC output, and DVC does not ignore anything in it. Without `--reports-dir`, `selection.py` rewrites the stage's own five files there; without `--out`, `sensitivity.py` writes `Model-Development/reports/sensitivity/` into it. While such files are there, `dvc status` lists the `select` stage's `reports` as modified, and `dvc commit -f select` would record them as the stage's output. `--reports-dir Model-Development/runs/selection` and `--out Model-Development/runs/sensitivity` keep them in a gitignored folder that no stage owns.
- **In the training image**, which needs no packages on the host, the selection and the analysis share one artifacts folder. After `docker build -f Model-Development/Dockerfile -t brt-train:local .`:

  ```bash
  A=$(mktemp -d); export ARTIFACTS_DIR=$A IMAGE=brt-train:local
  bash .github/scripts/in_image.sh python Model-Development/scripts/selection.py     # about a minute
  bash .github/scripts/in_image.sh python Model-Development/scripts/sensitivity.py   # about 6 s; writes $A/reports/sensitivity/ and $A/mlruns/
  ```

  The default reports folder and output are then inside `$A`, outside the checkout.
- **It stops, exit 2, printing `sensitivity:` and the problem.** Four of the stops also say to run `selection.py` again:
  - `selection.json` comes from another data version;
  - a run folder has no `model.joblib`;
  - the test rows differ from the run's `predictions.parquet`;
  - a model no longer gives back its run's test probabilities (to within 1e-9).

  It also stops when a tree model's SHAP values miss its probability by more than 1e-6, when the test split has no scored rows, and when `selection.json`, `training.csv` or `tuning.csv` is missing or invalid.
- **MLflow:** one run, `sensitivity-<model>`, in the experiment `model-sensitivity`. It goes to the server in `MLFLOW_TRACKING_URI`, else to the `mlflow_store` named in `training.csv`.
- **It repeats.**
  - A rerun on #113's image selection (2026-11-13) gave the same files byte for byte, except `shap_beeswarm.png`, whose dots shap draws in a random order.
  - New selections on main (2026-11-14), on macOS and in the image, gave identical SHAP numbers: `shap_importance.csv` and `shap_examples.csv` byte for byte, and the same SHAP and check blocks in `sensitivity.json`.
  - The tuning importances depend on the platform. They match `importance.csv` on the machine that ran the studies; on Linux they differ by up to 0.004 (0.0037 measured), in the same order. `hp_importance.csv`, the LightGBM and XGBoost importance charts and the tuning lines of `report.md` differ with them.
  - The other charts, except the beeswarm, are not byte-identical between the platforms either, but they match pixel for pixel: only their PNG compression differs.

### Model registry (#111, ADR-006)

The Vertex AI Model Registry in project 2 holds one model, `surge-forecast`; every registered push is a new version of it. The settings are in `Model-Development/registry/registry.csv`, not in `Model-Development/config`, because the training stage depends on that whole folder and a registry setting must not retrain the model. Credentials are Application Default Credentials: the CI identity in GitHub Actions (#131), or `gcloud auth application-default login` on a laptop. Calls are billed to project 2, so a personal login needs no quota project.

- **Credentials in the training image** (ADR-035). On main, only the re-score, registry push and set champion steps get ci-writer's credentials file, mounted read-only by `in_image.sh` with `MOUNT_GCP_CREDENTIALS=1`; every other step and every pull request run has none. `test_steps_workflow.py` fails when the flag is set anywhere else in `model.yml`: inline or exported in a `run:` script, written to `$GITHUB_ENV`, or in another step's, a job's or the workflow's `env:` (#175). It also pins the pipeline job's `MAIN_RUN` expression, which keeps these steps and ci-writer off pull requests, and fails when a step, job or script sets `MAIN_RUN`. To run one of these steps in the image from a laptop, after `gcloud auth application-default login`:

  ```bash
  MOUNT_GCP_CREDENTIALS=1 GOOGLE_APPLICATION_CREDENTIALS=~/.config/gcloud/application_default_credentials.json \
    ARTIFACTS_DIR=<dir> IMAGE=brt-train:local bash .github/scripts/in_image.sh python Model-Development/scripts/steps/step_rescore_champion.py --artifacts artifacts
  ```

  A user login is billed through the quota project `vertex_client.py` sets for user credentials only (project 2). Every other credential type gets none (the CI identity's Workload Identity, service accounts, impersonated service accounts, compute credentials): with one, the token exchange is billed to project 2 by the GitHub identity and fails with `403 USER_PROJECT_DENIED` on iamcredentials. The file is your own login: never set the flag on a step that does not need project 2.
- **Aliases.** `candidate` is the newest pushed version, `production` the champion, `previous` what a rollback restores. `default` is Vertex's own: it assigns it to version 1, the first version of the model, and moves it by itself when a version is deleted; nothing in this project reads or sets it.
- **One run, in this order** (`registry.py` subcommands; on main the model workflow, #112, calls them through `step_rescore_champion.py`, `step_registry_push.py` with `--evaluation artifacts/evaluation.json`, and `step_set_champion.py`):
  1. `rescore --metrics <gates input>`: downloads the `production` version from the model bucket, checks its `model.joblib` against the sha256 in its `metadata.json`, scores it on the validation rows of this data version with the shared threshold rule, and writes the `champion` block into the gates input (null with no champion). Exits 2 when the champion needs an input this data does not have, or does not load.
  2. `gates.py --metrics <gates input> --out gate_report.json` (ADR-026).
  3. `push --gate-report gate_report.json [--image-digest sha256:...] --out push.json`: only for `promote` or `keep_champion`. Uploads the winner's files to `gs://boston-resilience-twin-p2-models/surge-forecast/<run id>/<MLflow run id>/` (never overwritten; the MLflow run id makes the folder new for every training run, since the workflow's run ids are always `ci-<model>`), with `metadata.json`: metrics, data version, git commit, MLflow run id, image digest, the train, validation and test windows, the `gates.csv` sha256 and every file's sha256. Registers the version, gives it `candidate`, and tags the MLflow run with `registry_version` when MLflow answers. It refuses a run trained on a tree with uncommitted changes; `--dry-run` only warns and prints the plan. When the winner's `model.joblib` has the sha256 that the `production` version's `metadata.json` records, it uploads and registers nothing: it logs `registry push skipped: model.joblib equals the champion's, version <id>: nothing registered` and writes a record with `unchanged` (the champion's version id) to `--out` (#175). Only `production` is compared; a version without an alias is not. The bytes repeat only for a retrain on the same data and code on the same machine type: LightGBM writes its thread count into `model.joblib` (#206), and logistic regression's threshold, log loss and Brier skill differ in the 11th digit between machines (#214). So a retrain on another machine type registers a new version even when nothing changed; the gates then compare it with the champion as usual.
  4. `promote --push-record push.json --gate-report gate_report.json --out promotion.json`: the rollback rule. With `promote`, the old champion gets `previous` and the pushed version `production`; with `keep_champion`, nothing moves. On an `unchanged` push record it writes `decision` `keep_champion` with `unchanged: true`, moves nothing and exits 0, also with `--require-access`, so a main run stays green and starts no deploy (#175). It refuses a gate report whose champion is not the version holding `production` on this data version, and a gate report other than the one the push uploaded (the version's `gate_report` label).
- **Without project 2 access** `rescore` leaves `champion` null, `push` logs `registry push skipped: ...` and writes `{"skipped": ...}` to `--out`, and `promote` skips on that record. All exit 0, so the run still succeeds, with one exception: in the image without `GITHUB_SHA`, run.json records no commit, so `push` stops (exit 2) before it checks access; the local chain in CLAUDE.md sets `GITHUB_SHA` for that reason. On main the steps pass `--require-access`: ci-writer's credentials are always mounted there (ADR-035), so no access fails the step (exit 2) and Slack names it, instead of a green run that registered nothing. The push step on main also fails without `GITHUB_SHA` or without the registry digest of the training image. Only a refusal of the first call is a skip: once project 2 has answered, a 401 or 403 (a missing role, expired credentials) is an error and exits 2, so a run cannot go green with the registry half changed.
- **Upload refused with 400 "Vertex AI Service Agent ... does not have permission to access Artifact Registry repository"**: `models:upload` checks that project 2's Vertex AI service agent can read the version's image. `Deployment/terraform-project2/iam.tf` grants it `artifactregistry.reader` on `brt-images` (ADR-030, note of 2026-11-15); if the grant is missing, a project 2 admin runs `terraform plan` and `apply` there, then reruns the failed job (`gh run rerun <run id> --failed`), which trains again and so writes a new model folder (next item). The first real push (version 1, 2026-11-15) was also the first time `ci-writer` polled the upload operation and moved aliases, so a new 403 there is checked against the `modelRegistrar` custom role in the same file first.
- **A push that failed after uploading** (the files are in `gs://boston-resilience-twin-p2-models/surge-forecast/<run id>/<MLflow run id>/` but no version names them) cannot be pushed again from the same training run: the bucket never overwrites, so the second try fails on the first file. Rerun the model workflow, which trains again under a new MLflow run id and so writes a new folder. The orphaned folder costs cents; after `registry.py status` shows no version naming it, a bucket admin may delete it with [Delete an orphaned model folder](project-2-terraform.md#delete-an-orphaned-model-folder-bucket-admin-only) (`ci-writer` cannot delete).
- **A promotion that failed partway.** If moving `production` fails, `promote` puts `previous` back and exits 2. If putting it back fails too, it exits 2 with both errors and the alias state, for example "`previous` is on version 4 and should be on version 3; `production` is still on version 4". Run `registry.py status`, then move `previous` back to the named version (or remove it) with the Vertex AI `mergeVersionAliases` call, or in the console's version list. `production` has not moved, so the champion is unchanged.
- **See what serves:**

  ```bash
  python Model-Development/scripts/registry.py status
  ```

- **Roll back** (a person runs it; no access is an error here):

  ```bash
  python Model-Development/scripts/registry.py status                      # check which version holds what first
  python Model-Development/scripts/registry.py rollback                    # production back to the version holding previous
  python Model-Development/scripts/registry.py rollback --to <version>     # or to a named version from status
  ```

  After a plain `rollback`, `production` and `previous` name the same version until the next promotion (ADR-006 step 5). `rollback --to <version>` moves only `production`: `previous` stays where it was, or stays unset. Exercised live on 2026-11-16: `rollback --to 2` then `rollback --to 1`, each exit 0, with `production` back on version 1 (README, "Model registry", M8). Only the aliases move: there is no forecast API on Cloud Run yet, so no traffic moves.
- **The champion loads with today's libraries.** A scikit-learn or XGBoost upgrade that cannot read an old `model.joblib` makes `rescore` exit 2, naming the error. Load models only from the project's own bucket: joblib can run code while loading.

### dvc.lock check (#111)

CI fails when a code dependency in `Data-Pipeline/dvc.lock` or `Model-Development/dvc.lock` (a script, a config file or folder, another lock) no longer matches the file in the tree, because the data version a model records is the sha256 of a lock. Data dependencies are not checked: they are not in git. A folder is hashed from its git-tracked files only, as a CI checkout has it, so a local `__pycache__` or scratch file is no mismatch, while a new file counts once it is added to git. Run it locally from an LF checkout:

```bash
python Model-Development/scripts/lock_check.py
```

It names each stale dependency and prints the `dvc repro --single-item <stage>` command that refreshes the lock; refresh it as in "Training stage (DVC, #107)" or [Stages (#18, ADR-024)](dvc.md#stages-18-adr-024) and commit the lock.

### Training image package lock (#111)

`Model-Development/requirements.lock` holds every package of the training image, transitive ones included, and the Dockerfile installs `requirements.txt` with `-c requirements.lock` (ADR-032, note of 2026-11-15). It was taken by `pip freeze` inside the image that registry version 1 records, so every later image holds the libraries the champion was trained with. Without it, a new release of a dependency (scipy, threadpoolctl, anything MLflow pulls in) would reach the next build unseen. `test_steps_requirements.py` fails when a pin in `requirements.txt` differs from the lock or a direct package is missing from it, before any build (it compares package names normalized per PEP 503, so `PyYAML` and `pyyaml`, or `zope.interface` and `zope_interface`, are one package, #175), and when the lock header's `# packages:` count or `# base:` image disagrees with the file or the Dockerfile's `FROM`. The model workflow's "Check the image against the lock" step, right after the build on every ref, diffs the built image's `pip freeze` against the lock and fails on any difference: a package in the image that the lock lacks, a lock line the image lacks, or a version pip installed differently. It cannot catch a version edited by hand that pip can install, because `-c` installs the edited version and the freeze then matches the lock; a hand edit is caught in review, where the lock's diff shows in the PR. The Dockerfile's base is pinned by digest (`python:3.12.13-slim@sha256:229a2c5b...`, the base version 1's image was built on: its uncompressed layers are the same), so a rebuilt tag cannot move the image either.

- **Check an image against the lock** (from the repo root; the lock's lines are what `pip freeze` prints, after its comment header):

  ```bash
  docker build -f Model-Development/Dockerfile -t brt-train:local .
  docker run --rm --entrypoint pip brt-train:local freeze | diff <(grep -v '^#' Model-Development/requirements.lock) - && echo "image matches the lock"
  ```

  On 2026-11-15 a linux/arm64 build and a linux/amd64 build (CI's platform) both printed `image matches the lock`.
- **Read the packages of a registered version's image**, for example to compare with the lock (after `gcloud auth configure-docker us-east1-docker.pkg.dev`, once per machine; the digest is `training_image_digest` in the version's `metadata.json`):

  ```bash
  docker run --rm --platform linux/amd64 --entrypoint pip us-east1-docker.pkg.dev/boston-resilience-twin-p2/brt-images/brt-train@sha256:<digest> freeze
  ```

- **Change a package** (bump a pin in `requirements.txt` or add one). The lock must change in the same PR, or the build fails on the conflict. Keep everything else where it is: rebuild the lock with the old lock as constraints, minus the packages that change. The commands write the whole file, header included: the fixed comment lines are kept, and the `# source:`, `# base:` and `# packages:` lines are written from `SOURCE`, the Dockerfile's `FROM` line and the frozen list, so the lock is made on exactly the base the image builds on:

  ```bash
  P='numpy'   # the packages whose pins change, separated by |
  L=Model-Development/requirements.lock
  SOURCE="requirements.txt bumps numpy (PR #<n>), every other package kept from the previous lock"
  BASE=$(sed -n 's/^FROM //p' Model-Development/Dockerfile)
  T=$(mktemp -d); grep '^#' "$L" | grep -Ev '^# (source|base|packages): ' > "$T/fixed.txt"
  grep -v '^#' "$L" > "$T/all.txt"
  if [ -n "$P" ]; then grep -Eiv "^($P)==" "$T/all.txt"; else cat "$T/all.txt"; fi > "$T/rest.txt"
  docker run --rm --platform linux/amd64 -v "$PWD/Model-Development:/m:ro" -v "$T/rest.txt:/c.txt:ro" "$BASE" \
    sh -c 'pip install -q --root-user-action=ignore --disable-pip-version-check -r /m/requirements.txt -c /c.txt && pip check >&2 && pip freeze' > "$T/freeze.txt"
  { cat "$T/fixed.txt"
    printf '# source: %s\n# base: %s, linux/amd64\n# packages: %s\n' "$SOURCE" "$BASE" "$(grep -c . "$T/freeze.txt")"
    cat "$T/freeze.txt"; } > "$L"
  ```

  If pip reports a conflict with a pinned dependency, add that package to `P` too and run it again. Then run `test_steps_requirements.py` and the image check above. With nothing in `P` (`P=''`) and `SOURCE="$(sed -n 's/^# source: //p' "$L")"` (the current `# source:` text, read from the lock rather than pasted: it holds an apostrophe), the commands give back the lock unchanged. To move the base image, change the digest in the Dockerfile's `FROM` first, in the same PR. After the merge, the main run re-scores the champion with the new image; if it cannot load the old `model.joblib`, the re-score step exits 2 and Slack names it ("Model registry (#111, ADR-006)", "The champion loads with today's libraries").
- **Never edit a version by hand**, and never regenerate the whole lock from scratch without a reason in the PR: every transitive package would move at once.
