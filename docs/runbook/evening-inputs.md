# Runbook: Evening forecast inputs

## Evening forecast inputs (#160, ADR-039)

What the inputs are, how to start an evening run and what it writes: [Data-Pipeline README, "Evening forecast inputs"](../../Data-Pipeline/README.md#evening-forecast-inputs). The steps below assume the full build's downloads and `dvc repro` ran for the same as-of date ([DVC and reproducibility](../../Data-Pipeline/README.md#dvc-and-reproducibility)).

On airflow-vm, `daily_pipeline` runs itself every day at 18:05 Boston (#162, ADR-041), so each scheduled run there is an evening run. Its publishing tasks, its 20:00 check and its alerts are in [The evening run (#162, ADR-041)](airflow-vm.md#the-evening-run-162-adr-041). Anywhere else the DAG is triggered by hand.

The commands below run from the repo root: on a laptop with the stack up, and on airflow-vm from `/opt/boston-resilience-twin` with `sudo` before `jq` and `docker compose`. `jq` runs on the host (airflow-vm has it); Python runs inside the scheduler container, which has `pandas` and `pyarrow`.

### Is it an evening run?

A run is the evening run of its as-of date A when its `run_after`, the time it was scheduled or triggered, falls from the cutoff, 18:00 Boston on A (`forecast_cutoff_local` in `Data-Pipeline/config/labels_features.csv`), up to midnight (`is_evening` in `pipeline_steps.py`). A is the Boston date of `run_after` unless the run's `as_of` param sets it. Only the evening run of the full build writes tomorrow's rows.

`check_range` logs the run's as-of date, and ` (evening run)` after it for an evening run. Airflow 3 writes task logs as JSON lines, so print the `event` field of each line:

```bash
jq -r 'select(.event | tostring | contains("as of")) | .event' "Data-Pipeline/logs/dag_id=daily_pipeline/run_id=<run id>/task_id=check_range/attempt=1.log"
```

Run on airflow-vm on 2026-12-06 for the scheduled run `scheduled__2026-12-05T23:05:00+00:00`, it printed:

```
full build 2015-01-01_latest, as of 2026-12-05 (evening run): legacy years [2015, 2016, 2017, 2018, 2019, 2020, 2021, 2022, 2023, 2024, 2025, 2026], outputs in /opt/airflow/repo/Data-Pipeline/data
```

A run triggered before 18:00, after midnight, or with `as_of` set to an earlier date builds the history only. So does a slice (`start` or `end` set), even though `check_range` logs ` (evening run)` for it. In all of these `forecast_rows` writes nothing and still ends `success`: it logs `<range> is not an evening run of the full build, so tomorrow's rows are not written` and returns. A green `forecast_rows` is not proof of rows; read its line below. To get tomorrow's rows, trigger a new run in the evening. Clearing a task of the earlier run keeps that run's as-of date and its `run_after`, so it stays a history run.

### Check tomorrow's rows

When it writes the file, `forecast_rows` logs one line:

```bash
jq -r 'select(.event | tostring | contains("rows for")) | .event' "Data-Pipeline/logs/dag_id=daily_pipeline/run_id=<run id>/task_id=forecast_rows/attempt=1.log"
```

For the same run it printed:

```
24 rows for 2026-12-06 (as of 2026-12-05), 31 inputs, 311 days up to 2026-12-04, cutoff 2026-12-05 23:00:00+00:00; wrote /opt/airflow/repo/Data-Pipeline/data/forecast/2026-12-05/features.parquet
```

The file must match the contract fixture's schema exactly (`docs/contracts/predict.md`, "The forecast rows file"). Set the run's as-of date first:

```bash
export BRT_AS_OF=<as-of date>
docker compose exec -T -w /opt/airflow/repo airflow-scheduler python -c "
import pyarrow.parquet as pq, sys
rows = pq.read_table(f'Data-Pipeline/data/forecast/{sys.argv[1]}/features.parquet')
fixture = pq.read_schema('docs/contracts/fixtures/forecast-rows/2026-11-25/features.parquet')
print(rows.num_rows, 'rows;', 'schema matches the contract fixture' if rows.schema.equals(fixture) else 'SCHEMA DIFFERS')
" $BRT_AS_OF
```

On airflow-vm on 2026-12-06, with `BRT_AS_OF=2026-12-05`, it printed `24 rows; schema matches the contract fixture`. On 2026-12-02 it printed the same for the local stack's file of `evening-2026-12-02` and for the by-hand one.

### Parity

Nothing runs `forecast_parity.py` on its own: neither the DAG nor airflow-vm calls it. The evening inputs' owner (CLAUDE.md, "Owners") runs it by hand once a day while the live run lasts, after that evening's run, on the machine that stored the answers:

```bash
docker compose exec -T -w /opt/airflow/repo airflow-scheduler python Data-Pipeline/scripts/forecast_parity.py
```

It compares each stored evening answer with the archive through the same availability rule. A day's archive values are final once the GFS year file was fetched after D + 1 12:00 UTC (`FINAL_AFTER` in `forecast_parity.py`). Each evening run fetches it again, so after the run of A it can compare the evenings up to A - 2. It prints one row per evening and exits 1 when a daily value differs by more than `TOLERANCE` (0.05 in its own unit, also in `forecast_parity.py`).

It leaves out an answer it cannot compare and prints why, one line each:
- `left out <A>: fetched ..., before the cutoff ...`: an answer saved before 18:00.
- `left out <A>: fetched ..., after <D> began at ...`: an answer saved after midnight.
- `left out <A>: the year files were not fetched after ... yet (rerun open_meteo.py)`: D's archive is not final yet. The next evening run fetches it.
- `no evening to compare yet`: no answer can be compared yet. It exits 0.

airflow-vm has stored its own answers since the evening of 2026-12-04. Run there on 2026-12-06, before that evening's run, it printed:

```
left out 2026-12-04: the year files were not fetched after 2026-12-06 12:00:00+00:00 yet (rerun open_meteo.py)
left out 2026-12-05: the year files were not fetched after 2026-12-07 12:00:00+00:00 yet (rerun open_meteo.py)
no evening to compare yet
```

The answers of 2026-11-19 to 2026-12-01 came from a scheduled job on a team laptop, with the request `--evening` sends, before the evening run stored its own; the job is not in the repo (#197). Those of 2026-11-19 to 2026-11-29 are attached to [#160](https://github.com/PritKalariya/boston-resilience-twin/issues/160#issuecomment-7296148149), so the result below can be rerun: unzip them into `Data-Pipeline/data/state/open_meteo/day_before_ncep_gfs_global/` and run the command above.

On 2026-12-02, with the GFS year file fetched at 05:52 UTC, it printed the two evenings it left out, a table with one row per evening, and this summary:

```
left out 2026-11-30: the year files were not fetched after 2026-12-02 12:00:00+00:00 yet (rerun open_meteo.py)
left out 2026-12-01: the year files were not fetched after 2026-12-03 12:00:00+00:00 yet (rerun open_meteo.py)
...
| 2026-11-29 | 2026-11-29 23:15:03+00:00 | 2026-11-30 | 9.2 | 0.0 | 0.0 | 0.0 | 0.0 | 39 | 0 | 9.2 |

11 evenings; largest daily difference 9.200 (tolerance 0.05)
1 evenings differ by more than 0.05: 2026-11-29
```

Ten evenings were within the tolerance, each 0.000 at three decimals. The evening of 2026-11-29 was over it: 9.2 mm of precipitation more on 2026-11-30 than the archive. Rerun on 2026-12-06 in the local stack, with the year file fetched on 2026-12-04, it also compared 2026-11-30 and 2026-12-01: twelve evenings within the tolerance, each 0.000, and 2026-11-29 over it again, so it exited 1. `raw_day1_differ` and `raw_day2_differ` count the hourly values that changed after the evening; the daily columns are what the model reads. Hours can differ and the day still match, when they fall outside the hours the availability rule takes from that column. What caused 2026-11-29 is on [#160](https://github.com/PritKalariya/boston-resilience-twin/issues/160#issuecomment-7336427651).

**When it exits 1.** The evening run is not stopped or failed: parity runs by hand, outside the DAG. A day over the tolerance means the evening run fed the model other weather than the history shows: the API filled an hour the availability rule uses, or a GFS run arrived later than `forecast_issue_margin_hours` (7, in `labels_features.csv`) allows. 2026-11-29 is a known limitation: the [decision on #160](https://github.com/PritKalariya/boston-resilience-twin/issues/160#issuecomment-7353951547) changes nothing before 2026-12-06, and if more evenings go over, the fix is decided after that in its own issue and ADR. A new date over the tolerance is ADR-039's first "Revisit when": post its output on [#160](https://github.com/PritKalariya/boston-resilience-twin/issues/160).

`evening/2026-11-29.json` stays on the laptop that stored it (airflow-vm's answers start on 2026-12-04), so every run there from now on exits 1, and its last line names 2026-11-29. A new failure is any other date on that line.

### When an evening run fails

Each failure stops the task before it writes, so no row is built from missing or early data. The failure alert (`ALERT daily_pipeline.<task> failed in run <run> ...`, [Pipeline alerts (Slack)](local-stack.md#pipeline-alerts-slack)) names the task. After the cause clears, clear the failed task and its downstream tasks in the same run: they keep the run's as-of date, so they still run as the evening run. What the freshness check tests is in "Evening freshness check" under [Surge labels and features (#16)](data-pipeline.md#surge-labels-and-features-16); the fixes are here.

| Task | Message | Cause and fix |
|---|---|---|
| `ingest_alert_history` | `FreshnessError: the IEM pull from ... is older than the cutoff ...` or `the NWS snapshot from ... is older than the cutoff ...` | Not seen in an Airflow run: no `daily_pipeline` log in #160's local stack or on airflow-vm has a `FreshnessError` (checked 2026-12-06). An evening run pulls again (`--download`) after `ingest_nws_alerts` took a new snapshot. By hand, it comes from `alert_history.py` without `--download`, or without `pipeline_steps.py ingest_nws_alerts` after 18:00 first. Run both again in the evening. |
| `ingest_alert_history` | `FreshnessError: the IEM pull from ... lacks n NWS message(s) sent before the cutoff ...` | IEM has not published an alert the NWS sent before 18:00. The task retries on its own; if it keeps failing, check https://mesonet.agron.iastate.edu and clear the task later. Never skip the check: a missing alert would count as zero. |
| `ingest_alert_history` | `FreshnessError: no NWS alert snapshot in ...` | The snapshot folder has no snapshot file: a by-hand run before `pipeline_steps.py ingest_nws_alerts`, or a new clone. Run it first. In Airflow a failed `ingest_nws_alerts` leaves this task `upstream_failed` instead, with no message: fix `ingest_nws_alerts` (often `NWS_USER_AGENT is not set`) and clear it with its downstream tasks. |
| `ingest_alert_history` | `FreshnessError: .../_downloads.json has no pull time for [...]; run with --download` | A by-hand `alert_history.py` without `--download` on a state folder that never pulled those years. Run it with `--download`. |
| `ingest_open_meteo` | `... evening answer for <as_of> not stored: ... is after ..., when <D> began` (a warning; the task succeeds) | The task ran at or after midnight Boston, so its answer would not show the evening. Nothing to fix for the rows; that evening has no parity row. |
| `forecast_rows` | `forecast_rows cannot start: missing ...` | An input is missing; the message ends with the steps to run: the full build's `daily_counts`, `ingest_alert_history`, `ingest_open_meteo` and `ingest_tides` for the same as-of date. |
| `forecast_rows` | `.../state/open_meteo/day_before_ncep_gfs_global/_manifest.json not found; run ingest_open_meteo in the evening run` | The GFS set was never downloaded on this machine. Clear `ingest_open_meteo` and its downstream tasks. |
| `forecast_rows` | `daily counts end on ..., but the features of <D> read 311 days up to ...; rerun the 311 downloads and daily_counts (an export is behind)` | A 311 export is behind D - 2. Check the two 311 downloads' logs; clear `ingest_legacy_311`, `ingest_new_311` and their downstream tasks once the city's files have the days. |
| `forecast_rows` | `day_before_ncep_gfs_global/<year>.json was fetched ..., before the cutoff ...; run ingest_open_meteo after the cutoff` | The GFS year file holding D's hours was fetched before 18:00. Clear `ingest_open_meteo` and its downstream tasks. |
| `forecast_rows` | `<D> has no <features>; check the evening's Open-Meteo and tide downloads` | A weather or tide value of D is missing. Read the `ingest_open_meteo` and `ingest_tides` logs (a failed year, a short answer) and clear them once the source has the hours. |
| `forecast_rows` | `.../feature_catalog.csv has no use_in_model = yes feature` or `the feature table has no ..., which the catalog marks use_in_model = yes` | `Data-Pipeline/config/feature_catalog.csv` and the feature code disagree, which a PR changed. The inputs are the `/predict` contract (`docs/contracts/predict.md`): open an issue with the message; rerunning does not help. |
| `forecast_rows` | `AssertionError: N rows for M units` | The rows of D are not one per unit: a bug, not the data. Open an issue with the log. |

The stored answers and the rows file stay under `Data-Pipeline/data/`, gitignored; the parity check only prints its table. Delete nothing in `evening/`: the parity check reads every answer in it.
