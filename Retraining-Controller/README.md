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

`python -m retraining.decide --bucket <copy> --today <date> --model <folder> --out <dir>` runs in the Monitoring image in `.github/workflows/monitor.yml` (the image copies `src/retraining` and the thresholds file). It reads today's monitoring output and the earlier ones the drift test needs, and writes `monitoring/decisions/<date>.json` and `latest.json` under `--out`; the workflow uploads both, the dated file first. With no monitoring output for today it writes nothing. The workflow steps are in [docs/runbook/monitoring.md](../docs/runbook/monitoring.md#monitor-workflow-163).

## The replay

`retraining.replay` scores a registry version's `model.joblib` on every day of the test window (2025-01-01 to 2026-06-30 by default) as the monitor would have on that day: the 7- and 30-day windows end two days earlier and hold only test-window rows, graded with `monitoring.grade`; drift compares the 14 forecast dates ending the next day with the same dates of earlier years from 2024, with `monitoring.drift`. It applies the rule and the cooldown and writes `timeline.csv`, `replay.png` and `summary.json`.

The committed run is in [replay/](replay/): the champion (registry version 1, `model.joblib` sha256 `80cb778e…`) on `manifests/2026-12-04.json`, with the thresholds in `config/thresholds.yaml`. The champion was trained on 2015 to 2023 and its threshold chosen on 2024, so nothing in the replay window was fitted on.

Run it, Docker only, from the repository root, with a local copy of the bucket holding the manifest and its labels and features files at their `content_path`s, and the version's folder (`model.joblib` and `metadata.json`, as `Serving/scripts/deploy.py --dry-run --keep <folder>` writes it):

```bash
docker build -f Retraining-Controller/Dockerfile --target runtime -t brt-retrain:local .
docker run --rm --network none -e HOME=/tmp -v "$PWD/bucket:/data:ro" -v "$PWD/model:/model:ro" -v "$PWD/replay:/out" brt-retrain:local python -m retraining.replay --bucket /data --manifest 2026-12-04 --model /model --out /out
```

The run takes about eight minutes, most of it one Evidently report a day.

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
