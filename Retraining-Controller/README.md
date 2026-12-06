# Retraining-Controller

The retraining trigger (#170, [ADR-047](../docs/decisions/ADR-047-retraining-rule.md), amending ADR-007): the rule that reads each evening's monitoring output and decides whether to retrain, the monitor workflow's decide step that writes the decision, and the replay the thresholds were calibrated on.

## The rule

A day's decision (`docs/contracts/retrain-decision.md`) says retrain for any of three reasons, read from `monitoring/<date>.json`:

| Reason | Fires when | Threshold |
|---|---|---|
| `f1_decay` | the 30-day F1 is below the served model's validation F1 (registry `metadata.json` `validation.f1`) minus the margin, and the window holds at least the minimum positives | `f1_decay.margin`, `f1_decay.min_positives` |
| `drift_persistent` | `drift.share` is at or above the share on each of the last `days` monitoring dates, today included | `drift.share`, `drift.days` |
| `fairness_gap` | the 30-day recall gap is above the gap, with at least the minimum positives in each poverty group | `fairness.gap`, `fairness.min_group_positives` |

A null metric gives no reason. A retrain opens a cooldown of `cooldown_days`: the decision's `cooldown_until`, which the dispatch rule (`Monitoring/src/monitoring/dispatch.py`) reads, with its other checks (one dispatch a decision date, none while a `model.yml` run is in progress, a forced retrain skips both).

The thresholds are frozen in [config/thresholds.yaml](config/thresholds.yaml). Each decision carries the sha256 of that file's bytes, so a decision names the thresholds it used. The file's `alerts` section holds the drift alert's line (#171); the F1 alert's floor is derived from `f1_decay`, and the Cloud Run alert's thresholds are set on #218.

## The decide step

`python -m retraining.decide --bucket <copy> --today <date> --model <folder> --out <dir>` runs in the Monitoring image in `.github/workflows/monitor.yml` (the image copies `src/retraining` and the thresholds file). It reads today's monitoring output and the earlier ones the drift test needs, and writes `monitoring/decisions/<date>.json` and `latest.json` under `--out`; the workflow uploads both, the dated file first. With no monitoring output for today it writes nothing. The workflow steps are in [docs/runbook/monitoring.md](../docs/runbook/monitoring.md#monitor-workflow-163), and how to read and act on a decision in its [The retrain decision](../docs/runbook/monitoring.md#the-retrain-decision-170-adr-047).

**Run it locally**, Docker only, from the repository root, with a copy of the bucket's monitoring outputs and the served version's folder in `model/`: with project 2 access `Serving/scripts/deploy.py --dry-run --keep model` writes it, and without it run 47440889548's artifacts give the same files ([The replay](#the-replay)). The step reads only the folder's `metadata.json` (`validation.f1`); with no folder it prints `no model folder, so no F1 test` and skips that test:

```bash
docker build -f Retraining-Controller/Dockerfile --target runtime -t brt-retrain:local .
mkdir -p bucket/monitoring out && gcloud storage cp "gs://boston-resilience-twin-data/monitoring/*.json" bucket/monitoring/
docker run --rm --network none -e HOME=/tmp -v "$PWD/bucket:/data:ro" -v "$PWD/model:/model:ro" -v "$PWD/out:/out" brt-retrain:local python -m retraining.decide --bucket /data --today "$(TZ=America/New_York date +%F)" --model /model --out /out
```

Run on main at `5f0d02a` on 2026-12-06, with the bucket's outputs of 2026-12-05 and 2026-12-06 and the champion's `metadata.json` (below), it printed `decision 2026-12-06: no retrain (F1 floor 0.2435; thresholds 2645e2cc0400); wrote 2026-12-06.json and latest.json`. That day's output had no final positive in its 30-day window yet (F1 null) and a drift share of 0.1935. With `--today 2026-12-07`, a date with no output, it printed `no monitoring output for 2026-12-07: no decision written` and exited 0.

## The replay

`retraining.replay` scores a registry version's `model.joblib` on every day of the test window (2025-01-01 to 2026-06-30 by default) as the monitor would have on that day: the 7- and 30-day windows end two days earlier and hold only test-window rows, graded with `monitoring.grade`; drift compares the 14 forecast dates ending the next day with the same dates of earlier years from 2024, with `monitoring.drift`. It applies the rule and the cooldown and writes `timeline.csv`, `replay.png` and `summary.json`.

The committed run is in [replay/](replay/): the champion (registry version 1, `model.joblib` sha256 `80cb778e…`) on `manifests/2026-12-04.json`, with the thresholds in `config/thresholds.yaml`. The champion was trained on 2015 to 2023 and its threshold chosen on 2024, so nothing in the replay window was fitted on.

Run it, Docker only, from the repository root, with a local copy of the bucket holding the manifest and its labels and features files at their `content_path`s, and the version's folder (`model.joblib` and `metadata.json`, as `Serving/scripts/deploy.py --dry-run --keep <folder>` writes it):

```bash
docker build -f Retraining-Controller/Dockerfile --target runtime -t brt-retrain:local .
docker run --rm --network none -e HOME=/tmp -v "$PWD/bucket:/data:ro" -v "$PWD/model:/model:ro" -v "$PWD/replay:/out" brt-retrain:local python -m retraining.replay --bucket /data --manifest 2026-12-04 --model /model --out /out
```

The run takes about eight minutes, most of it one Evidently report a day.

The folder can come without project 2 access: run 47440889548's `model-artifacts` holds the same model (`runs/ci-lightgbm/model.joblib`, sha256 `80cb778e…`, since training is deterministic), and its `push.json` holds the metadata (`jq .metadata push.json > model/metadata.json`). The bucket copy needs the manifest at `manifests/2026-12-04.json` and its two files at the paths of their `content_path`s, under `dvc/files/md5/`. Run so on main at `5f0d02a` on 2026-12-06 (macOS, Docker 29.8.2), it took 8 min 51 s, printed `replay 2025-01-01 to 2026-06-30: 129 days fired, 14 dispatched`, and wrote `timeline.csv`, `replay.png` and `summary.json` byte for byte the committed ones.

**Reading the timeline.** Two things make the replay differ from a live run:
- The windows hold only rows from 2025-01-01 on, so the first days have short windows: on 2025-01-16, the first dispatch, the 30-day window covers 14 days, and its `fairness_gap` had 7 and 6 positives a group. Live windows are always full.
- `drift_persistent` retrains a model whose F1 is fine: the dispatches of 2026-02-02, 2026-02-16 and 2026-03-02 had a 30-day F1 of 0.60 to 0.71, far above the floor of 0.2435. The promotion gate keeps the champion when the retrain does not beat it, so each costs one `model.yml` run (ADR-047, "Consequences").

## What it produces and where results live

- **Each evening's decision:** `monitoring/decisions/<date>.json` and `latest.json` (`docs/contracts/retrain-decision.md`): `retrain`, the `reasons`, `cooldown_until`, `source: live` and `thresholds_sha256`. The monitor's job summary says what it did with it, and the artifact `monitor-plan` holds the plan.
- **The replay:** `timeline.csv` (one row a day: the window's positives, F1, recall gap, drift share and drifted features, the reasons, and whether it dispatched or the cooldown blocked it), `replay.png` and `summary.json` (the model's and the thresholds' sha256, the days that fired, the dispatches and the count of each reason).

| Output | Location | Kept |
|---|---|---|
| Decisions | `gs://boston-resilience-twin-data/monitoring/decisions/` (project 1), uploaded by `monitor.yml` | Until deleted; a replaced `latest.json` is kept 30 days as a noncurrent version (`Deployment/terraform/storage.tf`) |
| The plan of a monitor run | The run's artifact `monitor-plan` (`plan.json`, `runs.json`) | 90 days |
| The replay the thresholds were frozen on | [replay/](replay/), committed | In git |
| The thresholds | [config/thresholds.yaml](config/thresholds.yaml), committed; a decision names it by `thresholds_sha256` | In git |

## Tests

```bash
docker build --target test -f Retraining-Controller/Dockerfile -t brt-retrain:test .
docker run --rm --network none brt-retrain:test python -m pytest tests --cov=retraining --cov-fail-under=70 --cov-report=term-missing
```

CI runs the same through `.github/workflows/component-ci.yml` (the `retraining-controller` job in `ci.yml`).

## Code structure

```
Retraining-Controller/
  Dockerfile                 runtime (the replay) and test; build context: the repository root
  config/thresholds.yaml     the frozen thresholds
  replay/                    the committed replay: timeline.csv, replay.png, summary.json
  src/retraining/            thresholds.py, rule.py, decide.py, replay.py
  tests/
```
