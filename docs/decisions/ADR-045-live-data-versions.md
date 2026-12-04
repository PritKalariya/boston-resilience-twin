# ADR-045: The model workflow trains on the files a data manifest names, checked by md5; the git dvc.lock stays for the reference backtest

- Status: proposed
- Date: 2026-12-04
- Owner: Srikarmk
- Phase: deploy
- Amends ADR-032 decision 1: the runner pulls the labels and features that a data manifest names, by md5, and DVC pulls the git `dvc.lock`'s only when no manifest applies. Only ADR-032's status line changes, to point here.

## Context

ADR-032 decision 1 has the runner `dvc pull` the labels and features that the git `Data-Pipeline/dvc.lock` names. Since #162 (ADR-041) the evening run builds both files every evening on airflow-vm and writes a data manifest ([data-manifest.md](../contracts/data-manifest.md)) that names them by md5. No commit is made. `live_manifest.py` uploads each file create-only to the object its `content_path` names in the DVC remote. A retrain that monitor.yml dispatches (#163) passes the manifest it decided on, and ADR-043 rolls the windows from it. Until now `model.yml` recorded that manifest and trained on the git `dvc.lock` anyway (#167, D13).

These facts shape it:
- `ci-reader` and `ci-writer` both hold `roles/storage.objectViewer` on the whole data bucket (`ci_data_bucket_reader` in `Deployment/terraform/iam.tf`). No new grant is needed.
- The runner installs DVC with dvc-gs (`requirements-pull.txt`), which brings gcsfs. The training image has no credentials outside the three registry steps (ADR-035).
- On 2026-12-04 the bucket held no manifest: `gcloud storage ls gs://boston-resilience-twin-data/manifests/` printed `One or more URLs matched no objects`.
- `Model-Development/config` and `train.py`, `selection.py` and `training_data.py` are dependencies of the DVC stage `select`. Editing one makes `lock_check.py` fail until the stage lock is refreshed.

## Decision

1. **Which data a run trains on.**
   - A dispatch's `manifest` input wins: it is the data the retrain is for.
   - Otherwise `DATA_SOURCE`, an environment setting of the `pipeline` job in `model.yml`, decides:
     - `manifest`, the committed value: `manifests/latest.json`.
     - `dvc_lock`: the git `dvc.lock`, as ADR-032 did. This is the reference backtest (ADR-043).
   - Push, pull request and dispatch runs all follow this rule.
2. **Before go-live.** With `DATA_SOURCE` `manifest` and no `latest.json`, the run pulls from the git `dvc.lock` only when `manifests/` holds no file at all, and the job summary says so. A folder with dated manifests but no `latest.json` fails the run. After go-live, a lost `latest.json` cannot quietly turn runs back to the git lock.
3. **One name per manifest.** `latest.json` must be byte-identical to `manifests/<as_of>.json` of its `as_of`, as the contract requires, or the run fails. The run names the dated file. A dispatched manifest must be a file under `gs://boston-resilience-twin-data/manifests/`.
4. **Download by md5, checked before use.**
   - `.github/scripts/pull_training_data.py` runs on the runner. It reads the manifest's `files.labels` and `files.features`.
   - Each `content_path` must be exactly `<remote>/files/md5/<2 hex>/<30 hex>` of its md5, where `<remote>` is the DVC remote in `.dvc/config`, so a manifest cannot point the runner at another object.
   - Each file goes to a `.partial` file. It replaces the file training reads only when its md5 and size are the manifest's.
   - Any failure exits 2 and fails the step "Pull the training data". Slack's "pipeline failed" names that step.
   - The script uses gcsfs, which dvc-gs installs, and the credentials file the auth step exports.
5. **The data version is the manifest's sha256.**
   - The manifest's exact bytes go to `artifacts/manifest.json` (uploaded with the artifacts). Every step that records or reads the data version gets it as `--manifest`: pull data, train, evaluate, re-score and the reload check.
   - In the image, `step_pull_data` checks the mounted labels' and features' md5 and size against the manifest again. It then writes `data_version.txt` with `training_data.run_data_version`: `"sha256:"` plus the sha256 of the manifest's bytes, or, with no manifest, the git `dvc.lock`'s as before.
   - `train.py` and `selection.py` record the same value. It reaches `run.json`, the gates input and gate report, the registry's `metadata.json` and the version's `data_version` label, through the code that carries it today.
