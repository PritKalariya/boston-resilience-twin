# Runbook: Evening forecast inputs

## Evening forecast inputs (#160, ADR-039)

What an evening run adds, how to start one and what it writes: [Data-Pipeline README, "Evening forecast inputs"](../../Data-Pipeline/README.md#evening-forecast-inputs). The steps below assume the full build's downloads and `dvc repro` ran for the same as-of date ([Data versions (#40)](dvc.md#data-versions-40)).

### Is it an evening run?

`check_range` logs the run's as-of date, and ` (evening run)` after it when the run was triggered from 18:00 up to midnight Boston on that date:

```bash
grep -rh "as of" "Data-Pipeline/logs/dag_id=daily_pipeline/run_id=<run id>/task_id=check_range/"
```

On `evening-2026-12-02` it printed:

```
full build 2015-01-01_latest, as of 2026-12-02 (evening run): legacy years [2015, 2016, 2017, 2018, 2019, 2020, 2021, 2022, 2023, 2024, 2025, 2026], outputs in /opt/airflow/repo/Data-Pipeline/data
```

A run triggered before 18:00, after midnight, or with `as_of` set to an earlier date builds the history only. To get tomorrow's rows, trigger a new run in the evening; clearing and rerunning a task of the earlier run keeps that run's as-of date and its `run_after`, so it stays a history run.

### Check tomorrow's rows

`forecast_rows` prints one line when it writes the file. On `evening-2026-12-02`:

```
24 rows for 2026-12-03 (as of 2026-12-02), 31 inputs, 311 days up to 2026-12-01, cutoff 2026-12-02 23:00:00+00:00; wrote /opt/airflow/repo/Data-Pipeline/data/forecast/2026-12-02/features.parquet
```

The file must match the contract fixture's schema exactly (`docs/contracts/predict.md`, "The forecast rows file"):

```bash
python -c "
import pyarrow.parquet as pq, sys
rows = pq.read_table(f'Data-Pipeline/data/forecast/{sys.argv[1]}/features.parquet')
fixture = pq.read_schema('docs/contracts/fixtures/forecast-rows/2026-11-25/features.parquet')
print(rows.num_rows, 'rows;', 'schema matches the contract fixture' if rows.schema.equals(fixture) else 'SCHEMA DIFFERS')
" $BRT_AS_OF
```

On 2026-12-02 it printed `24 rows; schema matches the contract fixture` for the Airflow run's file and for the by-hand one.

### Parity

Run `python Data-Pipeline/scripts/forecast_parity.py` once the forecast day is over. It leaves out an answer fetched before the cutoff or after the forecast day began, and a day whose year file was fetched before D + 1 12:00 UTC (not final yet), naming each one. It prints one row per evening and exits 1 when a daily value differs by more than 0.05 in its own unit.

On 2026-12-02, with the GFS year file fetched at 05:52 UTC, it printed the two evenings it left out, a table with one row per evening, and this summary:

```
left out 2026-11-30: the year files were not fetched after 2026-12-02 12:00:00+00:00 yet (rerun open_meteo.py)
left out 2026-12-01: the year files were not fetched after 2026-12-03 12:00:00+00:00 yet (rerun open_meteo.py)
...
| 2026-11-29 | 2026-11-29 23:15:03+00:00 | 2026-11-30 | 9.2 | 0.0 | 0.0 | 0.0 | 0.0 | 39 | 0 | 9.2 |

11 evenings; largest daily difference 9.200 (tolerance 0.05)
1 evenings differ by more than 0.05: 2026-11-29
```

`raw_day1_differ` and `raw_day2_differ` count the hourly values that changed after the evening; the daily columns are what the model reads. Hours can differ and the day still match, when they fall outside the hours the availability rule takes from that column. The over-tolerance evening of 2026-11-29 and what caused it are on [#160](https://github.com/PritKalariya/boston-resilience-twin/issues/160#issuecomment-7336427651).

A day over the tolerance means the evening run fed the model other weather than the history shows: the API filled an hour the availability rule uses, or a GFS run arrived more than 7 hours late. That is ADR-039's first "Revisit when": raise it with the owner before the live forecasts are relied on.

### When an evening run fails

Each failure stops the task before it writes, so no row is built from missing or early data. The failure alert (`ALERT daily_pipeline.<task> failed in run <run> ...`, [Pipeline alerts (Slack)](local-stack.md#pipeline-alerts-slack)) names the task. After the cause clears, clear the failed task and its downstream tasks in the same run: they keep the run's as-of date, so they still run as the evening run.

| Task | Message | Cause and fix |
|---|---|---|
| `ingest_alert_history` | `FreshnessError: the IEM pull from ... is older than the cutoff ...` or `the NWS snapshot from ... is older than the cutoff ...` | A download ran before 18:00, which a run triggered by hand before the cutoff and then cleared can do. Trigger a new evening run. |
| `ingest_alert_history` | `FreshnessError: the IEM pull from ... lacks n NWS message(s) sent before the cutoff ...` | IEM has not published an alert the NWS sent before 18:00. The task retries on its own; if it keeps failing, check https://mesonet.agron.iastate.edu and clear the task later. Never skip the check: a missing alert would count as zero. |
| `ingest_alert_history` | `FreshnessError: no NWS alert snapshot in ...` | `ingest_nws_alerts` failed or wrote nothing (often `NWS_USER_AGENT is not set`). Fix it and clear both tasks. |
| `ingest_open_meteo` | `... evening answer for <as_of> not stored: ... is after ..., when <D> began` (a warning; the task succeeds) | The task ran at or after midnight Boston, so its answer would not show the evening. Nothing to fix for the rows; that evening has no parity row. |
| `forecast_rows` | `daily counts end on ..., but the features of <D> read 311 days up to ...; rerun the 311 downloads and daily_counts (an export is behind)` | A 311 export is behind D - 2. Check the two 311 downloads' logs; clear `ingest_legacy_311`, `ingest_new_311` and their downstream tasks once the city's files have the days. |
| `forecast_rows` | `day_before_ncep_gfs_global/<year>.json was fetched ..., before the cutoff ...; run ingest_open_meteo after the cutoff` | The GFS year file holding D's hours was fetched before 18:00. Clear `ingest_open_meteo` and its downstream tasks. |
| `forecast_rows` | `<D> has no <features>; check the evening's Open-Meteo and tide downloads` | A weather or tide value of D is missing. Read the `ingest_open_meteo` and `ingest_tides` logs (a failed year, a short answer) and clear them once the source has the hours. |

The parity table, the stored answers and the rows file stay under `Data-Pipeline/data/`, gitignored. Delete nothing in `evening/`: the parity check reads every answer in it.
