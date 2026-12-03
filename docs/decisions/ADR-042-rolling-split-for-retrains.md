# ADR-042: A retrain rolls its splits with the data manifest; the reference backtest keeps the fixed dates

- Status: accepted; amends ADR-027 (its fixed splits stay for the reference backtest, and a retrain rolls them) and, for retrains only, ADR-003 (model choice on the 2024 validation year, and observed weather in training)
- Date: 2026-12-01
- Owner: Pu1ni2
- Phase: deploy

## Context

Every training run so far uses the fixed windows in `Model-Development/config/training.csv` (ADR-003, ADR-027): train 2015 to 2023, validation 2024, test 2025-01-01 to 2026-06-30. Later days are dropped.

ADR-037 (decision 6) has the drift-threshold rule (#170) trigger a retrain, and ADR-026's gates decide whether it replaces the champion. D13 (#167) makes `model.yml` train on the data that a manifest names: the evening run's labels and features (#162, `docs/contracts/data-manifest.md`). A retrain on the fixed windows would learn nothing from the days since 2024. It would also be checked on the same 2024 days as the champion, so neither model would be scored on the days whose drift triggered it.

These facts shape the decision:
- A day's labels are final 48 hours after the day ends. The manifest names the newest final day, `last_final_label_date`: on the evening of `as_of` it is `as_of` minus 3 (`live_manifest.py`). The labels file also holds the newer, provisional days.
- The weather inputs are observed weather (NOAA GHCN-D) for 2015 to 2023 and the GFS day-before forecast from 2024 on (`Data-Pipeline/config/feature_catalog.csv`; ADR-003). 2024-01-01 to 01-20 have no forecast.
- On the current data version (`cf3945f8`, built with as_of 2026-11-26) the labels run to 2026-11-24 and the last final day is 2026-11-23.

## Decision

1. **A split policy, for runs that name a manifest.** `training.csv` gets `split_policy`, `fixed` or `rolling`; the committed value is `rolling`.
   - A run given `--manifest` takes the policy. D13 passes the manifest it pulled.
   - A run from the git `dvc.lock`, with no manifest, always keeps `training.csv`'s dates. That is the reference backtest that the README, ADR-026's gate and ADR-027's numbers describe, and the DVC stage `select`.
   - `run.json`, the MLflow tag `split_policy` and the registry's `windows` record what a run used.
2. **The rolling windows**, from the manifest's `last_final_label_date` L:
   - test is L-29 to L (`rolling_test_days` 30);
   - validation is the 365 days before that (`rolling_validation_days` 365), every season once, like the fixed year;
   - train is every day from `train_start` before validation;
   - the days after L have provisional labels and fall in no split;
   - a run whose labels end before L fails and names both dates (`training_data.load_table`), since test would otherwise hold fewer than 30 days without a word.

   On the current data:

   | window | from | to |
   |---|---|---|
   | train | 2015-01-01 | 2025-10-24 |
   | validation | 2025-10-25 | 2026-10-24 |
   | test | 2026-10-25 | 2026-11-23 |
   | provisional, left out | 2026-11-24 | 2026-11-24 |
3. **The inner fold years stay 2019, 2022 and 2023.** Every run checks that each is a whole year inside its train window and not down-weighted (`training_data.load_settings`). On the current data a rolling train window ends on 2025-10-24, so all three fit, and it only moves later. The years are not recomputed on each retrain, so a candidate chooses its settings on the same years as in the reference.
4. **Training weather (amends ADR-003 for retrains).** A rolling train window holds the days from 2024 on, whose weather inputs come from the day-before forecast. At L = 2026-11-23 that is 15,432 train rows (18.0 percent), plus 480 with missing weather.
   - **This is an option ADR-003 rejected.** Its alternatives table rejected "Forecast weather in training where it exists, observed before", because the model can learn the switch instead of the weather. It is accepted for retrains for three reasons:
     - The switch is not a model input. `wx_source`, which marks observed or forecast weather, has `use_in_model` no in `feature_catalog.csv`.
     - With observed weather only, every retrain's train window would end on 2023-12-31, so a retrain could never learn from a later day (the alternatives row "Retrains on observed weather only").
     - A retrain replaces the champion only when it beats it on the same validation rows (decision 6), and "Revisit when" names the check if retrains keep losing.
   - **It settles ADR-003's last "Revisit when"** ("The training years change, for example to add 2024") for retrains. The reference backtest keeps 2015 to 2023. ADR-003's history rule still holds on a rolling train window: on the 2026-11-26 data version, every model input covers 2024 and 2025 at the missing share it has in 2016 to 2023. The exception is the five weather inputs on the 20 January 2024 days (Srikar's check in the review of #206).
   - **Snowfall is a third kind of weather.** GFS stored no snowfall before 2024-12-06. So from 2024-01-21 to 2024-12-05, `wx_snowfall_mm` is `fill_snowfall`'s estimate from the same forecast: precipitation x 7 at or below 1 C (the GFS ratio of 0.7 cm of snow per mm; `feature_catalog.csv`, `open_meteo_forecast.py`). About 10.5 months of a retrain's training snowfall are estimated.
   - ADR-003 keeps observed weather in training, which makes the backtest an upper bound. A retrain instead also learns from the forecasts it is scored on live.
   - The 20 days of January 2024 with no forecast (480 rows) become train rows with missing weather. The trees learn a branch for a missing value, and the logistic regression takes the median with a missing flag (`models.py`).
   - Validation and test rows with no forecast are still not scored (`forecast_inputs`, unchanged).
5. **Model choice on the rolling validation window (amends ADR-003 for retrains).** A retrain picks its threshold and its winner on its own validation window. Tuning (M6, `tuned_params.yaml`) and the sensitivity analysis (M10) stay on the fixed split, and a retrain reuses the tuned parameters.
6. **ADR-026 is unchanged.**
   - The gates are the same: the F1 margin over the seasonal baseline trained on the same windows, the fairness gap, and the champion rule.
   - On a retrain, `registry.py rescore` is given the same manifest. It scores the champion on the challenger's rolling validation rows, days neither model trained on, so the champion rule compares like with like as the window moves.
   - ADR-026's reopen condition "the validation split changes" concerns the reference split, which stays. The bias step still counts each group's validation surges on every retrain, and merges a group under the floor as the gate does.
7. **The rolling test window is reported, never a gate.** Thirty days hold few surges, or none outside winter: on the current data, 2026-10-25 to 2026-11-23 holds no surge, so the candidates' test F1 is undefined. The window also moves with every retrain, so test results are not compared across retrains. ADR-027 rejected "the test window through the latest data" for the reference comparison, and that comparison keeps its fixed test window.
8. **Every step loads the same windows.** The workflow steps that read windows (train, evaluate, rescore_champion, reload_check), `train.py`, `selection.py`, `bias.py` and `registry.py` take `--manifest`. Evaluate, the reload check and `bias.py` stop unless their windows are the ones the run recorded in `run.json`.

**Evidence.** Both runs used the training image on `cf3945f8`, on 2026-12-01. The rolling run's manifest is D5's fixture with `as_of` 2026-11-26, `last_final_label_date` 2026-11-23 and the two training files' md5.

| | fixed (no manifest) | rolling (the manifest) |
|---|---|---|
| train | 2015-01-01 to 2023-12-31: 70,008 rows | 2015-01-01 to 2025-10-24: 85,920 rows: 15,432 (18.0%) on forecast weather, 480 (2024-01-01 to 01-20) with missing weather, the rest observed |
| validation | 2024: 8,784 rows, 421 surges; 8,304 rows and 379 surges scored | 2025-10-25 to 2026-10-24: 8,760 rows, all scored, 506 surges |
| test | 2025-01-01 to 2026-06-30: 13,104 rows, 669 surges | 2026-10-25 to 2026-11-23: 720 rows, no surge |
| left out | 3,528 rows after 2026-06-30 | 24 rows of 2026-11-24, provisional |
| validation F1: baseline, logistic regression, XGBoost, LightGBM | 0.1219, 0.2888, 0.3317, 0.3435 | 0.1854, 0.5612, 0.6090, 0.6090 |
| winner and gates | LightGBM; gate 0.1719; promote | LightGBM; gate 0.2354; promote |
| fairness gap, worst group | 0.043, higher | 0.008, lower |
| validation surges, higher and lower group | 182 and 197 | 232 and 274 |
| winner's test F1 against the baseline's | 0.4534 against 0.1549 | undefined (no surge, no alarm) against 0.0000 |

- Both runs pass the missing-share check (`training_data.check_missing_gaps`) and `train.py`'s rule that every split has scored rows, and the reload check matches every validation row.
- The champion comparison a retrain would face: the fixed winner, trained on 2015 to 2023 and re-scored on the rolling validation rows (`registry.score_champion`), gets F1 0.6058 (tp 252, fp 74, fn 254). The rolling winner gets 0.6090 (tp 264, fp 97, fn 242) on the same 506 surges, so the champion rule would promote it.
- The fixed run matches `main`'s code on the same machine in every metric (all 82 numbers of `selection.json`, and `test_slices.csv` byte for byte).

## Alternatives considered

| Option | Cost | Effort | Failure behavior |
|---|---|---|---|
| **Rolling for runs given a manifest, fixed for the git `dvc.lock` (chosen)** | $0 | Small | A step given another manifest than training's would read other days: evaluate, the reload check and `bias.py` stop on it, and the champion re-score fails on different validation rows |
| Rolling for every run | $0 | Small | The reference backtest moves with each data version, so the README's and the ADRs' numbers stop being reproducible |
| Fold years recomputed on each retrain (the last three whole train years) | $0 | Small | The candidates choose their settings on different years each time, so retrains and the reference are not comparable |
| Retrains on observed weather only (train ends 2023-12-31) | $0 | None | A retrain never learns from a day after 2023 and changes little beyond its threshold, so retraining cannot answer drift |
| A test window that grows with the data | $0 | None | ADR-027's objection: test results stop being comparable; every new final day goes to test instead of training |
| A validation window shorter than a year | $0 | None | The threshold and the winner are chosen on the latest season only |

## Consequences

- For a retrain to roll, D13 (#167) passes `--manifest` to the four steps, with the manifest it pulls, and it owns the data version of such a run. Until then `model.yml` passes no manifest, so every run stays fixed.
- `Model-Development/dvc.lock` is refreshed with the fixed selection `20261201T235751Z-selection` from the training image. Every metric equals `main`'s code on the same machine. Against the previous lock (`20261126T061725Z-selection`, made on another machine), only the logistic regression's log loss and Brier skill differ, in the 12th significant digit.
- #187 writes the README section and the runbook steps.
- ADR-003's and ADR-027's status lines point here. `CLAUDE.md`'s data and model rules name the retrain case.

## Revisit when

- labels become final on another schedule than 48 hours after the day;
- the weather source changes, or observed weather in training is wanted again;
- ADR-026's gates change;
- a fold year stops fitting inside a rolling train window;
- the rolling test window keeps holding no surge (it held none at L = 2026-11-23): lengthen it, or drop it for retrains;
- retrains lose to the champion on most triggers: the mix of observed and forecast weather in training is one cause to check.
