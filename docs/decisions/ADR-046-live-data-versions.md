# ADR-046: The model workflow trains on the files a data manifest names, checked by md5; the git dvc.lock stays for the reference backtest

- Status: proposed
- Date: 2026-12-04
- Owner: Srikarmk
- Phase: deploy
- Amends ADR-032 decision 1: the runner pulls the labels and features that a data manifest names, by md5, and DVC pulls the git `dvc.lock`'s only when no manifest applies. Only ADR-032's status line changes, to point here. ADR-037 decision 3 gets a dated note.

## Context

ADR-032 decision 1 has the runner `dvc pull` the labels and features that the git `Data-Pipeline/dvc.lock` names. Since #162 (ADR-041) the evening run builds both files every evening on airflow-vm and writes a data manifest ([data-manifest.md](../contracts/data-manifest.md)) that names them by md5. No commit is made. `live_manifest.py` uploads each file create-only to the object its `content_path` names in the DVC remote. A retrain that monitor.yml dispatches (#163) passes the manifest it decided on, and ADR-043 rolls the windows from it. Until now `model.yml` recorded that manifest and trained on the git `dvc.lock` anyway (#167, D13).

These facts shape it:
- `ci-reader` and `ci-writer` both hold `roles/storage.objectViewer` on the whole data bucket (`ci_data_bucket_reader` in `Deployment/terraform/iam.tf`). No new grant is needed.
- The runner installs DVC with dvc-gs (`requirements-pull.txt`), which brings gcsfs. gcsfs maps every 404 to `FileNotFoundError`, a missing bucket included, and waits on a request forever by default. The training image has no credentials outside the three registry steps (ADR-035).
- On 2026-12-04 the bucket held no manifest: `gcloud storage ls gs://boston-resilience-twin-data/manifests/` printed `One or more URLs matched no objects`.
- `Model-Development/config` and `train.py`, `selection.py` and `training_data.py` are dependencies of the DVC stage `select`. Editing one makes `lock_check.py` fail until the stage lock is refreshed.

## Decision

1. **Which data a run trains on.**
   - A dispatch's `manifest` input wins: it is the data the retrain is for. On main before go-live it is refused (decision 2).
   - Otherwise `DATA_SOURCE`, an environment setting of the `pipeline` job in `model.yml`, decides:
     - `dvc_lock`: the git `dvc.lock`, as ADR-032 did. It is the committed value until go-live, and the reference backtest (ADR-043).
     - `manifest`: `manifests/latest.json`. A missing `latest.json` or bucket fails the run; there is no fallback to the git lock.
   - Push, pull request and dispatch runs all follow this rule.
2. **An explicit go-live.** The first manifest is confirmed by a branch dispatch on it (`gh workflow run model.yml --ref <branch> -f manifest=<dated>`; a branch run never writes the registry). When that run passes, one pull request sets `DATA_SOURCE` to `manifest`, pins `test_steps_workflow.py`'s `DATA_SOURCE` assert to `manifest` (so a later pull request that sets `dvc_lock` must change the test, which its reviewer sees) and cites the run. Until then every run on main trains on the git lock: a manifest dispatched on main, which is how monitor.yml asks for a retrain (#163), is refused while `DATA_SOURCE` is `dvc_lock`, since that run would write the registry before the first manifest is confirmed. A refused retrain is not retried: `Monitoring/src/monitoring/dispatch.py` counts a failed run as dispatched (only a cancelled one is not), so it uses up that decision and opens its cooldown. `monitor.yml` stays green, and Slack gets a separate "pipeline failed" naming "Pull the training data", without the reason, which is in the run's log. A dispatch on a branch is allowed, and is the first run on a manifest. The switch is then a reviewed commit with a run behind it, and the history says which data each commit trained on. It can wait past the Expo.
3. **One name per manifest.** `latest.json` must be byte-identical to `manifests/<as_of>.json` of its `as_of`, as the contract requires, or the run fails. The run names the dated file. A dispatched manifest must be a file under `gs://boston-resilience-twin-data/manifests/`, and a dated file's `as_of` must be its file name's date, so the summary's name and the rolled windows (ADR-043) cannot disagree.
4. **Download by md5, checked before use.**
   - `.github/scripts/pull_training_data.py` runs on the runner. It reads the manifest's `files.labels` and `files.features`.
   - Each `content_path` must be exactly `<remote>/files/md5/<2 hex>/<30 hex>` of its md5, where `<remote>` is the DVC remote in `.dvc/config`, so a manifest cannot point the runner at another object.
   - Each `md5` must be 32 lowercase hex and each `size_bytes` a positive integer; `training_data.read_manifest` applies the same rule in the image.
   - Both files go to `.partial` files first. Only when both have the manifest's md5 and size do they replace the files training reads, so a failure while downloading or checking leaves the old pair and no `.partial`. The replace is two renames on one filesystem: a failure between them, or in writing `artifacts/manifest.json`, exits 2 and can leave new labels beside old features until the next pull. No backup and restore is kept for that.
   - Every failure exits 2 and fails the step "Pull the training data", a bucket, permission or network error included (exit 1 is a failed gate, ADR-028). Slack's "pipeline failed" names that step.
   - gcsfs is pinned in `requirements-pull.txt` (2026.8.1, the version the Airflow constraints and dvc-gs 3.1.0 resolve to), and a request stops after 60 s. The step has a 10 minute limit, so a stalled read cannot hold the required check for the job's 30.
   - A manifest whose `feature_catalog_sha256` is not the checkout's `feature_catalog.csv` (hashed with LF line endings, as the manifest is) gets a warning in the summary. Training reads the checkout's catalog: an input the features lack stops `load_table` ("features.parquet is missing columns"), and a removed input trains on fewer columns.
   - The script uses the credentials file the auth step exports.
