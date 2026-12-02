# Runbook: Bias slicing and mitigation

## Bias slicing (#32)

`bias_slicing.py` slices the labels and the located requests by neighborhood, ACS group, flood zone and 311 system, and tests each gap. It is the `bias_slicing` task, after `validate_processed`.

```bash
python Data-Pipeline/scripts/bias_slicing.py   # about 40 s on the full build
```

- **Reads** `Data-Pipeline/data/processed/labels.parquet` (`surge_labels`), `Data-Pipeline/data/interim/311_located.parquet` (`spatial_join`) and the static layers in `Data-Pipeline/data/interim/static/`; thresholds in `Data-Pipeline/config/bias_slicing.csv`.
- **Writes** `slices.csv` (every rate, with numerator and denominator), `gaps.csv` (every test) and `report.md` to `Data-Pipeline/data/interim/reports/bias/` (a slice's own `interim/reports/bias/` for a slice run). It prints how many gaps are significant; a gap never fails the task.
- **Reviewed copy.** After a `dvc repro` whose results go to review, copy the three files to `Data-Pipeline/reports/bias/` in the PR, with the refreshed `dvc.lock` and the outputs pushed, so `dvc pull` reproduces the committed report; note the data dates in the PR.
- **DVC.** It is the `bias_slicing` stage of `Data-Pipeline/dvc.yaml` (ADR-024), so `dvc repro` reruns it when the labels, the located requests, the static layers or `bias_slicing.csv` change.
- **A significant gap** fails the four-fifths rule (`ratio_min`) and its test gives p under `alpha`. A group with no surges is tested like any other. The tests assume independent days, while one storm raises many at once, so read the ratio first; and the system slice compares two different years, so weather is mixed into it. Change either only in a reviewed PR; #33 decides what to do about each gap.
- **Run only this task in Airflow** with `docker compose exec airflow-scheduler airflow tasks test daily_pipeline bias_slicing`, after `docker compose exec airflow-scheduler airflow dags pause daily_pipeline`. The test creates a temporary run, and while the DAG is unpaused the scheduler starts that run's other tasks too, downloads and `ingest_static_layers` included, which clears `interim/static/` while the test reads it.
- **Student areas** (#126): neighborhoods with at least `student_area_factor` (2) times the city's share of residents in college or graduate school (ACS B14002) form the `student_area` slice, and `poverty_share_without_student_areas` repeats the poverty split without them. They are diagnostics: the gate groups (ADR-026) stay #32's poverty split.
- **Missing locations** count under the neighborhoods their recorded 311 neighborhood name covers, learned from the placed requests with the same name (`name_unit_min_share`, `name_min_placed`); the report lists the names. Most requests without coordinates have no usable name, so these shares are lower bounds.

## Bias mitigation (#33, ADR-025)

Self-relative 311 lags (`{group}_rel_last`, `{group}_rel3`, `rel7`, `rel28` in `features.parquet`) are the default model inputs in place of the raw counts, because the raw counts carry the reporting gap #32 found. `feature_table` builds both; `feature_catalog.csv` marks which ones the model uses, and Model Development compares the two before fixing the inputs (ADR-025).

```bash
python Data-Pipeline/scripts/bias_mitigation.py   # before and after numbers, about 6 s
```

- **Reads** `features.parquet`, `labels.parquet`, the static layers, `bias_slicing.csv` (`ratio_min`) and `labels_features.csv` (`feature_groups`).
- **Writes** `mitigation.csv` (every group mean) and `mitigation.md` to `Data-Pipeline/data/interim/reports/bias/`. It is not a DAG task or DVC stage: rerun it after a `dvc repro` that changes the features or labels, and copy both files to `Data-Pipeline/reports/bias/` with the #32 files.
- **A self-relative lag is missing** until the neighborhood has a baseline (from January 2016), never filled; the leakage check reads it by date like the raw lags.