6. **The champion check is unchanged.** `registry.py rescore`, given the same manifest, scores the champion on that data version and the challenger's validation rows. `set_champion_block` and the promotion rule compare the two data versions as strings, so they hold for either source. The champion's own `trained_on` may be a lock's or a manifest's.
7. **The change filter** adds `.github/scripts/pull_training_data.py`, so a change to how data is pulled runs the pipeline.

**Evidence** (2026-12-04, on `167-live-data-versions`):
- The pull script's tests use a fake bucket and D5's fixture manifest. They cover the latest manifest, a dispatched one, the git lock, the pre-go-live fallback, a corrupted or missing object, a `latest.json` that differs from its dated file, and a `content_path` outside the remote.
- The step tests run pull data, train and evaluate on a fixture manifest that names a synthetic repo's files. Every run, the gates input and the bias report carry the manifest's sha256. The pull step refuses a labels file whose md5 differs.
- The registry test re-scores a champion on a manifest's data version, and the promotion rule refuses a champion re-scored on the git lock's.
- Against the real bucket, with application default credentials, the script's download path fetched the labels and features of the current `dvc.lock` by md5 through gcsfs. They were byte-identical to what `dvc pull` fetched.

## Alternatives considered

| Option | Cost | Effort | Failure behavior |
|---|---|---|---|
| **Download by md5 on the runner with gcsfs, `DATA_SOURCE` in `model.yml` (chosen)** | $0; about 5 MB read per run | Small: one script and its tests | A missing or changed object fails "Pull the training data" by name |
| `dvc pull` from a `.dvc` file written from the manifest | $0 | Medium | Couples the pull to DVC's repo state on the runner; the md5 check is DVC's, not ours, and a wrong path is harder to read in the log |
| `gcloud storage cp` on the runner | $0 | Small | Not testable with a fake bucket; another tool whose presence on the runner image is assumed |
| The VM commits each evening's `dvc.lock` | $0 | Large | A commit on main every evening, which runs `model.yml` every evening; the VM has no push rights and must not get them |
| `data_source` in `training.csv` | $0 | Small | `Model-Development/config` is a dependency of the `select` stage, so flipping the setting makes the lock check fail until the stage is rerun |
| A repository variable | $0 | Small | Changed outside git and review, so the history does not say which data a run should have used |
| Fall back to the git lock whenever `latest.json` is missing | $0 | Small | A lost `latest.json` after go-live turns every run back to old data with only a summary line |

## Consequences

- After go-live, model runs on pull requests train on the newest evening's data. Two runs a day apart can differ, and a gate warning on a pull request can come from the data rather than the code.
- A pull request that adds a model input to `feature_catalog.csv` trains against a manifest built before it, so training stops on the missing column until an evening run on main builds it. Such a pull request can set `DATA_SOURCE` to `dvc_lock` with its new `dvc.lock` to test, and must set it back before merging.
- The reference backtest that the README, ADR-026 and ADR-027 quote is the DVC stage `select` and `model.yml` with `DATA_SOURCE` `dvc_lock`. Neither changes.
- A model trained from a manifest records that manifest's sha256 as its training data version. That is the same value as the live `data_version` of forecasts made from that evening's data. The contracts README now says when the two are equal instead of saying they never are.
- `dvc gc -c` must never run on the remote: no git commit points at the objects the manifests name (already said in `live_manifest.py`).
- `train.py`, `selection.py` and `training_data.py` changed, so `Model-Development/dvc.lock` was refreshed in the training image. A run with no manifest gives the same numbers as before.

## Revisit when

- the manifest contract moves past `manifest/v1`, or the DVC cache layout (`files/md5/`) changes;
- pull requests that change the data inputs often need model CI before an evening run has built their data;
- the live run ends and the bucket's newest manifest stops moving, so `DATA_SOURCE` should go back to `dvc_lock`.