5. **The data version is the manifest's sha256.**
   - The manifest's exact bytes go to `artifacts/manifest.json` (uploaded with the artifacts). Every step that records or reads the data version gets it as `--manifest`: pull data, train, evaluate, re-score and the reload check.
   - In the image, `step_pull_data` checks the mounted labels' and features' md5 and size against the manifest again. It then writes `data_version.txt` with `training_data.run_data_version`: `"sha256:"` plus the sha256 of the manifest's bytes, or, with no manifest, the git `dvc.lock`'s as before.
   - `train.py` and `selection.py` record the same value. It reaches `run.json`, the gates input and gate report, the registry's `metadata.json` and the version's `data_version` label, through the code that carries it today.
6. **The champion check is unchanged.** `registry.py rescore`, given the same manifest, scores the champion on that data version and the challenger's validation rows. `set_champion_block` and the promotion rule compare the two data versions as strings, so they hold for either source. The champion's own `trained_on` may be a lock's or a manifest's.
7. **The change filter** adds `.github/scripts/pull_training_data.py`, so a change to how data is pulled runs the pipeline.

**Evidence** (2026-12-04, on `167-live-data-versions`):
- The pull script's tests use a fake bucket and D5's fixture manifest. They cover the latest manifest, a dispatched one, the git lock, an empty bucket and a bucket with dated files but no `latest.json` (both fail), a dated file whose `as_of` is another date, a corrupted features file (both old files stay), a read that fails partway, a 403 and any other error (exit 2 with the stack and an `::error::` line), a manifest dispatched on main before go-live (refused) and on a branch (pulled), the catalog warning (a `::warning::` in the log, a plain sentence in the summary), a summary that cannot be written (exit 2), a missing object, a `latest.json` that differs from its dated file, and a `content_path` outside the remote.
- The step tests run pull data, train and evaluate on a fixture manifest that names a synthetic repo's files. Every run, the gates input and the bias report carry the manifest's sha256. The pull step refuses a labels file whose md5 differs.
- The registry test re-scores a champion on a manifest's data version, and the promotion rule refuses a champion re-scored on the git lock's.
- Against the real bucket, with application default credentials, the script's download path fetched the labels and features of the current `dvc.lock` by md5 through gcsfs. They were byte-identical to what `dvc pull` fetched.

## Alternatives considered

| Option | Cost | Effort | Failure behavior |
|---|---|---|---|
| **Download by md5 on the runner with gcsfs, `DATA_SOURCE` in `model.yml`, switched by an explicit go-live pull request (chosen)** | $0; on 2026-12-04 the labels were 1.46 MB and the features 3.94 MB | Small: one script and its tests | A missing or changed object fails "Pull the training data" by name |
| Switch implicitly: `manifest` committed, falling back to the git lock while `manifests/` is empty | $0 | Small | The first evening run switches every pull request and main push to live data with no commit, and that is the first time the manifest path runs in CI. A missing or renamed bucket also reads as empty (gcsfs maps every 404 to `FileNotFoundError`), so it would train on old data and look healthy |
| `dvc pull` from a `.dvc` file written from the manifest | $0 | Medium | Couples the pull to DVC's repo state on the runner; the md5 check is DVC's, not ours, and a wrong path is harder to read in the log |
| `gcloud storage cp` on the runner | $0 | Small | Not testable with a fake bucket; another tool whose presence on the runner image is assumed |
| The VM commits each evening's `dvc.lock` | $0 | Large | A commit on main every evening, which runs `model.yml` every evening; the VM has no push rights and must not get them |
| `data_source` in `training.csv` | $0 | Small | `Model-Development/config` is a dependency of the `select` stage, so flipping the setting makes the lock check fail until the stage is rerun |
| A repository variable | $0 | Small | Changed outside git and review, so the history does not say which data a run should have used |
| Fall back to the git lock whenever `latest.json` is missing | $0 | Small | A lost `latest.json` after go-live turns every run back to old data with only a summary line |

## Consequences

- The largest cost: after go-live `model-ci` is a required check, so a missing, broken or mismatched `latest.json` fails every model pull request and main push until the evening run writes a valid one. The recovery is to fix the evening run, or merge a pull request that sets `DATA_SOURCE` back to `dvc_lock` until it is fixed.
- After go-live, model runs on pull requests train on the newest evening's data. Two runs a day apart can differ, and a gate warning on a pull request can come from the data rather than the code.
- A pull request that adds a model input to `feature_catalog.csv` trains against a manifest built before it, so training stops on the missing column until an evening run on main builds it. Such a pull request can set `DATA_SOURCE` to `dvc_lock` with its new `dvc.lock` to test, and must set it back before merging.
- The reference backtest that the README, ADR-026 and ADR-027 quote is the DVC stage `select` and `model.yml` with `DATA_SOURCE` `dvc_lock`. Neither changes.
- A model trained from a manifest records that manifest's sha256 as its training data version. That is the same value as the live `data_version` of forecasts made from that evening's data. The contracts README now says when the two are equal instead of saying they never are.
- `dvc gc -c` must never run on the remote: no git commit points at the objects the manifests name (already said in `live_manifest.py`).
- `train.py`, `selection.py` and `training_data.py` changed, so `Model-Development/dvc.lock` was refreshed in the training image. A run with no manifest selects the same model with the same validation and test F1, precision and recall.

## Revisit when

- the manifest contract moves past `manifest/v1`, or the DVC cache layout (`files/md5/`) changes;
- pull requests that change the data inputs often need model CI before an evening run has built their data;
- the live run ends and the bucket's newest manifest stops moving, so `DATA_SOURCE` should go back to `dvc_lock`.
