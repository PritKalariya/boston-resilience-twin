# Runbook: Model CI/CD pipeline

## Model CI/CD pipeline (#123)

`.github/workflows/model.yml` (ADR-028, ADR-032) trains the baseline and the candidates in the training image, picks the winner after the bias check, applies the promotion gates and checks that the saved model reloads. What it is and how to run its steps on a laptop is in `Model-Development/README.md`, "Model CI/CD pipeline and training image". On main it also re-scores the champion, registers the winner in Vertex AI Model Registry and keeps or changes the champion (#111, ADR-006, ADR-035); the registry itself is in [Model registry (#111, ADR-006)](training.md#model-registry-111-adr-006). Commands below were run on 2026-11-15 (the CI ones against the files and logs GitHub still holds); those that read CI use main's run 43781040573 (commit `d700173`, 5 minutes 26 seconds, gates: `keep_champion`, version 4 registered as `candidate`) and, where the text is about it, the dispatch run 43560763834.

### Start a run

- **A pull request** starts it with no action: the workflow runs on every pull request. A newer push to the same branch cancels the older run.
- **A push to main** (a merge) runs it as `ci-writer` and pushes the image. The champion re-score runs before the gates; with passing gates, the registry push and the champion step run after the reload check and write to project 2 (a new version of `surge-forecast`, and the `production` alias on `promote`).
- **A manual dispatch** is enabled (`workflow_dispatch`) and always runs the pipeline, whatever changed. On main it is a main run: it pushes an image to Artifact Registry, registers a model version in project 2 and posts to Slack, so use it deliberately. Run 43560763834 (a dispatch on main, success) pushed an image and posted to Slack; it ran before the registry steps were real.

```bash
gh workflow run model.yml --ref main
gh workflow run model.yml --ref main -f reason="<why>" -f manifest=gs://boston-resilience-twin-data/manifests/<as_of>.json   # a retrain on that evening's data, as monitor.yml sends it; refused on main until go-live (below)
```

```bash
gh run list --workflow model.yml --branch main --limit 5       # newest first: status, title, run id, time
gh run list --workflow model.yml --event pull_request --limit 3
```

A pull request run takes about 3 minutes (2 m 53 s on run 43782266734) and a main run about 5 (5 m 26 s on run 43781040573); a run is stopped after 30 minutes. The pipeline starts only when a changed file is under `Model-Development/`, or is `model.yml`, `.github/scripts/in_image.sh`, `.github/scripts/pull_training_data.py`, `Data-Pipeline/dvc.lock` or `Data-Pipeline/config/feature_catalog.csv`. Markdown under `Model-Development/` does not count (#175): no step reads it, so a pull request or push that changes only `Model-Development/README.md` (or any other `.md` file there) skips the pipeline, and `model-ci` passes. With any other model file in the same change, the pipeline runs. A moved file counts under both its old and its new name (`git diff --no-renames`), so a script renamed to a `.md` file, or `dvc.lock` moved away, still runs it. A dispatch always runs it.

### Training data: a manifest or the git dvc.lock (#167, ADR-046)

The step "Pull the training data" runs `.github/scripts/pull_training_data.py` on the runner. It fetches the two files training reads and decides the run's data version:

- **A dispatch with `manifest`** trains on that manifest's labels and features, whatever the setting says. A dated file's `as_of` must be its file name's date. On main (`MAIN_RUN`, where the registry is written) it is refused while `DATA_SOURCE` is `dvc_lock`, so a retrain that monitor.yml dispatches before go-live fails "Pull the training data" with `a manifest dispatched on main ... needs DATA_SOURCE manifest` and trains on nothing. A refused retrain is not retried: `Monitoring/src/monitoring/dispatch.py` counts a failed run as dispatched (only a cancelled one is not), so it uses up that decision and opens its cooldown. `monitor.yml` stays green, and Slack gets a separate "pipeline failed" naming "Pull the training data", without the reason, which is in the run's log.
- **Otherwise `DATA_SOURCE`** in `model.yml` (the `pipeline` job's `env`) decides:
  - `dvc_lock`, the committed value until go-live: a `dvc pull` of the two files the git `Data-Pipeline/dvc.lock` names. This is also the reference backtest (ADR-043).
  - `manifest`: `gs://boston-resilience-twin-data/manifests/latest.json`, which must be byte-identical to the dated file of its `as_of`. A missing `latest.json` or bucket fails the run. There is no fallback to the git lock.

From a manifest, both files are downloaded to `.partial` files from their `content_path`, which must be the md5's object in the DVC remote of `.dvc/config`. Only when both have the manifest's md5 and size do they replace the files training reads, so a failure while downloading or checking leaves the old pair. The replace itself is two renames: a failure between them, or in writing `artifacts/manifest.json`, exits 2 and can leave new labels beside old features, which the next pull replaces. Every failure, a bucket error or a stalled read included, exits 2, and the step has a 10 minute limit (gcsfs also stops a request after 60 s). The manifest's bytes go to `artifacts/manifest.json`, and pull data, train, evaluate, the re-score and the reload check get `--manifest artifacts/manifest.json`. The data version in `data_version.txt`, `run.json`, the gate report and the registry's `metadata.json` is then `sha256:` plus the sha256 of those bytes, the same value as the live `data_version` of that evening's forecasts. The registry's `data_version` label holds the first 32 hex characters of that sha256, without `sha256:` (`_hash_label` in `registry.py`). From the git lock the version stays the sha256 of `dvc.lock`. The job summary's "Training data" lines say which, for example `the manifest gs://boston-resilience-twin-data/manifests/<as_of>.json, data version sha256:...` or `the git dvc.lock (DATA_SOURCE dvc_lock)`. A manifest built with a different `feature_catalog.csv` than the checkout's adds a warning: training reads the checkout's catalog and stops on an input the features lack.

**Go-live** is one pull request, made only after the first manifest is confirmed:

1. Once an evening run has written a manifest, train on it from a branch (a branch run never writes the registry):

   ```bash
   gcloud storage ls gs://boston-resilience-twin-data/manifests/
   gh workflow run model.yml --ref <branch> -f manifest=gs://boston-resilience-twin-data/manifests/<as_of>.json
   ```

   On 2026-12-06, run 47629568503 (branch `186-live-data-versions-docs`, main's code at `8819a6b` plus docs) did this with `manifests/2026-12-05.json`: "Pull the training data" printed `data: the manifest gs://boston-resilience-twin-data/manifests/2026-12-05.json`, `step_pull_data` printed `labels and features match the manifest of 2026-12-05`, the gates decided `promote`, the reload check passed, and the registry steps were skipped, as on every branch.

2. When that run passes "Pull the training data" and the gates, open a pull request that sets `DATA_SOURCE: manifest` in `model.yml` and pins the `DATA_SOURCE` assert in `Model-Development/tests/test_steps_workflow.py` to `manifest`, citing the run id. Until it merges, a retrain monitor.yml dispatches on main is refused (above), so this branch run is the first run on a manifest.

After go-live, `model-ci` is a required check, so a missing, broken or mismatched `latest.json` fails every model pull request and main push. To recover, fix the evening run so it writes a valid manifest, or merge a pull request that sets `DATA_SOURCE: dvc_lock` and the test back until it does. A pull request that adds a model input to `feature_catalog.csv` before any evening run has built it can also set `dvc_lock` with its new `dvc.lock`; it then fails the pinned test, so it sets both back before merging.

Check what a run would pull, from a laptop with application default credentials:

```bash
gcloud storage ls gs://boston-resilience-twin-data/manifests/
gcloud storage cat gs://boston-resilience-twin-data/manifests/latest.json | jq '.as_of, .files.labels.md5, .files.features.md5'
```

On 2026-12-04 the first printed `One or more URLs matched no objects`: no evening run had written a manifest yet. On 2026-12-06 it listed `2026-12-04.json`, `2026-12-05.json` and `latest.json`, and the second printed `"2026-12-05"`, `"8ee96dd1385a41631549f363a8731c2d"` and `"8eed3805e8e28c75e416ada2ae63be0a"`. To train on a manifest from a laptop, without the workflow, see the Model-Development README's [Training data: a manifest or the git dvc.lock (D13)](../../Model-Development/README.md#training-data-a-manifest-or-the-git-dvclock-d13).

### The `model-ci` required check

`pipeline` is skipped when no model file changed, and GitHub counts a skipped required job as passed, which would also hide a failed `changes` job. So the required check is `model-ci`, a third job with `if: always()`: it passes when `pipeline` succeeded, or when `changes` found no model file and `pipeline` was skipped, and fails on anything else, including a failed `changes`. Never mark `pipeline` as required, and if the job `model-ci` is renamed, change the branch rule too, or every pull request waits for a check that never reports.

```bash
gh api repos/PritKalariya/boston-resilience-twin/branches/main/protection/required_status_checks --jq '.contexts[]'
gh run view 43518003043 --json jobs --jq '.jobs[]|.name+": "+.conclusion'
```

The first prints `Lint and test (Python 3.12)` and `model-ci` (the rule is also "up to date before merging"). The second is a pull request that touched no model file: `Detect model changes: success`, `model-ci: success`, `Train, evaluate, gate: skipped`, and `model-ci`'s log says `changes=success model_changed=false pipeline=skipped`. A pull request with a model change shows all three jobs run (run 43544972672). A fork pull request gets no Google token, so its `pipeline` fails at the auth step: a maintainer reruns it from a branch of this repository.

### Read a run

```bash
gh run view <run id>                                    # the jobs and their results; <run id> is the id the list above prints
gh api repos/PritKalariya/boston-resilience-twin/actions/jobs/$(gh run view <run id> --json jobs --jq '.jobs[]|select(.name=="Train, evaluate, gate")|.databaseId')/logs | sed 's/\x1b\[[0-9;]*m//g' | grep -E 'pushed |"decision"|Slack message'
D=$(mktemp -d); gh run download <run id> -D "$D"        # the artifacts, kept 90 days
jq '.decision, .f1_gate.reason, .fairness_gate.reason' "$D/model-artifacts/gate_report.json"
jq -r '.winner, .selected' "$D/model-artifacts/evaluation.json"
```

On run 43781040573 the first command prints the three jobs, each with a check mark: `Detect model changes` in 10s, `Train, evaluate, gate` in 5m6s and `model-ci` in 3s. The second prints (each line behind a timestamp) the `pushed ...brt-train@sha256:b2eb79f2...` line, three `"decision": "keep_champion"` lines (the gate report, the push record's `metadata.gate` and the promotion record) and `Slack message sent: training complete`. The last two print `"keep_champion"`, `margin 0.221623 >= threshold 0.05`, `gap 0.043454 <= threshold 0.15`, then `lightgbm` and `lightgbm: best validation F1 and its fairness gate passes`. The decision is `keep_champion` and not `promote` because the champion was re-scored on this data version and the candidate's validation F1 (0.343529) equals its. (`gh run view <run id> --log` printed nothing with gh 2.46.0, so the log comes from the API.) The Notify Slack step names the first failed step, and the artifacts are uploaded even when a step failed, so the folder holds what ran before it. `bias/bias_report.md` is the winner's validation bias report and `evaluation.json` lists ADR-026's reopen conditions. The files of the registry steps (`champion_rescore.json`, `push.json`, `registry.json`, `promotion.json`, and `champion.json` after a `promote`) are listed in the README's "What it produces".

### Gate failed (exit 1)

`gates.py` exits 1 when a candidate does not beat the seasonal baseline by 0.05 F1, or the worst-group recall gap is above 0.15; `gate_report.json` has decision `blocked` and says which gate in `f1_gate.reason` and `fairness_gate.reason` (print them with the `jq` line above). Slack says "gate failed" and "Model not pushed".

- **On a pull request** the run stays green and `model-ci` passes: the log and the job summary show a warning, "Gates failed (not a merge blocker)". Merging code does not promote a model. Read the numbers and decide whether the code change caused it (compare with main's newest `gate_report.json`).
- **On main** the run fails and nothing after the gates runs, so no reload check, registry push or champion step. The image was already pushed right after the build (every main run pushes one), so a failed run still has an image, and the champion re-score has run (it only reads the registry).
- **The fix is never in `gates.csv`.** ADR-026 froze its thresholds and the poverty groups before any model trained, and the build fails if `poverty_groups.csv` no longer matches its sha256. Improve the model or the data in a new pull request; a change to a threshold is a new ADR by its owner.

### Pipeline failed (exit 2)

Slack says "pipeline failed" and names the step. Look at that step's log first. Every run stops at its first failed step. The message says "Model not pushed" unless this run's `registry.json` shows a registered version (`pushed` true and a `model_version`), as after a failed `Set champion`: then it says "Model registered as `<version>` with the candidate alias; check the production and previous aliases with registry.py status" (#175). Run `registry.py status` ([Model registry (#111, ADR-006)](training.md#model-registry-111-adr-006)) before rerunning anything.

- **Authenticate to Google Cloud** (`ci-reader` on pull requests and branches, `ci-writer` on main only): a fork pull request has no token and fails here by design. Otherwise the Workload Identity provider or the identity's grant in project 2 (#131, ADR-030) changed; do not work around it in the workflow.
- **Pull the training data**: the `::error::` line names the cause.
  - `... does not exist (or the bucket cannot be found)`, `... is not byte-identical to ...`, `... holds the manifest of as_of ...` or `... is not the DVC remote's object for its md5`: the manifest is missing or broken. Read it with the `gcloud storage cat` line above. A broken manifest comes from the evening run (#162), so fix it there and dispatch again; never edit a manifest in the bucket.
  - `<name>: the downloaded file has md5 ... but the manifest lists ...` or `... does not exist in the DVC remote`: the object the manifest names is not the file the evening run uploaded. Training never sees it, and the old pair of files stays. Tell the evening run's owner. If it cannot be fixed the same day, the recovery under Go-live above (a pull request setting `dvc_lock`) keeps model pull requests running; never set it only to make one run pass.
  - `cannot read ...` or `cannot download ...` with an error type (`OSError: Forbidden`, a timeout): the bucket or the network failed. Rerun the job once; if it repeats, check the identity's read grant below.
  - An error such as `Anonymous caller does not have storage.objects.get access ... 401` means the identity cannot read the bucket in project 1.
  - `<file> is missing or empty after the pull`, or `dvc pull of the labels and features failed`, is the git lock's path. On a laptop, `dvc status -c Data-Pipeline/data/processed/labels.parquet Data-Pipeline/data/processed/features.parquet` prints `Cache and remote 'gcs' are in sync.` when the commit's data is on the remote; if not, the data was never pushed (`dvc_push.py`, [Versioned data (DVC)](dvc.md#versioned-data-dvc)).
- **Build the training image**: the Dockerfile installs `requirements.txt` with `-c requirements.lock` (#155), so a pin in `requirements.txt` that conflicts with the lock fails `pip install`; `pip check` found an inconsistent package set; or `gates.py --validate-config` failed because `gates.csv` or `poverty_groups.csv` changed without its sha256. Reproduce on a laptop:

  ```bash
  docker build -f Model-Development/Dockerfile -t brt-train:local .
  docker run --rm brt-train:local python Model-Development/scripts/gates.py --validate-config
  ```

  The second prints `18 gate settings loaded` and both sha256 values, and exits 0.
- **Check the image against the lock** (the step right after the build): the built image's `pip freeze` differs from `Model-Development/requirements.lock`, so the step prints the `diff` (`<` is the lock, `>` the image) and `::error::the image's pip freeze differs from Model-Development/requirements.lock`, and fails. A package in the image that the lock lacks, a lock line the image lacks, and a version pip installed differently all fail it; on a passing run it prints `image matches the lock: 95 packages` (run 43781040573). Reproduce and fix it with [Training image package lock (#111)](training.md#training-image-package-lock-111): [check an image against the lock](training.md#training-image-package-lock-111), and change a package only there, in the same PR as the `requirements.txt` change.
- **A step** (`Check the data`, `Train`, `Evaluate`, `Reload check`) printed `error: ...` and exited 2. Run the chain from the README on the same data version: `pull_data` stops on a file that is missing or not parquet, or whose md5 is not the manifest's, `train` on a model that failed or an input whose missing share moved ([Training interface (#106, ADR-027)](training.md#training-interface-106-adr-027)), `evaluate` on a run trained on another data version, `reload_check` when the reloaded model scores differently from training.
- **A registry step** (`Re-score the champion`, `Registry push`, `Set champion`; main only) printed `error: ...` and exited 2. On main these run with `--require-access`, so project 2 refusing the first call (no access) fails the step, where on a laptop the same call skips; a 401 or 403 after the first call answered fails it on every ref. The push also fails on main without `GITHUB_SHA` or without the registry digest of the image. The causes and fixes (a missing role, the Vertex AI service agent's grant, a push that failed after uploading, a promotion that failed partway, a champion that no longer loads) are in [Model registry (#111, ADR-006)](training.md#model-registry-111-adr-006). These steps run only on main: reproduce them from a laptop with the command in that section, never by adding the credentials flag to the chain in the README.

### Find the image a run pushed

Main runs only; a pull request builds the image but does not push it, and its `image_digest.txt` holds a local image ID. A run's image is the digest in its `image_digest.txt`. The tag `<git sha>` points to the newest push of that commit, so a dispatch or rerun on the same commit moves the tag to the new image and leaves the earlier one untagged; it is still there by digest.

```bash
D=$(mktemp -d); gh run download <run id> -D "$D"; cat "$D/model-artifacts/image_digest.txt"
gcloud artifacts docker images list us-east1-docker.pkg.dev/boston-resilience-twin-p2/brt-images/brt-train --include-tags
gcloud artifacts docker images describe <digest>        # <digest> is the whole line the first command prints
gcloud ai models list-version 586684011418484736 --region=us-east1 --project=boston-resilience-twin-p2   # the registry versions; 586684011418484736 is the id of `surge-forecast` in `gcloud ai models list`
```

The first prints the digest of that run's image. Run 43781040573 printed `...brt-train@sha256:b2eb79f21a21936fde9e6e191e63bc9d819f191dc0f628c8864e4d402365fa82`. The list has one row per image (`gcloud artifacts docker images list ... --format='value(version)' | wc -l` prints the count). The tag `d7001731c28802e4b33feaec0b77acb32a63375b` is on `sha256:b2eb79f21a21...`. `describe` on that digest prints `fully_qualified_digest` equal to the reference it was given. The fourth command prints one row per version of `surge-forecast`; version 4 is the one run 43781040573 registered. `gcloud ai models describe 586684011418484736@4 --region=us-east1 --project=boston-resilience-twin-p2` prints its `containerSpec.imageUri` ending in the same `@sha256:b2eb79f2...` and the labels `git_commit` `d7001731...` and `gate_decision` `keep_champion`. It had the alias `candidate` until the next push took it; `production` stays on version 1, which the gates kept (`@1` prints `default` and `production`). Aliases, rollback and `registry.py status` are in [Model registry (#111, ADR-006)](training.md#model-registry-111-adr-006).

The tag points to the newest push of that commit, so a dispatch or rerun moves it and leaves the earlier image untagged but reachable by its digest: of the two images built from `2afe4bc`, the tag is on the dispatch run 43560763834's `sha256:694b6bb02004...` and the first push, `sha256:2fb821823532...`, was left untagged. The cleanup policy's first pass deleted that one (checked 2026-12-03), when it still deleted untagged training images after 7 days. Since the #207 review (2026-12-04) it keeps every `brt-train` image, tagged or not, because a deploy scores the fixture in the training image its version records ([Cleanup policy on `brt-images`](project-2-terraform.md#cleanup-policy-on-brt-images-176)). So every main run still adds one. `gcloud` needs a login with read access to project 2.

### A Slack alert did not arrive

The webhook is the repository secret `SLACK_ALERT_WEBHOOK`, read only by the last step, Notify Slack. No message is expected for a successful or cancelled pull request.

A repository admin sets the secret under Settings, Secrets and variables, Actions.

```bash
gh api repos/PritKalariya/boston-resilience-twin/actions/secrets --jq '.secrets[].name'   # names only; needs repo admin
gh api repos/PritKalariya/boston-resilience-twin/actions/jobs/$(gh run view <run id> --json jobs --jq '.jobs[]|select(.name=="Train, evaluate, gate")|.databaseId')/logs | sed 's/\x1b\[[0-9;]*m//g' | grep -E 'Slack|SLACK'
```

The first prints `SLACK_ALERT_WEBHOOK`. In the second, `Slack message sent: <kind>` means Slack took it (check the channel and the webhook's app). `::warning::SLACK_ALERT_WEBHOOK is empty (not set, or a fork PR)` means the secret is missing or the run is a fork's; the message it would have sent follows in the log. `is not an https URL` means the value is wrong, and `Slack post failed (<ExceptionType>)` is a Slack or network error; neither fails the run. To see the message for a finished run without sending it:

```bash
D=$(mktemp -d); gh run download 43781040573 -D "$D"
env -u SLACK_ALERT_WEBHOOK python3 Model-Development/scripts/steps/step_notify.py --artifacts "$D/model-artifacts" --repo PritKalariya/boston-resilience-twin --ref main --run-url https://github.com/PritKalariya/boston-resilience-twin/actions/runs/43781040573 --job-status success --main
```

It prints the warning and `Model pipeline: training complete` with the data version, `Decision: keep_champion`, `F1 margin: 0.2216` and `Worst-group recall gap: 0.0435` (run 43781040573). The same webhook serves the Airflow alerts ([Pipeline alerts (Slack)](local-stack.md#pipeline-alerts-slack)).
