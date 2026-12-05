# ADR-045: Live grading, fairness and drift: graded against the latest final labels, drift against the same weeks from 2024 on, scored with the served model

- Status: proposed
- Date: 2026-12-03 (decisions 4 to 7 revised 2026-12-04 after #212's review)
- Owner: alekhyabulusu
- Phase: deploy
- Amends ADR-008: the drift reference is the same calendar weeks of the forecast-weather years (decision 4), not the training data, and the live fairness gap is the gap between the two poverty groups of `poverty_groups.csv` (decision 3), counted with Fairlearn, not a worst-group gap over the 24 neighborhoods. Only ADR-008's status line changes, to point here.

## Context

#169 (D15) fills the grade and drift steps of the monitor workflow (#163, `.github/workflows/monitor.yml`). It writes `monitoring/<date>.json` ([monitoring-output.md](../contracts/monitoring-output.md)) and the custom metrics ([metric-names.md](../contracts/metric-names.md)), which #170's retrain rule, #171's dashboards and alert policies and #173's brief read. The contracts fix the windows, the 5-positive rule and every field. This ADR records the choices they leave open:
- which labels grade a forecast;
- where the graded rows go;
- how the groups are counted;
- what the drift is measured against;
- how the run reaches the served model;
- how the metrics are written.

These facts shape it:
- The monitor runs in GitHub Actions as `ci-writer`, in `Monitoring/`'s own image, with no network inside the container (ADR-037 decision 4). `ci-writer` reads the whole data bucket, writes only under `monitoring/`, and reads project 2's registry as `deploy.yml` does.
- Live rows take their weather from the day-before forecast. The training years 2015 to 2023 use observed weather, and 2024 is the first forecast-weather year (ADR-003). The 311 system switch, `docs/data/change-points.csv`, falls in 2025 and 2026.
- The registry keeps each version's `model.joblib` and `metadata.json` (ADR-006), not the probabilities it gave on past days. `model.joblib` is a scikit-learn `FixedThresholdClassifier` over LightGBM, which loads with scikit-learn and LightGBM only (`Serving/src/serving/model_store.py`).
- `Serving/scripts/deploy.py --dry-run --version <id> --keep <dir>` already resolves a registry version, downloads its files, checks each sha256 against `metadata.json` and stops before any build (#161).

## Decision

1. **Grading uses the latest manifest's labels.**
   - The labels are the file named by the latest manifest's `files.labels`, checked against its md5. A label is final through the manifest's `last_final_label_date`, so the windows end on `min(last_final_label_date, date - 2 days)`.
   - Every stored forecast up to that day is graded at its own threshold, using the `prediction` it was issued with. A forecast row whose neighborhood-day has no label is not graded, and `grade.json` counts it.
   - A forecast joins its labels by unit and date, never by a data version. A model's training data version can equal a forecast's live one (a retrain on a manifest, #167), so nothing compares the two.
   - Each forecast's `data_version` must be its evening's manifest's: `"sha256:"` plus the sha256 of the stored bytes of `manifests/<as_of>.json`, as `.github/scripts/pull_training_data.py` computes it (#167). A mismatch means an evening was rerun and the rerun did not rewrite its forecast (data-manifest.md, "A rerun for the same `as_of`"). It is found only once that forecast is due, after the evening can be rerun, so failing the step would stop grading, drift and the decision until the forecast left the 30-day window, about a month. Instead that forecast is skipped: it is listed in `grade.json` `skipped_forecasts` with both versions, the step prints a `::warning::`, and the rest are graded (#212 review). The shared fixture manifest, `docs/contracts/fixtures/manifests/2026-11-25.json`, tests both sides against `data_version.txt`.
   - Each run grades again from the current labels. The output is a snapshot of what was final on its date, as the contract says.
2. **The graded rows go in `monitoring/graded/<forecast_date>.parquet`, one file per forecast date.**
   - Each file holds the forecast file's columns plus `label`, `outcome` (`tp`, `fp`, `fn` or `tn`) and `labels_manifest`, the as-of date of the labels used.
   - A rerun replaces the file. No other issue reads it yet, so it is not a contract. A reader that needs it later gets one in `docs/contracts/` first.
3. **The fairness counts come from Fairlearn's `MetricFrame`** (ADR-008).
   - The groups are `poverty_groups.csv`'s `higher` and `lower`, the gate's groups (ADR-033), over the 30-day window. Harbor Islands is ungrouped.
   - The counts are positives, tp, fp and negatives per group. A unit with no poverty group row fails the step. The contract gives the recall, the false-positive rate, the gaps and their nulls.
4. **Drift is measured on the last 14 forecast dates against the same calendar dates of each year from 2024 on.**
   - The current rows are the forecast rows sent to `/predict`: the `files.forecast_rows` of each evening's manifest, checked against its md5, with the forecast's probability.
   - The reference rows come from the latest manifest's features file.
   - 2024 is the start because it is the first year with the same weather source as the live rows. Starting in 2015 would flag the five weather inputs every day for the source change alone.
   - February 29 is left out of a year without one.
   - An input of a day-level catalog group (the calendar, the alerts, the weather and the tide: 15 of the 31 inputs) has one value per day for all 24 neighborhoods. It is tested on one value per date, in the current and the reference rows alike. Tested as 24 copies, 14 days give 336 rows but 14 values, and Evidently's default test reads ordinary year-to-year weather as drift: on the features file, `drift.share` was 0.26 to 0.58 on nine ordinary windows from 2025-02-15 to 2026-11-20 (#212's review). The 311 ratios and the static descriptors vary by neighborhood and keep 24 rows a day.
   - With no current or no reference rows, `drift.share` is null with `no data` and the probability test does not run.
5. **The reference probabilities come from the served model, scored offline.**
   - The runner downloads the version that issued the newest forecast with `deploy.py --dry-run --version <id> --keep model`.
   - In the image, `monitoring.model` checks it again before it loads: the sha256 of `model.joblib`, `metadata.json`'s `mlflow_run_id` against the forecasts' `model_run_id`, and the embedded threshold. Unpickling runs code, so nothing loads before these checks pass.
   - It then scores the reference rows on the model's own inputs.
   - A reference day inside the version's train window (`metadata.json` `windows.train`) is left out of the probability test: a model is sharper on the rows it was fitted on, so after a rolling retrain (ADR-043) the probability would drift for that reason alone, and a retrain would make the next one likelier. The fixed-split champion trained on 2015 to 2023, so it keeps every reference day. With no reference day after the window the probability test does not run (`method` `not run`). The feature test keeps every reference day.
   - The image installs scikit-learn and LightGBM at the training lock's versions (`-c Model-Development/requirements.lock`), as Serving does.
6. **Drift uses Evidently's own tests.**
   - One report runs `DataDriftPreset` over the catalog's model inputs and `ValueDrift` on the probability, with Evidently's default test and threshold for each column, by its type and number of values.
   - The one-value-per-date inputs keep their first value of each day and are blank on the other 23 rows. Evidently drops a missing value before it picks its test, so this is the same test as on a frame of one row per date, and one report and one HTML file stay.
   - A column counts as drifted when Evidently's per-column test fails, and that count is checked against Evidently's `DriftedColumnsCount`.
   - A column with no value in the current or the reference rows cannot be tested (Evidently refuses an empty column). It is listed in `drift.json` and not counted.
   - `drift.share` is the drifted count over all model inputs, the contract's denominator.
   - `prediction_drift.method` names Evidently's test, and `score` is its statistic.
   - The thresholds that turn a share into an alert or a retrain stay with #170.
7. **The monitor writes the metrics as a REST call from the runner.**
   - `monitoring.metrics` builds the `projects.timeSeries.create` body in the image, from the contract's `metric-names.json`: names, value types and allowed label values. It is one gauge point per metric at the run's time, on the `global` resource of project 1.
   - The runner posts the body with `ci-writer`'s access token, which is passed in a header and never printed.
   - A null metric writes no point. `forecast_freshness_hours` is written on every run once a forecast file exists. `retrain_decision` is written when today's decision file exists (#170).
   - After a failed step, once the forecasts are downloaded, the metric steps still run and write `forecast_freshness_hours` only. Otherwise a failed grade or drift together with a missed evening would show nothing, since #171's freshness alert waits for a point. The other points would come from a run that did not finish, so they are not written. The run still fails, and Slack names the failed step.
   - `ci-writer` gets `roles/monitoring.metricWriter` on project 1 (`Deployment/terraform/iam.tf`, ADR-037 decision 8).
8. **Nothing is written before the first forecast.** With no manifest or no forecast file there is no version to name, so no monitoring file and no point are written. The run still succeeds.
9. **A dry run writes nothing.** `dry_run` skips the uploads and the metric write, as it already skips the dispatch and Slack.

## Alternatives considered

| Option | Cost | Effort | Failure behavior |
|---|---|---|---|
| **Reference probabilities from the served model, scored offline in the image (chosen)** | $0; a larger image | Medium: the model packages and the checks | A version the registry no longer has fails the drift step, which names it |
| Score the reference rows through `/predict` | $0; about 140 requests a run | Low: no new packages | Load on the live service each evening. Each request must carry a live `data_version` the rows were not built from |
| Compare with earlier live forecasts' probabilities | $0 | Low | Null most days in a two-week live run: there is nothing earlier to compare |
| Feature drift against the training years 2015 to 2023 | $0 | Low | The five weather inputs drift every day from the change of source alone, so `drift.share` stops meaning anything |
| Every earlier year as the reference | $0 | Low | Mixes the two weather sources, so the weather inputs drift for the same reason |
| Write the metrics with the Cloud Monitoring client library in the image | $0 | Low | Needs network in the container and credentials mounted into it, which the image's design avoids |
| Graded rows in one growing file | $0 | Low | Each run rewrites the whole history; a partial write loses it |

## Consequences

- The Monitoring image now holds Evidently, Fairlearn, scikit-learn, LightGBM and their packages, pinned in `Monitoring/requirements.txt`. The build takes a few minutes, and the workflow's timeout is 30 minutes.
- The monitor reads project 2's registry through `deploy.py`, whose dry run warns, rather than stops, when the checkout is not the tip of main.
- The bucket gains `monitoring/graded/` and `monitoring/drift/`, under the prefix `ci-writer` may write.
- Prit applies `ci_writer_metric_writer`. It costs nothing, and removing the resource takes the grant away. Until it is applied, the metric write fails with a 403 and the run fails at "Write the metrics to Cloud Monitoring".
- #188 (D15-docs) writes the README section and the runbook steps.

## Revisit when

- the weather source of the live rows or of 2024 onward changes;
- the 311 change points make request features drift for a reason other than demand;
- #170's calibration finds Evidently's default per-column tests too loose or too strict for its thresholds;
- a day-level input starts to vary by neighborhood (a per-zone alert, a second weather station);
- a reader needs the graded rows (give them a contract), or the forecast history makes downloading every forecast file slow;
- the served model is no longer a scikit-learn and LightGBM object that loads without the training code.
